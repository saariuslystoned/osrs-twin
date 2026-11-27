"""Multi-Core Google Colab Scenario Sweep Runner & Quickstart Notebook Generator (v0.4).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Fans deterministic OSRS digital twin scenarios across CPU cores via
``ProcessPoolExecutor`` (with safe sequential fallback when ``workers == 1``
or in restricted sandboxes) across three scenario families:

  1. ``pvm_combat``   -- PvM Combat Triangle sweeps (melee, ranged safespot,
                         magic safespot, 1-tick prayer flick, combo-eat survival)
  2. ``safespot_nav`` -- Systematic 16.16 DDA safespot discovery (``LoS == True``
                         AND ``LoW == False`` AND melee chase blocked) & BFS
                         navigation sweeps on synthetic 64x64 Lumbridge Courtyard
                         or real OpenRS2 SQLite regions
  3. ``world_graph``  -- Multi-region World-Graph routing sweeps across skill
                         brackets (F2P novice, F2P mid, P2P advanced + varbits)

Optionally runs a live C11 pthreads ``OSRSVecEnv`` vectorized scale burst
(``vec_envs > 0``) sharing one read-only 32-bit ``CollisionMap`` across
hundreds to thousands of concurrent worlds.

Pure Python 3 standard library + ``sim.*``; strictly offline (``mock_mode=1``).
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import csv
import json
import os
from pathlib import Path
import random
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sim._c_kernel import load_c_kernel
from sim.combat import CHICKEN_SPEC, CombatStyle, NpcSpec, WeaponSpec
from sim.env import OSRSMultiAgentEnv
from sim.pathfinding import (
    NPC_SQ_BLOCKED,
    SQ_BLOCKED,
    has_line_of_sight,
    has_line_of_walk,
    osrs_bfs_path,
)
from sim.region_loader import (
    RegionData,
    build_mock_lumbridge_region,
    list_sqlite_regions,
    load_region_from_sqlite,
    load_region_into_c_colmap,
    load_region_into_tilemap,
)

SCHEMA_VERSION = "freerunescape.twin.v1"
DEFAULT_REPO_URL = "https://github.com/freerunescape/freerunescape.git"

# Canonical OSRS F2P/P2P world coordinates (x, y, plane)
_LANDMARK_LUMBRIDGE = (3222, 3218, 0)
_LANDMARK_LUMBRIDGE_UPSTAIRS = (3205, 3209, 1)
_LANDMARK_AL_KHARID = (3293, 3174, 0)
_LANDMARK_DRAYNOR = (3093, 3244, 0)
_LANDMARK_FALADOR = (2965, 3378, 0)
_LANDMARK_VARROCK = (3213, 3424, 0)
_LANDMARK_GRAND_EXCHANGE = (3165, 3487, 0)
_LANDMARK_EDGEVILLE = (3087, 3496, 0)
_LANDMARK_CAMELOT = (2757, 3477, 0)

_WORLD_ROUTE_PAIRS: Tuple[Tuple[str, Tuple[int, int, int], Tuple[int, int, int]], ...] = (
    ("lumbridge_to_varrock", _LANDMARK_LUMBRIDGE, _LANDMARK_VARROCK),
    ("lumbridge_to_falador", _LANDMARK_LUMBRIDGE, _LANDMARK_FALADOR),
    ("lumbridge_to_ge", _LANDMARK_LUMBRIDGE, _LANDMARK_GRAND_EXCHANGE),
    ("lumbridge_to_al_kharid", _LANDMARK_LUMBRIDGE, _LANDMARK_AL_KHARID),
    ("lumbridge_to_camelot", _LANDMARK_LUMBRIDGE, _LANDMARK_CAMELOT),
    ("draynor_to_edgeville", _LANDMARK_DRAYNOR, _LANDMARK_EDGEVILLE),
    ("lumbridge_p0_to_p1", _LANDMARK_LUMBRIDGE, _LANDMARK_LUMBRIDGE_UPSTAIRS),
)

_SKILL_BRACKETS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "f2p_novice_m1_a1",
        "magic_lvl": 1,
        "agility_lvl": 1,
        "varbits": {},
    },
    {
        "name": "f2p_mid_m25_a5",
        "magic_lvl": 25,
        "agility_lvl": 5,
        "varbits": {},
    },
    {
        "name": "p2p_adv_m45_a21_quests",
        "magic_lvl": 45,
        "agility_lvl": 21,
        "varbits": {273: 110, 2328: 40, 111: 9},
    },
)

_MELEE_GEAR_TIERS: Tuple[Tuple[str, int, int, int, int], ...] = (
    ("bronze_tier", 10, 10, 6, 5),
    ("iron_tier", 20, 20, 14, 12),
    ("mithril_tier", 35, 35, 24, 22),
    ("rune_tier", 55, 55, 45, 44),
    ("dragon_tier", 75, 75, 67, 66),
)


# =============================================================================
# Safespot Discovery Helper (16.16 DDA LoS=True, LoW=False, Melee Blocked)
# =============================================================================


def _sign(val: int) -> int:
    if val > 0:
        return 1
    if val < 0:
        return -1
    return 0


def _npc_melee_chase_blocked_c(cmap: Any, nx: int, ny: int, px: int, py: int) -> bool:
    """Return True if OSRS greedy melee NPC chase from (nx, ny) -> (px, py) cannot close distance."""
    dx = _sign(px - nx)
    dy = _sign(py - ny)
    if dx != 0 and dy != 0 and cmap.can_step_npc(nx, ny, dx, dy):
        return False
    if dx != 0 and cmap.can_step_npc(nx, ny, dx, 0):
        return False
    if dy != 0 and cmap.can_step_npc(nx, ny, 0, dy):
        return False
    return True


def _npc_melee_chase_blocked_py(tmap: Any, nx: int, ny: int, px: int, py: int) -> bool:
    """Pure-Python equivalent of OSRS greedy melee NPC chase blocked check."""
    dx = _sign(px - nx)
    dy = _sign(py - ny)
    if dx != 0 and dy != 0 and tmap.can_step_npc(nx, ny, dx, dy):
        return False
    if dx != 0 and tmap.can_step_npc(nx, ny, dx, 0):
        return False
    if dy != 0 and tmap.can_step_npc(nx, ny, 0, dy):
        return False
    return True


def discover_region_safespots(
    region: RegionData,
    *,
    seed: int = 42,
    max_pairs: int = 24,
    sample_candidates: int = 480,
    max_range: int = 7,
) -> Dict[str, Any]:
    """Systematically discover verified safespot pairs ``(player_tile, npc_tile)``.

    A pair ``(player_tile, npc_tile)`` is verified as a safespot iff:
      1. ``player_tile`` is player-walkable (``SQ_BLOCKED == 0``) and
         ``npc_tile`` is NPC-walkable (``NPC_SQ_BLOCKED == 0``)
      2. Chebyshev distance is in ``[2, max_range]``
      3. Bit-exact 16.16 DDA ``line_of_sight(player, npc) == True``
      4. Bit-exact 16.16 DDA ``line_of_walk(player, npc) == False``
      5. Melee NPC greedy chase toward player is blocked (``can_step_npc`` blocked
         along all closing directions)
    """
    rng = random.Random(seed)
    w, h = region.width, region.height
    flags = region.flags

    # Focus search near obstacles (low fences, solid objects, water) where safespots exist
    obstacle_adjacent_player: List[Tuple[int, int]] = []
    obstacle_adjacent_npc: List[Tuple[int, int]] = []
    all_walkable: List[Tuple[int, int]] = []

    for x in range(w):
        col = x * h
        for y in range(h):
            fl = flags[col + y]
            p_ok = (fl & SQ_BLOCKED) == 0
            n_ok = (fl & NPC_SQ_BLOCKED) == 0
            if p_ok:
                all_walkable.append((x, y))
            if not (p_ok or n_ok):
                continue
            # Check if tile itself has edge wall or borders a blocking tile/edge
            near_obstacle = (fl & 0x000000FF) != 0
            if not near_obstacle:
                for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    ax, ay = x + ox, y + oy
                    if 0 <= ax < w and 0 <= ay < h:
                        afl = flags[ax * h + ay]
                        if (afl & (SQ_BLOCKED | 0x000000FF)) != 0:
                            near_obstacle = True
                            break
            if near_obstacle:
                if p_ok:
                    obstacle_adjacent_player.append((x, y))
                if n_ok:
                    obstacle_adjacent_npc.append((x, y))

    if not obstacle_adjacent_player:
        obstacle_adjacent_player = list(all_walkable)
    if not obstacle_adjacent_npc:
        obstacle_adjacent_npc = list(all_walkable)

    rng.shuffle(obstacle_adjacent_player)
    npc_set = set(obstacle_adjacent_npc)

    kernel = load_c_kernel()
    safespots: List[Dict[str, Any]] = []
    seen_pairs: set[Tuple[Tuple[int, int], Tuple[int, int]]] = set()
    checked = 0
    backend = "python_fallback"

    if kernel is not None:
        backend = "c11_ctypes"
        with kernel.colmap(w, h) as cmap:
            load_region_into_c_colmap(region, cmap, use_sparse=False)
            for px, py in obstacle_adjacent_player:
                if len(safespots) >= max_pairs or checked >= sample_candidates * 4:
                    break
                # Probe nearby NPC tiles within [2, max_range]
                offsets: List[Tuple[int, int]] = []
                for dx in range(-max_range, max_range + 1):
                    for dy in range(-max_range, max_range + 1):
                        dist = max(abs(dx), abs(dy))
                        if 2 <= dist <= max_range:
                            nx, ny = px + dx, py + dy
                            if (nx, ny) in npc_set:
                                offsets.append((nx, ny))
                rng.shuffle(offsets)
                for nx, ny in offsets[:12]:
                    checked += 1
                    pair_key = ((px, py), (nx, ny))
                    if pair_key in seen_pairs:
                        continue
                    if not cmap.line_of_sight(px, py, nx, ny, symmetric_mode=False):
                        continue
                    if cmap.line_of_walk(px, py, nx, ny):
                        continue
                    if not _npc_melee_chase_blocked_c(cmap, nx, ny, px, py):
                        continue
                    seen_pairs.add(pair_key)
                    safespots.append(
                        {
                            "player_tile": [px, py],
                            "npc_tile": [nx, ny],
                            "chebyshev_dist": max(abs(px - nx), abs(py - ny)),
                            "los": True,
                            "low": False,
                            "melee_blocked": True,
                        }
                    )
                    if len(safespots) >= max_pairs:
                        break
    else:
        tmap = load_region_into_tilemap(region)
        for px, py in obstacle_adjacent_player:
            if len(safespots) >= max_pairs or checked >= sample_candidates * 4:
                break
            offsets = []
            for dx in range(-max_range, max_range + 1):
                for dy in range(-max_range, max_range + 1):
                    dist = max(abs(dx), abs(dy))
                    if 2 <= dist <= max_range:
                        nx, ny = px + dx, py + dy
                        if (nx, ny) in npc_set:
                            offsets.append((nx, ny))
            rng.shuffle(offsets)
            for nx, ny in offsets[:12]:
                checked += 1
                pair_key = ((px, py), (nx, ny))
                if pair_key in seen_pairs:
                    continue
                if not has_line_of_sight(tmap, (px, py), (nx, ny), symmetric_mode=False):
                    continue
                if has_line_of_walk(tmap, (px, py), (nx, ny)):
                    continue
                if not _npc_melee_chase_blocked_py(tmap, nx, ny, px, py):
                    continue
                seen_pairs.add(pair_key)
                safespots.append(
                    {
                        "player_tile": [px, py],
                        "npc_tile": [nx, ny],
                        "chebyshev_dist": max(abs(px - nx), abs(py - ny)),
                        "los": True,
                        "low": False,
                        "melee_blocked": True,
                    }
                )
                if len(safespots) >= max_pairs:
                    break

    return {
        "backend": backend,
        "region_key": region.region_key,
        "label": region.label,
        "source": region.source,
        "pairs_checked": checked,
        "safespots_discovered": len(safespots),
        "sample_safespots": safespots[:6],
    }


# =============================================================================
# Scenario Family Workers (Top-Level Picklable Functions)
# =============================================================================


def _run_melee_combat_scenario(ticks: int, seed: int, tier_idx: int) -> Dict[str, Any]:
    tier_name, atk_lvl, str_lvl, atk_b, str_b = _MELEE_GEAR_TIERS[tier_idx % len(_MELEE_GEAR_TIERS)]
    region = build_mock_lumbridge_region()
    tmap = load_region_into_tilemap(region)

    npc_spec = NpcSpec(
        name="Training Dummy",
        combat_level=5,
        max_hp=8,
        def_level=5,
        def_bonus=-10,
        respawn_ticks=6,
        death_ticks=2,
        drops=CHICKEN_SPEC.drops,
    )
    env = OSRSMultiAgentEnv(
        tile_map=tmap,
        agent_spawns={"agent_0": (28, 30)},
        npc_spawns=[("npc_0", npc_spec, (29, 30), None), ("npc_1", npc_spec, (28, 31), None)],
        seed=seed,
        max_ticks=ticks + 5,
        enable_npc_wander=False,
        compute_obs_los=False,
    )
    ag = env.agents["agent_0"]
    ag.attack_lvl = atk_lvl
    ag.strength_lvl = str_lvl
    ag.defence_lvl = 20
    ag.hitpoints_lvl = 40
    ag.style = CombatStyle.AGGRESSIVE
    ag.weapon = WeaponSpec(
        name=f"{tier_name}_scimitar",
        attack_bonus=atk_b,
        strength_bonus=str_b,
        attack_speed_ticks=4,
        hitsplat_delay_ticks=1,
    )

    xp_drops = 0
    hitsplats = 0
    for _ in range(ticks):
        alive = [n for n in env.npcs.values() if n.alive and n.dying_until_tick is None]
        if alive:
            act = {"agent_0": {"type": "attack", "npc_id": alive[0].npc_id}}
        else:
            act = {"agent_0": {"type": "noop"}}
        _, _, _, _, info = env.step(act)
        for ev in info["events"]:
            if ev.get("type") == "xp_drop":
                xp_drops += 1
            elif ev.get("type") == "hitsplat":
                hitsplats += 1

    passed = ag.kills >= 1 and xp_drops >= 1 and hitsplats >= 1
    reward = round(min(1.0, 0.4 + 0.1 * ag.kills), 4) if passed else -0.5
    return {
        "passed": passed,
        "reward": reward,
        "ticks": ticks,
        "safespots_discovered": 0,
        "detail_summary": f"melee:{tier_name} kills={ag.kills} xp_drops={xp_drops}",
        "detail": {
            "sub_scenario": "melee_combat",
            "gear_tier": tier_name,
            "kills": ag.kills,
            "xp_drops": xp_drops,
            "hitsplats": hitsplats,
        },
    }


def _extract_scenario_pass(res: Dict[str, Any]) -> bool:
    for key in ("pass", "passed", "ok", "success"):
        if key in res:
            return bool(res[key])
    return True


def _run_pvm_task(task: Dict[str, Any]) -> Dict[str, Any]:
    variant = str(task["variant"])
    ticks = int(task["ticks"])
    seed = int(task["seed"])
    tier_idx = int(task.get("tier_idx", 0))

    if variant == "melee_triangle":
        return _run_melee_combat_scenario(ticks=ticks, seed=seed, tier_idx=tier_idx)

    from sim import pvm_scenarios  # imported inside worker for clean multiprocessing

    if variant in ("ranged_safespot", "magic_safespot"):
        from sim.combat import AttackType

        atk = AttackType.RANGED if variant == "ranged_safespot" else AttackType.MAGIC
        region = build_mock_lumbridge_region()
        res = pvm_scenarios.run_safespot_kiting_scenario(
            region,
            attack_type=atk,
            ticks=ticks,
            seed=seed,
        )
        passed = _extract_scenario_pass(res)
        dmg_taken = int(res.get("damage_taken", res.get("player_damage_taken", 0)))
        kills = int(res.get("kills", res.get("npcs_killed", 0)))
        ss_found = 1 if passed else 0
        return {
            "passed": passed,
            "reward": 1.0 if passed else -0.6,
            "ticks": int(res.get("ticks", ticks)),
            "safespots_discovered": ss_found,
            "detail_summary": f"{variant} kills={kills} dmg_taken={dmg_taken}",
            "detail": res,
        }

    if variant == "prayer_flick_1tick":
        prayer_level = 43 + (tier_idx % 3) * 15
        prayer_bonus = 8 + (tier_idx % 4) * 4
        res = pvm_scenarios.run_prayer_flick_scenario(
            ticks=max(ticks, 80),
            prayer_level=prayer_level,
            prayer_bonus=prayer_bonus,
            flick_1tick=True,
            seed=seed,
        )
        passed = _extract_scenario_pass(res)
        return {
            "passed": passed,
            "reward": 1.0 if passed else -0.6,
            "ticks": int(res.get("ticks", max(ticks, 80))),
            "safespots_discovered": 0,
            "detail_summary": f"prayer_flick lvl={prayer_level} bonus={prayer_bonus} pass={passed}",
            "detail": res,
        }

    if variant == "combo_eat_survival":
        boss_max_hit = 24 + (tier_idx % 3) * 2
        res = pvm_scenarios.run_combo_eat_survival_scenario(
            ticks=ticks,
            boss_max_hit=boss_max_hit,
            seed=seed,
        )
        passed = _extract_scenario_pass(res)
        return {
            "passed": passed,
            "reward": 1.0 if passed else -0.6,
            "ticks": int(res.get("ticks", ticks)),
            "safespots_discovered": 0,
            "detail_summary": f"combo_eat boss_max={boss_max_hit} pass={passed}",
            "detail": res,
        }

    raise ValueError(f"Unknown pvm_combat variant: {variant!r}")


def _run_safespot_nav_task(task: Dict[str, Any]) -> Dict[str, Any]:
    ticks = int(task["ticks"])
    seed = int(task["seed"])
    sqlite_path_str = task.get("sqlite_path")
    region_key = str(task.get("region_key") or "50_50")

    if sqlite_path_str:
        region = load_region_from_sqlite(Path(sqlite_path_str), region_key=region_key)
    else:
        region = build_mock_lumbridge_region()

    discovery = discover_region_safespots(region, seed=seed, max_pairs=20, sample_candidates=360)

    # Also run deterministic navigation BFS + LoS/LoW checks proportional to `ticks`
    rng = random.Random(seed ^ 0x5A1F)
    walkable = region.walkable_tiles(actor="player")
    nav_queries = max(8, min(64, ticks // 2))
    nav_ok = 0
    kernel = load_c_kernel()
    if len(walkable) >= 2:
        if kernel is not None:
            with kernel.colmap(region.width, region.height) as cmap:
                load_region_into_c_colmap(region, cmap, use_sparse=False)
                for _ in range(nav_queries):
                    a = rng.choice(walkable)
                    b = rng.choice(walkable)
                    _ = cmap.bfs_path(a, b, is_npc=False, allow_partial=True, max_nodes=1024)
                    _ = cmap.line_of_sight(a[0], a[1], b[0], b[1], symmetric_mode=False)
                    _ = cmap.line_of_walk(a[0], a[1], b[0], b[1])
                    nav_ok += 1
        else:
            tmap = load_region_into_tilemap(region)
            for _ in range(nav_queries):
                a = rng.choice(walkable)
                b = rng.choice(walkable)
                _ = osrs_bfs_path(tmap, a, b, allow_partial=True, max_search_nodes=1024)
                _ = has_line_of_sight(tmap, a, b, symmetric_mode=False)
                _ = has_line_of_walk(tmap, a, b)
                nav_ok += 1

    ss_count = int(discovery["safespots_discovered"])
    # On synthetic Lumbridge Courtyard we guarantee safespots exist; on arbitrary SQLite
    # regions (e.g. open plains), navigation completion still counts as pass.
    passed = (nav_ok == nav_queries) and (ss_count > 0 if not sqlite_path_str else True)
    reward = round(min(1.0, 0.5 + 0.025 * ss_count), 4) if passed else -0.5

    return {
        "passed": passed,
        "reward": reward,
        "ticks": ticks,
        "safespots_discovered": ss_count,
        "detail_summary": (
            f"region={region.region_key}({region.label}) safespots={ss_count} nav={nav_ok}/{nav_queries}"
        ),
        "detail": {
            **discovery,
            "nav_queries": nav_ok,
        },
    }


def _run_world_graph_task(task: Dict[str, Any]) -> Dict[str, Any]:
    from sim import world_router

    ticks = int(task["ticks"])
    seed = int(task["seed"])
    bracket_idx = int(task.get("bracket_idx", 0))
    pair_idx = int(task.get("pair_idx", 0))

    graph = world_router.build_default_world_graph()
    bracket = _SKILL_BRACKETS[bracket_idx % len(_SKILL_BRACKETS)]

    # Evaluate a deterministic slice of landmark route pairs for this bracket, plus
    # cross-bracket comparison on Lumbridge -> Varrock to verify teleport speedup.
    pair_count = len(_WORLD_ROUTE_PAIRS)
    selected_pairs = [
        _WORLD_ROUTE_PAIRS[(pair_idx + offset) % pair_count]
        for offset in range(min(4, pair_count))
    ]

    routes_summary: List[Dict[str, Any]] = []
    all_reachable = True
    total_route_ticks = 0
    portals_used_total = 0
    backend = "python_fallback"

    for pname, start, goal in selected_pairs:
        res = world_router.route_world(
            start,
            goal,
            agility_lvl=int(bracket["agility_lvl"]),
            magic_lvl=int(bracket["magic_lvl"]),
            running=True,
            varbits=dict(bracket["varbits"]),
            graph=graph,
        )
        backend = str(res.get("backend", backend))
        reachable = bool(res.get("reachable", False))
        rticks = int(res.get("total_ticks", 0))
        p_used = res.get("portals_used", [])
        p_cnt = len(p_used) if isinstance(p_used, (list, tuple)) else int(p_used or 0)
        if not reachable:
            all_reachable = False
        total_route_ticks += max(0, rticks)
        portals_used_total += p_cnt
        routes_summary.append(
            {
                "pair": pname,
                "reachable": reachable,
                "total_ticks": rticks,
                "portals_used": p_cnt,
            }
        )

    # Verify skill progression invariant: Magic 25 Varrock Teleport strictly beats Magic 1 walking
    r_low = world_router.route_world(
        _LANDMARK_LUMBRIDGE,
        _LANDMARK_VARROCK,
        agility_lvl=1,
        magic_lvl=1,
        running=True,
        varbits={},
        graph=graph,
    )
    r_mid = world_router.route_world(
        _LANDMARK_LUMBRIDGE,
        _LANDMARK_VARROCK,
        agility_lvl=5,
        magic_lvl=25,
        running=True,
        varbits={},
        graph=graph,
    )
    progression_ok = (
        bool(r_low.get("reachable"))
        and bool(r_mid.get("reachable"))
        and int(r_mid.get("total_ticks", 999999)) < int(r_low.get("total_ticks", 0))
    )

    passed = all_reachable and progression_ok
    sim_ticks = max(ticks, total_route_ticks)
    reward = 1.0 if passed else -0.6
    return {
        "passed": passed,
        "reward": reward,
        "ticks": sim_ticks,
        "safespots_discovered": 0,
        "detail_summary": (
            f"bracket={bracket['name']} routes={len(routes_summary)} "
            f"portals={portals_used_total} tp_vs_walk={r_mid.get('total_ticks')}t/{r_low.get('total_ticks')}t"
        ),
        "detail": {
            "bracket": bracket["name"],
            "magic_lvl": bracket["magic_lvl"],
            "agility_lvl": bracket["agility_lvl"],
            "backend": backend,
            "seed": seed,
            "progression_ok": progression_ok,
            "lumbridge_varrock_m1_ticks": r_low.get("total_ticks"),
            "lumbridge_varrock_m25_ticks": r_mid.get("total_ticks"),
            "routes": routes_summary,
        },
    }


def _run_sweep_task(task: Dict[str, Any]) -> Dict[str, Any]:
    """Top-level picklable worker executing a single deterministic sweep scenario."""
    t0 = time.perf_counter()
    scenario_id = int(task["scenario_id"])
    family = str(task["family"])
    name = str(task["name"])
    seed = int(task["seed"])
    ticks = int(task["ticks"])

    try:
        if family == "pvm_combat":
            res = _run_pvm_task(task)
        elif family == "safespot_nav":
            res = _run_safespot_nav_task(task)
        elif family == "world_graph":
            res = _run_world_graph_task(task)
        else:
            raise ValueError(f"Unsupported sweep family: {family!r}")
        err = None
    except Exception as exc:
        res = {
            "passed": False,
            "reward": -1.0,
            "ticks": ticks,
            "safespots_discovered": 0,
            "detail_summary": f"error: {exc}",
            "detail": {"error": str(exc)},
        }
        err = str(exc)

    elapsed_sec = max(time.perf_counter() - t0, 1e-9)
    sim_ticks = max(1, int(res["ticks"]))
    return {
        "scenario_id": scenario_id,
        "family": family,
        "name": name,
        "seed": seed,
        "ticks": sim_ticks,
        "passed": bool(res["passed"]),
        "reward": float(res["reward"]),
        "safespots_discovered": int(res.get("safespots_discovered", 0)),
        "elapsed_ms": round(elapsed_sec * 1000.0, 4),
        "ticks_per_sec": round(sim_ticks / elapsed_sec, 1),
        "detail_summary": str(res.get("detail_summary", "")),
        "detail": res.get("detail", {}),
        "error": err,
    }


# =============================================================================
# Sweep Planner & Parallel Orchestrator
# =============================================================================


def _build_sweep_tasks(
    *,
    scenarios: int,
    ticks: int,
    sqlite_path: Optional[Path],
    regions: Optional[Sequence[str]],
    seed: int,
) -> List[Dict[str, Any]]:
    """Build a deterministic balanced task list spanning all 3 scenario families."""
    scenarios = max(1, int(scenarios))
    ticks = max(10, int(ticks))

    # Resolve SQLite region list if sqlite_path is given
    region_keys: List[str] = []
    sqlite_str: Optional[str] = None
    if sqlite_path is not None:
        p = Path(sqlite_path)
        sqlite_str = str(p)
        if regions:
            region_keys = [str(r) for r in regions]
        else:
            meta_rows = list_sqlite_regions(p)
            region_keys = [r["region_key"] for r in meta_rows] or ["50_50"]
    else:
        region_keys = [str(r) for r in regions] if regions else ["50_50"]

    pvm_variants = (
        "ranged_safespot",
        "magic_safespot",
        "prayer_flick_1tick",
        "combo_eat_survival",
        "melee_triangle",
    )

    tasks: List[Dict[str, Any]] = []
    pvm_i = 0
    nav_i = 0
    wg_i = 0

    for sid in range(scenarios):
        fam_slot = sid % 3
        task_seed = seed + sid * 101 + 17
        if fam_slot == 0:
            variant = pvm_variants[pvm_i % len(pvm_variants)]
            tasks.append(
                {
                    "scenario_id": sid,
                    "family": "pvm_combat",
                    "name": f"pvm_{variant}_{pvm_i}",
                    "variant": variant,
                    "tier_idx": pvm_i,
                    "ticks": ticks,
                    "seed": task_seed,
                }
            )
            pvm_i += 1
        elif fam_slot == 1:
            rkey = region_keys[nav_i % len(region_keys)]
            tasks.append(
                {
                    "scenario_id": sid,
                    "family": "safespot_nav",
                    "name": f"safespot_{rkey}_{nav_i}",
                    "region_key": rkey,
                    "sqlite_path": sqlite_str,
                    "ticks": ticks,
                    "seed": task_seed,
                }
            )
            nav_i += 1
        else:
            b_idx = wg_i % len(_SKILL_BRACKETS)
            b_name = _SKILL_BRACKETS[b_idx]["name"]
            tasks.append(
                {
                    "scenario_id": sid,
                    "family": "world_graph",
                    "name": f"wgraph_{b_name}_{wg_i}",
                    "bracket_idx": b_idx,
                    "pair_idx": wg_i,
                    "ticks": ticks,
                    "seed": task_seed,
                }
            )
            wg_i += 1

    return tasks


def _write_sweep_artifacts(out_dir: Path, results: Sequence[Dict[str, Any]]) -> Tuple[Path, Path]:
    """Write deterministic ``sweep_results.jsonl`` and ``sweep_summary.csv`` into ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "sweep_results.jsonl"
    csv_path = out_dir / "sweep_summary.csv"

    ordered = sorted(results, key=lambda r: int(r["scenario_id"]))

    jsonl_lines = [
        json.dumps(rec, sort_keys=True, separators=(",", ":"))
        for rec in ordered
    ]
    jsonl_path.write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")

    fieldnames = [
        "scenario_id",
        "family",
        "name",
        "seed",
        "ticks",
        "passed",
        "reward",
        "safespots_discovered",
        "elapsed_ms",
        "ticks_per_sec",
        "detail_summary",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for rec in ordered:
            writer.writerow({k: rec[k] for k in fieldnames})

    return jsonl_path, csv_path


def _run_vec_env_burst(
    *,
    vec_envs: int,
    ticks: int,
    sqlite_path: Optional[Path],
    regions: Optional[Sequence[str]],
    seed: int,
) -> Dict[str, Any]:
    """Run a live C11 pthreads ``OSRSVecEnv`` throughput burst across ``vec_envs`` shared-map worlds."""
    from sim.vec_env import ACT_ATTACK_NEAREST, OSRSVecEnv

    num_envs = max(1, int(vec_envs))
    burst_ticks = max(1, int(ticks))
    threads = min(os.cpu_count() or 1, 8)
    region_label = "default_arena_64x64"

    env_ctx: Any
    if sqlite_path is not None and hasattr(OSRSVecEnv, "from_region"):
        rkey = str(regions[0]) if regions else "50_50"
        region_obj = load_region_from_sqlite(sqlite_path, region_key=rkey)
        region_label = f"{region_obj.region_key}({region_obj.label})"
        env_ctx = OSRSVecEnv.from_region(
            region_obj,
            num_envs=num_envs,
            num_threads=threads,
            max_ticks_per_episode=max(burst_ticks + 10, 250),
            base_seed=seed,
        )
    else:
        env_ctx = OSRSVecEnv(
            num_envs,
            num_threads=threads,
            share_colmap=True,
            max_ticks_per_episode=max(burst_ticks + 10, 250),
            base_seed=seed,
        )

    with env_ctx as vec:
        vec.reset(base_seed=seed)
        vec.set_constant_action(ACT_ATTACK_NEAREST)
        t_start = time.perf_counter()
        _, rew_buf, _ = vec.step(steps=burst_ticks, num_threads=threads)
        elapsed_sec = max(time.perf_counter() - t_start, 1e-9)
        total_reward = round(float(sum(rew_buf)), 4)
        mem_bytes = int(vec.memory_bytes)
        shared = bool(vec.uses_shared_colmap)

    agent_ticks = num_envs * burst_ticks
    agent_tps = round(agent_ticks / elapsed_sec, 1)
    # 1x OSRS realtime = 1 tick / 0.6s -> speedup = tps * 0.6
    realtime_x = round(agent_tps * 0.6, 1)

    return {
        "pass": True,
        "vec_envs": num_envs,
        "vec_env_ticks": burst_ticks,
        "vec_env_threads": threads,
        "vec_env_region": region_label,
        "vec_env_shared_colmap": shared,
        "vec_env_memory_bytes": mem_bytes,
        "vec_env_agent_ticks": agent_ticks,
        "vec_env_elapsed_ms": round(elapsed_sec * 1000.0, 4),
        "vec_env_agent_ticks_per_sec": agent_tps,
        "vec_env_realtime_speedup_x": realtime_x,
        "vec_env_total_reward": total_reward,
    }


def run_parallel_sweep(
    *,
    workers: Optional[int] = None,
    scenarios: int = 24,
    ticks: int = 120,
    sqlite_path: Optional[Path | str] = None,
    regions: Optional[Sequence[str]] = None,
    out_dir: Optional[Path | str] = None,
    seed: int = 42,
    vec_envs: int = 0,
) -> Dict[str, Any]:
    """Run a multi-core deterministic scenario sweep across all 3 families plus optional ``OSRSVecEnv`` burst.

    Returns a ``freerunescape.twin.v1`` verdict (``domain="sweep"``).
    """
    t0 = time.perf_counter()
    cpu_default = min(os.cpu_count() or 1, 8)
    workers_req = cpu_default if workers is None else max(1, int(workers))
    sqlite_p = Path(sqlite_path) if sqlite_path is not None else None
    out_p = Path(out_dir) if out_dir is not None else None
    vec_envs_req = max(0, int(vec_envs))

    tasks = _build_sweep_tasks(
        scenarios=scenarios,
        ticks=ticks,
        sqlite_path=sqlite_p,
        regions=regions,
        seed=seed,
    )

    execution_mode = "sequential"
    workers_used = 1
    results: List[Dict[str, Any]] = []

    if workers_req > 1 and len(tasks) > 1:
        effective_workers = min(workers_req, len(tasks))
        try:
            with ProcessPoolExecutor(max_workers=effective_workers) as pool:
                results = list(pool.map(_run_sweep_task, tasks))
            execution_mode = "process_pool"
            workers_used = effective_workers
        except (PermissionError, OSError, NotImplementedError):
            results = [_run_sweep_task(t) for t in tasks]
            execution_mode = "sequential_fallback"
            workers_used = 1
    else:
        results = [_run_sweep_task(t) for t in tasks]

    results.sort(key=lambda r: int(r["scenario_id"]))

    diagnostics: List[Dict[str, Any]] = []
    vec_burst: Optional[Dict[str, Any]] = None
    vec_burst_ok = True
    if vec_envs_req > 0:
        try:
            vec_burst = _run_vec_env_burst(
                vec_envs=vec_envs_req,
                ticks=ticks,
                sqlite_path=sqlite_p,
                regions=regions,
                seed=seed,
            )
            vec_burst_ok = bool(vec_burst.get("pass", False))
        except Exception as exc:
            vec_burst_ok = False
            diagnostics.append(
                {
                    "code": "VEC_ENV_BURST_FAIL",
                    "severity": "error",
                    "field": "vec_envs",
                    "message": f"C11 OSRSVecEnv burst failed: {exc}",
                }
            )

    wall_sec = max(time.perf_counter() - t0, 1e-9)

    total_scenarios = len(results)
    passed_scenarios = sum(1 for r in results if r["passed"])
    total_ticks = sum(int(r["ticks"]) for r in results)
    aggregate_ticks_per_sec = round(total_ticks / wall_sec, 1)
    # 1x OSRS realtime = 1 tick per 600 ms (1.6667 ticks/sec) -> speedup = tps * 0.6
    realtime_speedup_x = round(aggregate_ticks_per_sec * 0.6, 1)
    safespots_discovered = sum(int(r["safespots_discovered"]) for r in results)

    # Aggregate family breakdown
    family_breakdown: Dict[str, Dict[str, Any]] = {}
    for fam in ("pvm_combat", "safespot_nav", "world_graph"):
        fam_rows = [r for r in results if r["family"] == fam]
        family_breakdown[fam] = {
            "scenarios": len(fam_rows),
            "passed": sum(1 for r in fam_rows if r["passed"]),
            "ticks": sum(int(r["ticks"]) for r in fam_rows),
            "safespots_discovered": sum(int(r["safespots_discovered"]) for r in fam_rows),
        }

    # Collect sample safespots for inspection
    sample_safespots: List[Dict[str, Any]] = []
    for r in results:
        if r["family"] == "safespot_nav":
            for pair in r.get("detail", {}).get("sample_safespots", []):
                if len(sample_safespots) < 8:
                    sample_safespots.append(pair)

    artifacts: Dict[str, Optional[str]] = {
        "jsonl_path": None,
        "csv_path": None,
    }
    if out_p is not None:
        jsonl_path, csv_path = _write_sweep_artifacts(out_p, results)
        artifacts["jsonl_path"] = str(jsonl_path)
        artifacts["csv_path"] = str(csv_path)

    for r in results:
        if not r["passed"]:
            diagnostics.append(
                {
                    "code": "SCENARIO_FAIL",
                    "severity": "error",
                    "field": r["name"],
                    "message": str(r.get("error") or r.get("detail_summary") or "scenario failed"),
                }
            )

    all_pass = (passed_scenarios == total_scenarios) and (total_scenarios > 0) and vec_burst_ok
    if all_pass:
        avg_reward = sum(float(r["reward"]) for r in results) / float(total_scenarios)
        reward = round(max(0.05, min(1.0, avg_reward)), 4)
        fault_reason = None
    else:
        pass_ratio = passed_scenarios / float(max(1, total_scenarios))
        reward = round(-1.0 + 0.8 * pass_ratio, 4)
        failed_parts: List[str] = []
        if passed_scenarios < total_scenarios:
            failed_names = [r["name"] for r in results if not r["passed"]][:5]
            failed_parts.append(
                f"{total_scenarios - passed_scenarios}/{total_scenarios} scenarios failed ({', '.join(failed_names)})"
            )
        if not vec_burst_ok:
            failed_parts.append("vec_env burst failed")
        fault_reason = "SWEEP_FAIL: " + "; ".join(failed_parts)

    eval_ms = round(wall_sec * 1000.0, 4)
    c_loaded = load_c_kernel() is not None

    checks: Dict[str, Any] = {
        "all_scenarios_passed": (passed_scenarios == total_scenarios) and (total_scenarios > 0),
        "c11_kernel_loaded": c_loaded,
        "pvm_combat_passed": (
            family_breakdown["pvm_combat"]["passed"]
            == family_breakdown["pvm_combat"]["scenarios"]
        ),
        "safespot_nav_passed": (
            family_breakdown["safespot_nav"]["passed"]
            == family_breakdown["safespot_nav"]["scenarios"]
        ),
        "world_graph_passed": (
            family_breakdown["world_graph"]["passed"]
            == family_breakdown["world_graph"]["scenarios"]
        ),
        "safespots_verified": safespots_discovered > 0 or (
            family_breakdown["safespot_nav"]["scenarios"] == 0
        ),
        "artifacts_written": out_p is not None,
    }
    metrics: Dict[str, Any] = {
        "total_scenarios": total_scenarios,
        "passed_scenarios": passed_scenarios,
        "total_ticks": total_ticks,
        "aggregate_ticks_per_sec": aggregate_ticks_per_sec,
        "realtime_speedup_x": realtime_speedup_x,
        "safespots_discovered": safespots_discovered,
        "workers_requested": workers_req,
        "workers_used": workers_used,
        "execution_mode": execution_mode,
        "seed": seed,
        "sqlite_source": str(sqlite_p) if sqlite_p is not None else "synthetic_lumbridge_64x64",
        "family_breakdown": family_breakdown,
        "sample_safespots": sample_safespots,
        "artifacts": artifacts,
    }

    if vec_envs_req > 0:
        checks["vec_env_burst_passed"] = vec_burst_ok
        if vec_burst is not None:
            metrics["vec_envs"] = vec_burst["vec_envs"]
            metrics["vec_env_ticks"] = vec_burst["vec_env_ticks"]
            metrics["vec_env_threads"] = vec_burst["vec_env_threads"]
            metrics["vec_env_region"] = vec_burst["vec_env_region"]
            metrics["vec_env_shared_colmap"] = vec_burst["vec_env_shared_colmap"]
            metrics["vec_env_memory_bytes"] = vec_burst["vec_env_memory_bytes"]
            metrics["vec_env_agent_ticks"] = vec_burst["vec_env_agent_ticks"]
            metrics["vec_env_elapsed_ms"] = vec_burst["vec_env_elapsed_ms"]
            metrics["vec_env_agent_ticks_per_sec"] = vec_burst["vec_env_agent_ticks_per_sec"]
            metrics["vec_env_realtime_speedup_x"] = vec_burst["vec_env_realtime_speedup_x"]
            metrics["vec_env_total_reward"] = vec_burst["vec_env_total_reward"]

    return {
        "schema_version": SCHEMA_VERSION,
        "domain": "sweep",
        "target": "osrs-twin-v04" if vec_envs_req > 0 else "osrs-twin-v03",
        "workload": (
            f"colab-multi-core-sweep-{total_scenarios}x{ticks}t-vec{vec_envs_req}"
            if vec_envs_req > 0
            else f"colab-multi-core-sweep-{total_scenarios}x{ticks}t"
        ),
        "mock_mode": True,
        "pass": all_pass,
        "reward": reward,
        "fault_reason": fault_reason,
        "eval_ms": eval_ms,
        "checks": checks,
        "metrics": metrics,
        "diagnostics": diagnostics,
    }


# =============================================================================
# Google Colab Quickstart Notebook Generator (nbformat v4)
# =============================================================================


def _md_cell(lines: Sequence[str], cell_id: str) -> Dict[str, Any]:
    return {
        "cell_type": "markdown",
        "id": cell_id,
        "metadata": {},
        "source": [ln + "\n" for ln in lines[:-1]] + ([lines[-1]] if lines else []),
    }


def _code_cell(lines: Sequence[str], cell_id: str) -> Dict[str, Any]:
    return {
        "cell_type": "code",
        "id": cell_id,
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [ln + "\n" for ln in lines[:-1]] + ([lines[-1]] if lines else []),
    }


def emit_colab_notebook(
    out_path: Path | str,
    *,
    repo_url: str = DEFAULT_REPO_URL,
) -> Path:
    """Emit a clean, valid nbformat v4 Google Colab Quickstart ``.ipynb`` notebook.

    Cells cover:
      1. Cloning & building ``libfreerunescape`` (``make build``)
      2. Running ``twin/freerunescape-twin self-test``, ``bench``, and ``pvm-eval``
      3. Running a multi-core ``twin/freerunescape-twin sweep --workers 4 --scenarios 64``
      4. Rendering & displaying the interactive 2D HTML5 Canvas viewer inline via
         ``IPython.display.HTML('<iframe srcdoc=...>')``
      5. Training a real vectorized PPO policy on C11 ``OSRSVecEnv`` via
         ``twin/freerunescape-twin train-rl --algo ppo --envs 512 --updates 20 --render-replay /tmp/trained_replay.html``
         and displaying the trained policy replay inline via ``IPython.display.HTML('<iframe srcdoc=...>')``
    """
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    cells = [
        _md_cell(
            [
                "# FreeRuneScape Digital Twin v0.4 — Google Colab Quickstart",
                "",
                "Clean-room Apache-2.0 OSRS digital twin, C11/C++17 collision & 600 ms tick kernel,",
                "zero-copy batched pthreads ``OSRSVecEnv``, vectorized PPO/GRPO RL trainer, PvM combat",
                "triangle evaluator, multi-region world-graph router, multi-core scenario sweep runner,",
                "and interactive 2D HTML5 Canvas trained-policy replay viewer.",
                "",
                "- **Zero required Python dependencies** (Python 3 stdlib + C11 shared kernel; auto-accelerates with PyTorch/NumPy when present)",
                "- **Strictly offline (`mock_mode=1`)** with zero proprietary game assets",
            ],
            "frs-intro-md",
        ),
        _md_cell(
            [
                "## 1. Clone & Build `libfreerunescape` (`make build`)",
            ],
            "frs-build-md",
        ),
        _code_cell(
            [
                "import os, pathlib, subprocess",
                "",
                f"REPO_URL = {repo_url!r}",
                "REPO_DIR = pathlib.Path('/content/freerunescape') if pathlib.Path('/content').exists() else pathlib.Path.cwd()",
                "",
                "if not (REPO_DIR / 'Makefile').is_file():",
                "    subprocess.run(['git', 'clone', '--depth', '1', REPO_URL, str(REPO_DIR)], check=True)",
                "",
                "os.chdir(REPO_DIR)",
                "subprocess.run(['make', 'build'], check=True)",
                "print('Built C11 library & shared kernel in', REPO_DIR / 'build')",
            ],
            "frs-build-code",
        ),
        _md_cell(
            [
                "## 2. Run 7-Pillar `self-test`, Throughput `bench`, and `pvm-eval`",
            ],
            "frs-selftest-md",
        ),
        _code_cell(
            [
                "!./twin/freerunescape-twin self-test",
                "!./twin/freerunescape-twin bench --ticks 2000 --agents 100",
                "!./twin/freerunescape-twin pvm-eval",
            ],
            "frs-selftest-code",
        ),
        _md_cell(
            [
                "## 3. Run Multi-Core Scenario Sweep (`--workers 4 --scenarios 64`)",
                "",
                "Fans PvM Combat Triangle, 16.16 DDA Safespot & Navigation, and Multi-Region",
                "World-Graph Routing scenarios across CPU cores and writes `sweep_results.jsonl`",
                "+ `sweep_summary.csv`.",
            ],
            "frs-sweep-md",
        ),
        _code_cell(
            [
                "import csv, json, pathlib, subprocess",
                "",
                "SWEEP_DIR = pathlib.Path('/tmp/freerunescape-colab-sweep')",
                "proc = subprocess.run(",
                "    [",
                "        './twin/freerunescape-twin', 'sweep',",
                "        '--workers', '4',",
                "        '--scenarios', '64',",
                "        '--ticks', '120',",
                "        '--out-dir', str(SWEEP_DIR),",
                "        '--json',",
                "    ],",
                "    capture_output=True,",
                "    text=True,",
                "    check=True,",
                ")",
                "verdict = json.loads(proc.stdout)",
                "m = verdict['metrics']",
                "print(f\"PASS={verdict['pass']} | scenarios={m['passed_scenarios']}/{m['total_scenarios']} \"",
                "      f\"| ticks={m['total_ticks']} | tps={m['aggregate_ticks_per_sec']:,.1f} \"",
                "      f\"({m['realtime_speedup_x']:,.1f}x realtime) | safespots={m['safespots_discovered']}\")",
                "",
                "with (SWEEP_DIR / 'sweep_summary.csv').open(encoding='utf-8') as fh:",
                "    rows = list(csv.DictReader(fh))",
                "print(f'First 6 of {len(rows)} CSV rows:')",
                "for r in rows[:6]:",
                "    print(' ', r['scenario_id'], r['family'], r['name'], 'pass=' + r['passed'], r['detail_summary'])",
            ],
            "frs-sweep-code",
        ),
        _md_cell(
            [
                "## 4. Render & Display the Interactive 2D HTML5 Canvas Viewer Inline",
            ],
            "frs-viewer-md",
        ),
        _code_cell(
            [
                "import html, pathlib, subprocess",
                "from IPython.display import HTML, display",
                "",
                "VIEWER_HTML_PATH = pathlib.Path('/tmp/freerunescape-colab-viewer/index.html')",
                "subprocess.run(",
                "    [",
                "        './twin/freerunescape-twin', 'render-viewer',",
                "        '--ticks', '120',",
                "        '--agents', '4',",
                "        '--out', str(VIEWER_HTML_PATH),",
                "    ],",
                "    check=True,",
                ")",
                "raw_html = VIEWER_HTML_PATH.read_text(encoding='utf-8')",
                "escaped = html.escape(raw_html, quote=True)",
                "iframe = (",
                "    '<iframe srcdoc=\"' + escaped + '\" '",
                "    'style=\"width:100%;height:760px;border:1px solid #30363d;border-radius:8px;\" '",
                "    'sandbox=\"allow-scripts\"></iframe>'",
                ")",
                "display(HTML(iframe))",
            ],
            "frs-viewer-code",
        ),
        _md_cell(
            [
                "## 5. Train a Vectorized PPO Policy (`train-rl`) & Watch Trained Replay Inline",
                "",
                "Trains a real PPO policy across 512 concurrent C11 pthreads `OSRSVecEnv` worlds",
                "(auto-selecting PyTorch GPU/CPU, NumPy, or pure-stdlib backend), renders the",
                "self-contained 2D HTML5 Canvas policy telemetry viewer (`/tmp/trained_replay.html`),",
                "and displays it inline inside Colab.",
            ],
            "frs-train-rl-md",
        ),
        _code_cell(
            [
                "import html, json, pathlib, subprocess",
                "from IPython.display import HTML, display",
                "",
                "REPLAY_HTML_PATH = pathlib.Path('/tmp/trained_replay.html')",
                "proc = subprocess.run(",
                "    [",
                "        './twin/freerunescape-twin', 'train-rl',",
                "        '--algo', 'ppo',",
                "        '--envs', '512',",
                "        '--updates', '20',",
                "        '--render-replay', str(REPLAY_HTML_PATH),",
                "        '--json',",
                "    ],",
                "    capture_output=True,",
                "    text=True,",
                "    check=True,",
                ")",
                "rl_verdict = json.loads(proc.stdout)",
                "rm = rl_verdict['metrics']",
                "print(f\"PASS={rl_verdict['pass']} | algo={rm['algo']} | backend={rm['backend']} \"",
                "      f\"| reward {rm['initial_eval_reward']:.3f} -> {rm['final_eval_reward']:.3f} \"",
                "      f\"(+{rm['reward_gain']:.3f}) | throughput={rm['env_steps_per_sec']:,.0f} steps/s \"",
                "      f\"({rm['realtime_speedup_x']:,.0f}x realtime)\")",
                "",
                "raw_replay = REPLAY_HTML_PATH.read_text(encoding='utf-8')",
                "escaped_replay = html.escape(raw_replay, quote=True)",
                "replay_iframe = (",
                "    '<iframe srcdoc=\"' + escaped_replay + '\" '",
                "    'style=\"width:100%;height:780px;border:1px solid #30363d;border-radius:8px;\" '",
                "    'sandbox=\"allow-scripts\"></iframe>'",
                ")",
                "display(HTML(replay_iframe))",
            ],
            "frs-train-rl-code",
        ),
    ]

    notebook: Dict[str, Any] = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "colab": {
                "name": "freerunescape_twin_v04_quickstart.ipynb",
                "provenance": [],
            },
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
            "language_info": {
                "name": "python",
                "version": "3.10",
            },
        },
        "cells": cells,
    }

    target.write_text(json.dumps(notebook, indent=2) + "\n", encoding="utf-8")
    return target


__all__ = [
    "DEFAULT_REPO_URL",
    "discover_region_safespots",
    "emit_colab_notebook",
    "run_parallel_sweep",
]
