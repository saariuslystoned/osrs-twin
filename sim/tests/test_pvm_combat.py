"""Unit tests for v0.3 PvM Combat Triangle (C11 parity, prayers, combo-eating, scenarios)."""

from __future__ import annotations

import ctypes
import math
import unittest

from sim._c_kernel import (
    FrsFoodSpec,
    FrsPortalEdge,
    FrsSpellSpec,
    load_c_kernel,
)
from sim.combat import (
    ANGLERFISH_FOOD,
    CHICKEN_SPEC,
    FIRE_STRIKE_SPELL,
    KARAMBWAN_FOOD,
    SHARK_FOOD,
    TRIDENT_SPELL,
    AttackType,
    CombatStyle,
    FoodSpec,
    PrayerFlag,
    SpellSpec,
    apply_eat_food,
    apply_prayer_damage,
    compute_combat_xp,
    compute_effective_level,
    compute_magic_attack_roll,
    compute_magic_max_hit,
    compute_npc_magic_defence_roll,
    compute_prayer_drain_per_tick,
    compute_projectile_delay_ticks,
    compute_ranged_attack_roll,
    compute_ranged_max_hit,
)
from sim.pvm_scenarios import (
    run_combo_eat_survival_scenario,
    run_prayer_flick_scenario,
    run_pvm_eval_suite,
    run_safespot_kiting_scenario,
    verify_c11_python_pvm_parity,
)
from sim.region_loader import build_mock_lumbridge_region


class TestPvMCombatFormulas(unittest.TestCase):
    def test_preserved_v01_exports_and_new_presets(self) -> None:
        self.assertEqual(CHICKEN_SPEC.max_hp, 3)
        self.assertEqual(compute_combat_xp(CombatStyle.AGGRESSIVE, 10)["strength"], 40.0)
        self.assertEqual(SHARK_FOOD.heal_hp, 20)
        self.assertEqual(SHARK_FOOD.eat_delay_ticks, 3)
        self.assertFalse(SHARK_FOOD.is_karambwan)
        self.assertEqual(KARAMBWAN_FOOD.heal_hp, 18)
        self.assertEqual(KARAMBWAN_FOOD.eat_delay_ticks, 2)
        self.assertTrue(KARAMBWAN_FOOD.is_karambwan)
        self.assertEqual(FIRE_STRIKE_SPELL.base_max_hit, 8)
        self.assertEqual(FIRE_STRIKE_SPELL.attack_speed_ticks, 5)
        self.assertEqual(TRIDENT_SPELL.base_max_hit, 28)
        self.assertEqual(TRIDENT_SPELL.attack_speed_ticks, 4)
        self.assertIsInstance(SpellSpec("Ice Barrage", 30, 5, 10, 1.15), SpellSpec)

    def test_ranged_and_magic_formulas_and_clamping(self) -> None:
        eff_r = compute_effective_level(99, 0, 1.23)  # Rigour ~121 + 8 = 129
        self.assertEqual(eff_r, 129)
        self.assertEqual(compute_ranged_max_hit(110, 100, 1.0), 28)
        self.assertEqual(compute_ranged_max_hit(110, 100, 1.15), math.floor(28 * 1.15))
        self.assertEqual(compute_ranged_max_hit(0, -100, 1.0), 0)
        self.assertEqual(compute_ranged_attack_roll(110, 100, 1.0), 110 * 164)
        self.assertEqual(compute_ranged_attack_roll(10, -100, 1.0), 0)

        self.assertEqual(compute_magic_max_hit(28, 1.15), math.floor(28 * 1.15))
        self.assertEqual(compute_magic_max_hit(-5, 1.15), 0)
        self.assertEqual(compute_magic_attack_roll(99, 80, 1.0), 99 * 144)
        self.assertEqual(compute_magic_attack_roll(50, -100, 1.0), 0)
        self.assertEqual(compute_npc_magic_defence_roll(50, 20), 59 * 84)
        self.assertEqual(compute_npc_magic_defence_roll(1, -100), 0)

    def test_projectile_delay_ticks_exact(self) -> None:
        for d in (-3, 0, 1, 5, 10):
            self.assertEqual(compute_projectile_delay_ticks(AttackType.MELEE, d), 1)
        # Ranged: 1 + (3 + dist) // 6
        self.assertEqual(compute_projectile_delay_ticks(AttackType.RANGED, 0), 1)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.RANGED, 2), 1)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.RANGED, 3), 2)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.RANGED, 8), 2)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.RANGED, 9), 3)
        # Magic: 1 + (1 + dist) // 3
        self.assertEqual(compute_projectile_delay_ticks(AttackType.MAGIC, 1), 1)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.MAGIC, 2), 2)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.MAGIC, 4), 2)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.MAGIC, 5), 3)
        self.assertEqual(compute_projectile_delay_ticks(AttackType.MAGIC, 8), 4)

    def test_protection_prayers_and_drain_resistance(self) -> None:
        # PvM: 100% block on matching style, full damage on non-matching
        self.assertEqual(
            apply_prayer_damage(30, AttackType.MELEE, PrayerFlag.PROTECT_MELEE, False), 0
        )
        self.assertEqual(
            apply_prayer_damage(30, AttackType.RANGED, PrayerFlag.PROTECT_MELEE, False), 30
        )
        self.assertEqual(
            apply_prayer_damage(30, AttackType.RANGED, PrayerFlag.PROTECT_MISSILES, False), 0
        )
        self.assertEqual(
            apply_prayer_damage(30, AttackType.MAGIC, PrayerFlag.PROTECT_MAGIC, False), 0
        )
        # PvP: 40% reduction -> (raw * 6) // 10
        self.assertEqual(
            apply_prayer_damage(25, AttackType.MELEE, PrayerFlag.PROTECT_MELEE, True), 15
        )
        self.assertEqual(
            apply_prayer_damage(-5, AttackType.MELEE, PrayerFlag.NONE, False), 0
        )
        # Drain per tick: sum(drain) / (60 + 2 * max(0, prayer_bonus))
        self.assertAlmostEqual(
            compute_prayer_drain_per_tick(PrayerFlag.NONE, 10), 0.0, places=12
        )
        self.assertAlmostEqual(
            compute_prayer_drain_per_tick(PrayerFlag.PROTECT_MELEE, 0), 12.0 / 60.0, places=12
        )
        self.assertAlmostEqual(
            compute_prayer_drain_per_tick(PrayerFlag.PROTECT_MELEE, 10), 12.0 / 80.0, places=12
        )
        self.assertAlmostEqual(
            compute_prayer_drain_per_tick(PrayerFlag.PROTECT_MELEE | PrayerFlag.PIETY, 15),
            36.0 / 90.0,
            places=12,
        )
        self.assertAlmostEqual(
            compute_prayer_drain_per_tick(PrayerFlag.RIGOUR, -5), 24.0 / 60.0, places=12
        )

    def test_eat_food_and_overheal(self) -> None:
        # Standard shark + same-tick karambwan = +38 HP
        hp1, d1 = apply_eat_food(30, 99, SHARK_FOOD)
        self.assertEqual((hp1, d1), (50, 3))
        hp2, d2 = apply_eat_food(hp1, 99, KARAMBWAN_FOOD)
        self.assertEqual((hp2, d2), (68, 2))
        self.assertEqual(hp2 - 30, 38)

        # Standard food clamps at max_hp
        self.assertEqual(apply_eat_food(90, 99, SHARK_FOOD), (99, 3))
        # Already-overhealed HP is preserved
        self.assertEqual(apply_eat_food(115, 99, SHARK_FOOD), (115, 3))
        # Overheal food uses max_hp + max_hp//10 + 3 = 111 at 99 HP
        self.assertEqual(apply_eat_food(99, 99, ANGLERFISH_FOOD), (111, 3))
        self.assertEqual(apply_eat_food(115, 99, ANGLERFISH_FOOD), (115, 3))
        with self.assertRaises(ValueError):
            apply_eat_food(10, 0, SHARK_FOOD)


class TestC11ParityAndStructBindings(unittest.TestCase):
    def test_ctypes_struct_layouts(self) -> None:
        self.assertGreaterEqual(ctypes.sizeof(FrsFoodSpec), 16)
        self.assertGreaterEqual(ctypes.sizeof(FrsSpellSpec), 20)
        self.assertGreaterEqual(ctypes.sizeof(FrsPortalEdge), 48)

    def test_c11_vs_python_formula_parity(self) -> None:
        kernel = load_c_kernel()
        res = verify_c11_python_pvm_parity(kernel=kernel)
        self.assertTrue(res["pass"], msg=f"Parity mismatches: {res['mismatches'][:5]}")
        if kernel is not None and kernel.has_pvm_combat():
            self.assertTrue(res["c11_available"])
            self.assertGreater(res["checks_run"], 300)
            # Validate C11 error handling on invalid max_hp / NULL pointers
            food = FrsFoodSpec(20, 3, 0, 0)
            out_hp = ctypes.c_int32(0)
            out_d = ctypes.c_int32(0)
            rc_bad_hp = kernel.lib.frs_combat_eat_food(
                10, 0, ctypes.byref(food), ctypes.byref(out_hp), ctypes.byref(out_d)
            )
            self.assertEqual(rc_bad_hp, -1)
            rc_null = kernel.lib.frs_combat_eat_food(
                10, 99, None, ctypes.byref(out_hp), ctypes.byref(out_d)
            )
            self.assertEqual(rc_null, -1)


class TestPvMScenariosAndEvalSuite(unittest.TestCase):
    def test_safespot_kiting_ranged_and_magic(self) -> None:
        ranged = run_safespot_kiting_scenario(None, attack_type=AttackType.RANGED, ticks=120, seed=42)
        self.assertTrue(ranged["pass"], msg=str(ranged))
        self.assertTrue(ranged["los_verified"])
        self.assertTrue(ranged["low_blocked"])
        self.assertEqual(ranged["damage_taken"], 0)
        self.assertGreaterEqual(ranged["kills"], 1)
        self.assertTrue(ranged["xp_before_hitsplat_verified"])
        self.assertIn(2, ranged["projectile_delays_observed"])

        lumbridge = build_mock_lumbridge_region()
        magic = run_safespot_kiting_scenario(
            lumbridge, attack_type=AttackType.MAGIC, ticks=120, seed=42
        )
        self.assertTrue(magic["pass"], msg=str(magic))
        self.assertTrue(magic["los_verified"])
        self.assertTrue(magic["low_blocked"])
        self.assertEqual(magic["damage_taken"], 0)
        self.assertGreaterEqual(magic["kills"], 1)
        self.assertTrue(magic["xp_before_hitsplat_verified"])

    def test_prayer_flick_vs_camping(self) -> None:
        flick = run_prayer_flick_scenario(
            ticks=200, prayer_level=43, prayer_bonus=10, flick_1tick=True, seed=42
        )
        camp = run_prayer_flick_scenario(
            ticks=200, prayer_level=43, prayer_bonus=10, flick_1tick=False, seed=42
        )
        self.assertTrue(flick["pass"], msg=str(flick))
        self.assertEqual(flick["damage_taken"], 0)
        self.assertEqual(flick["prayer_points_drained"], 0.0)
        self.assertGreater(flick["raw_damage_blocked"], 0)
        self.assertEqual(flick["hits_blocked"], flick["boss_hits_landed"])

        self.assertTrue(camp["pass"], msg=str(camp))
        self.assertAlmostEqual(camp["drain_per_tick"], 12.0 / 80.0, places=6)
        self.assertAlmostEqual(camp["prayer_points_drained"], 200 * (12.0 / 80.0), places=4)

    def test_combo_eat_survival_beats_shark_only(self) -> None:
        for seed in (42, 7, 1337):
            res = run_combo_eat_survival_scenario(ticks=120, boss_max_hit=28, seed=seed)
            self.assertTrue(res["pass"], msg=f"seed={seed}: {res}")
            self.assertTrue(res["combo_survived"])
            self.assertFalse(res["shark_only_survived"])
            self.assertEqual(res["combo_eat"]["max_single_tick_heal"], 38)
            self.assertLessEqual(res["shark_only"]["max_single_tick_heal"], 20)

    def test_pvm_eval_suite_verdict_contract(self) -> None:
        verdict = run_pvm_eval_suite(seed=42)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "pvm-eval")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"], msg=str(verdict.get("diagnostics")))
        self.assertEqual(verdict["reward"], 1.0)
        self.assertIsNone(verdict["fault_reason"])
        self.assertGreaterEqual(verdict["eval_ms"], 0.0)
        for key in (
            "c11_python_formula_parity",
            "ranged_safespot_pass",
            "magic_safespot_pass",
            "prayer_flick_pass",
            "prayer_camp_drain_pass",
            "combo_eat_survival_pass",
        ):
            self.assertTrue(verdict["checks"][key], msg=f"Check {key} failed")

        # Also verify pure-Python fallback produces passing verdict
        py_verdict = run_pvm_eval_suite(seed=42, force_python=True)
        self.assertTrue(py_verdict["pass"])
        self.assertEqual(py_verdict["target"], "python-fallback")
        self.assertEqual(py_verdict["checks"]["backend"], "python_fallback")


if __name__ == "__main__":
    unittest.main()
