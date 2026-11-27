"""Comprehensive C11 ctypes vs Python parity, collision, combat, and throughput tests."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
import random
import tempfile
import unittest

from sim._c_kernel import (
    FrsAgentState,
    FrsCoord,
    FrsNpcSpec,
    FrsTwinConfig,
    FrsWeaponSpec,
    c_kernel_available,
    load_c_kernel,
)
from sim.benchmark import run_benchmark, run_c_kernel_benchmark, run_suite
from sim.combat import (
    CHICKEN_SPEC,
    CombatStyle,
    WeaponSpec,
    compute_attack_roll,
    compute_combat_xp,
    compute_effective_level,
    compute_ge_tax_gp,
    compute_hit_chance,
    compute_max_hit,
    compute_npc_defence_roll,
    roll_drops,
)
from sim.env import (
    OSRSGymEnv,
    OSRSMultiAgentEnv,
    OSRSSingleAgentGymEnv,
    create_lumbridge_chicken_pen,
    make_lumbridge_chicken_env,
)
from sim.pathfinding import (
    LOS_INTERMEDIATE_E,
    LOS_INTERMEDIATE_N,
    LOS_INTERMEDIATE_S,
    LOS_INTERMEDIATE_W,
    NPC_SQ_BLOCKED,
    OSRS_BFS_DIRS,
    PL_WALK_N,
    NPC_WALK_N,
    SQ_BLOCKED,
    VIS_E_NON_PC,
    VIS_N_NON_PC,
    VIS_S_NON_PC,
    VIS_W_NON_PC,
    CollisionFlag,
    TileMap,
    has_line_of_sight,
    has_line_of_walk,
    osrs_bfs_path,
)


class TestCollision32BitAndPathing(unittest.TestCase):
    def test_32bit_collision_flag_constants_match_abi(self) -> None:
        self.assertEqual(int(CollisionFlag.W_NW), 0x00000001)
        self.assertEqual(int(CollisionFlag.W_N), 0x00000002)
        self.assertEqual(int(CollisionFlag.W_W), 0x00000080)
        self.assertEqual(int(CollisionFlag.LOC), 0x00000100)
        self.assertEqual(int(CollisionFlag.V_NW), 0x00000200)
        self.assertEqual(int(CollisionFlag.V_W), 0x00010000)
        self.assertEqual(int(CollisionFlag.VIS_LOC), 0x00020000)
        self.assertEqual(int(CollisionFlag.WR_GROUND_DECOR), 0x00040000)
        self.assertEqual(int(CollisionFlag.BLOCK_NPC_AND_PLAYERS), 0x00080000)
        self.assertEqual(int(CollisionFlag.ROOF), 0x00100000)
        self.assertEqual(int(CollisionFlag.WR_GRND), 0x00200000)
        self.assertEqual(int(CollisionFlag.BLOCK_ALL), 0x01000000)
        self.assertEqual(int(CollisionFlag.NPCS_OR_PLAYERS), 0x02000000)
        self.assertEqual(SQ_BLOCKED, 0x01240100)
        self.assertEqual(NPC_SQ_BLOCKED, 0x01040100)
        self.assertEqual(PL_WALK_N ^ NPC_WALK_N, int(CollisionFlag.WR_GRND))
        self.assertEqual(LOS_INTERMEDIATE_N, VIS_N_NON_PC | int(CollisionFlag.BLOCK_NPC_AND_PLAYERS))
        self.assertEqual(LOS_INTERMEDIATE_E, VIS_E_NON_PC | int(CollisionFlag.BLOCK_NPC_AND_PLAYERS))
        self.assertEqual(LOS_INTERMEDIATE_S, VIS_S_NON_PC | int(CollisionFlag.BLOCK_NPC_AND_PLAYERS))
        self.assertEqual(LOS_INTERMEDIATE_W, VIS_W_NON_PC | int(CollisionFlag.BLOCK_NPC_AND_PLAYERS))

        tmap = TileMap(8, 8)
        self.assertEqual(tmap.get_flags(-1, 0), int(CollisionFlag.BLOCK_ALL))
        self.assertEqual(tmap.get_flags(8, 0), int(CollisionFlag.BLOCK_ALL))

    def test_player_vs_npc_wr_grnd_walkability(self) -> None:
        tmap = TileMap(8, 8)
        tmap.add_flag(4, 3, CollisionFlag.WR_GRND)
        # Player cannot step onto WR_GRND water/floor tile; NPC can.
        self.assertFalse(tmap.can_step_player(3, 3, 1, 0))
        self.assertTrue(tmap.can_step_npc(3, 3, 1, 0))
        # Ground decor blocks both player and NPC.
        tmap.add_flag(4, 4, CollisionFlag.WR_GROUND_DECOR)
        self.assertFalse(tmap.can_step_player(3, 4, 1, 0))
        self.assertFalse(tmap.can_step_npc(3, 4, 1, 0))

    def test_diagonal_pillar_blocks_diagonal_step_and_bfs(self) -> None:
        # Closes diagonal pillar parity delta (W_NW/W_NE/W_SE/W_SW)
        tmap = TileMap(10, 10)
        tmap.add_pillar(5, 5, rotation=1, blocks_projectile=True)  # NE corner pillar
        self.assertFalse(tmap.can_step_player(5, 5, 1, 1))
        self.assertTrue(tmap.can_step_player(5, 5, 1, 0))
        self.assertTrue(tmap.can_step_player(5, 5, 0, 1))
        # BFS from (5,5) to (6,6) must detour 2 cardinal steps instead of 1 diagonal step.
        path = osrs_bfs_path(tmap, (5, 5), (6, 6), allow_partial=False)
        self.assertEqual(len(path), 2)
        self.assertEqual(path, [(6, 5), (6, 6)])  # E expanded before N

    def test_bfs_west_east_before_north_south_tie_breaking(self) -> None:
        tmap = TileMap(12, 12)
        tmap.set_solid_object(5, 6)
        path = osrs_bfs_path(tmap, (5, 5), (5, 7))
        self.assertEqual(path, [(4, 5), (4, 6), (4, 7), (5, 7)])

    def test_bfs_alternative_path_sw_most_tiebreak_and_radius_10(self) -> None:
        # Exact OSRS post-BFS +/-10 fallback: SW-most (min x, then min y) wins equal (dist_sq, cost)
        tmap = TileMap(32, 32)
        tmap.set_solid_object(12, 10)
        tmap.set_solid_object(11, 11)
        path = osrs_bfs_path(tmap, (10, 12), (12, 10), allow_partial=True)
        self.assertEqual(path[-1], (11, 10))

        # No reachable tile within +/-10 box of unreachable goal -> empty path
        walled = TileMap(40, 40)
        for y in range(40):
            walled.set_solid_object(10, y)
        self.assertEqual(osrs_bfs_path(walled, (5, 20), (25, 20), allow_partial=True), [])

    def test_los_bit19_start_vs_intermediate_and_target_inclusivity(self) -> None:
        tmap = TileMap(16, 16)
        # Bit 19 on start tile does NOT block LoS (VIS_*_NON_PC peeled first step)
        tmap.add_flag(2, 5, CollisionFlag.BLOCK_NPC_AND_PLAYERS)
        self.assertTrue(has_line_of_sight(tmap, (2, 5), (7, 5)))
        # Bit 19 on intermediate tile DOES block LoS (0x010Axxxx)
        tmap.add_flag(4, 5, CollisionFlag.BLOCK_NPC_AND_PLAYERS)
        self.assertFalse(has_line_of_sight(tmap, (2, 5), (7, 5)))

        # Target tile with VIS_LOC is exempted in LoS
        tmap2 = TileMap(16, 16)
        tmap2.set_solid_object(7, 5, blocks_projectile=True)
        self.assertTrue(has_line_of_sight(tmap2, (2, 5), (7, 5)))
        # But lineOfWalk checks SQ_BLOCKED on target tile -> False
        self.assertFalse(has_line_of_walk(tmap2, (2, 5), (7, 5)))

    def test_los_lua_vs_symmetric_diagonal_mode(self) -> None:
        # Block Y-then-X intermediate (4, 5) while leaving X-then-Y intermediate (5, 4) open
        tmap = TileMap(12, 12)
        tmap.set_solid_object(4, 5, blocks_projectile=True)
        # Lua mode (symmetric_mode=False): 45-deg diagonal is Y-major -> hits (4,5) -> False
        self.assertFalse(has_line_of_sight(tmap, (4, 4), (5, 5), symmetric_mode=False))
        # Symmetric mode (symmetric_mode=True): OR-corner tries (5,4) -> True
        self.assertTrue(has_line_of_sight(tmap, (4, 4), (5, 5), symmetric_mode=True))
        self.assertTrue(has_line_of_sight(tmap, (5, 5), (4, 4), symmetric_mode=True))

        # Regression: symmetric_mode=True must satisfy LoS(A, B) == LoS(B, A) even with VIS_LOC on an endpoint
        tmap_vis = TileMap(12, 12)
        tmap_vis.set_solid_object(5, 2, blocks_projectile=True)
        self.assertEqual(
            has_line_of_sight(tmap_vis, (2, 2), (5, 2), symmetric_mode=True),
            has_line_of_sight(tmap_vis, (5, 2), (2, 2), symmetric_mode=True),
        )
        self.assertTrue(has_line_of_sight(tmap_vis, (2, 2), (5, 2), symmetric_mode=True))
        tmap_vis2 = TileMap(12, 12)
        tmap_vis2.set_solid_object(2, 2, blocks_projectile=True)
        self.assertEqual(
            has_line_of_sight(tmap_vis2, (2, 2), (5, 2), symmetric_mode=True),
            has_line_of_sight(tmap_vis2, (5, 2), (2, 2), symmetric_mode=True),
        )
        self.assertFalse(has_line_of_sight(tmap_vis2, (2, 2), (5, 2), symmetric_mode=True))

    def test_fence_blocks_movement_until_gate_opened_but_allows_los(self) -> None:
        tmap = TileMap(16, 16)
        tmap.add_fence_rect(5, 5, 10, 10, blocks_projectile=False)
        tmap.add_gate(5, 7, "W", is_open=False, blocks_projectile=False)

        self.assertEqual(osrs_bfs_path(tmap, (3, 7), (7, 7), allow_partial=False), [])
        self.assertFalse(has_line_of_walk(tmap, (3, 7), (7, 7)))
        self.assertTrue(has_line_of_sight(tmap, (3, 7), (7, 7)))

        tmap.add_edge_wall(7, 7, "E", blocks_projectile=True)
        self.assertFalse(has_line_of_sight(tmap, (6, 7), (9, 7)))

        self.assertTrue(tmap.set_gate_open((5, 7), True))
        open_path = osrs_bfs_path(tmap, (3, 7), (7, 7), allow_partial=False)
        self.assertTrue(len(open_path) > 0)
        self.assertEqual(open_path[-1], (7, 7))
        self.assertTrue(has_line_of_walk(tmap, (3, 7), (7, 7)))


class TestCombatAndGeTax(unittest.TestCase):
    def test_effective_level_max_hit_and_rolls(self) -> None:
        eff_str = compute_effective_level(99, CombatStyle.AGGRESSIVE.bonuses()[1], prayer_mult=1.23)
        self.assertEqual(eff_str, 132)
        self.assertEqual(compute_max_hit(eff_str, 100), 34)
        self.assertEqual(compute_npc_defence_roll(CHICKEN_SPEC.def_level, CHICKEN_SPEC.def_bonus), 220)

        atk_roll = compute_attack_roll(compute_effective_level(1, 3), 4)
        self.assertEqual(atk_roll, 816)
        chance = compute_hit_chance(atk_roll, 220)
        self.assertAlmostEqual(chance, 1.0 - 222 / (2.0 * 817), places=9)

    def test_xp_formula_styles(self) -> None:
        self.assertEqual(compute_combat_xp(CombatStyle.ACCURATE, 3), {"attack": 12.0, "hitpoints": 3.99})
        self.assertEqual(compute_combat_xp(CombatStyle.AGGRESSIVE, 2), {"strength": 8.0, "hitpoints": 2.66})
        self.assertEqual(compute_combat_xp(CombatStyle.DEFENSIVE, 1), {"defence": 4.0, "hitpoints": 1.33})
        self.assertEqual(
            compute_combat_xp(CombatStyle.CONTROLLED, 3),
            {"attack": 3.99, "strength": 3.99, "defence": 3.99, "hitpoints": 3.99},
        )

    def test_ge_tax_2pct_exempt_and_cap(self) -> None:
        self.assertEqual(compute_ge_tax_gp(0), 0)
        self.assertEqual(compute_ge_tax_gp(49), 0)
        self.assertEqual(compute_ge_tax_gp(50), 1)
        self.assertEqual(compute_ge_tax_gp(99), 1)
        self.assertEqual(compute_ge_tax_gp(100), 2)
        self.assertEqual(compute_ge_tax_gp(1000), 20)
        self.assertEqual(compute_ge_tax_gp(250_000_000), 5_000_000)
        self.assertEqual(compute_ge_tax_gp(500_000_000), 5_000_000)

    def test_chicken_drops(self) -> None:
        rng = random.Random(12345)
        feathers = set()
        for _ in range(40):
            drops = dict(roll_drops(rng, CHICKEN_SPEC.drops))
            self.assertEqual(drops["bones"], 1)
            self.assertEqual(drops["raw_chicken"], 1)
            self.assertIn(drops["feathers"], (5, 15))
            feathers.add(drops["feathers"])
        self.assertEqual(feathers, {5, 15})


class TestCKernelParity(unittest.TestCase):
    def setUp(self) -> None:
        self.kernel = load_c_kernel()
        if self.kernel is None:
            self.skipTest("Compiled build/libfreerunescape.frslib not present")

    def test_defaults_fnv1_lua_events_and_cs2_limits(self) -> None:
        k = self.kernel
        assert k is not None
        self.assertTrue(c_kernel_available())

        cfg = k.twin_config_default()
        self.assertEqual(cfg.struct_size, ctypes.sizeof(FrsTwinConfig))
        self.assertEqual(cfg.mock_mode, 1)
        self.assertEqual(cfg.tick_ms, 600)

        limits = k.cs2_vm_limits_default()
        self.assertEqual(limits.int_stack_capacity, 1000)
        self.assertEqual(limits.obj_stack_capacity, 1000)
        self.assertEqual(limits.long_stack_capacity, 1000)
        self.assertEqual(limits.call_depth_max, 50)
        self.assertEqual(limits.array_length_cap, 5000)
        self.assertEqual(limits.triggerop_max_depth, 10)
        self.assertEqual(limits.obj_variant_bytes, 40)
        self.assertEqual(limits.call_frame_bytes, 96)
        self.assertEqual(limits.default_exec_budget, 100000)

        # FNV-1 32-bit hashes for all 5 RuneTek 7 core UBOs
        self.assertEqual(k.fnv1_32("ViewTransforms"), 0x376F8FC1)
        self.assertEqual(k.fnv1_32("ModelConsts"), 0x013430AC)
        self.assertEqual(k.fnv1_32("TerrainConsts"), 0x9A1F3608)
        self.assertEqual(k.fnv1_32("WaterShaderConsts"), 0x88F8D181)
        self.assertEqual(k.fnv1_32("SunlightShadows"), 0x36F51266)

        # 65 Lua event names (-1..63) and global bus bounds (0..62)
        self.assertEqual(k.lua_event_name(-1), "NULL_EVENT")
        self.assertEqual(k.lua_event_name(0), "POINTER_MOVE")
        self.assertEqual(k.lua_event_name(44), "ON_GAME_TICK")
        self.assertEqual(k.lua_event_name(62), "ON_PERF_CAPTURE_END")
        self.assertEqual(k.lua_event_name(63), "COUNT")
        self.assertIsNone(k.lua_event_name(-2))
        self.assertIsNone(k.lua_event_name(64))

        for eid in range(-1, 64):
            self.assertIsNotNone(k.lua_event_name(eid))
            expected_valid = 0 <= eid <= 62
            self.assertEqual(k.lua_event_is_global_valid(eid), expected_valid)

    def test_c_vs_python_collision_los_low_and_bfs_parity(self) -> None:
        k = self.kernel
        assert k is not None

        tmap = TileMap(24, 24)
        with k.colmap(24, 24) as cmap:
            # Mirror identical features: fence, solid walls, pillars, water (WR_GRND), bit 19
            for x in range(6, 18):
                tmap.add_edge_wall(x, 6, "S", blocks_projectile=False)
                tmap.add_edge_wall(x, 17, "N", blocks_projectile=False)
                cmap.add_cardinal_wall(x, 6, "S", blocks_projectile=False)
                cmap.add_cardinal_wall(x, 17, "N", blocks_projectile=False)
            for y in range(6, 18):
                tmap.add_edge_wall(6, y, "W", blocks_projectile=False)
                tmap.add_edge_wall(17, y, "E", blocks_projectile=False)
                cmap.add_cardinal_wall(6, y, "W", blocks_projectile=False)
                cmap.add_cardinal_wall(17, y, "E", blocks_projectile=False)
            # Open west gate at (6, 11)
            tmap.remove_edge_wall(6, 11, "W")
            cmap.remove_cardinal_wall(6, 11, "W")

            # Solid objects, water, bit-19 actor block, and diagonal pillar
            for ox, oy in ((10, 10), (11, 11), (12, 10), (15, 14)):
                tmap.set_solid_object(ox, oy, blocks_projectile=True)
                cmap.set_solid_object(ox, oy, blocks_projectile=True)
            for wx, wy in ((8, 8), (8, 9), (9, 8)):
                tmap.add_flag(wx, wy, CollisionFlag.WR_GRND)
                cmap.add_flag(wx, wy, int(CollisionFlag.WR_GRND))
            tmap.add_flag(13, 12, CollisionFlag.BLOCK_NPC_AND_PLAYERS)
            cmap.add_flag(13, 12, int(CollisionFlag.BLOCK_NPC_AND_PLAYERS))
            # Diagonal pillar on (14, 8) NE -> (15, 9) SW
            tmap.add_pillar(14, 8, rotation=1, blocks_projectile=True)
            cmap.add_flag(14, 8, int(CollisionFlag.W_NE | CollisionFlag.V_NE))
            cmap.add_flag(15, 9, int(CollisionFlag.W_SW | CollisionFlag.V_SW))

            # Exhaustive can_step parity (player & npc) across sample region
            for x in range(4, 20):
                for y in range(4, 20):
                    self.assertEqual(tmap.get_flags(x, y), cmap.get_flags(x, y))
                    for dx, dy in OSRS_BFS_DIRS:
                        self.assertEqual(
                            tmap.can_step_player(x, y, dx, dy),
                            cmap.can_step_player(x, y, dx, dy),
                        )
                        self.assertEqual(
                            tmap.can_step_npc(x, y, dx, dy),
                            cmap.can_step_npc(x, y, dx, dy),
                        )

            # Differential LoS (both Lua & symmetric) and LoW across cardinal, 45-deg, and shallow slopes
            origins = [(4, 11), (7, 7), (9, 12), (13, 12), (14, 12)]
            offsets = [
                (1, 0), (-1, 0), (0, 1), (0, -1), (4, 0), (0, 4),
                (2, 2), (-2, 2), (3, -3), (3, 2), (4, 3), (5, 2), (-3, 4),
            ]
            for ox, oy in origins:
                for dx, dy in offsets:
                    tx, ty = ox + dx, oy + dy
                    self.assertEqual(
                        has_line_of_sight(tmap, (ox, oy), (tx, ty), symmetric_mode=False),
                        cmap.line_of_sight(ox, oy, tx, ty, symmetric_mode=False),
                    )
                    self.assertEqual(
                        has_line_of_sight(tmap, (ox, oy), (tx, ty), symmetric_mode=True),
                        cmap.line_of_sight(ox, oy, tx, ty, symmetric_mode=True),
                    )
                    self.assertEqual(
                        has_line_of_walk(tmap, (ox, oy), (tx, ty)),
                        cmap.line_of_walk(ox, oy, tx, ty),
                    )

            # Exact BFS parity (including partial SW-most tie-break and NPC WR_GRND walkability)
            bfs_cases = [
                ((4, 11), (16, 16), False, True),
                ((10, 12), (12, 10), False, True),
                ((7, 8), (8, 8), False, False),
                ((7, 8), (8, 8), True, False),
                ((14, 8), (15, 9), False, False),
            ]
            for start, goal, is_npc, allow_partial in bfs_cases:
                actor = "npc" if is_npc else "player"
                py_p = osrs_bfs_path(tmap, start, goal, allow_partial=allow_partial, actor=actor)
                c_p = cmap.bfs_path(start, goal, is_npc=is_npc, allow_partial=allow_partial)
                self.assertEqual(py_p, c_p)

    def test_c_vs_python_combat_and_ge_tax_parity(self) -> None:
        k = self.kernel
        assert k is not None

        for price in (0, 1, 49, 50, 99, 100, 1000, 250_000_000, 500_000_000):
            self.assertEqual(k.ge_tax_gp(price), compute_ge_tax_gp(price))

        for lvl, sb, pm in ((1, 3, 1.0), (70, 0, 1.15), (99, 3, 1.23)):
            self.assertEqual(
                k.combat_effective_level(lvl, sb, pm),
                compute_effective_level(lvl, sb, pm),
            )
            eff = compute_effective_level(lvl, sb, pm)
            for bonus in (0, 3, 64, 100):
                self.assertEqual(k.combat_max_hit(eff, bonus, 1.0), compute_max_hit(eff, bonus, 1.0))
                self.assertEqual(k.combat_attack_roll(eff, bonus, 1.0), compute_attack_roll(eff, bonus, 1.0))

        self.assertEqual(k.combat_npc_defence_roll(1, -42), compute_npc_defence_roll(1, -42))
        self.assertAlmostEqual(k.combat_hit_chance(816, 220), compute_hit_chance(816, 220), places=12)

        # XP table parity across all 4 styles
        for style_id, style_enum in (
            (0, CombatStyle.ACCURATE),
            (1, CombatStyle.AGGRESSIVE),
            (2, CombatStyle.DEFENSIVE),
            (3, CombatStyle.CONTROLLED),
        ):
            c_xp = k.combat_xp_for_hit(style_id, 3)
            py_xp = compute_combat_xp(style_enum, 3)
            self.assertAlmostEqual(c_xp[0], py_xp.get("attack", 0.0), places=6)
            self.assertAlmostEqual(c_xp[1], py_xp.get("strength", 0.0), places=6)
            self.assertAlmostEqual(c_xp[2], py_xp.get("defence", 0.0), places=6)
            self.assertAlmostEqual(c_xp[3], py_xp.get("hitpoints", 0.0), places=6)

    def test_c_varstore_varp_and_varbit_slices(self) -> None:
        k = self.kernel
        assert k is not None
        with k.varstore(64, 128) as vs:
            self.assertEqual(vs.define_varbit(10, 5, 0, 3), 0)   # bits 0..3 (4 bits, max 15)
            self.assertEqual(vs.define_varbit(11, 5, 4, 7), 0)   # bits 4..7 (4 bits, max 15)
            self.assertEqual(vs.define_varbit(12, 5, 8, 15), 0)  # bits 8..15

            self.assertEqual(vs.set_varbit(10, 0x1D), 0)  # clamps to 0xD (13)
            self.assertEqual(vs.set_varbit(11, 0xA), 0)
            self.assertEqual(vs.set_varbit(12, 0x55), 0)

            self.assertEqual(vs.get_varbit(10), 0xD)
            self.assertEqual(vs.get_varbit(11), 0xA)
            self.assertEqual(vs.get_varbit(12), 0x55)
            self.assertEqual(vs.get_varp(5), 0x55AD)

            vs.reset()
            self.assertEqual(vs.get_varp(5), 0)
            self.assertEqual(vs.get_varbit(10), 0)

    def test_c_world_xp_before_hitsplat_and_deterministic_reset(self) -> None:
        k = self.kernel
        assert k is not None
        cfg = k.twin_config_default()
        cfg.map_width = 16
        cfg.map_height = 16
        cfg.enable_npc_wander = 0
        cfg.seed = 99

        with k.world(cfg) as world:
            chicken = FrsNpcSpec(
                npc_type_id=1, combat_level=1, max_hp=3, def_level=1, def_bonus=-42,
                respawn_ticks=10, death_ticks=2,
            )
            nid = world.add_npc(chicken, (5, 5))
            ag = FrsAgentState(
                agent_id=0,
                pos=FrsCoord(4, 5, 0),
                attack_lvl=99,
                strength_lvl=99,
                defence_lvl=1,
                hitpoints_lvl=10,
                style=1,  # AGGRESSIVE
                weapon=FrsWeaponSpec(120, 120, 4, 1),
                target_npc_id=-1,
            )
            aid = world.add_agent(ag)
            world.agent_attack_npc(aid, nid)

            # Tick 1: swing -> XP emitted on Tick 1, hitsplat delayed to Tick 2!
            self.assertEqual(world.step_tick(), 0)
            ev1 = world.get_events()
            types1 = [e.type for e in ev1]
            self.assertIn(3, types1)      # FRS_EVT_XP_DROP
            self.assertNotIn(4, types1)   # FRS_EVT_HITSPLAT must NOT be on tick 1
            self.assertEqual(world.get_npc(nid).hp, 3)
            self.assertGreater(world.get_agent(aid).xp_strength, 0.0)

            # Tick 2: hitsplat applies -> NPC hp drops to 0
            self.assertEqual(world.step_tick(), 0)
            ev2 = world.get_events()
            self.assertIn(4, [e.type for e in ev2])
            self.assertEqual(world.get_npc(nid).hp, 0)

            # Advance through death_ticks (2) + respawn_ticks (10)
            death_seen = False
            respawn_seen = False
            for _ in range(20):
                world.step_tick()
                for e in world.get_events():
                    if e.type == 5:
                        death_seen = True
                    elif e.type == 6:
                        respawn_seen = True
            self.assertTrue(death_seen)
            self.assertTrue(respawn_seen)
            self.assertEqual(world.get_agent(aid).kills, 1)
            self.assertEqual(world.get_npc(nid).hp, 3)
            rng_end = world.get_tick_state().rng_state

            # Deterministic replay after reset with same seed
            world.reset(99)
            world.agent_attack_npc(aid, nid)
            world.step_ticks(22)
            self.assertEqual(world.get_tick_state().rng_state, rng_end)

    def test_c_and_python_block_melee_across_fence_and_symmetric_los(self) -> None:
        k = self.kernel
        assert k is not None

        # 1. C11 symmetric LoS symmetry regression with VIS_LOC on (5, 2)
        with k.colmap(12, 12) as cmap:
            cmap.set_solid_object(5, 2, blocks_projectile=True)
            self.assertEqual(
                cmap.line_of_sight(2, 2, 5, 2, symmetric_mode=True),
                cmap.line_of_sight(5, 2, 2, 2, symmetric_mode=True),
            )
            self.assertTrue(cmap.line_of_sight(2, 2, 5, 2, symmetric_mode=True))

        # 2. C11 world: agent at (4,5) cannot melee NPC at (5,5) across a closed fence on East of (4,5)
        cfg = k.twin_config_default()
        cfg.map_width = 16
        cfg.map_height = 16
        cfg.enable_npc_wander = 0
        cfg.seed = 77
        with k.world(cfg) as world:
            cm = world.colmap()
            # Enclose NPC at (5,5) with a closed fence on all 4 sides
            for side in ("N", "S", "E", "W"):
                cm.add_cardinal_wall(5, 5, side, blocks_projectile=False)
            chicken = FrsNpcSpec(
                npc_type_id=1, combat_level=1, max_hp=3, def_level=1, def_bonus=-42,
                respawn_ticks=10, death_ticks=2,
            )
            nid = world.add_npc(chicken, (5, 5))
            ag = FrsAgentState(
                agent_id=0,
                pos=FrsCoord(4, 5, 0),
                attack_lvl=99,
                strength_lvl=99,
                defence_lvl=1,
                hitpoints_lvl=10,
                style=1,
                weapon=FrsWeaponSpec(120, 120, 4, 1),
                target_npc_id=-1,
            )
            aid = world.add_agent(ag)
            world.agent_attack_npc(aid, nid)
            for _ in range(5):
                world.step_tick()
                ev_types = [e.type for e in world.get_events()]
                self.assertNotIn(2, ev_types)  # FRS_EVT_ATTACK_SWING
                self.assertNotIn(3, ev_types)  # FRS_EVT_XP_DROP
                self.assertNotIn(4, ev_types)  # FRS_EVT_HITSPLAT
            self.assertEqual(world.get_npc(nid).hp, 3)

            # Removing the separating fence wall restores melee immediately
            cm.remove_cardinal_wall(5, 5, "W")
            world.step_tick()
            self.assertIn(2, [e.type for e in world.get_events()])  # FRS_EVT_ATTACK_SWING

        # 3. Python env: agent at (4,5) cannot melee NPC at (5,5) across a closed fence
        tmap = TileMap(16, 16)
        tmap.add_fence_rect(5, 5, 5, 5, blocks_projectile=False)
        env = OSRSMultiAgentEnv(
            tile_map=tmap,
            agent_spawns={"agent_0": (4, 5)},
            npc_spawns=[("chicken_0", CHICKEN_SPEC, (5, 5), (5, 5, 5, 5))],
            seed=77,
            enable_npc_wander=False,
        )
        env.agents["agent_0"].attack_lvl = 99
        env.agents["agent_0"].strength_lvl = 99
        for _ in range(5):
            _, _, _, _, info = env.step({"agent_0": {"type": "attack", "npc_id": "chicken_0"}})
            ev_types = [e["type"] for e in info["events"]]
            self.assertNotIn("xp_drop", ev_types)
            self.assertNotIn("hitsplat", ev_types)
        self.assertEqual(env.npcs["chicken_0"].hp, 3)

        # Opening the West fence edge unlocks melee attack
        tmap.remove_edge_wall(5, 5, "W")
        _, _, _, _, info_open = env.step({"agent_0": {"type": "attack", "npc_id": "chicken_0"}})
        self.assertIn("xp_drop", [e["type"] for e in info_open["events"]])


class TestPythonSimEnvAndBenchmarks(unittest.TestCase):
    def test_xp_drop_before_hitsplat_and_respawn(self) -> None:
        tmap = TileMap(10, 10)
        env = OSRSMultiAgentEnv(
            tile_map=tmap,
            agent_spawns={"agent_0": (4, 5)},
            npc_spawns=[("chicken_0", CHICKEN_SPEC, (5, 5), (0, 0, 9, 9))],
            seed=99,
            enable_npc_wander=False,
        )
        agent = env.agents["agent_0"]
        agent.attack_lvl = 99
        agent.strength_lvl = 99
        agent.weapon = WeaponSpec("Test scimitar", attack_bonus=120, strength_bonus=120, attack_speed_ticks=4, hitsplat_delay_ticks=1)

        _, _, _, _, info1 = env.step({"agent_0": {"type": "attack", "npc_id": "chicken_0"}})
        self.assertIn("xp_drop", [e["type"] for e in info1["events"]])
        self.assertNotIn("hitsplat", [e["type"] for e in info1["events"]])
        self.assertEqual(env.npcs["chicken_0"].hp, 3)

        _, _, _, _, info2 = env.step({"agent_0": {"type": "noop"}})
        self.assertIn("hitsplat", [e["type"] for e in info2["events"]])
        self.assertEqual(env.npcs["chicken_0"].hp, 0)

    def test_deterministic_seed_replay_and_jsonl_export(self) -> None:
        def run_episode(seed: int) -> list[dict]:
            env = make_lumbridge_chicken_env(
                num_agents=3, num_chickens=6, seed=seed, gate_open=True, record_trace=True
            )
            for _ in range(30):
                env.step(
                    {
                        "agent_0": {"type": "attack", "npc_id": "chicken_0"},
                        "agent_1": {"type": "attack", "npc_id": "chicken_1"},
                        "agent_2": {"type": "attack", "npc_id": "chicken_2"},
                    }
                )
            with tempfile.TemporaryDirectory() as td:
                out_path = Path(td) / "trace.jsonl"
                self.assertEqual(env.export_trace_jsonl(out_path), 30)
                return [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()]

        self.assertEqual(run_episode(2026), run_episode(2026))

    def test_gym_single_agent_wrapper_and_aliases(self) -> None:
        self.assertIs(OSRSGymEnv, OSRSSingleAgentGymEnv)
        self.assertIs(make_lumbridge_chicken_env, create_lumbridge_chicken_pen)
        base = make_lumbridge_chicken_env(num_agents=1, num_chickens=4, seed=7, gate_open=False)
        gym_env = OSRSGymEnv(base)
        obs, info = gym_env.reset(seed=7)
        self.assertEqual(info["tick"], 0)
        self.assertIn("pos", obs)
        for _ in range(3):
            obs, _, term, trunc, _ = gym_env.step({"type": "move", "target": (5, 11)})
            self.assertFalse(term)
            self.assertFalse(trunc)
        obs, _, _, _, info = gym_env.step({"type": "toggle_gate", "pos": (6, 11)})
        self.assertTrue(any(e["type"] == "gate_toggle" and e["is_open"] for e in info["events"]))

    def test_throughput_benchmarks_python_and_c11(self) -> None:
        py_single = run_benchmark(num_agents=1, num_ticks=200, seed=42)
        py_hundred = run_benchmark(num_agents=100, num_ticks=100, seed=42)
        self.assertGreater(py_single["realtime_speedup_x"], 500.0)
        self.assertGreater(py_hundred["agent_ticks_per_sec"], 5_000.0)

        if c_kernel_available():
            c_single = run_c_kernel_benchmark(num_agents=1, num_ticks=1000, seed=42)
            c_hundred = run_c_kernel_benchmark(num_agents=100, num_ticks=200, seed=42)
            self.assertTrue(c_single["available"])
            self.assertTrue(c_hundred["available"])
            self.assertGreater(c_single["ticks_per_sec"], 10_000.0)
            self.assertGreater(c_hundred["agent_ticks_per_sec"], 100_000.0)

        suite = run_suite(single_ticks=200, multi_ticks=50, multi_agents=50, seed=42)
        self.assertIn("python", suite)
        self.assertIn("c11", suite)


if __name__ == "__main__":
    unittest.main()
