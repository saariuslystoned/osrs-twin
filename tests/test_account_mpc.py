"""Offline unit tests for sim/account_mpc.py and `freerunescape-twin account-mpc`.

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

from sim.account_mpc import (
    ACCOUNT_MPC_SCHEMA,
    PHASES,
    STRATEGIES,
    build_account_state,
    compute_ge_tax,
    run_account_mpc,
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


class TestAccountMPC(unittest.TestCase):
    def test_ge_tax_and_20m_p2p_bond_sustainability(self) -> None:
        self.assertEqual(compute_ge_tax(49), 0)
        self.assertEqual(compute_ge_tax(50), 1)
        self.assertEqual(compute_ge_tax(1_000_000), 20_000)
        self.assertEqual(compute_ge_tax(500_000_000), 5_000_000)

        state = build_account_state(cash_gp=20_000_000, p2p_days_left=13, bond_gp=14_500_000, mining=7)
        plan = run_account_mpc(state, runs=200, seed=42)
        self.assertEqual(plan["schema"], ACCOUNT_MPC_SCHEMA)
        self.assertLess(plan["replan_ms"], 300.0, f"replan_ms too slow: {plan['replan_ms']}")
        self.assertEqual(plan["recommended_strategy"], "funded_ehp_net_positive")

        strats = plan["capital_plan"]["strategies_comparison"]
        self.assertEqual(set(strats.keys()), set(STRATEGIES))

        ehp = strats["funded_ehp_net_positive"]
        bal = strats["bond_sustained_balanced"]
        rush = strats["max_rush_spend"]
        cons = strats["flip_heavy_conservative"]

        self.assertEqual(ehp["active_moneymaking_hours"], 0.0)
        self.assertTrue(ehp["bond_covered"])
        self.assertTrue(ehp["net_gp_positive_passively"])
        self.assertTrue(bal["bond_covered"])
        self.assertGreaterEqual(bal["bond_coverage_prob_pct"], 95.0)
        self.assertGreater(bal["surplus_after_bond_gp_mean"], rush["surplus_after_bond_gp_mean"])
        self.assertGreater(cons["working_flip_capital_gp"], rush["working_flip_capital_gp"])
        self.assertEqual(len(plan["next_5_actions"]), 5)

        # Verify Day-1 GE Starter Shopping List (~3-5M GP out of 20M, ~15M+ passive flip cap)
        sl = plan["day1_ge_shopping_list"]
        self.assertGreaterEqual(sl["total_cost_gp"], 3_000_000)
        self.assertLessEqual(sl["total_cost_gp"], 5_000_000)
        self.assertGreaterEqual(sl["remaining_passive_ge_flip_capital_gp"], 14_500_000)

        # Verify all 5 inventory phase layouts & k=0..8 sweeps
        layouts = plan["inventory_layouts"]
        self.assertEqual(set(layouts.keys()), set(PHASES))
        for phase_id, lay in layouts.items():
            self.assertEqual(len(lay["k_sweep"]), 9, f"{phase_id} must sweep k=0..8")
            self.assertEqual(
                lay["optimal_fixed_utility_slots"] + lay["optimal_free_payload_slots"],
                28,
            )
            self.assertIn("when_to_switch", lay)
            self.assertTrue(lay["when_to_switch"])
        # Bankstanding uses fewer fixed utility slots than quest_travel
        self.assertLess(
            layouts["bankstanding"]["optimal_fixed_utility_slots"],
            layouts["quest_travel"]["optimal_fixed_utility_slots"],
        )

    def test_dynamic_filtering_and_state_json_hydration(self) -> None:
        sample_status = {
            "player": {
                "skills": {"Magic": 55, "Prayer": 43, "Attack": 40, "Mining": 15},
                "inventory": [{"name": "Coins", "qty": 18_500_000}],
            },
            "quests": {"Waterfall Quest": "FINISHED", "Fight Arena": "FINISHED", "Bone Voyage": "FINISHED"},
        }
        with tempfile.TemporaryDirectory(prefix="frs_mpc_state_") as tmp_dir:
            st_path = Path(tmp_dir) / "status.json"
            st_path.write_text(json.dumps(sample_status), encoding="utf-8")

            st = build_account_state(state_json=st_path, p2p_days_left=10)
            self.assertEqual(st.cash_gp, 18_500_000)
            self.assertEqual(st.skill("Magic"), 55)
            self.assertEqual(st.skill("Prayer"), 43)

            plan = run_account_mpc(st, runs=60, seed=42)
            completed = set(plan["account_state"]["already_completed_unlocks"])
            pending_ids = {u["unlock_id"] for u in plan["unlocks_ranked"]}
            for done_id in (
                "prayer_1_to_43_gilded_altar",
                "magic_to_37_teleports",
                "magic_to_55_high_alch",
                "p2p_combat_quest_rocket",
                "bone_voyage_birdhouses",
            ):
                self.assertIn(done_id, completed)
                self.assertNotIn(done_id, pending_ids)

    def test_cli_account_mpc_json_and_schema(self) -> None:
        proc = _run_twin(
            "account-mpc",
            "--cash-gp",
            "20000000",
            "--p2p-days",
            "13",
            "--bond-gp",
            "14500000",
            "--magic",
            "1",
            "--prayer",
            "1",
            "--attack",
            "1",
            "--mining",
            "7",
            "--runs",
            "200",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, f"account-mpc failed:\n{proc.stdout}\n{proc.stderr}")
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "account-mpc")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])
        self.assertEqual(verdict["metrics"]["schema"], ACCOUNT_MPC_SCHEMA)
        self.assertLess(verdict["metrics"]["replan_ms"], 300.0)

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

    def test_cli_account_mpc_human_mode(self) -> None:
        proc = _run_twin("account-mpc", "--runs", "50")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("account-mpc (funded_ehp_net_positive): PASS", proc.stdout)
        self.assertIn("Day-1 GE Starter Shopping List", proc.stdout)
        self.assertIn("Next 5 Highest-ROI Actions", proc.stdout)


if __name__ == "__main__":
    unittest.main()
