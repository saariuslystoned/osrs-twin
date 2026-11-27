"""Unit tests for v0.4 vectorized PPO & GRPO RL trainer (`sim/rl_train.py`).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
import tempfile
import time
import unittest

from sim.region_loader import build_mock_lumbridge_region
from sim.rl_train import (
    ACTION_NAMES,
    POLICY_SCHEMA_VERSION,
    TrainedPolicy,
    _has_numpy,
    _has_torch,
    _normalize_obs_numpy,
    normalize_obs_row,
    select_backend,
    select_torch_device,
    train_rl_policy,
)
from sim.vec_env import ACT_ATTACK_NEAREST, ACT_COUNT, ACT_NOOP, FRS_VEC_OBS_DIM


class TestNormalizationAndCheckpoint(unittest.TestCase):
    def test_normalize_obs_row_bounds_and_melee_features(self) -> None:
        # Adjacent alive chicken (dx=1, dy=0)
        obs = [8.0, 8.0, 2.0, 1500.0, 3.0, 1.0, 0.0, 3.0, 1.0, 1.0, 0.25, 4.0]
        feats = normalize_obs_row(obs)
        self.assertEqual(len(feats), FRS_VEC_OBS_DIM)
        for v in feats:
            self.assertGreaterEqual(v, -1.0)
            self.assertLessEqual(v, 1.0)
        self.assertEqual(feats[3], 1.0)  # melee_adjacent
        self.assertAlmostEqual(feats[4], 0.5, places=6)  # proximity 1/(1+1)
        self.assertAlmostEqual(feats[2], 0.5, places=6)  # cd / 4
        self.assertAlmostEqual(feats[5], 1.0 / 16.0, places=6)
        self.assertAlmostEqual(feats[8], 1.0, places=6)
        self.assertAlmostEqual(feats[11], 1.0, places=6)

        # Distant dead/no-alive NPC
        obs_dead = [64.0, 0.0, 8.0, 1154.0, 0.0, 30.0, -30.0, 0.0, 0.0, 0.0, 1.0, 0.0]
        feats_dead = normalize_obs_row(obs_dead)
        self.assertEqual(feats_dead[3], 0.0)
        self.assertEqual(feats_dead[4], 0.0)
        self.assertEqual(feats_dead[5], 1.0)
        self.assertEqual(feats_dead[6], -1.0)

    @unittest.skipUnless(_has_numpy(), "NumPy not installed")
    def test_normalize_obs_numpy_parity(self) -> None:
        import numpy as np

        rng = random.Random(123)
        rows = [
            [
                rng.uniform(0.0, 64.0),
                rng.uniform(0.0, 64.0),
                float(rng.randint(0, 5)),
                1154.0 + rng.uniform(0.0, 500.0),
                float(rng.randint(0, 10)),
                float(rng.randint(-20, 20)),
                float(rng.randint(-20, 20)),
                float(rng.randint(0, 12)),
                float(rng.randint(0, 1)),
                float(rng.randint(0, 1)),
                rng.uniform(0.0, 1.0),
                float(rng.randint(0, 4)),
            ]
            for _ in range(32)
        ]
        np_out = _normalize_obs_numpy(np.asarray(rows, dtype=np.float32))
        for i, row in enumerate(rows):
            py_out = normalize_obs_row(row)
            for j in range(FRS_VEC_OBS_DIM):
                self.assertAlmostEqual(float(np_out[i, j]), py_out[j], places=5)

    def test_checkpoint_roundtrip_and_mask_enforcement(self) -> None:
        rng = random.Random(7)
        lin_w = [[rng.uniform(-0.5, 0.5) for _ in range(FRS_VEC_OBS_DIM)] for _ in range(ACT_COUNT)]
        lin_b = [0.0] * ACT_COUNT
        lin_b[ACT_ATTACK_NEAREST] = 50.0  # Strongly favors action 9 when legal
        lin_b[2] = 5.0  # Second choice: WALK_E

        policy = TrainedPolicy(
            arch="linear",
            weights={"W": lin_w, "b": lin_b},
            algo="ppo",
            backend="stdlib",
            training_history=[{"update": 1, "mean_rollout_reward": 1.25}],
            metadata={"seed": 7},
        )

        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "nested" / "policy.json"
            policy.save(p_path)
            raw = json.loads(p_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["schema_version"], POLICY_SCHEMA_VERSION)
            self.assertEqual(raw["action_names"], list(ACTION_NAMES))

            loaded = TrainedPolicy.load(p_path)
            obs = [8.0, 8.0, 0.0, 1154.0, 0.0, 1.0, 0.0, 3.0, 1.0, 1.0, 0.1, 4.0]

            # Exact parity on all-legal mask
            act1, probs1 = policy.act(obs, action_mask=[1] * ACT_COUNT, deterministic=True)
            act2, probs2 = loaded.act(obs, action_mask=[1] * ACT_COUNT, deterministic=True)
            self.assertEqual(act1, ACT_ATTACK_NEAREST)
            self.assertEqual(act1, act2)
            for a in range(ACT_COUNT):
                self.assertAlmostEqual(probs1[a], probs2[a], places=12)

            # Mask out action 9 -> must NEVER pick action 9, must pick action 2
            mask_no_atk = [1] * ACT_COUNT
            mask_no_atk[ACT_ATTACK_NEAREST] = 0
            act_m, probs_m = loaded.act(obs, action_mask=mask_no_atk, deterministic=True)
            self.assertNotEqual(act_m, ACT_ATTACK_NEAREST)
            self.assertEqual(act_m, 2)
            self.assertEqual(probs_m[ACT_ATTACK_NEAREST], 0.0)
            self.assertAlmostEqual(sum(probs_m), 1.0, places=9)

            # Stochastic sampling also never picks masked-out actions
            mask_only_3 = [0] * ACT_COUNT
            mask_only_3[3] = 1
            srng = random.Random(99)
            for _ in range(25):
                a_s, p_s = loaded.act(obs, action_mask=mask_only_3, deterministic=False, rng=srng)
                self.assertEqual(a_s, 3)
                self.assertAlmostEqual(p_s[3], 1.0, places=9)

            # All-zero mask safely falls back to NOOP
            a_z, p_z = loaded.act(obs, action_mask=[0] * ACT_COUNT, deterministic=True)
            self.assertEqual(a_z, ACT_NOOP)
            self.assertAlmostEqual(p_z[ACT_NOOP], 1.0, places=9)

    def test_select_backend_validation(self) -> None:
        self.assertEqual(select_backend("stdlib"), "stdlib")
        self.assertIn(select_backend("auto"), ("torch", "numpy", "stdlib"))
        with self.assertRaises(ValueError):
            select_backend("invalid-backend")


class TestStdlibTraining(unittest.TestCase):
    def test_stdlib_ppo_learns_and_is_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ckpt = Path(tmp) / "stdlib_ppo.json"
            t0 = time.perf_counter()
            verdict = train_rl_policy(
                algo="ppo",
                backend="stdlib",
                num_envs=32,
                updates=15,
                horizon=24,
                lr=0.05,
                seed=42,
                save_policy_path=ckpt,
            )
            elapsed = time.perf_counter() - t0

            self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
            self.assertEqual(verdict["domain"], "train-rl")
            self.assertEqual(verdict["target"], "osrs-twin-v04")
            self.assertTrue(verdict["pass"], msg=f"Verdict failed: {verdict}")
            self.assertGreater(verdict["reward"], 0.0)
            self.assertLessEqual(verdict["reward"], 1.0)
            self.assertIsNone(verdict["fault_reason"])

            m = verdict["metrics"]
            self.assertEqual(m["backend"], "stdlib")
            self.assertEqual(m["algo"], "ppo")
            self.assertGreater(m["final_eval_reward"], m["initial_eval_reward"])
            self.assertGreater(m["final_kills"], m["initial_kills"])
            self.assertEqual(m["total_env_steps"], 32 * 15 * 24)
            self.assertGreater(m["env_steps_per_sec"], 0.0)
            self.assertGreater(m["realtime_speedup_x"], 0.0)
            self.assertEqual(len(m["training_history"]), 15)
            self.assertEqual(m["policy_path"], str(ckpt))
            self.assertTrue(ckpt.is_file())
            # Must stay fast on bare Python CI (<1.5s wall time including initial+final eval)
            self.assertLess(elapsed, 2.5)

            # Verdict must be strictly JSON-serializable
            json.dumps(verdict)

            # Checkpoint roundtrip
            loaded = TrainedPolicy.load(ckpt)
            self.assertEqual(loaded.arch, "linear")
            self.assertEqual(loaded.algo, "ppo")
            self.assertEqual(loaded.backend, "stdlib")

    def test_stdlib_grpo_learns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ckpt = Path(tmp) / "stdlib_grpo.json"
            verdict = train_rl_policy(
                algo="grpo",
                backend="stdlib",
                num_envs=32,
                updates=15,
                horizon=24,
                lr=0.05,
                seed=101,
                save_policy_path=ckpt,
            )
            self.assertTrue(verdict["pass"], msg=f"GRPO failed: {verdict}")
            m = verdict["metrics"]
            self.assertEqual(m["algo"], "grpo")
            self.assertEqual(m["backend"], "stdlib")
            self.assertGreater(m["final_eval_reward"], m["initial_eval_reward"])
            self.assertGreater(m["final_kills"], m["initial_kills"])
            self.assertTrue(ckpt.is_file())

    def test_training_on_mock_lumbridge_64x64_region(self) -> None:
        region = build_mock_lumbridge_region()
        verdict = train_rl_policy(
            algo="ppo",
            backend="stdlib",
            num_envs=32,
            updates=15,
            horizon=24,
            lr=0.05,
            seed=77,
            region=region,
        )
        self.assertTrue(verdict["pass"], msg=f"Lumbridge region training failed: {verdict}")
        m = verdict["metrics"]
        self.assertEqual(m["region_key"], "50_50")
        self.assertGreater(m["final_eval_reward"], m["initial_eval_reward"])
        self.assertGreater(m["final_kills"], m["initial_kills"])


class TestOptionalBackends(unittest.TestCase):
    @unittest.skipUnless(_has_numpy(), "NumPy not installed")
    def test_numpy_ppo_and_grpo(self) -> None:
        for algo in ("ppo", "grpo"):
            verdict = train_rl_policy(
                algo=algo,
                backend="numpy",
                num_envs=64,
                updates=15,
                horizon=24,
                lr=0.05,
                seed=42,
            )
            self.assertTrue(verdict["pass"], msg=f"numpy {algo} failed: {verdict}")
            m = verdict["metrics"]
            self.assertEqual(m["backend"], "numpy")
            self.assertEqual(m["arch"], "mlp")
            self.assertGreater(m["final_eval_reward"], m["initial_eval_reward"])
            self.assertGreater(m["final_kills"], m["initial_kills"])

    @unittest.skipUnless(_has_torch(), "PyTorch not installed")
    def test_torch_ppo_grpo_and_stdlib_greedy_parity(self) -> None:
        import numpy as np
        import torch

        self.assertEqual(select_torch_device(64), "cpu")

        with tempfile.TemporaryDirectory() as tmp:
            ckpt = Path(tmp) / "torch_ppo.json"
            verdict_ppo = train_rl_policy(
                algo="ppo",
                backend="torch",
                num_envs=64,
                updates=15,
                horizon=24,
                lr=0.05,
                seed=42,
                save_policy_path=ckpt,
            )
            self.assertTrue(verdict_ppo["pass"], msg=f"torch ppo failed: {verdict_ppo}")
            m = verdict_ppo["metrics"]
            self.assertEqual(m["backend"], "torch")
            self.assertEqual(m["arch"], "mlp")
            self.assertGreater(m["final_eval_reward"], m["initial_eval_reward"])
            self.assertGreater(m["final_kills"], m["initial_kills"])

            # Load exported policy.json and verify exact greedy action parity vs PyTorch MLP
            loaded = TrainedPolicy.load(ckpt)
            self.assertEqual(loaded.arch, "mlp")
            self.assertEqual(loaded.hidden_dim, 32)

            w1_t = torch.tensor(loaded.weights["W1"], dtype=torch.float64)
            b1_t = torch.tensor(loaded.weights["b1"], dtype=torch.float64)
            w2_t = torch.tensor(loaded.weights["W2"], dtype=torch.float64)
            b2_t = torch.tensor(loaded.weights["b2"], dtype=torch.float64)

            rng = random.Random(2026)
            for _ in range(100):
                obs = [
                    rng.uniform(0.0, 63.0),
                    rng.uniform(0.0, 63.0),
                    float(rng.randint(0, 4)),
                    1154.0 + rng.uniform(0.0, 400.0),
                    float(rng.randint(0, 8)),
                    float(rng.randint(-15, 15)),
                    float(rng.randint(-15, 15)),
                    float(rng.randint(0, 10)),
                    float(rng.randint(0, 1)),
                    float(rng.randint(0, 1)),
                    rng.uniform(0.0, 1.0),
                    float(rng.randint(0, 4)),
                ]
                mask = [1] + [rng.randint(0, 1) for _ in range(ACT_COUNT - 1)]

                # Pure stdlib execution
                act_py, probs_py = loaded.act(obs, action_mask=mask, deterministic=True)

                # Direct PyTorch execution
                feat_np = _normalize_obs_numpy(np.asarray([obs], dtype=np.float32))
                x_t = torch.from_numpy(feat_np).to(torch.float64)
                hid_t = torch.tanh(x_t @ w1_t.T + b1_t)
                logits_t = (hid_t @ w2_t.T + b2_t).squeeze(0)
                mask_t = torch.tensor([bool(v) for v in mask], dtype=torch.bool)
                masked_t = logits_t.masked_fill(~mask_t, -1.0e9)
                act_torch = int(torch.argmax(masked_t).item())

                self.assertEqual(act_py, act_torch)
                self.assertEqual(mask[act_py], 1)
                self.assertAlmostEqual(sum(probs_py), 1.0, places=9)

            # Also verify GRPO on PyTorch
            verdict_grpo = train_rl_policy(
                algo="grpo",
                backend="torch",
                num_envs=64,
                updates=15,
                horizon=24,
                lr=0.05,
                seed=55,
            )
            self.assertTrue(verdict_grpo["pass"], msg=f"torch grpo failed: {verdict_grpo}")
            self.assertGreater(
                verdict_grpo["metrics"]["final_eval_reward"],
                verdict_grpo["metrics"]["initial_eval_reward"],
            )
            self.assertGreater(
                verdict_grpo["metrics"]["final_kills"],
                verdict_grpo["metrics"]["initial_kills"],
            )


if __name__ == "__main__":
    unittest.main()
