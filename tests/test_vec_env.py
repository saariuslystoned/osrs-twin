"""Unit tests for C11 frs_vec_env (pthreads) & shared read-only CollisionMap."""

from __future__ import annotations

import ctypes
import json
import subprocess
import unittest
from pathlib import Path

from sim.pathfinding import CollisionFlag, TileMap
from sim.region_loader import build_mock_lumbridge_region
from sim.vec_env import (
    ACTION_NAMES,
    ACT_ATTACK_NEAREST,
    ACT_COUNT,
    ACT_NOOP,
    ACT_WALK_E,
    ACT_WALK_N,
    ACT_WALK_S,
    ACT_WALK_W,
    FRS_VEC_OBS_DIM,
    OSRSVecEnv,
)

try:
    import numpy as np  # type: ignore[import-not-found]
except ImportError:
    np = None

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

    def test_action_masks_wall_and_combat(self) -> None:
        # Build a small 16x16 map with a West wall at (8, 8) so WALK_W is masked out.
        tmap = TileMap(16, 16)
        tmap.add_edge_wall(8, 8, "W", blocks_projectile=True)
        with OSRSVecEnv.from_region(
            tmap, num_envs=8, num_threads=2, base_seed=101, enable_npc_wander=False
        ) as vec:
            vec.reset(base_seed=101)
            masks = vec.action_masks()
            self.assertEqual(len(masks), 8 * ACT_COUNT)
            for env_idx in range(8):
                row = [masks[env_idx * ACT_COUNT + a] for a in range(ACT_COUNT)]
                self.assertEqual(row[ACT_NOOP], 1)
                self.assertEqual(row[ACT_WALK_W], 0)
                self.assertEqual(row[ACT_WALK_E], 1)
                self.assertEqual(row[ACT_WALK_N], 1)
                self.assertEqual(row[ACT_WALK_S], 1)
                self.assertEqual(row[ACT_ATTACK_NEAREST], 1)

    def test_rollout_linear_policy_determinism_and_masking(self) -> None:
        num_envs = 64
        horizon = 16
        # Bias strongly toward ACT_ATTACK_NEAREST; zero weights.
        weights = [0.0] * (ACT_COUNT * FRS_VEC_OBS_DIM)
        bias = [0.0] * ACT_COUNT
        bias[ACT_ATTACK_NEAREST] = 5.0

        with OSRSVecEnv(num_envs, num_threads=1, share_colmap=True, base_seed=321) as v1:
            v1.reset(base_seed=321)
            r1 = v1.rollout_linear_policy(weights, bias, horizon, num_threads=1)
            out1 = (list(r1["obs"]), list(r1["actions"]), list(r1["rewards"]), list(r1["dones"]))

        with OSRSVecEnv(num_envs, num_threads=4, share_colmap=True, base_seed=321) as v4:
            v4.reset(base_seed=321)
            r4 = v4.rollout_linear_policy(weights, bias, horizon, num_threads=4)
            out4 = (list(r4["obs"]), list(r4["actions"]), list(r4["rewards"]), list(r4["dones"]))

        self.assertEqual(len(out1[0]), horizon * num_envs * FRS_VEC_OBS_DIM)
        self.assertEqual(len(out1[1]), horizon * num_envs)
        self.assertEqual(out1, out4)
        self.assertGreater(sum(out1[2]), 0.0)
        self.assertTrue(all(0 <= a < ACT_COUNT for a in out1[1]))

        # Verify blocked walk direction is never selected even with massive bias.
        tmap = TileMap(16, 16)
        tmap.add_edge_wall(8, 8, "W", blocks_projectile=True)
        bias_blocked = [0.0] * ACT_COUNT
        bias_blocked[ACT_WALK_W] = 100.0
        bias_blocked[ACT_NOOP] = 1.0
        with OSRSVecEnv.from_region(
            tmap, num_envs=4, num_threads=2, base_seed=77, enable_npc_wander=False
        ) as vb:
            vb.reset(base_seed=77)
            rb = vb.rollout_linear_policy(weights, bias_blocked, horizon=4, num_threads=2)
            self.assertTrue(all(a == ACT_NOOP for a in rb["actions"]))

    def test_from_region_lumbridge_and_blocked_default_spawn(self) -> None:
        region = build_mock_lumbridge_region()
        with OSRSVecEnv.from_region(region, num_envs=16, num_threads=2, base_seed=55) as vec:
            self.assertTrue(vec.uses_shared_colmap)
            self.assertEqual(vec.map_width, 64)
            self.assertEqual(vec.map_height, 64)
            vec.reset(base_seed=55)
            snap = vec.snapshot_world(0)
            ax, ay = snap["agent"]["x"], snap["agent"]["y"]
            self.assertEqual(region.get_flags(ax, ay) & int(CollisionFlag.LOC | CollisionFlag.WR_GRND), 0)
            vec.set_constant_action(ACT_ATTACK_NEAREST)
            _, rews, _ = vec.step(steps=20)
            self.assertGreater(sum(rews), 0.0)

        # Now block (8, 8) and surrounding tiles with solid water/objects so walkable spawning triggers!
        blocked = TileMap(64, 64)
        for x in range(0, 18):
            for y in range(0, 18):
                blocked.add_flag(x, y, CollisionFlag.WR_GRND)
        # Also block exact center (32, 32) so outward spiral must step away from center too.
        blocked.set_solid_object(32, 32, blocks_projectile=True)

        with OSRSVecEnv.from_region(blocked, num_envs=8, num_threads=2, base_seed=88) as bvec:
            bvec.reset(base_seed=88)
            snap = bvec.snapshot_world(0)
            ax, ay = snap["agent"]["x"], snap["agent"]["y"]
            self.assertNotEqual((ax, ay), (8, 8))
            self.assertNotEqual((ax, ay), (32, 32))
            self.assertEqual(blocked.get_flags(ax, ay), 0)
            self.assertEqual(len(snap["npcs"]), 4)
            for npc in snap["npcs"]:
                self.assertEqual(blocked.get_flags(npc["x"], npc["y"]), 0)
            bvec.set_constant_action(ACT_ATTACK_NEAREST)
            _, rews, _ = bvec.step(steps=25)
            self.assertGreater(sum(rews), 0.0)

    def test_snapshot_world_structure_and_progression(self) -> None:
        self.assertEqual(len(ACTION_NAMES), ACT_COUNT)
        with OSRSVecEnv(4, num_threads=1, base_seed=19) as vec:
            vec.reset(base_seed=19)
            snap0 = vec.snapshot_world(0)
            self.assertEqual(snap0["env_idx"], 0)
            self.assertIn("agent", snap0)
            self.assertIn("npcs", snap0)
            self.assertEqual(len(snap0["npcs"]), 4)
            self.assertEqual(snap0["agent"]["kills"], 0)

            vec.set_constant_action(ACT_ATTACK_NEAREST)
            vec.step(steps=25)
            snap1 = vec.snapshot_world(0)
            self.assertGreater(snap1["agent"]["xp_total"], snap0["agent"]["xp_total"])

            with self.assertRaises(IndexError):
                vec.snapshot_world(4)

    @unittest.skipIf(np is None, "NumPy not installed")
    def test_zero_copy_numpy_views(self) -> None:
        with OSRSVecEnv(16, num_threads=2, base_seed=42) as vec:
            vec.reset(base_seed=42)
            obs_np = vec.obs_numpy()
            act_np = vec.actions_numpy()
            rew_np = vec.rewards_numpy()
            done_np = vec.dones_numpy()
            mask_np = vec.action_masks_numpy()

            self.assertEqual(obs_np.shape, (16, FRS_VEC_OBS_DIM))
            self.assertEqual(act_np.shape, (16,))
            self.assertEqual(rew_np.shape, (16,))
            self.assertEqual(done_np.shape, (16,))
            self.assertEqual(mask_np.shape, (16, ACT_COUNT))

            # Verify true zero-copy shared memory pointers with underlying ctypes buffers.
            self.assertEqual(obs_np.ctypes.data, ctypes.addressof(vec._obs_buf))
            self.assertEqual(act_np.ctypes.data, ctypes.addressof(vec._actions_buf))
            self.assertEqual(rew_np.ctypes.data, ctypes.addressof(vec._rewards_buf))
            self.assertEqual(done_np.ctypes.data, ctypes.addressof(vec._dones_buf))
            self.assertEqual(mask_np.ctypes.data, ctypes.addressof(vec._masks_buf))

            # Write actions directly into zero-copy NumPy buffer and step without copying.
            act_np[:] = ACT_ATTACK_NEAREST
            vec.step(steps=15)
            self.assertGreater(float(rew_np.sum()), 0.0)
            self.assertTrue(bool((mask_np[:, ACT_NOOP] == 1).all()))


if __name__ == "__main__":
    unittest.main()
