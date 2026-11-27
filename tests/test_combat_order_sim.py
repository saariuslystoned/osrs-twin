"""Offline unit tests for sim/combat_order_sim.py and twin combat-order-sim CLI.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from sim.combat import (
    compute_attack_roll,
    compute_effective_level,
    compute_hit_chance,
    compute_max_hit,
    compute_npc_defence_roll,
)
from sim.combat_order_sim import (
    COMBAT_ORDER_SIM_SCHEMA,
    compute_magic_xp_per_hr,
    compute_ranged_xp_per_hr,
    resolve_melee_loadout,
    run_combat_order_sim,
    run_combat_order_sim_verdict,
    select_best_melee_training,
)
from sim.max_cape_sim import level_to_xp

REPO_ROOT = Path(__file__).resolve().parent.parent
TWIN_CLI = REPO_ROOT / "twin" / "freerunescape-twin"


class TestCombatOrderSim(unittest.TestCase):
    def test_exact_xp_table_and_combat_dps_formulas(self) -> None:
        self.assertEqual(level_to_xp(99), 13_034_431)
        # Verify Piety + Overload + Ghrazi Rapier + Dragon Defender at 80/99/80/70 uses sim/combat.py exact math
        loadout = resolve_melee_loadout(80, 99, 80, 70, "strength", True, "nmz_rumble")
        self.assertEqual(loadout.weapon_name, "Ghrazi Rapier")
        self.assertEqual(loadout.offhand_name, "Dragon Defender")
        self.assertAlmostEqual(loadout.str_prayer_mult, 1.23)

        # Verify Full Obsidian + Berserker Neck is BiS in NMZ at 60/75/60/70 (authentic OSRS meta!)
        obby = resolve_melee_loadout(60, 75, 60, 70, "strength", True, "nmz_rumble")
        self.assertEqual(obby.weapon_name, "Obsidian Sword + Berserker Neck")

        xphr, tid, _, diag = select_best_melee_training(80, 99, 80, 70, True, "strength", "nmz_rumble")
        self.assertEqual(tid, "nmz_rumble")
        boosted_str = 99 + int(99 * 0.15) + 5
        eff_str = compute_effective_level(boosted_str, 3, 1.23)
        expected_max = compute_max_hit(eff_str, loadout.equip_strength_bonus, loadout.gear_dmg_mult)
        self.assertEqual(diag["max_hit"], expected_max)
        boosted_atk = 80 + int(80 * 0.15) + 5
        eff_atk = compute_effective_level(boosted_atk, 0, 1.20)
        atk_roll = compute_attack_roll(eff_atk, loadout.equip_attack_bonus, loadout.gear_atk_mult)
        def_roll = compute_npc_defence_roll(30, 0)
        self.assertAlmostEqual(diag["hit_chance"], compute_hit_chance(atk_roll, def_roll), places=3)
        self.assertGreater(xphr, 90_000.0)

    def test_warriors_guild_dragon_defender_gate(self) -> None:
        # Atk + Str = 129 -> no Dragon Defender
        lo_129 = resolve_melee_loadout(64, 65, 60, 43, "strength", True, "nmz_rumble")
        self.assertNotEqual(lo_129.offhand_name, "Dragon Defender")
        # Atk + Str = 130 & Def >= 60 -> Dragon Defender unlocked!
        lo_130 = resolve_melee_loadout(65, 65, 60, 43, "strength", True, "nmz_rumble")
        self.assertEqual(lo_130.offhand_name, "Dragon Defender")

    def test_dp_optimal_beats_all_naive_and_balanced_baselines(self) -> None:
        res = run_combat_order_sim(atk=1, str_lvl=1, def_lvl=1, pray=1, rng=1, mag=1, target="both")
        self.assertEqual(res["schema"], COMBAT_ORDER_SIM_SCHEMA)
        self.assertEqual(res["xp_99_exact"], 13_034_431)

        cmp_a = res["target_a_melee_dp"]["comparison"]
        self.assertLess(cmp_a["dp_optimal_hours"], cmp_a["naive_str_first_hours"])
        self.assertLess(cmp_a["dp_optimal_hours"], cmp_a["naive_atk_first_hours"])
        self.assertLess(cmp_a["dp_optimal_hours"], cmp_a["balanced_10_hours"])
        self.assertLess(cmp_a["dp_optimal_hours"], cmp_a["heuristic_dscim_str99_hours"])
        self.assertGreater(cmp_a["hours_saved_vs_naive_str_first"], 50.0)
        self.assertGreater(cmp_a["hours_saved_vs_naive_atk_first"], 30.0)
        self.assertGreater(cmp_a["hours_saved_vs_balanced_10"], 10.0)

        staircase = res["target_a_melee_dp"]["staircase"]
        self.assertGreaterEqual(len(staircase), 5)
        self.assertEqual(staircase[-1]["end_stats"]["atk"], 99)
        self.assertEqual(staircase[-1]["end_stats"]["str"], 99)
        self.assertEqual(staircase[-1]["end_stats"]["def"], 99)
        self.assertGreaterEqual(staircase[-1]["end_stats"]["pray"], 70)

    def test_defensive_magic_zero_time_alch_and_chinning_synergy(self) -> None:
        # Defensive Ice Barrage yields both high Magic XP/hr and high passive Defence XP/hr
        mag_rate, def_rate, method, _ = compute_magic_xp_per_hr(94, 74, defensive_cast=True)
        self.assertIn("Defensive", method)
        self.assertGreater(mag_rate, 150_000.0)
        self.assertGreater(def_rate, 90_000.0)

        # Defensive Chinning yields both Ranged and Defence XP/hr
        rng_rate, chin_def_rate, chin_method, _ = compute_ranged_xp_per_hr(80, 74, 70, defensive_chinning=True)
        self.assertIn("Defensive", chin_method)
        self.assertGreater(rng_rate, 150_000.0)
        self.assertAlmostEqual(rng_rate, chin_def_rate, delta=10.0)

        res = run_combat_order_sim(atk=1, str_lvl=1, def_lvl=1, pray=9, rng=1, mag=6, target="both")
        qc = res["target_b_full_suite"]["quest_cape"]
        self.assertGreater(qc["hours_saved_from_zero_time_alch"], 5.0)
        self.assertGreater(qc["hours_saved_vs_naive"], 20.0)

        mc = res["target_b_full_suite"]["max_combat"]
        syn = mc["synergy_savings"]
        self.assertGreater(syn["def_burst_barrage_alone_hours_saved"], 25.0)
        self.assertGreater(syn["synergy_hours_saved_vs_melee_defence"], 40.0)
        self.assertGreaterEqual(syn["def_level_reached_from_mag_70_99_alone"], 92)

    def test_cli_json_and_validate_verdict_pass(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(TWIN_CLI),
                "combat-order-sim",
                "--atk",
                "1",
                "--str",
                "1",
                "--def",
                "1",
                "--pray",
                "9",
                "--rng",
                "1",
                "--mag",
                "6",
                "--target",
                "both",
                "--mock",
                "--json",
            ],
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "combat-order-sim")
        self.assertTrue(verdict["pass"])
        self.assertTrue(verdict["mock_mode"])

        val = subprocess.run(
            [sys.executable, str(TWIN_CLI), "validate-verdict", "-"],
            cwd=str(REPO_ROOT),
            input=proc.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)
        self.assertTrue(json.loads(val.stdout)["valid"])

        # Direct verdict helper check
        v2 = run_combat_order_sim_verdict(atk=1, str_lvl=1, def_lvl=1, pray=9, rng=1, mag=6, target="quest_cape")
        self.assertTrue(v2["pass"])
        self.assertIn("quest_cape", v2["metrics"]["target_b_full_suite"])
        self.assertNotIn("max_combat", v2["metrics"]["target_b_full_suite"])


if __name__ == "__main__":
    unittest.main()
