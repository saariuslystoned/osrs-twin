"""Offline unit tests for sim/ui_lag_sim.py and `freerunescape-twin ui-lag-sim`.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from sim.ui_lag_sim import (
    UI_LAG_SIM_SCHEMA,
    UI_WORKFLOWS,
    compute_forensic_ge_calibration,
    run_ui_lag_simulation,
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


class TestUiLagSim(unittest.TestCase):
    def test_forensic_ge_calibration_and_14_workflows(self) -> None:
        cal = compute_forensic_ge_calibration()
        self.assertAlmostEqual(cal["observed_sec_per_item"], 105.45, places=1)
        self.assertGreater(cal["pre_v035_lag_multiplier"], 20.0)
        self.assertGreaterEqual(cal["model_predicted_sec_per_item"], 90.0)
        self.assertLessEqual(cal["model_predicted_sec_per_item"], 125.0)
        self.assertEqual(len(UI_WORKFLOWS), 14)

    def test_monte_carlo_determinism_and_invariants(self) -> None:
        res_a = run_ui_lag_simulation(runs=60, seed=42)
        res_b = run_ui_lag_simulation(runs=60, seed=42)
        self.assertEqual(res_a["schema"], UI_LAG_SIM_SCHEMA)
        self.assertEqual(res_a["workflows_ranked"], res_b["workflows_ranked"])

        wfs = res_a["workflows_ranked"]
        self.assertEqual(len(wfs), 14)
        share_sum = sum(r["share_of_max_cape_lag_pct"] for r in wfs)
        self.assertAlmostEqual(share_sum, 100.0, delta=0.25)

        for idx in range(len(wfs) - 1):
            self.assertGreaterEqual(wfs[idx]["hours_wasted_max_cape"], wfs[idx + 1]["hours_wasted_max_cape"])

        for r in wfs:
            self.assertGreaterEqual(r["hours_wasted_max_cape"], r["hours_wasted_quest_cape"])
            self.assertGreater(r["lag_multiplier"], 1.0)
            self.assertIn(r["severity"], ("CRITICAL_NOW", "HIGH_MAX_CAPE", "MEDIUM"))
            self.assertTrue(r["current_v035_gap"])

        top5 = res_a["top_5_immediate_v036_fixes"]
        self.assertEqual(len(top5), 5)
        self.assertTrue(all(f["severity"] == "CRITICAL_NOW" for f in top5))
        top5_ids = {f["workflow_id"] for f in top5}
        self.assertIn("w330_poh_travel_hub", top5_ids)
        self.assertIn("bank_preset_regear", top5_ids)

    def test_cli_ui_lag_sim_mock_json_and_schema(self) -> None:
        proc = _run_twin("ui-lag-sim", "--runs", "50", "--mock", "--json")
        self.assertEqual(proc.returncode, 0, f"ui-lag-sim failed:\n{proc.stdout}\n{proc.stderr}")
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "ui-lag-sim")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])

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

    def test_cli_ui_lag_sim_human_mode(self) -> None:
        proc = _run_twin("ui-lag-sim", "--runs", "30")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ui-lag-sim (14 workflows", proc.stdout)
        self.assertIn("PASS", proc.stdout)
        self.assertIn("Top 5 Immediate v0.3.6 Fixes", proc.stdout)


if __name__ == "__main__":
    unittest.main()
