"""Offline unit tests for sim/movement_bench.py and `freerunescape-twin movement-bench`.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sim.movement_bench import (
    LOOKAHEAD_PROFILE_SCHEMA,
    MOCK_QUEST_LEGS,
    MockCollisionGrid,
    counterfactual_from_trace,
    run_movement_sweep,
    run_rl_micro_benchmark,
    simulate_leg_movement,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TWIN_CLI = REPO_ROOT / "twin" / "freerunescape-twin"
SHLIB_PATH = REPO_ROOT / "build" / "libfreerunescape.frslib"


def _run_twin(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TWIN_CLI), *args],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


class TestMovementBench(unittest.TestCase):
    def test_lookahead_beats_stop_and_go_on_mock_leg(self) -> None:
        grid = MockCollisionGrid()
        leg = MOCK_QUEST_LEGS[0]
        path = grid.find_path((leg.start[0], leg.start[1]), (leg.end[0], leg.end[1]))
        self.assertGreater(len(path), 80, "Mock collision leg must span >80 collision-valid tiles")

        stop_and_go = simulate_leg_movement(
            path,
            lead_tiles=0,
            hop_tiles=12,
            latency_ms=4000.0,
            running=True,
            seed=42,
            leg_name=leg.name,
        )
        lookahead = simulate_leg_movement(
            path,
            lead_tiles=5,
            hop_tiles=12,
            latency_ms=400.0,
            running=True,
            seed=42,
            leg_name=leg.name,
        )

        # Core continuity assertions: lookahead >0.90 vs stop-and-go <0.60
        self.assertGreater(lookahead["moving_ratio"], 0.90)
        self.assertLess(stop_and_go["moving_ratio"], 0.60)
        self.assertEqual(lookahead["stops_gt1s"], 0)
        self.assertGreater(stop_and_go["stops_gt1s"], 5)
        self.assertLess(lookahead["inter_hop_gap_max_s"], stop_and_go["inter_hop_gap_max_s"])
        self.assertLess(lookahead["total_s"], stop_and_go["total_s"])
        self.assertGreater(lookahead["efficiency_pct"], stop_and_go["efficiency_pct"])

    def test_sweep_emits_valid_lookahead_profile_and_determinism(self) -> None:
        res_a = run_movement_sweep(mock=True, target_latency_ms=400, seed=42)
        res_b = run_movement_sweep(mock=True, target_latency_ms=400, seed=42)

        prof = res_a["lookahead_profile"]
        self.assertEqual(prof, res_b["lookahead_profile"], "Mock sweep must be deterministic")
        self.assertEqual(prof["schema"], LOOKAHEAD_PROFILE_SCHEMA)
        self.assertEqual(prof["mode"], "mock")
        self.assertIn("lead_tiles_run", prof)
        self.assertIn("lead_tiles_walk", prof)
        self.assertIn("hop_tiles", prof)
        self.assertGreaterEqual(prof["lead_tiles_run"], 3)
        self.assertLessEqual(prof["lead_tiles_walk"], prof["lead_tiles_run"])
        for lat in ("150", "400", "800"):
            self.assertIn(lat, prof["per_latency"])
            self.assertIn("run", prof["per_latency"][lat])
            self.assertIn("walk", prof["per_latency"][lat])

        rec = prof["recommended"]
        base = prof["baseline_stop_and_go"]
        self.assertGreater(rec["moving_ratio_run"], 0.90)
        self.assertLess(base["moving_ratio"], 0.60)
        self.assertLess(rec["inter_hop_gap_max_s_run"], base["inter_hop_gap_max_s"])
        self.assertLess(rec["total_s_run"], base["total_s"])

    def test_counterfactual_from_trace_offline(self) -> None:
        cf = counterfactual_from_trace(
            actual_elapsed_s=112.0,
            actual_moving_s=49.2,
            start_tile=(3222, 3218),
            end_tile=(3093, 3244),
            atlas_db=None,
            lead_tiles=5,
            hop_tiles=14,
            latency_ms=400.0,
        )
        self.assertEqual(cf["collision_source"], "synthetic_chebyshev")
        self.assertEqual(cf["path_tiles"], 129)
        self.assertLess(cf["actual"]["moving_ratio"], 0.60)
        self.assertGreater(cf["predicted_lookahead"]["moving_ratio"], 0.90)
        self.assertGreater(cf["delta"]["time_saved_s"], 50.0)
        self.assertGreater(cf["delta"]["speedup_x"], 2.0)

    def test_cli_movement_bench_mock_json_and_out_profile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frs_move_bench_") as tmp_dir:
            profile_path = Path(tmp_dir) / "lookahead_profile.json"
            proc = _run_twin(
                "movement-bench",
                "--mock",
                "--latency-ms",
                "400",
                "--out-profile",
                str(profile_path),
                "--json",
            )
            self.assertEqual(proc.returncode, 0, f"movement-bench failed:\n{proc.stdout}\n{proc.stderr}")
            verdict = json.loads(proc.stdout)
            self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
            self.assertEqual(verdict["domain"], "movement-bench")
            self.assertTrue(verdict["mock_mode"])
            self.assertTrue(verdict["pass"])
            self.assertIsNone(verdict["fault_reason"])

            # Validate verdict against REWARD-SCHEMA.json
            val_proc = subprocess.run(
                [sys.executable, str(TWIN_CLI), "validate-verdict", "-"],
                input=proc.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            self.assertEqual(val_proc.returncode, 0, val_proc.stdout + val_proc.stderr)
            self.assertTrue(json.loads(val_proc.stdout)["valid"])

            # Verify --out-profile JSON written cleanly
            self.assertTrue(profile_path.is_file(), "--out-profile file must exist")
            written = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(written["schema"], LOOKAHEAD_PROFILE_SCHEMA)
            self.assertEqual(written, verdict["metrics"]["lookahead_profile"])

    def test_cli_movement_bench_defaults_to_mock_human_mode(self) -> None:
        proc = _run_twin("movement-bench")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("movement-bench (mock", proc.stdout)
        self.assertIn("PASS", proc.stdout)

    def test_rl_micro_benchmark_when_c_shlib_present(self) -> None:
        if not SHLIB_PATH.is_file():
            self.skipTest("C11 shared library not compiled; run `make build` first")
        rl = run_rl_micro_benchmark(envs=16, updates=5, seed=42, inference_iters=200)
        self.assertTrue(rl["available"], f"RL micro-bench unavailable: {rl}")
        self.assertTrue(rl["sub_1ms_inference"], f"Inference latency >= 1ms: {rl}")
        self.assertLess(rl["inference_ms_mean"], 1.0)
        self.assertTrue(rl["beats_random_baseline"], f"Policy did not beat random baseline: {rl}")
        self.assertGreater(rl["reward_delta_vs_random"], 0.0)


if __name__ == "__main__":
    unittest.main()
