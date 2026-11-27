"""Unit tests for v0.3 Multi-Region World Graph & Portal/Teleport/Shortcut Router."""

from __future__ import annotations

import ctypes
import unittest

import sim
from sim._c_kernel import load_c_kernel
from sim.pathfinding import TileMap
from sim.region_loader import build_mock_lumbridge_region
from sim.world_router import (
    LANDMARKS,
    VARBIT_FAIRYTALE_II,
    VARBIT_FAIRYTALE_II_FAIRY_RINGS,
    VARBIT_PRINCE_ALI_RESCUE,
    VARBIT_PRINCE_ALI_RESCUE_DONE,
    VARBIT_TREE_GNOME_VILLAGE,
    VARBIT_TREE_GNOME_VILLAGE_DONE,
    CWorldGraph,
    FrsPortalEdge,
    PortalEdge,
    PortalType,
    WorldGraph,
    benchmark_world_routing,
    build_default_world_graph,
    c_world_graph_available,
    portal_allowed,
    route_world,
    run_world_router_self_test,
)


class TestWorldRouterPresetAndGating(unittest.TestCase):
    def test_sim_exports_world_router(self) -> None:
        self.assertIs(sim.world_router.build_default_world_graph, build_default_world_graph)
        self.assertIs(sim.route_world, route_world)
        self.assertIs(sim.WorldGraph, WorldGraph)

    def test_default_world_graph_landmarks_and_portals(self) -> None:
        wg = build_default_world_graph()
        for name in (
            "lumbridge_castle",
            "lumbridge_courtyard",
            "lumbridge_swamp",
            "draynor_village",
            "al_kharid",
            "falador_square",
            "varrock_square",
            "grand_exchange",
            "edgeville",
            "camelot",
        ):
            self.assertIn(name, wg.landmarks)
        portal_names = {p.name for p in wg.portals}
        for required in (
            "lumbridge_home_teleport",
            "varrock_teleport",
            "lumbridge_teleport",
            "falador_teleport",
            "camelot_teleport",
            "al_kharid_gate_free_e",
            "al_kharid_gate_toll_e",
            "falador_west_crumble_wall_in",
            "ge_underwall_tunnel_e",
            "lumbridge_stairs_0_to_1",
            "lumbridge_stairs_1_to_2",
        ):
            self.assertIn(required, portal_names)

    def test_magic_teleports_beat_walking(self) -> None:
        wg = build_default_world_graph()

        # Lumbridge Castle -> Varrock Square: Magic 1 walks (~103t), Magic 25 teleports (5t)
        r_m1 = route_world("lumbridge_castle", "varrock_square", magic_lvl=1, running=True, graph=wg)
        r_m25 = route_world("lumbridge_castle", "varrock_square", magic_lvl=25, running=True, graph=wg)
        self.assertTrue(r_m1["reachable"])
        self.assertTrue(r_m25["reachable"])
        self.assertEqual(r_m1["portals_used"], [])
        self.assertEqual(r_m25["portals_used"], ["varrock_teleport"])
        self.assertEqual(r_m25["total_ticks"], 5)
        self.assertEqual(r_m25["sim_time_s"], 3.0)
        self.assertGreater(r_m1["total_ticks"], 90)
        self.assertLess(r_m25["total_ticks"] * 15, r_m1["total_ticks"])

        # Magic 1 uses Lumbridge Home Teleport (17t) when returning from Camelot (>200t walk)
        r_home = route_world("camelot", "lumbridge_castle", magic_lvl=1, running=True, graph=wg)
        self.assertTrue(r_home["reachable"])
        self.assertEqual(r_home["total_ticks"], 17)
        self.assertEqual(r_home["portals_used"], ["lumbridge_home_teleport"])

        # Magic 31 Lumbridge Teleport (5t) beats Home Teleport (17t)
        r_lumb31 = route_world("camelot", "lumbridge_castle", magic_lvl=31, running=True, graph=wg)
        self.assertEqual(r_lumb31["total_ticks"], 5)
        self.assertEqual(r_lumb31["portals_used"], ["lumbridge_teleport"])

        # Magic 37 Falador Teleport & Magic 45 Camelot Teleport
        r_fally_low = route_world("lumbridge_castle", "falador_square", magic_lvl=36, graph=wg)
        r_fally_37 = route_world("lumbridge_castle", "falador_square", magic_lvl=37, graph=wg)
        self.assertNotIn("falador_teleport", r_fally_low["portals_used"])
        self.assertEqual(r_fally_37["total_ticks"], 5)
        self.assertEqual(r_fally_37["portals_used"], ["falador_teleport"])

        r_cammy_low = route_world("lumbridge_castle", "camelot", magic_lvl=44, graph=wg)
        r_cammy_45 = route_world("lumbridge_castle", "camelot", magic_lvl=45, graph=wg)
        self.assertNotIn("camelot_teleport", r_cammy_low["portals_used"])
        self.assertEqual(r_cammy_45["total_ticks"], 5)
        self.assertEqual(r_cammy_45["portals_used"], ["camelot_teleport"])

    def test_agility_5_and_21_shortcut_gating(self) -> None:
        wg = build_default_world_graph()

        # Grand Exchange Underwall Tunnel (Agility 21): 2t tunnel beats 3t running walk
        r_ge_a20 = route_world(
            (3137, 3516, 0),
            (3143, 3514, 0),
            agility_lvl=20,
            magic_lvl=1,
            running=True,
            graph=wg,
        )
        r_ge_a21 = route_world(
            (3137, 3516, 0),
            (3143, 3514, 0),
            agility_lvl=21,
            magic_lvl=1,
            running=True,
            graph=wg,
        )
        self.assertEqual(r_ge_a20["total_ticks"], 3)
        self.assertEqual(r_ge_a20["portals_used"], [])
        self.assertEqual(r_ge_a21["total_ticks"], 2)
        self.assertEqual(r_ge_a21["portals_used"], ["ge_underwall_tunnel_e"])

        # Falador West Crumble Wall (Agility 5) with a collision wall blocking direct walk
        tmap = TileMap(16, 16)
        for y in range(16):
            tmap.set_solid_object(5, y, blocks_projectile=True)
        # Origin aligns local x=5 to world x=2935 (between 2934 and 2936)
        origin = (2930, 3347)
        r_fally_a4 = route_world(
            (2932, 3355, 0),
            (2938, 3355, 0),
            agility_lvl=4,
            magic_lvl=1,
            region=tmap,
            origin=origin,
            graph=wg,
        )
        r_fally_a5 = route_world(
            (2932, 3355, 0),
            (2938, 3355, 0),
            agility_lvl=5,
            magic_lvl=1,
            region=tmap,
            origin=origin,
            graph=wg,
        )
        # Agility 4 cannot use crumble wall; must take expensive global Home Teleport + long walk
        self.assertNotIn("falador_west_crumble_wall_in", r_fally_a4["portals_used"])
        self.assertGreater(r_fally_a4["total_ticks"], 100)
        # Agility 5 walks 2 tiles -> crumble wall (3t) -> walks 2 tiles = 5t!
        self.assertTrue(r_fally_a5["reachable"])
        self.assertIn("falador_west_crumble_wall_in", r_fally_a5["portals_used"])
        self.assertEqual(r_fally_a5["total_ticks"], 5)

    def test_varbit_gated_al_kharid_gate_fairy_rings_and_spirit_trees(self) -> None:
        wg = build_default_world_graph()

        # Al Kharid gate with a wall at local x=8 (world x=3268) separating west/east
        tmap = TileMap(16, 16)
        for y in range(16):
            tmap.set_solid_object(8, y, blocks_projectile=True)
        origin = (3260, 3220)

        # Without Prince Ali Rescue varbit 273 >= 110 -> falls back to 12-tick toll gate
        r_toll = route_world(
            (3265, 3228, 0),
            (3271, 3228, 0),
            magic_lvl=1,
            varbits={VARBIT_PRINCE_ALI_RESCUE: 100},
            region=tmap,
            origin=origin,
            graph=wg,
        )
        # With Prince Ali Rescue complete (varbit 273 == 110) -> takes 2-tick free gate
        r_free = route_world(
            (3265, 3228, 0),
            (3271, 3228, 0),
            magic_lvl=1,
            varbits={VARBIT_PRINCE_ALI_RESCUE: VARBIT_PRINCE_ALI_RESCUE_DONE},
            region=tmap,
            origin=origin,
            graph=wg,
        )
        self.assertIn("al_kharid_gate_toll_e", r_toll["portals_used"])
        self.assertIn("al_kharid_gate_free_e", r_free["portals_used"])
        self.assertEqual(r_toll["total_ticks"] - r_free["total_ticks"], 10)

        # Fairy Ring network: Lumbridge Swamp -> Zanaris
        r_fairy_locked = route_world(
            "lumbridge_swamp",
            "zanaris",
            magic_lvl=1,
            varbits={VARBIT_FAIRYTALE_II: 39},
            graph=wg,
        )
        r_fairy_unlocked = route_world(
            "lumbridge_swamp",
            "zanaris",
            magic_lvl=1,
            varbits={VARBIT_FAIRYTALE_II: VARBIT_FAIRYTALE_II_FAIRY_RINGS},
            graph=wg,
        )
        self.assertFalse(
            any(p.startswith("fairy_ring_") for p in r_fairy_locked["portals_used"])
        )
        self.assertGreater(r_fairy_locked["total_ticks"], 500)
        self.assertIn("fairy_ring_lumbridge_swamp_dis_to_zanaris_hub", r_fairy_unlocked["portals_used"])
        self.assertLess(r_fairy_unlocked["total_ticks"], 10)

        # Spirit Tree network: Grand Exchange -> Grand Tree
        r_st_locked = route_world("grand_exchange", "grand_tree", magic_lvl=1, varbits=None, graph=wg)
        r_st_unlocked = route_world(
            "grand_exchange",
            "grand_tree",
            magic_lvl=1,
            varbits={VARBIT_TREE_GNOME_VILLAGE: VARBIT_TREE_GNOME_VILLAGE_DONE},
            graph=wg,
        )
        self.assertIn("spirit_tree_ge_to_grand_tree", r_st_unlocked["portals_used"])
        self.assertLess(r_st_unlocked["total_ticks"] * 5, r_st_locked["total_ticks"])

    def test_collision_map_barrier_forces_portal(self) -> None:
        tmap = TileMap(20, 20)
        for y in range(20):
            tmap.set_solid_object(10, y, blocks_projectile=True)

        g_empty = WorldGraph()
        r_unreach = route_world((3, 10, 0), (16, 10, 0), region=tmap, origin=(0, 0), graph=g_empty)
        self.assertFalse(r_unreach["reachable"])
        self.assertEqual(r_unreach["total_ticks"], 0)
        self.assertEqual(r_unreach["waypoints"], [])

        g_door = WorldGraph()
        g_door.add_portal("secret_door", (9, 10, 0), (11, 10, 0), PortalType.DOOR, tick_cost=2)
        r_door = route_world((3, 10, 0), (16, 10, 0), region=tmap, origin=(0, 0), graph=g_door)
        self.assertTrue(r_door["reachable"])
        self.assertEqual(r_door["portals_used"], ["secret_door"])
        self.assertEqual(
            r_door["waypoints"],
            [(3, 10, 0), (9, 10, 0), (11, 10, 0), (16, 10, 0)],
        )
        # 6 steps (3t running) + 2t door + 5 steps (3t running) = 8t
        self.assertEqual(r_door["total_ticks"], 8)

    def test_multi_plane_staircase_routing(self) -> None:
        wg = build_default_world_graph()
        empty = WorldGraph(landmarks=dict(LANDMARKS))

        # No cross-plane walking without stairs
        r_no_stairs = route_world("lumbridge_castle", "lumbridge_castle_f1", graph=empty)
        self.assertFalse(r_no_stairs["reachable"])

        # Plane 0 -> Plane 1
        r_f1 = route_world("lumbridge_castle", "lumbridge_castle_f1", graph=wg)
        self.assertTrue(r_f1["reachable"])
        self.assertEqual(r_f1["portals_used"], ["lumbridge_stairs_0_to_1"])
        self.assertEqual(r_f1["waypoints"][-1][2], 1)

        # Plane 0 -> Plane 2 requires climbing both flights
        r_f2 = route_world("lumbridge_castle", "lumbridge_castle_f2", graph=wg)
        self.assertTrue(r_f2["reachable"])
        self.assertEqual(
            r_f2["portals_used"],
            ["lumbridge_stairs_0_to_1", "lumbridge_stairs_1_to_2"],
        )
        self.assertEqual(r_f2["waypoints"][-1][2], 2)

        # Plane 2 -> Plane 0 can either climb down stairs OR teleport from plane 2!
        r_down = route_world("lumbridge_castle_f2", "varrock_square", magic_lvl=25, graph=wg)
        self.assertTrue(r_down["reachable"])
        self.assertEqual(r_down["total_ticks"], 5)
        self.assertEqual(r_down["portals_used"], ["varrock_teleport"])

    def test_c11_vs_python_router_parity(self) -> None:
        wg = build_default_world_graph()
        cases = [
            ("lumbridge_castle", "varrock_square", 1, 1, True, None),
            ("lumbridge_castle", "varrock_square", 1, 25, True, None),
            ("lumbridge_castle", "camelot", 1, 45, True, None),
            ("lumbridge_castle", "lumbridge_castle_f2", 1, 1, True, None),
            ("lumbridge_swamp", "zanaris", 1, 1, False, {VARBIT_FAIRYTALE_II: 40}),
            ("grand_exchange", "grand_tree", 21, 1, True, {VARBIT_TREE_GNOME_VILLAGE: 9}),
            ((3137, 3516, 0), (3143, 3514, 0), 21, 1, True, None),
            ((3222, 3218, 0), (3222, 3218, 0), 1, 1, True, None),
        ]
        for start, goal, agil, mag, run, vbits in cases:
            py_res = route_world(
                start,
                goal,
                agility_lvl=agil,
                magic_lvl=mag,
                running=run,
                varbits=vbits,
                graph=wg,
                use_c_kernel=False,
            )
            self.assertEqual(py_res["backend"], "python")
            if c_world_graph_available():
                c_res = route_world(
                    start,
                    goal,
                    agility_lvl=agil,
                    magic_lvl=mag,
                    running=run,
                    varbits=vbits,
                    graph=wg,
                    use_c_kernel=True,
                )
                self.assertEqual(c_res["backend"], "c11")
                self.assertEqual(c_res["reachable"], py_res["reachable"])
                self.assertEqual(c_res["total_ticks"], py_res["total_ticks"])
                self.assertEqual(c_res["waypoints"], py_res["waypoints"])
                self.assertEqual(c_res["portals_used"], py_res["portals_used"])

        # Also check parity on a real 64x64 synthetic Lumbridge RegionData with barrier + shortcut
        reg = build_mock_lumbridge_region()
        g_local = WorldGraph()
        g_local.add_portal(
            "river_raft",
            (36, 15, 0),
            (42, 15, 0),
            PortalType.AGILITY_SHORTCUT,
            tick_cost=2,
            req_agility_lvl=10,
        )
        for agil in (1, 10):
            py_r = route_world(
                (30, 15, 0),
                (45, 15, 0),
                agility_lvl=agil,
                region=reg,
                origin=(0, 0),
                graph=g_local,
                use_c_kernel=False,
            )
            self.assertTrue(py_r["reachable"])
            if c_world_graph_available():
                c_r = route_world(
                    (30, 15, 0),
                    (45, 15, 0),
                    agility_lvl=agil,
                    region=reg,
                    origin=(0, 0),
                    graph=g_local,
                    use_c_kernel=True,
                )
                self.assertEqual(c_r["total_ticks"], py_r["total_ticks"])
                self.assertEqual(c_r["waypoints"], py_r["waypoints"])
                self.assertEqual(c_r["portals_used"], py_r["portals_used"])

    @unittest.skipUnless(c_world_graph_available(), "C11 world graph kernel not built")
    def test_c11_direct_varstore_and_error_guards(self) -> None:
        kernel = load_c_kernel()
        assert kernel is not None

        with CWorldGraph(kernel, max_edges=2) as cg:
            e1 = PortalEdge(
                edge_id=1,
                name="gated",
                src=(1, 1, 0),
                dst=(10, 1, 0),
                portal_type=PortalType.DOOR,
                tick_cost=2,
                req_agility_lvl=5,
                req_magic_lvl=10,
                req_varbit_id=273,
                req_varbit_min=110,
            )
            self.assertEqual(cg.add_portal(e1), 0)
            self.assertEqual(cg.portal_count(), 1)

            # NULL varstore -> disallowed when req_varbit_id != 0
            self.assertFalse(cg.portal_allowed(e1, 5, 10, None))
            self.assertFalse(portal_allowed(e1, 5, 10, None))

            with kernel.varstore(max_varps=32, max_varbits=512) as vs:
                self.assertEqual(vs.define_varbit(273, 0, 0, 15), 0)
                self.assertEqual(vs.set_varbit(273, 109), 0)
                self.assertFalse(cg.portal_allowed(e1, 5, 10, vs))
                self.assertEqual(vs.set_varbit(273, 110), 0)
                self.assertTrue(cg.portal_allowed(e1, 5, 10, vs))
                self.assertFalse(cg.portal_allowed(e1, 4, 10, vs))
                self.assertFalse(cg.portal_allowed(e1, 5, 9, vs))

            # Capacity limit check
            self.assertEqual(cg.add_portal(e1), 0)
            self.assertEqual(cg.add_portal(e1), -5)  # FRS_ERR_CAPACITY

        # Verify ABI struct size matches 13 * 4 = 52 bytes
        self.assertEqual(ctypes.sizeof(FrsPortalEdge), 52)

    def test_benchmark_and_self_test(self) -> None:
        bench = benchmark_world_routing(num_queries=80, seed=42)
        self.assertEqual(bench["num_queries"], 80)
        self.assertTrue(bench["parity_ok"])
        self.assertEqual(bench["mismatches"], 0)
        self.assertGreater(bench["py_queries_per_sec"], 0.0)
        if c_world_graph_available():
            self.assertTrue(bench["c_kernel_available"])
            self.assertEqual(bench["parity_checked"], 80)
            self.assertGreater(bench["c_queries_per_sec"], 0.0)

        report = run_world_router_self_test()
        self.assertTrue(report["ok"], f"Self-test failed: {report}")
        for name, val in report["checks"].items():
            self.assertTrue(val, f"Check {name} failed")


if __name__ == "__main__":
    unittest.main()
