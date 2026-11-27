"""Offline unit tests for sim/gear_prog_sim.py and twin gear-prog-sim CLI.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from sim.gear_prog_sim import (
    BOBBY_LIVE_WORN,
    EQUIPMENT_SLOTS,
    GEAR_PROG_SIM_SCHEMA,
    VALID_VERDICTS,
    aggregate_loadout,
    evaluate_melee_loadout,
    run_gear_prog_sim,
    run_gear_prog_sim_verdict,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TWIN_CLI = REPO_ROOT / "twin" / "freerunescape-twin"


class TestGearProgSim(unittest.TestCase):
    def test_11_slot_weight_clamping_and_prayer_drain_formula(self) -> None:
        self.assertEqual(len(EQUIPMENT_SLOTS), 11)
        # Negative total weight clamps to 0.0 kg effective weight (0% run-drain penalty)
        light_kit = {
            "amulet": "amulet_of_glory",
            "ammo": "holy_blessing",
            "body": "monks_robe_top",
            "legs": "monks_robe",
            "gloves": "combat_bracelet",
            "boots": "boots_of_lightness",
            "ring": "ring_of_wealth",
        }
        agg = aggregate_loadout(light_kit)
        self.assertLess(agg["raw_weight_kg"], 0.0)
        self.assertEqual(agg["effective_weight_kg"], 0.0)
        self.assertEqual(agg["run_drain_penalty_vs_0kg_pct"], 0.0)
        # Exact Prayer drain formula: 1 + prayer_bonus / 30 (3 + 1 + 6 + 5 = 15 -> 1.500x)
        self.assertEqual(agg["pray_bonus"], 15)
        self.assertAlmostEqual(agg["prayer_duration_mult"], 1.5, places=3)

        # Heavy kit above 0 kg incurs positive run-drain penalty
        heavy = aggregate_loadout(
            {"body": "bandos_chestplate", "legs": "bandos_tassets", "weapon": "granite_hammer"}
        )
        self.assertGreater(heavy["effective_weight_kg"], 20.0)
        self.assertGreater(heavy["run_drain_penalty_vs_0kg_pct"], 30.0)

    def test_stage0_live_diff_and_working_capital_preservation(self) -> None:
        res = run_gear_prog_sim(atk=5, str_lvl=5, def_lvl=3, pray=9, cash_gp=20_000_000)
        self.assertEqual(res["schema"], GEAR_PROG_SIM_SCHEMA)
        self.assertEqual(res["xp_99_exact"], 13_034_431)

        s0 = res["stage0_live_diff"]
        self.assertEqual(s0["current_worn"]["filled_slots"], 6)
        self.assertEqual(s0["current_worn"]["attack_speed_ticks"], 5)

        rec = s0["recommended_stage0_melee"]
        # 3-tick Event RPG beats 5-tick Steel longsword by >50% DPS!
        self.assertEqual(rec["attack_speed_ticks"], 3)
        self.assertGreater(rec["dps_gain_pct"], 50.0)
        self.assertTrue(s0["preserves_12m_working_capital"])
        self.assertGreaterEqual(s0["remaining_liquid_after_full_stage0_gp"], 12_000_000)

        # Verify Event RPG (500 GP) matches or beats Steel scimitar (4-tick) at 5/5/3
        by_id = {c["config_id"]: c for c in s0["melee_candidates"]}
        self.assertGreater(by_id["stage0_event_rpg_budget"]["dps"], by_id["stage0_steel_scim_funded"]["dps"])
        # Current worn vs 3-tick Event RPG exact sim/combat.py check
        cur_ev = evaluate_melee_loadout(BOBBY_LIVE_WORN, 5, 5, 9, npc_def_level=1, def_lvl=3)
        self.assertAlmostEqual(cur_ev["dps"], s0["current_worn"]["dps"], places=4)

    def test_full_stages_and_untradeable_roi_verdicts(self) -> None:
        res = run_gear_prog_sim()
        self.assertEqual(len(res["gear_stages"]), 9)
        roi = {r["upgrade_id"]: r for r in res["upgrade_roi_table"]}
        for row in roi.values():
            self.assertIn(row["verdict"], VALID_VERDICTS)

        # Positive-ROI must-stops / stage-stops
        self.assertEqual(roi["boots_of_lightness"]["verdict"], "MUST_STOP_NOW")
        self.assertGreater(roi["boots_of_lightness"]["net_hours_saved_max_cape"], 2.0)
        self.assertEqual(roi["berserker_ring_i"]["verdict"], "MUST_STOP_NOW")
        self.assertGreater(roi["berserker_ring_i"]["net_hours_saved_max_cape"], 5.0)
        self.assertEqual(roi["dragon_defender"]["verdict"], "STOP_AT_STAGE")
        self.assertGreater(roi["dragon_defender"]["net_hours_saved_max_cape"], 5.0)
        self.assertEqual(roi["barrows_gloves"]["verdict"], "STOP_AT_STAGE")
        self.assertEqual(roi["fire_cape"]["verdict"], "STOP_AT_STAGE")
        self.assertEqual(roi["lumberjack_outfit"]["verdict"], "STOP_AT_STAGE")
        self.assertGreater(roi["lumberjack_outfit"]["net_hours_saved_max_cape"], 2.0)

        # Negative-ROI traps accurately caught!
        self.assertEqual(roi["prospector_kit"]["verdict"], "SKIP_NEGATIVE_ROI_UNLESS_DIARY")
        self.assertLess(roi["prospector_kit"]["net_hours_saved_max_cape"], 0.0)
        self.assertEqual(roi["elite_void_range"]["verdict"], "SKIP_NEGATIVE_ROI_UNLESS_DIARY")
        self.assertLess(roi["elite_void_range"]["net_hours_saved_max_cape"], 0.0)
        self.assertEqual(roi["anglers_outfit"]["verdict"], "SKIP_NEGATIVE_ROI_UNLESS_DIARY")
        self.assertLess(roi["anglers_outfit"]["net_hours_saved_max_cape"], 0.0)
        self.assertEqual(roi["fighter_torso"]["verdict"], "SKIP_NEGATIVE_ROI_UNLESS_DIARY")
        self.assertLess(roi["fighter_torso"]["net_hours_saved_max_cape"], 0.0)

        sc = res["strategy_comparison"]
        self.assertGreater(sc["net_hours_saved_vs_budget_gear"], 50.0)
        self.assertGreater(sc["hours_avoided_by_skipping_negative_roi_grinds"], 12.0)

    def test_cli_json_human_and_validate_verdict(self) -> None:
        p_json = subprocess.run(
            [sys.executable, str(TWIN_CLI), "gear-prog-sim", "--mock", "--json"],
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(p_json.returncode, 0, p_json.stdout + p_json.stderr)
        verdict = json.loads(p_json.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "gear-prog-sim")
        self.assertTrue(verdict["pass"])

        val = subprocess.run(
            [sys.executable, str(TWIN_CLI), "validate-verdict", "-"],
            cwd=str(REPO_ROOT),
            input=p_json.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)
        self.assertTrue(json.loads(val.stdout)["valid"])

        p_hum = subprocess.run(
            [sys.executable, str(TWIN_CLI), "gear-prog-sim", "--mock"],
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(p_hum.returncode, 0, p_hum.stdout + p_hum.stderr)
        self.assertIn("Stage 0 Live Diff", p_hum.stdout)
        self.assertIn("Unlock-Time & GP Payback Proof", p_hum.stdout)

        v2 = run_gear_prog_sim_verdict()
        self.assertTrue(v2["pass"])


if __name__ == "__main__":
    unittest.main()
