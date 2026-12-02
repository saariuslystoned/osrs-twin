"""Unit tests for the coupled 3-Cape CRN world model & strategy policy."""

from __future__ import annotations

import dataclasses
import unittest

from sim.three_cape_policy import build_policy
from sim.three_cape_world import (
    AUTOMATION_BUDGET_CAP,
    PlanStep,
    compute_human_likeness_score,
    evaluate_policy,
    validate_policy_static,
)


class ThreeCapeSimTests(unittest.TestCase):
    def test_baseline_policy_valid_and_crn_deterministic(self) -> None:
        pol = build_policy()
        self.assertEqual(validate_policy_static(pol), [])
        r1 = evaluate_policy(pol, split="dev", n_trials=40)
        r2 = evaluate_policy(pol, split="dev", n_trials=40)
        self.assertEqual(r1["blended_3cape_cost"], r2["blended_3cape_cost"])
        self.assertEqual(r1["hours_to_3capes"], r2["hours_to_3capes"])
        self.assertEqual(r1["api_usd"], r2["api_usd"])
        self.assertGreater(r1["hours_to_3capes"], 500.0)
        self.assertGreaterEqual(r1["human_likeness_score"], 80.0)

    def test_stress_split_is_harder_than_dev(self) -> None:
        pol = build_policy()
        dev = evaluate_policy(pol, split="dev", n_trials=40)
        stress = evaluate_policy(pol, split="stress_gate", n_trials=40)
        self.assertGreater(stress["blended_3cape_cost"], dev["blended_3cape_cost"])
        self.assertGreater(stress["api_usd"], dev["api_usd"])

    def test_automation_budget_cap_and_prereqs_fail_closed(self) -> None:
        pol = build_policy()
        over = dataclasses.replace(
            pol,
            automation_budget={k: 25.0 for k in pol.automation_budget},
        )
        errs = validate_policy_static(over)
        self.assertTrue(any(str(int(AUTOMATION_BUDGET_CAP)) in e for e in errs))

        bad_order = dataclasses.replace(pol, steps=(PlanStep("milestone", "dt2"),) + pol.steps)
        with self.assertRaises(ValueError):
            evaluate_policy(bad_order, split="dev", n_trials=5)

    def test_human_likeness_penalizes_bot_extremes(self) -> None:
        pol = build_policy()
        bot = dataclasses.replace(pol, organic_hours_per_day=19.0, apm_jitter_pct=5.0, max_chain=8)
        self.assertLess(compute_human_likeness_score(bot), 80.0)


if __name__ == "__main__":
    unittest.main()
