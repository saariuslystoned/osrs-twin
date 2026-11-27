"""Offline unit tests for sim/travel_sim.py and `freerunescape-twin travel-sim`.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from sim.travel_sim import (
    TRAVEL_SIM_SCHEMA,
    TravelGraph,
    build_default_profiles,
    run_travel_simulation,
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


class TestTravelSim(unittest.TestCase):
    def test_dijkstra_routing_and_prerequisites(self) -> None:
        graph = TravelGraph()
        profiles = {p.profile_id: p for p in build_default_profiles()}

        # F2P walk-only cannot use Chronicle or Varrock teleport
        rt_walk = graph.query_route("lumbridge", "varrock", profiles["f2p_walk_only"])
        self.assertTrue(rt_walk["found"])
        self.assertTrue(all(h["kind"] in ("walk_run", "gate", "ship_ferry") for h in rt_walk["hops"]))

        # F2P Chronicle uses Chronicle to Champions' Guild, faster than pure walk
        rt_chron = graph.query_route("lumbridge", "varrock", profiles["f2p_chronicle_canoe"])
        self.assertTrue(rt_chron["found"])
        self.assertLess(rt_chron["seconds"], rt_walk["seconds"])

        # F2P Magic 37 teleports directly to Varrock in 3.0s (5 ticks)
        rt_mag = graph.query_route("lumbridge", "varrock", profiles["f2p_magic_runes"])
        self.assertTrue(rt_mag["found"])
        self.assertEqual(rt_mag["seconds"], 3.0)
        self.assertEqual(rt_mag["gp_cost"], 140)

        # W330 House Tab reaches Canifis in 18 ticks (10.8s) with 1 inv slot & 0 Magic
        rt_w330 = graph.query_route("lumbridge", "canifis", profiles["p2p_w330_house_tab"])
        self.assertTrue(rt_w330["found"])
        self.assertLess(rt_w330["seconds"], 15.0)
        self.assertEqual(profiles["p2p_w330_house_tab"].inv_slots_used, 1)

    def test_full_simulation_sub_1ms_and_payback_invariants(self) -> None:
        res = run_travel_simulation(mock=True, runs=50, seed=42)
        self.assertEqual(res["schema"], TRAVEL_SIM_SCHEMA)
        self.assertTrue(res["dijkstra_bench"]["sub_1ms_p95"])
        self.assertLess(res["dijkstra_bench"]["p95_ms"], 1.0)

        wl_a = {r["profile_id"]: r for r in res["workload_a_f2p_100_legs"]}
        wl_b = {r["profile_id"]: r for r in res["workload_b_p2p_400_legs"]}
        self.assertEqual(len(wl_a), 7)
        self.assertEqual(len(wl_b), 7)

        # F2P speedup ordering
        self.assertLess(wl_a["f2p_chronicle_canoe"]["total_travel_min"], wl_a["f2p_walk_only"]["total_travel_min"])
        self.assertLess(wl_a["f2p_magic_runes"]["total_travel_min"], wl_a["f2p_chronicle_canoe"]["total_travel_min"])

        # P2P W330 PoH beats walk-only dramatically while using only 1 inventory slot
        self.assertLess(wl_b["p2p_w330_house_tab"]["total_travel_min"], wl_b["f2p_walk_only"]["total_travel_min"] * 0.25)
        self.assertLess(wl_b["p2p_rune_pouch_quests"]["total_travel_min"], wl_b["p2p_tabs_only"]["total_travel_min"])

        # Magic quest shortcut strictly reduces training minutes
        for row in res["payback"]["magic_power_train"]:
            self.assertLess(row["train_min_with_quests"], row["train_min_without_quests"])
            self.assertGreater(row["breakeven_trips_with_quests"], 0)

    def test_cli_travel_sim_mock_json_and_schema(self) -> None:
        proc = _run_twin("travel-sim", "--mock", "--runs", "50", "--json")
        self.assertEqual(proc.returncode, 0, f"travel-sim failed:\n{proc.stdout}\n{proc.stderr}")
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "travel-sim")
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

    def test_cli_travel_sim_human_default_mock(self) -> None:
        proc = _run_twin("travel-sim", "--runs", "20")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("travel-sim (mock", proc.stdout)
        self.assertIn("PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
