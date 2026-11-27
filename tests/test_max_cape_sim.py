"""Offline unit tests for sim/max_cape_sim.py and `freerunescape-twin max-cape-sim`.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from sim.max_cape_sim import (
    ALL_24_SKILLS,
    CLASSIC_23_SKILLS,
    LEVEL_99_XP,
    PRIMITIVES,
    PRIMITIVE_STATUS,
    level_to_xp,
    run_max_cape_simulation,
    xp_to_level,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TWIN_CLI = REPO_ROOT / "twin" / "freerunescape-twin"


def _run_twin(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TWIN_CLI), *args],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


class TestMaxCapeSim(unittest.TestCase):
    def test_exact_osrs_xp_table(self) -> None:
        self.assertEqual(level_to_xp(1), 0)
        self.assertEqual(level_to_xp(2), 83)
        self.assertEqual(level_to_xp(10), 1_154)
        self.assertEqual(level_to_xp(50), 101_333)
        self.assertEqual(level_to_xp(92), 6_517_253)
        self.assertEqual(level_to_xp(99), 13_034_431)
        self.assertEqual(LEVEL_99_XP, 13_034_431)
        self.assertEqual(xp_to_level(13_034_431), 99)
        self.assertEqual(xp_to_level(0), 1)
        self.assertEqual(len(CLASSIC_23_SKILLS), 23)
        self.assertEqual(len(ALL_24_SKILLS), 24)
        self.assertIn("Sailing", ALL_24_SKILLS)

    def test_monotonic_scenarios_and_pareto_shares(self) -> None:
        res_a = run_max_cape_simulation(mock=True, runs=40, scenario="all", seed=42)
        res_b = run_max_cape_simulation(mock=True, runs=40, scenario="all", seed=42)
        self.assertEqual(res_a, res_b, "Seeded Monte Carlo simulation must be deterministic")

        self.assertEqual(res_a["level_99_xp"], 13_034_431)
        self.assertEqual(res_a["totals_23_classic_max_xp"], 23 * 13_034_431)
        self.assertEqual(res_a["totals_24_with_sailing_max_xp"], 24 * 13_034_431)

        sc = res_a["scenarios"]
        qc = sc["quest_cape_only"]
        eff = sc["max_cape_efficient"]
        rel = sc["max_cape_relaxed"]

        # Monotonic scenario invariants
        self.assertGreater(eff["total_actions_mean"], qc["total_actions_mean"])
        self.assertGreater(eff["total_game_hours_mean"], qc["total_game_hours_mean"])
        self.assertGreater(rel["total_game_hours_mean"], eff["total_game_hours_mean"])

        # 24-skill totals strictly exceed 23-classic totals for max cape
        c23 = res_a["scenarios_23_classic"]
        self.assertGreater(eff["total_game_hours_mean"], c23["max_cape_efficient"]["total_game_hours_mean"])

        # Pareto share invariants across every scenario
        for name, data in sc.items():
            ranked = data["primitives_ranked"]
            self.assertEqual(len(ranked), len(PRIMITIVES))
            act_sum = sum(r["share_of_actions_pct"] for r in ranked)
            hr_sum = sum(r["share_of_hours_pct"] for r in ranked)
            self.assertAlmostEqual(act_sum, 100.0, delta=0.25, msg=f"{name} action shares sum={act_sum}")
            self.assertAlmostEqual(hr_sum, 100.0, delta=0.25, msg=f"{name} hour shares sum={hr_sum}")
            # Verify sorted descending & cumulative monotonic
            for idx in range(len(ranked) - 1):
                self.assertGreaterEqual(ranked[idx]["actions_mean"], ranked[idx + 1]["actions_mean"])
                self.assertLessEqual(ranked[idx]["cumulative_actions_pct"], ranked[idx + 1]["cumulative_actions_pct"])
            for r in ranked:
                self.assertEqual(r["osrs_terminal_status"], PRIMITIVE_STATUS[r["primitive"]])
                self.assertGreaterEqual(r["actions_p95"], r["actions_mean"] * 0.95)
                self.assertGreater(r["llm_hours_saved"], 0.0)
                self.assertGreater(r["tokens_saved_estimate"], 0)

    def test_cli_max_cape_sim_mock_json_and_schema(self) -> None:
        proc = _run_twin("max-cape-sim", "--mock", "--runs", "30", "--scenario", "all", "--json")
        self.assertEqual(proc.returncode, 0, f"max-cape-sim failed:\n{proc.stdout}\n{proc.stderr}")
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "max-cape-sim")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])

        # Validate against REWARD-SCHEMA.json via validate-verdict
        val = subprocess.run(
            [sys.executable, str(TWIN_CLI), "validate-verdict", "-"],
            input=proc.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)
        self.assertTrue(json.loads(val.stdout)["valid"])

    def test_cli_max_cape_sim_human_default_mock(self) -> None:
        proc = _run_twin("max-cape-sim", "--runs", "20", "--scenario", "quest_cape_only")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("max-cape-sim (mock", proc.stdout)
        self.assertIn("PASS", proc.stdout)
        self.assertIn("quest_cape_only", proc.stdout)


if __name__ == "__main__":
    unittest.main()
