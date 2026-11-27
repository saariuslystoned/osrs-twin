"""Unit tests for C11 frs_vec_env (pthreads) & shared read-only CollisionMap."""

from __future__ import annotations

import ctypes
import json
import subprocess
import unittest
from pathlib import Path

from sim.vec_env import (
    ACT_ATTACK_NEAREST,
    ACT_WALK_E,
    FRS_VEC_OBS_DIM,
    OSRSVecEnv,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
BENCH_SCALE_BIN = REPO_ROOT / "build" / "bench_scale"


class TestVecEnvAndSharedColmap(unittest.TestCase):
    def test_shared_colmap_reduces_memory_dramatically(self) -> None:
        with OSRSVecEnv(256, num_threads=2, share_colmap=True) as shared_vec:
            with OSRSVecEnv(256, num_threads=2, share_colmap=False) as unshared_vec:
                self.assertTrue(shared_vec.uses_shared_colmap)
                self.assertFalse(unshared_vec.uses_shared_colmap)
                # Shared map drops per-world map + default varstore overhead drastically.
                self.assertLess(shared_vec.memory_bytes * 4, unshared_vec.memory_bytes)
                kb_per_world = (shared_vec.memory_bytes / 256.0) / 1024.0
                self.assertLess(kb_per_world, 12.0)

    def test_multithreaded_bit_exact_determinism(self) -> None:
        num_envs = 256
        actions = [ACT_ATTACK_NEAREST if (i % 2 == 0) else ACT_WALK_E for i in range(num_envs)]

        with OSRSVecEnv(num_envs, num_threads=1, share_colmap=True, base_seed=777) as v1:
            obs1_init = list(v1.reset(base_seed=777))
            obs1, rew1, done1 = v1.step(actions, steps=20, num_threads=1)
            out1 = (obs1_init, list(obs1), list(rew1), list(done1))

        with OSRSVecEnv(num_envs, num_threads=8, share_colmap=True, base_seed=777) as v8:
            obs8_init = list(v8.reset(base_seed=777))
            obs8, rew8, done8 = v8.step(actions, steps=20, num_threads=8)
            out8 = (obs8_init, list(obs8), list(rew8), list(done8))

        self.assertEqual(len(out1[1]), num_envs * FRS_VEC_OBS_DIM)
        self.assertEqual(out1, out8)
        # Ensure real combat rewards accrued across attacking envs
        self.assertGreater(sum(out1[2]), 0.0)

    def test_episode_horizon_auto_reset(self) -> None:
        with OSRSVecEnv(
            64, num_threads=4, share_colmap=True, max_ticks_per_episode=10, base_seed=99
        ) as vec:
            vec.reset(base_seed=99)
            vec.set_constant_action(ACT_ATTACK_NEAREST)
            _, _, dones_mid = vec.step(steps=5)
            self.assertEqual(sum(dones_mid), 0)
            obs_end, _, dones_end = vec.step(steps=5)
            self.assertEqual(sum(dones_end), 64)
            # tick_norm (obs slot 10) resets to 0.0 after auto-reset
            self.assertEqual(obs_end[10], 0.0)

    def test_bench_scale_cli_json(self) -> None:
        self.assertTrue(BENCH_SCALE_BIN.is_file(), "build/bench_scale must exist")
        proc = subprocess.run(
            [str(BENCH_SCALE_BIN), "--worlds", "10,1000", "--ticks", "10", "--compare-shared", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(len(data["points"]), 2)
        self.assertTrue(all(p["ok"] for p in data["points"]))
        self.assertLess(data["points"][1]["kb_per_world"], data["unshared_1000_ref"]["kb_per_world"])


if __name__ == "__main__":
    unittest.main()
