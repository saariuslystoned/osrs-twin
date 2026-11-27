"""Deterministic RL / GRPO Policy Evaluation & OSRS Copilot MCP Eval Harness (v0.2).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Evaluates 4 deterministic policies (``random``, ``nearest_greedy``, ``los_kiter``,
``scripted_optimal``) across single-agent and multi-agent 600 ms tick episodes on
either the synthetic Lumbridge Chicken Pen OR a loaded OpenRS2 64x64 RegionData
map. Uses the compiled C11 ``ctypes`` kernel (``build/libfreerunescape.frslib``)
when available with automatic pure-Python fallback.

Also validates ``tools.osrs_copilot`` (GE 2% tax & net-margin accuracy in
``best_flips(mock_mode=True)`` and theoretical ``sim_dps`` hit_chance/avg_hit
against a 2,000-swing deterministic Monte Carlo combat rollout within 3-sigma).

Pure Python 3 standard library + ``sim`` + ``tools.osrs_copilot``. Strictly offline.
"""

from __future__ import annotations

from collections import deque
import ctypes
import math
from pathlib import Path
import random
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .combat import (
    CHICKEN_SPEC,
    CombatStyle,
    WeaponSpec,
    compute_attack_roll,
    compute_effective_level,
    compute_ge_tax_gp,
    compute_hit_chance,
    compute_max_hit,
    compute_npc_defence_roll,
    roll_melee_hit,
)
from .env import (
    OSRSMultiAgentEnv,
    TICK_MS,
    create_lumbridge_chicken_pen,
)
from .pathfinding import (
    CollisionFlag,
    Coord,
    SQ_BLOCKED,
    TileMap,
    has_line_of_sight,
)

POLICY_NAMES: Tuple[str, ...] = (
    "random",
    "nearest_greedy",
    "los_kiter",
    "scripted_optimal",
)

_CARDINAL_AND_DIAG: Tuple[Tuple[int, int], ...] = (
    (-1, 0),
    (1, 0),
    (0, -1),
    (0, 1),
    (-1, -1),
    (1, -1),
    (-1, 1),
    (1, 1),
)

_EVAL_WEAPON = WeaponSpec(
    name="Bronze scimitar",
    attack_bonus=12,
    strength_bonus=12,
    attack_speed_ticks=4,
    hitsplat_delay_ticks=1,
)

_FRS_EVT_MOVE = 1
_FRS_EVT_XP_DROP = 3
_FRS_EVT_HITSPLAT = 4
_FRS_EVT_NPC_DEATH = 5
_FRS_STYLE_AGGRESSIVE = 1


def _try_get_c_lib() -> Optional[ctypes.CDLL]:
    """Load compiled C11 kernel ``ctypes.CDLL`` via ``sim._c_kernel`` if available."""
    try:
        from ._c_kernel import load_c_kernel

        kernel = load_c_kernel()
        if kernel is None:
            return None
        lib = getattr(kernel, "lib", kernel)
        if lib is not None and hasattr(lib, "frs_colmap_load_dense"):
            lib.frs_colmap_load_dense.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.c_uint32,
            ]
            lib.frs_colmap_load_dense.restype = ctypes.c_int
        return lib
    except Exception:
        return None


def _try_load_region(
    sqlite_path: Optional[str | Path],
    region_key: str,
) -> Tuple[Optional[TileMap], Dict[str, Any]]:
    """Load an OpenRS2 region TileMap from SQLite when ``sqlite_path`` is supplied."""
    if sqlite_path is None:
        return None, {
            "map_source": "synthetic_lumbridge_chicken_pen",
            "region_key": "synthetic_24x24",
            "width": 24,
            "height": 24,
        }
    try:
        from .region_loader import load_region_from_sqlite, load_region_into_tilemap

        region = load_region_from_sqlite(sqlite_path, region_key=region_key)
        tmap = load_region_into_tilemap(region)
        return tmap, {
            "map_source": getattr(region, "source", "sqlite_cache"),
            "region_key": getattr(region, "region_key", region_key),
            "label": getattr(region, "label", region_key),
            "width": tmap.width,
            "height": tmap.height,
        }
    except ImportError as exc:
        raise RuntimeError(f"sim.region_loader unavailable for sqlite region loading: {exc}") from exc


def _tilemap_from_region_data(region_data: Any) -> Tuple[TileMap, Dict[str, Any]]:
    """Convert a ``RegionData`` object (column-major) into a ``TileMap`` and metadata dict."""
    if hasattr(region_data, "to_tilemap"):
        tmap = region_data.to_tilemap()
        width = tmap.width
        height = tmap.height
    else:
        width = int(getattr(region_data, "width"))
        height = int(getattr(region_data, "height"))
        flags = list(getattr(region_data, "flags"))
        tmap = TileMap(width, height)
        for x in range(width):
            col_off = x * height
            for y in range(height):
                f = int(flags[col_off + y])
                if f:
                    tmap.set_flags(x, y, f)
    return tmap, {
        "map_source": getattr(region_data, "source", "region_data"),
        "region_key": getattr(region_data, "region_key", f"{width}x{height}"),
        "label": getattr(region_data, "label", "region"),
        "width": width,
        "height": height,
    }


def _find_largest_walkable_component(tmap: TileMap) -> List[Coord]:
    """Return sorted tiles belonging to the largest player-walkable connected component."""
    visited = bytearray(tmap.width * tmap.height)
    best: List[Coord] = []

    for sy in range(tmap.height):
        for sx in range(tmap.width):
            idx = sy * tmap.width + sx
            if visited[idx]:
                continue
            if (tmap.get_flags(sx, sy) & SQ_BLOCKED) != 0:
                visited[idx] = 1
                continue
            comp: List[Coord] = []
            q: deque[Coord] = deque([(sx, sy)])
            visited[idx] = 1
            while q:
                cx, cy = q.popleft()
                comp.append((cx, cy))
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nx, ny = cx + dx, cy + dy
                    if not tmap.in_bounds(nx, ny):
                        continue
                    nidx = ny * tmap.width + nx
                    if visited[nidx]:
                        continue
                    if (tmap.get_flags(nx, ny) & SQ_BLOCKED) != 0:
                        visited[nidx] = 1
                        continue
                    if tmap.can_step_player(cx, cy, dx, dy):
                        visited[nidx] = 1
                        q.append((nx, ny))
            if len(comp) > len(best):
                best = comp
    return best


def _select_spawns_on_map(
    tmap: TileMap,
    num_agents: int,
    num_npcs: int,
    seed: int,
) -> Tuple[List[Coord], List[Coord]]:
    """Select clustered reachable walkable spawn tiles for agents and NPCs."""
    comp = _find_largest_walkable_component(tmap)
    if not comp:
        raise ValueError("Map contains zero player-walkable tiles")

    # Anchor near the centroid of the largest walkable component for lively combat encounters.
    avg_x = sum(p[0] for p in comp) / len(comp)
    avg_y = sum(p[1] for p in comp) / len(comp)
    anchor = min(comp, key=lambda p: (p[0] - avg_x) ** 2 + (p[1] - avg_y) ** 2)

    # Order tiles by distance to anchor so agents & NPCs start in a realistic local zone.
    ordered = sorted(comp, key=lambda p: ((p[0] - anchor[0]) ** 2 + (p[1] - anchor[1]) ** 2, p[0], p[1]))
    pool_size = min(len(ordered), max(64, (num_agents + num_npcs) * 6))
    local_pool = ordered[:pool_size]

    rng = random.Random(seed ^ 0x51A7)
    shuffled = list(local_pool)
    rng.shuffle(shuffled)

    agent_spawns = [shuffled[i % len(shuffled)] for i in range(num_agents)]
    npc_spawns = [shuffled[(num_agents + i) % len(shuffled)] for i in range(num_npcs)]
    return agent_spawns, npc_spawns


def _build_eval_scenario(
    num_agents: int,
    sqlite_path: Optional[str | Path],
    region_key: str,
    region_data: Any,
    seed: int,
) -> Tuple[TileMap, List[Coord], List[Coord], Optional[Tuple[int, int, int, int]], Dict[str, Any]]:
    """Build tile map and spawn positions for RL policy evaluation."""
    num_npcs = max(6, min(32, num_agents * 3))

    if region_data is not None:
        tmap, meta = _tilemap_from_region_data(region_data)
        agent_spawns, npc_spawns = _select_spawns_on_map(tmap, num_agents, num_npcs, seed)
        return tmap, agent_spawns, npc_spawns, None, meta

    loaded_map, meta = _try_load_region(sqlite_path, region_key)
    if loaded_map is not None:
        agent_spawns, npc_spawns = _select_spawns_on_map(loaded_map, num_agents, num_npcs, seed)
        return loaded_map, agent_spawns, npc_spawns, None, meta

    # Default: Synthetic Lumbridge Chicken Pen (open gate so agents & chickens interact freely)
    env = create_lumbridge_chicken_pen(
        num_agents=num_agents,
        num_chickens=num_npcs,
        seed=seed,
        gate_open=True,
        enable_npc_wander=True,
    )
    agent_spawns = [env.agents[f"agent_{i}"].pos for i in range(num_agents)]
    npc_spawns = [env.npcs[f"chicken_{i}"].spawn_pos for i in range(num_npcs)]
    pen_bounds = (6, 6, 17, 17)
    return env.tile_map, agent_spawns, npc_spawns, pen_bounds, meta


def _compute_scalar_reward(
    *,
    xp_total: float,
    kills: int,
    ticks: int,
    num_agents: int,
    wall_bumps: int,
    los_clear_ratio: float,
) -> float:
    """Bounded deterministic scalar reward in [-1.0, 1.0] for GRPO / policy ranking."""
    agent_ticks = max(1.0, float(ticks * num_agents))
    xp_per_agent_tick = xp_total / agent_ticks
    kills_per_agent_tick = kills / agent_ticks
    bump_rate = wall_bumps / agent_ticks

    # Smooth saturation around strong melee rates (~3.5 XP/tick, ~0.08 kills/tick)
    xp_term = math.tanh(xp_per_agent_tick / 2.2)
    kill_term = math.tanh(kills_per_agent_tick / 0.05)
    los_term = 0.15 * (2.0 * max(0.0, min(1.0, los_clear_ratio)) - 1.0)
    bump_penalty = min(0.65, bump_rate * 1.4)

    raw = 0.55 * xp_term + 0.30 * kill_term + los_term - bump_penalty
    return round(max(-1.0, min(1.0, raw)), 6)


def _run_policy_c11(
    lib: ctypes.CDLL,
    policy: str,
    tmap: TileMap,
    agent_spawns: Sequence[Coord],
    npc_spawns: Sequence[Coord],
    wander_bounds: Optional[Tuple[int, int, int, int]],
    ticks: int,
    seed: int,
) -> Dict[str, Any]:
    """Execute one deterministic policy episode accelerated by C11 ``frs_world_t``."""
    from ._c_kernel import (
        FrsAgentState,
        FrsCoord,
        FrsNpcSpec,
        FrsNpcState,
        FrsTickEvent,
        FrsWeaponSpec,
    )

    num_agents = len(agent_spawns)
    num_npcs = len(npc_spawns)

    cfg = lib.frs_twin_config_default()
    cfg.seed = seed
    cfg.map_width = tmap.width
    cfg.map_height = tmap.height
    cfg.max_agents = max(16, num_agents + 4)
    cfg.max_npcs = max(16, num_npcs + 4)
    cfg.enable_npc_wander = 1

    world = lib.frs_world_create(ctypes.byref(cfg))
    if not world:
        raise RuntimeError("frs_world_create returned NULL")

    policy_rng = random.Random(seed ^ (hash(policy) & 0xFFFFFFFF))
    steps_taken = 0
    wall_bumps = 0
    los_checks = 0
    los_clear = 0

    t0 = time.perf_counter()
    try:
        cmap = lib.frs_world_colmap(world)
        total_tiles = tmap.width * tmap.height
        if hasattr(lib, "frs_colmap_load_dense"):
            # C11 frs_collision_map_t stores flags in column-major [x * height + y] order.
            col_major = [
                tmap._flags[y * tmap.width + x]
                for x in range(tmap.width)
                for y in range(tmap.height)
            ]
            arr = (ctypes.c_uint32 * total_tiles)(*col_major)
            rc = lib.frs_colmap_load_dense(cmap, arr, total_tiles)
            if rc != 0:
                raise RuntimeError(f"frs_colmap_load_dense failed with status {rc}")
        else:
            for y in range(tmap.height):
                row_off = y * tmap.width
                for x in range(tmap.width):
                    fl = tmap._flags[row_off + x]
                    if fl:
                        lib.frs_colmap_set(cmap, x, y, fl)

        agent_ids: List[int] = []
        for idx, (ax, ay) in enumerate(agent_spawns):
            ag = FrsAgentState()
            ag.pos = FrsCoord(ax, ay, 0)
            ag.attack_lvl = 25
            ag.strength_lvl = 25
            ag.defence_lvl = 15
            ag.hitpoints_lvl = 25
            ag.style = _FRS_STYLE_AGGRESSIVE
            ag.weapon = FrsWeaponSpec(
                _EVAL_WEAPON.attack_bonus,
                _EVAL_WEAPON.strength_bonus,
                _EVAL_WEAPON.attack_speed_ticks,
                _EVAL_WEAPON.hitsplat_delay_ticks,
            )
            ag.running = 1 if policy == "scripted_optimal" else 0
            ag.target_npc_id = -1
            out_id = ctypes.c_uint32(0)
            rc = lib.frs_world_add_agent(world, ctypes.byref(ag), ctypes.byref(out_id))
            if rc != 0:
                raise RuntimeError(f"frs_world_add_agent failed for agent {idx}: {rc}")
            agent_ids.append(int(out_id.value))

        chicken_c = FrsNpcSpec(
            2692,
            CHICKEN_SPEC.combat_level,
            CHICKEN_SPEC.max_hp,
            CHICKEN_SPEC.def_level,
            CHICKEN_SPEC.def_bonus,
            10,  # fast respawn for dense RL episode signal
            2,
        )
        npc_ids: List[int] = []
        has_wb = 1 if wander_bounds is not None else 0
        wb = wander_bounds if wander_bounds is not None else (0, 0, tmap.width - 1, tmap.height - 1)
        for nx, ny in npc_spawns:
            out_nid = ctypes.c_uint32(0)
            rc = lib.frs_world_add_npc(
                world,
                ctypes.byref(chicken_c),
                FrsCoord(nx, ny, 0),
                has_wb,
                wb[0],
                wb[1],
                wb[2],
                wb[3],
                ctypes.byref(out_nid),
            )
            if rc != 0:
                raise RuntimeError(f"frs_world_add_npc failed: {rc}")
            npc_ids.append(int(out_nid.value))

        ag_buf = FrsAgentState()
        npc_buf = FrsNpcState()
        ev_buf = FrsTickEvent()

        for _ in range(ticks):
            alive_npcs: List[Tuple[int, int, int, int]] = []
            for nid in npc_ids:
                lib.frs_world_get_npc(world, nid, ctypes.byref(npc_buf))
                if npc_buf.alive and npc_buf.dying_until_tick < 0:
                    alive_npcs.append((nid, int(npc_buf.pos.x), int(npc_buf.pos.y), int(npc_buf.hp)))

            for aid in agent_ids:
                lib.frs_world_get_agent(world, aid, ctypes.byref(ag_buf))
                ax, ay = int(ag_buf.pos.x), int(ag_buf.pos.y)

                if not alive_npcs:
                    continue

                if policy == "random":
                    dx, dy = _CARDINAL_AND_DIAG[policy_rng.randrange(len(_CARDINAL_AND_DIAG))]
                    nx, ny = ax + dx, ay + dy
                    if lib.frs_colmap_can_step_player(cmap, ax, ay, dx, dy) == 0:
                        wall_bumps += 1
                    else:
                        lib.frs_world_agent_walk_to(world, aid, nx, ny, 0)
                    # Only rarely swing if directly adjacent by chance
                    adj = [
                        nid
                        for nid, tx, ty, _ in alive_npcs
                        if abs(tx - ax) + abs(ty - ay) == 1
                    ]
                    if adj and policy_rng.random() < 0.20:
                        lib.frs_world_agent_attack_npc(world, aid, adj[0])
                    # Sample LoS to first alive NPC for metric coverage
                    t0_npc = alive_npcs[0]
                    los_checks += 1
                    if lib.frs_colmap_line_of_sight(cmap, ax, ay, t0_npc[1], t0_npc[2], 0):
                        los_clear += 1

                elif policy == "nearest_greedy":
                    target = min(
                        alive_npcs,
                        key=lambda n: (abs(n[1] - ax) + abs(n[2] - ay), n[0]),
                    )
                    los_checks += 1
                    if lib.frs_colmap_line_of_sight(cmap, ax, ay, target[1], target[2], 0):
                        los_clear += 1
                    if ag_buf.target_npc_id != target[0]:
                        lib.frs_world_agent_attack_npc(world, aid, target[0])

                elif policy == "los_kiter":
                    scored: List[Tuple[int, int, int, int, int]] = []
                    for nid, tx, ty, hp in alive_npcs:
                        clear = int(lib.frs_colmap_line_of_sight(cmap, ax, ay, tx, ty, 0))
                        dist = abs(tx - ax) + abs(ty - ay)
                        scored.append((0 if clear else 1, dist, hp, nid, clear))
                    scored.sort()
                    best = scored[0]
                    los_checks += 1
                    if best[4]:
                        los_clear += 1
                        if ag_buf.target_npc_id != best[3]:
                            lib.frs_world_agent_attack_npc(world, aid, best[3])
                    else:
                        # Reposition one tile toward clear sightline
                        chosen_step = None
                        for dx, dy in _CARDINAL_AND_DIAG[:4]:
                            if lib.frs_colmap_can_step_player(cmap, ax, ay, dx, dy):
                                chosen_step = (ax + dx, ay + dy)
                                break
                            else:
                                wall_bumps += 1
                        if chosen_step is not None:
                            lib.frs_world_agent_walk_to(world, aid, chosen_step[0], chosen_step[1], 1)

                elif policy == "scripted_optimal":
                    # Prefer clear-LoS, lowest-HP, closest NPC; run enabled for fast gap closing.
                    # Spread multi-agents gently across targets to avoid overkill waste.
                    def _opt_key(n: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
                        nid, tx, ty, hp = n
                        dist = abs(tx - ax) + abs(ty - ay)
                        clear = int(lib.frs_colmap_line_of_sight(cmap, ax, ay, tx, ty, 0))
                        # Prefer adjacent or very close low-HP targets
                        return (0 if dist <= 1 else 1, 0 if clear else 1, dist + hp, (nid + aid) % max(1, len(alive_npcs)))

                    target = min(alive_npcs, key=_opt_key)
                    los_checks += 1
                    if lib.frs_colmap_line_of_sight(cmap, ax, ay, target[1], target[2], 0):
                        los_clear += 1
                    if ag_buf.target_npc_id != target[0]:
                        lib.frs_world_agent_attack_npc(world, aid, target[0])

            rc = lib.frs_world_step_tick(world)
            if rc != 0:
                raise RuntimeError(f"frs_world_step_tick failed: {rc}")

            n_ev = int(lib.frs_world_event_count(world))
            for ei in range(n_ev):
                lib.frs_world_get_event(world, ei, ctypes.byref(ev_buf))
                if ev_buf.type == _FRS_EVT_MOVE:
                    steps_taken += 1

        total_kills = 0
        total_xp = 0.0
        for aid in agent_ids:
            lib.frs_world_get_agent(world, aid, ctypes.byref(ag_buf))
            total_kills += int(ag_buf.kills)
            total_xp += (
                float(ag_buf.xp_attack)
                + float(ag_buf.xp_strength)
                + float(ag_buf.xp_defence)
                + float(ag_buf.xp_hitpoints)
            )
    finally:
        lib.frs_world_destroy(world)

    elapsed = max(1e-9, time.perf_counter() - t0)
    sim_hours = (ticks * (TICK_MS / 1000.0)) / 3600.0
    los_ratio = (los_clear / float(los_checks)) if los_checks > 0 else 1.0
    tps = ticks / elapsed
    scalar_reward = _compute_scalar_reward(
        xp_total=total_xp,
        kills=total_kills,
        ticks=ticks,
        num_agents=num_agents,
        wall_bumps=wall_bumps,
        los_clear_ratio=los_ratio,
    )
    return {
        "policy": policy,
        "backend": "c11_ctypes",
        "ticks": ticks,
        "agents": num_agents,
        "kills": total_kills,
        "xp_total": round(total_xp, 2),
        "kills_per_hour": round(total_kills / sim_hours, 2),
        "xp_per_hour": round(total_xp / sim_hours, 2),
        "steps_taken": steps_taken,
        "wall_bumps": wall_bumps,
        "los_clear_ratio": round(los_ratio, 4),
        "scalar_reward": scalar_reward,
        "ticks_per_sec": round(tps, 2),
        "realtime_speedup_x": round(tps * (TICK_MS / 1000.0), 2),
    }


def _run_policy_python(
    policy: str,
    tmap: TileMap,
    agent_spawns: Sequence[Coord],
    npc_spawns: Sequence[Coord],
    wander_bounds: Optional[Tuple[int, int, int, int]],
    ticks: int,
    seed: int,
) -> Dict[str, Any]:
    """Pure-Python fallback executing one deterministic policy episode on ``OSRSMultiAgentEnv``."""
    from .combat import NpcSpec

    fast_chicken = NpcSpec(
        name=CHICKEN_SPEC.name,
        combat_level=CHICKEN_SPEC.combat_level,
        max_hp=CHICKEN_SPEC.max_hp,
        def_level=CHICKEN_SPEC.def_level,
        def_bonus=CHICKEN_SPEC.def_bonus,
        respawn_ticks=10,
        death_ticks=2,
        drops=CHICKEN_SPEC.drops,
    )
    ag_map = {f"agent_{i}": pos for i, pos in enumerate(agent_spawns)}
    npc_list = [
        (f"chicken_{i}", fast_chicken, pos, wander_bounds)
        for i, pos in enumerate(npc_spawns)
    ]
    env = OSRSMultiAgentEnv(
        tile_map=tmap,
        agent_spawns=ag_map,
        npc_spawns=npc_list,
        seed=seed,
        max_ticks=ticks + 10,
        record_trace=False,
        enable_npc_wander=True,
        compute_obs_los=False,
    )

    initial_hp_xp = 0.0
    for ag in env.agents.values():
        ag.attack_lvl = 25
        ag.strength_lvl = 25
        ag.defence_lvl = 15
        ag.hitpoints_lvl = 25
        ag.style = CombatStyle.AGGRESSIVE
        ag.weapon = _EVAL_WEAPON
        ag.running = policy == "scripted_optimal"
        initial_hp_xp += float(ag.xp.get("hitpoints", 0.0))

    policy_rng = random.Random(seed ^ (hash(policy) & 0xFFFFFFFF))
    steps_taken = 0
    wall_bumps = 0
    los_checks = 0
    los_clear = 0

    t0 = time.perf_counter()
    for _ in range(ticks):
        alive_npcs = [
            (nid, npc.pos[0], npc.pos[1], npc.hp)
            for nid, npc in sorted(env.npcs.items())
            if npc.alive and npc.dying_until_tick is None
        ]
        prev_pos = {aid: ag.pos for aid, ag in env.agents.items()}
        actions: Dict[str, Dict[str, Any]] = {}

        for a_idx, aid in enumerate(sorted(env.agents.keys())):
            ag = env.agents[aid]
            ax, ay = ag.pos
            if not alive_npcs:
                actions[aid] = {"type": "noop"}
                continue

            if policy == "random":
                dx, dy = _CARDINAL_AND_DIAG[policy_rng.randrange(len(_CARDINAL_AND_DIAG))]
                nx, ny = ax + dx, ay + dy
                if not tmap.can_step_player(ax, ay, dx, dy):
                    wall_bumps += 1
                    actions[aid] = {"type": "noop"}
                else:
                    actions[aid] = {"type": "move", "target": (nx, ny)}
                adj = [
                    nid
                    for nid, tx, ty, _ in alive_npcs
                    if abs(tx - ax) + abs(ty - ay) == 1
                ]
                if adj and policy_rng.random() < 0.20:
                    actions[aid] = {"type": "attack", "npc_id": adj[0]}
                t0_npc = alive_npcs[0]
                los_checks += 1
                if has_line_of_sight(tmap, (ax, ay), (t0_npc[1], t0_npc[2])):
                    los_clear += 1

            elif policy == "nearest_greedy":
                target = min(
                    alive_npcs,
                    key=lambda n: (abs(n[1] - ax) + abs(n[2] - ay), n[0]),
                )
                los_checks += 1
                if has_line_of_sight(tmap, (ax, ay), (target[1], target[2])):
                    los_clear += 1
                actions[aid] = {"type": "attack", "npc_id": target[0]}

            elif policy == "los_kiter":
                scored = []
                for nid, tx, ty, hp in alive_npcs:
                    clear = has_line_of_sight(tmap, (ax, ay), (tx, ty))
                    dist = abs(tx - ax) + abs(ty - ay)
                    scored.append((0 if clear else 1, dist, hp, nid, clear))
                scored.sort()
                best = scored[0]
                los_checks += 1
                if best[4]:
                    los_clear += 1
                    actions[aid] = {"type": "attack", "npc_id": best[3]}
                else:
                    chosen_step = None
                    for dx, dy in _CARDINAL_AND_DIAG[:4]:
                        if tmap.can_step_player(ax, ay, dx, dy):
                            chosen_step = (ax + dx, ay + dy)
                            break
                        wall_bumps += 1
                    actions[aid] = (
                        {"type": "move", "target": chosen_step}
                        if chosen_step is not None
                        else {"type": "noop"}
                    )

            elif policy == "scripted_optimal":
                def _opt_key(n: Tuple[str, int, int, int]) -> Tuple[int, int, int, str]:
                    nid, tx, ty, hp = n
                    dist = abs(tx - ax) + abs(ty - ay)
                    clear = has_line_of_sight(tmap, (ax, ay), (tx, ty))
                    return (0 if dist <= 1 else 1, 0 if clear else 1, dist + hp, nid)

                target = min(alive_npcs, key=_opt_key)
                los_checks += 1
                if has_line_of_sight(tmap, (ax, ay), (target[1], target[2])):
                    los_clear += 1
                actions[aid] = {"type": "attack", "npc_id": target[0]}

        env.step(actions)
        for aid, ag in env.agents.items():
            px, py = prev_pos[aid]
            steps_taken += max(abs(ag.pos[0] - px), abs(ag.pos[1] - py))

    elapsed = max(1e-9, time.perf_counter() - t0)
    total_kills = sum(ag.kills for ag in env.agents.values())
    total_xp = sum(sum(ag.xp.values()) for ag in env.agents.values()) - initial_hp_xp
    total_xp = max(0.0, total_xp)
    sim_hours = (ticks * (TICK_MS / 1000.0)) / 3600.0
    los_ratio = (los_clear / float(los_checks)) if los_checks > 0 else 1.0
    tps = ticks / elapsed
    scalar_reward = _compute_scalar_reward(
        xp_total=total_xp,
        kills=total_kills,
        ticks=ticks,
        num_agents=len(agent_spawns),
        wall_bumps=wall_bumps,
        los_clear_ratio=los_ratio,
    )
    return {
        "policy": policy,
        "backend": "python_fallback",
        "ticks": ticks,
        "agents": len(agent_spawns),
        "kills": total_kills,
        "xp_total": round(total_xp, 2),
        "kills_per_hour": round(total_kills / sim_hours, 2),
        "xp_per_hour": round(total_xp / sim_hours, 2),
        "steps_taken": steps_taken,
        "wall_bumps": wall_bumps,
        "los_clear_ratio": round(los_ratio, 4),
        "scalar_reward": scalar_reward,
        "ticks_per_sec": round(tps, 2),
        "realtime_speedup_x": round(tps * (TICK_MS / 1000.0), 2),
    }


def run_copilot_eval(
    *,
    num_swings: int = 2000,
    seed: int = 42,
) -> Dict[str, Any]:
    """Validate ``tools.osrs_copilot`` GE flip math, MCP JSON-RPC, and DPS vs Monte Carlo rollout."""
    from tools import osrs_copilot

    lib = _try_get_c_lib()
    errors: List[str] = []

    # 1. Validate best_flips(mock_mode=True) net-margin, 2% GE tax, caps & sorting
    flips_res = osrs_copilot.best_flips(
        budget_gp=10_000_000,
        min_volume_1h=100,
        max_results=10,
        mock_mode=True,
    )
    flips = flips_res.get("flips", [])
    flips_ok = len(flips) >= 3
    if not flips_ok:
        errors.append(f"best_flips returned too few items: {len(flips)}")

    tax_checks = 0
    for item in flips:
        sell_p = int(item["sell_price"])
        buy_p = int(item["buy_price"])
        iid = int(item["id"])
        name = str(item["name"])
        expected_tax = osrs_copilot.compute_ge_tax(sell_p, item_id=iid, item_name=name)
        if int(item["ge_tax"]) != expected_tax:
            errors.append(f"GE tax mismatch on {name}: got {item['ge_tax']} != {expected_tax}")
        if iid not in osrs_copilot.GE_TAX_EXEMPT_ITEM_IDS and "old school bond" not in name.lower():
            py_sim_tax = compute_ge_tax_gp(sell_p)
            if expected_tax != py_sim_tax:
                errors.append(f"sim GE tax mismatch on {name}: {expected_tax} != {py_sim_tax}")
            if lib is not None:
                c_tax = int(lib.frs_ge_tax_gp(sell_p))
                if c_tax != expected_tax:
                    errors.append(f"C11 frs_ge_tax_gp mismatch on {name}: {c_tax} != {expected_tax}")
        expected_margin = sell_p - buy_p - expected_tax
        if int(item["net_margin_gp"]) != expected_margin or expected_margin <= 0:
            errors.append(f"net_margin_gp mismatch on {name}: got {item['net_margin_gp']} != {expected_margin}")
        if int(item["capital_required_gp"]) > 10_000_000:
            errors.append(f"budget exceeded on {name}: {item['capital_required_gp']}")
        buy_lim = int(item["buy_limit_4h"])
        if buy_lim > 0 and int(item["max_qty_for_budget"]) > buy_lim:
            errors.append(f"buy limit exceeded on {name}: {item['max_qty_for_budget']} > {buy_lim}")
        tax_checks += 1

    # Verify descending profit sort
    for idx in range(len(flips) - 1):
        a = (flips[idx]["est_profit_4h_limit_gp"], flips[idx]["roi_pct"], flips[idx]["volume_1h"])
        b = (flips[idx + 1]["est_profit_4h_limit_gp"], flips[idx + 1]["roi_pct"], flips[idx + 1]["volume_1h"])
        if a < b:
            errors.append(f"best_flips sort order violated at index {idx}")

    # 2. Validate MCP JSON-RPC tool discovery & execution in mock_mode
    mcp_list = osrs_copilot.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        default_mock_mode=True,
    )
    mcp_tools = [t["name"] for t in (mcp_list or {}).get("result", {}).get("tools", [])]
    mcp_ok = {"best_flips", "sim_dps", "player_hiscores"}.issubset(set(mcp_tools))
    if not mcp_ok:
        errors.append(f"MCP tools/list incomplete: {mcp_tools}")

    # 3. Validate sim_dps theoretical hit_chance & avg_hit vs 2,000-swing Monte Carlo rollout
    dps_args = dict(
        attack_lvl=70,
        strength_lvl=70,
        equip_atk=82,
        equip_str=82,
        attack_speed_ticks=4,
        npc_def_lvl=60,
        npc_def_bonus=20,
        npc_hp=100,
        stance="aggressive",
    )
    dps_res = osrs_copilot.sim_dps(**dps_args)
    theo_hit = float(dps_res["hit_chance"])
    theo_avg_dmg = float(dps_res["avg_hit"])
    atk_roll = int(dps_res["attack_roll"])
    def_roll = int(dps_res["defence_roll"])
    max_hit = int(dps_res["max_hit"])

    # Cross-check formulas with sim.combat
    eff_atk = compute_effective_level(70, 0)
    eff_str = compute_effective_level(70, 3)
    if compute_attack_roll(eff_atk, 82) != atk_roll:
        errors.append("sim_dps attack_roll disagrees with sim.combat")
    if compute_npc_defence_roll(60, 20) != def_roll:
        errors.append("sim_dps defence_roll disagrees with sim.combat")
    if compute_max_hit(eff_str, 82) != max_hit:
        errors.append("sim_dps max_hit disagrees with sim.combat")
    if abs(compute_hit_chance(atk_roll, def_roll) - theo_hit) > 1e-5:
        errors.append("sim_dps hit_chance disagrees with sim.combat")

    # Deterministic 2,000-swing Monte Carlo combat rollout (C11 accelerated when available)
    n_swings = max(200, int(num_swings))
    hits_landed = 0
    total_dmg = 0
    mc_backend = "python_fallback"
    if lib is not None:
        mc_backend = "c11_ctypes"
        rng_state = ctypes.c_uint64(seed & 0xFFFFFFFFFFFFFFFF)
        dmg_out = ctypes.c_int32(0)
        for _ in range(n_swings):
            landed = int(lib.frs_combat_roll_melee(ctypes.byref(rng_state), atk_roll, def_roll, max_hit, ctypes.byref(dmg_out)))
            if landed:
                hits_landed += 1
                total_dmg += int(dmg_out.value)
    else:
        rng = random.Random(seed)
        for _ in range(n_swings):
            landed, dmg = roll_melee_hit(rng, atk_roll, def_roll, max_hit)
            if landed:
                hits_landed += 1
                total_dmg += dmg

    emp_hit = hits_landed / float(n_swings)
    emp_avg_dmg = total_dmg / float(n_swings)

    # Exact 3-sigma confidence bounds
    sigma_hit = math.sqrt(max(1e-9, theo_hit * (1.0 - theo_hit) / float(n_swings)))
    hit_tol = max(3.0 * sigma_hit, 0.005)
    hit_delta = abs(emp_hit - theo_hit)
    hit_within_3sigma = hit_delta <= hit_tol

    # Exact variance of single-swing damage D: E[D] = p*M/2, E[D^2] = p * M*(2M+1)/6
    e_d2 = theo_hit * max_hit * (2 * max_hit + 1) / 6.0
    var_d = max(1e-9, e_d2 - theo_avg_dmg * theo_avg_dmg)
    sigma_dmg = math.sqrt(var_d / float(n_swings))
    dmg_tol = max(3.0 * sigma_dmg, 0.05)
    dmg_delta = abs(emp_avg_dmg - theo_avg_dmg)
    dmg_within_3sigma = dmg_delta <= dmg_tol

    if not hit_within_3sigma:
        errors.append(
            f"hit_chance outside 3-sigma: emp={emp_hit:.4f}, theo={theo_hit:.4f}, tol={hit_tol:.4f}"
        )
    if not dmg_within_3sigma:
        errors.append(
            f"avg_hit outside 3-sigma: emp={emp_avg_dmg:.4f}, theo={theo_avg_dmg:.4f}, tol={dmg_tol:.4f}"
        )

    return {
        "pass": len(errors) == 0,
        "flips_checked": tax_checks,
        "mcp_tools_verified": mcp_ok,
        "monte_carlo": {
            "backend": mc_backend,
            "swings": n_swings,
            "theoretical_hit_chance": round(theo_hit, 6),
            "empirical_hit_chance": round(emp_hit, 6),
            "hit_chance_delta": round(hit_delta, 6),
            "hit_chance_3sigma_tol": round(hit_tol, 6),
            "hit_chance_within_3sigma": hit_within_3sigma,
            "theoretical_avg_damage": round(theo_avg_dmg, 6),
            "empirical_avg_damage": round(emp_avg_dmg, 6),
            "avg_damage_delta": round(dmg_delta, 6),
            "avg_damage_3sigma_tol": round(dmg_tol, 6),
            "avg_damage_within_3sigma": dmg_within_3sigma,
        },
        "errors": errors,
    }


def run_rl_eval(
    *,
    ticks: int = 300,
    agents: int = 1,
    sqlite_path: Optional[str | Path] = None,
    region_key: str = "50_50",
    region_data: Any = None,
    seed: int = 42,
    copilot_swings: int = 2000,
    force_python: bool = False,
) -> Dict[str, Any]:
    """Run deterministic 4-policy RL/GRPO + Copilot MCP eval and return ``freerunescape.twin.v1`` verdict."""
    t0 = time.perf_counter()
    ticks = max(40, int(ticks))
    agents = max(1, int(agents))

    lib = None if force_python else _try_get_c_lib()
    backend_name = "c11_ctypes" if lib is not None else "python_fallback"
    target_name = "c11-kernel" if lib is not None else "python-fallback"

    diagnostics: List[Dict[str, Any]] = []
    tmap, agent_spawns, npc_spawns, wander_bounds, map_meta = _build_eval_scenario(
        num_agents=agents,
        sqlite_path=sqlite_path,
        region_key=region_key,
        region_data=region_data,
        seed=seed,
    )

    policy_results: Dict[str, Dict[str, Any]] = {}
    for pname in POLICY_NAMES:
        if lib is not None:
            res = _run_policy_c11(
                lib,
                pname,
                tmap,
                agent_spawns,
                npc_spawns,
                wander_bounds,
                ticks,
                seed,
            )
        else:
            res = _run_policy_python(
                pname,
                tmap,
                agent_spawns,
                npc_spawns,
                wander_bounds,
                ticks,
                seed,
            )
        policy_results[pname] = res

    rand_r = policy_results["random"]
    greedy_r = policy_results["nearest_greedy"]
    opt_r = policy_results["scripted_optimal"]

    opt_beats_rand_xp = opt_r["xp_total"] > rand_r["xp_total"]
    opt_beats_rand_rew = opt_r["scalar_reward"] > rand_r["scalar_reward"]
    greedy_beats_rand_xp = greedy_r["xp_total"] > rand_r["xp_total"]
    greedy_beats_rand_rew = greedy_r["scalar_reward"] > rand_r["scalar_reward"]
    ordering_ok = (
        opt_beats_rand_xp
        and opt_beats_rand_rew
        and greedy_beats_rand_xp
        and greedy_beats_rand_rew
    )

    if not ordering_ok:
        diagnostics.append(
            {
                "code": "POLICY_ORDERING_VIOLATION",
                "severity": "error",
                "field": "policies",
                "message": (
                    f"Expected scripted_optimal & nearest_greedy to beat random: "
                    f"opt=(xp={opt_r['xp_total']}, rew={opt_r['scalar_reward']}), "
                    f"greedy=(xp={greedy_r['xp_total']}, rew={greedy_r['scalar_reward']}), "
                    f"rand=(xp={rand_r['xp_total']}, rew={rand_r['scalar_reward']})"
                ),
            }
        )

    copilot_res = run_copilot_eval(num_swings=copilot_swings, seed=seed)
    copilot_ok = bool(copilot_res["pass"])
    for err in copilot_res.get("errors", []):
        diagnostics.append(
            {
                "code": "COPILOT_EVAL_FAIL",
                "severity": "error",
                "field": "copilot_eval",
                "message": err,
            }
        )

    passed = ordering_ok and copilot_ok
    if passed:
        # Reward blends optimal policy quality + verification pass bonus in (0.0, 1.0]
        verdict_reward = round(max(0.5, min(1.0, 0.5 + 0.5 * max(0.0, opt_r["scalar_reward"]))), 4)
        fault_reason = None
    else:
        verdict_reward = -0.5 if (ordering_ok or copilot_ok) else -1.0
        fault_reason = "; ".join(d["message"] for d in diagnostics) or "rl_eval failed"

    eval_ms = round((time.perf_counter() - t0) * 1000.0, 4)
    ranking = sorted(
        POLICY_NAMES,
        key=lambda p: (policy_results[p]["scalar_reward"], policy_results[p]["xp_total"]),
        reverse=True,
    )

    return {
        "schema_version": "freerunescape.twin.v1",
        "domain": "eval-rl",
        "target": target_name,
        "workload": f"rl-grpo-eval-{map_meta['region_key']}-{agents}a-{ticks}t",
        "mock_mode": True,
        "pass": passed,
        "reward": verdict_reward,
        "fault_reason": fault_reason,
        "eval_ms": eval_ms,
        "checks": {
            "backend": backend_name,
            "policies_evaluated": len(policy_results),
            "policy_ordering_invariant": ordering_ok,
            "optimal_beats_random_xp": opt_beats_rand_xp,
            "optimal_beats_random_reward": opt_beats_rand_rew,
            "greedy_beats_random_xp": greedy_beats_rand_xp,
            "greedy_beats_random_reward": greedy_beats_rand_rew,
            "copilot_eval_pass": copilot_ok,
            "copilot_ge_tax_flips": copilot_res["flips_checked"],
            "copilot_mc_within_3sigma": (
                copilot_res["monte_carlo"]["hit_chance_within_3sigma"]
                and copilot_res["monte_carlo"]["avg_damage_within_3sigma"]
            ),
        },
        "metrics": {
            "backend": backend_name,
            "seed": seed,
            "ticks": ticks,
            "agents": agents,
            "map": map_meta,
            "policy_ranking": ranking,
            "policies": policy_results,
            "copilot_eval": copilot_res,
        },
        "diagnostics": diagnostics,
    }
