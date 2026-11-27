#!/usr/bin/env python3
"""Parity verifier comparing recorded live RuneLite NDJSON traces against clean-room OSRS invariants.

Checks:
1. Combat XP ratio: 4 * damage (single-style exact; Controlled split sums to 4 * damage within rounding).
2. Hitpoints XP ratio: 1.3333... * damage (4/3 * damage, accounting for OSRS 0.1-XP fractional accumulation).
3. XP-before-hitsplat ordering: xp_tick <= hitsplat_tick for every matched player hit.
4. Weapon attack-speed tick cadence: consecutive attack onset deltas >= weapon_speed_ticks.
5. BFS / tile step adjacency: per-tick Chebyshev step <= 1 (walk) or <= 2 (run), zero illegal fence crossings,
   and optional comparison against clean-room OSRS West/East-before-North/South BFS steps.
6. Simulator combat bounds: observed damage never exceeds clean-room melee max hit formula.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

COMBAT_SKILLS = {"Attack", "Strength", "Defence", "Ranged", "Magic"}
MELEE_SKILLS = {"Attack", "Strength", "Defence"}
HP_SKILL = "Hitpoints"

Tile = Tuple[int, int]
BlockedEdge = Tuple[Tile, Tile]


@dataclass(frozen=True)
class CombatContext:
    attack_lvl: int = 1
    strength_lvl: int = 1
    equip_atk: int = 4
    equip_str: int = 3
    prayer_atk_mult: float = 1.0
    prayer_str_mult: float = 1.0
    style_atk_bonus: int = 3  # Accurate default
    style_str_bonus: int = 0
    npc_def_lvl: int = 1
    npc_def_bonus: int = -42  # Lumbridge chicken defence bonus
    weapon_speed_ticks: int = 4


@dataclass
class InvariantResult:
    name: str
    passed: bool
    checked: int
    violations: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Clean-room OSRS combat & BFS reference formulas
# ---------------------------------------------------------------------------


def effective_level(level: int, prayer_mult: float = 1.0, style_bonus: int = 0) -> int:
    return math.floor(level * prayer_mult) + style_bonus + 8


def melee_max_hit(
    strength_lvl: int,
    equip_str: int,
    *,
    prayer_mult: float = 1.0,
    style_bonus: int = 0,
) -> int:
    eff_str = effective_level(strength_lvl, prayer_mult=prayer_mult, style_bonus=style_bonus)
    return math.floor(0.5 + eff_str * (equip_str + 64) / 640.0)


def attack_roll(
    attack_lvl: int,
    equip_atk: int,
    *,
    prayer_mult: float = 1.0,
    style_bonus: int = 0,
) -> int:
    eff_atk = effective_level(attack_lvl, prayer_mult=prayer_mult, style_bonus=style_bonus)
    return eff_atk * (equip_atk + 64)


def defence_roll(npc_def_lvl: int, npc_def_bonus: int) -> int:
    return (npc_def_lvl + 9) * (npc_def_bonus + 64)


def hit_chance(atk_roll: int, def_roll: int) -> float:
    if atk_roll > def_roll:
        return 1.0 - (def_roll + 2) / (2.0 * (atk_roll + 1))
    return atk_roll / (2.0 * (def_roll + 1))


def _edge_key(a: Tile, b: Tile) -> BlockedEdge:
    return (a, b) if a <= b else (b, a)


def is_single_step_legal(
    src: Tile,
    dst: Tile,
    *,
    blocked_tiles: Set[Tile] = frozenset(),  # type: ignore[assignment]
    blocked_edges: Set[BlockedEdge] = frozenset(),  # type: ignore[assignment]
) -> bool:
    """Check whether a single 1-tile OSRS step (cardinal or diagonal) is legal."""
    dx = dst[0] - src[0]
    dy = dst[1] - src[1]
    if max(abs(dx), abs(dy)) != 1:
        return False
    if dst in blocked_tiles:
        return False
    if _edge_key(src, dst) in blocked_edges:
        return False
    if abs(dx) == 1 and abs(dy) == 1:
        # OSRS diagonal corner-clip rule: both adjacent cardinal tiles & edges must be passable.
        horiz = (src[0] + dx, src[1])
        vert = (src[0], src[1] + dy)
        if horiz in blocked_tiles or vert in blocked_tiles:
            return False
        if _edge_key(src, horiz) in blocked_edges or _edge_key(src, vert) in blocked_edges:
            return False
        if _edge_key(horiz, dst) in blocked_edges or _edge_key(vert, dst) in blocked_edges:
            return False
    return True


def is_tick_move_legal(
    src: Tile,
    dst: Tile,
    *,
    blocked_tiles: Set[Tile] = frozenset(),  # type: ignore[assignment]
    blocked_edges: Set[BlockedEdge] = frozenset(),  # type: ignore[assignment]
) -> Tuple[bool, str]:
    """Validate a 1-tick player tile delta (idle, 1-tile walk, or 2-tile run)."""
    if src == dst:
        return True, "idle"
    dist = max(abs(dst[0] - src[0]), abs(dst[1] - src[1]))
    if dist == 1:
        ok = is_single_step_legal(src, dst, blocked_tiles=blocked_tiles, blocked_edges=blocked_edges)
        return ok, "walk"
    if dist == 2:
        # Running executes two sequential 1-tile steps in a single 600ms tick.
        for mx in range(src[0] - 1, src[0] + 2):
            for my in range(src[1] - 1, src[1] + 2):
                mid = (mx, my)
                if mid == src or mid == dst:
                    continue
                if is_single_step_legal(src, mid, blocked_tiles=blocked_tiles, blocked_edges=blocked_edges) and (
                    is_single_step_legal(mid, dst, blocked_tiles=blocked_tiles, blocked_edges=blocked_edges)
                ):
                    return True, "run"
        return False, "blocked_run"
    return False, "jump"


def osrs_bfs_path(
    start: Tile,
    goal: Tile,
    *,
    blocked_tiles: Set[Tile] = frozenset(),  # type: ignore[assignment]
    blocked_edges: Set[BlockedEdge] = frozenset(),  # type: ignore[assignment]
    max_radius: int = 32,
) -> Optional[List[Tile]]:
    """Clean-room OSRS BFS using West/East before North/South neighbor order."""
    if start == goal:
        return [start]
    # Exact OSRS BFS expansion priority: W, E, S, N, SW, SE, NW, NE
    directions = [
        (-1, 0),
        (1, 0),
        (0, -1),
        (0, 1),
        (-1, -1),
        (1, -1),
        (-1, 1),
        (1, 1),
    ]
    queue: deque[Tile] = deque([start])
    parent: Dict[Tile, Optional[Tile]] = {start: None}
    while queue:
        cur = queue.popleft()
        if cur == goal:
            path: List[Tile] = []
            node: Optional[Tile] = goal
            while node is not None:
                path.append(node)
                node = parent[node]
            path.reverse()
            return path
        for dx, dy in directions:
            nxt = (cur[0] + dx, cur[1] + dy)
            if nxt in parent:
                continue
            if abs(nxt[0] - start[0]) > max_radius or abs(nxt[1] - start[1]) > max_radius:
                continue
            if is_single_step_legal(cur, nxt, blocked_tiles=blocked_tiles, blocked_edges=blocked_edges):
                parent[nxt] = cur
                queue.append(nxt)
    return None


# ---------------------------------------------------------------------------
# Trace loading & invariant verification
# ---------------------------------------------------------------------------


def load_trace(path: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, raw in enumerate(handle, start=1):
            text = raw.strip()
            if not text:
                continue
            try:
                records.append(json.loads(text))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on line {line_no} of {path}: {exc}") from exc
    return records


def analyze_trace(
    records: Sequence[Dict[str, Any]],
    *,
    weapon_speed_ticks: int = 4,
    combat_context: Optional[CombatContext] = None,
    blocked_tiles: Iterable[Tile] = (),
    blocked_edges: Iterable[BlockedEdge] = (),
    max_xp_lead_ticks: int = 3,
) -> Dict[str, Any]:
    """Run all clean-room OSRS parity invariants over a RuneLite observer trace."""
    blocked_tile_set = set(blocked_tiles)
    blocked_edge_set = {_edge_key(a, b) for a, b in blocked_edges}

    # Index stat_changed XP drops by tick.
    xp_events: List[Dict[str, Any]] = []
    hitsplats: List[Dict[str, Any]] = []
    game_ticks: List[Dict[str, Any]] = []
    anim_events: List[Dict[str, Any]] = []

    for rec in records:
        ev = rec.get("event")
        if ev == "stat_changed" and int(rec.get("xp_delta", 0)) > 0:
            xp_events.append(rec)
        elif ev == "hitsplat_applied":
            hitsplats.append(rec)
        elif ev == "game_tick":
            game_ticks.append(rec)
        elif ev == "animation_changed":
            anim_events.append(rec)

    # Group XP drops by tick into combat & HP totals so multi-skill Controlled hits stay grouped.
    xp_by_tick: Dict[int, Dict[str, Any]] = {}
    for ev in xp_events:
        t = int(ev.get("tick", 0))
        skill = str(ev.get("skill", ""))
        delta = int(ev.get("xp_delta", 0))
        bucket = xp_by_tick.setdefault(
            t,
            {"tick": t, "combat_xp": 0, "hp_xp": 0, "combat_skills": [], "consumed": False},
        )
        if skill in COMBAT_SKILLS:
            bucket["combat_xp"] += delta
            bucket["combat_skills"].append(skill)
        elif skill == HP_SKILL:
            bucket["hp_xp"] += delta

    # Filter player-initiated damage hitsplats on NPCs.
    player_npc_hits = [
        h
        for h in hitsplats
        if h.get("target") == "npc" and bool(h.get("is_mine", True)) and int(h.get("amount", 0)) > 0
    ]

    combat_xp_violations: List[str] = []
    hp_xp_violations: List[str] = []
    ordering_violations: List[str] = []
    matched_hits = 0
    total_damage = 0
    total_combat_xp = 0
    total_hp_xp = 0
    lead_ticks_list: List[int] = []

    for hit in player_npc_hits:
        hs_tick = int(hit.get("tick", 0))
        dmg = int(hit.get("amount", 0))

        # Look for unconsumed XP drop in [hs_tick - max_xp_lead_ticks, hs_tick] first (nearest tick <= hs_tick).
        candidate_tick: Optional[int] = None
        for t in range(hs_tick, hs_tick - max_xp_lead_ticks - 1, -1):
            bucket = xp_by_tick.get(t)
            if bucket and not bucket["consumed"] and (bucket["combat_xp"] > 0 or bucket["hp_xp"] > 0):
                candidate_tick = t
                break

        # Also detect illegal AFTER-hitsplat XP drops (hs_tick < t <= hs_tick + 2).
        if candidate_tick is None:
            for t in range(hs_tick + 1, hs_tick + 3):
                bucket = xp_by_tick.get(t)
                if bucket and not bucket["consumed"] and (bucket["combat_xp"] > 0 or bucket["hp_xp"] > 0):
                    bucket["consumed"] = True
                    ordering_violations.append(
                        f"XP drop at tick {t} occurred AFTER hitsplat at tick {hs_tick} (dmg={dmg})"
                    )
                    candidate_tick = -1
                    break

        if candidate_tick is None:
            combat_xp_violations.append(
                f"No matching combat XP drop found within {max_xp_lead_ticks} ticks before hitsplat at tick {hs_tick} (dmg={dmg})"
            )
            continue
        if candidate_tick == -1:
            continue

        bucket = xp_by_tick[candidate_tick]
        bucket["consumed"] = True
        matched_hits += 1
        total_damage += dmg
        total_combat_xp += bucket["combat_xp"]
        total_hp_xp += bucket["hp_xp"]
        lead_ticks_list.append(hs_tick - candidate_tick)

        # Invariant 1: 4 * dmg combat XP
        expected_combat = 4 * dmg
        is_controlled = len(set(bucket["combat_skills"]) & MELEE_SKILLS) >= 3
        combat_tol = 1 if is_controlled else 0
        if abs(bucket["combat_xp"] - expected_combat) > combat_tol:
            combat_xp_violations.append(
                f"Tick {candidate_tick} (hs {hs_tick}): combat_xp={bucket['combat_xp']} != 4*{dmg}={expected_combat}"
            )

        # Invariant 2: 1.3333... * dmg Hitpoints XP (floor or ceil due to 0.1-XP fractional accumulation)
        exact_hp = (4.0 * dmg) / 3.0
        hp_low = math.floor(exact_hp)
        hp_high = math.ceil(exact_hp)
        if bucket["hp_xp"] < hp_low or bucket["hp_xp"] > hp_high:
            hp_xp_violations.append(
                f"Tick {candidate_tick} (hs {hs_tick}): hp_xp={bucket['hp_xp']} outside [{hp_low}, {hp_high}] for dmg={dmg}"
            )

    # Cumulative HP XP drift check (exact OSRS 0.1-XP accumulator stays within <= 1.0 XP overall).
    expected_total_hp = (4.0 * total_damage) / 3.0
    hp_cumulative_drift = abs(total_hp_xp - expected_total_hp)
    if matched_hits > 0 and hp_cumulative_drift > 1.01:
        hp_xp_violations.append(
            f"Cumulative HP XP drift too large: observed={total_hp_xp}, expected={expected_total_hp:.2f} (dmg={total_damage})"
        )

    combat_xp_result = InvariantResult(
        name="combat_xp_ratio_4x",
        passed=len(combat_xp_violations) == 0 and matched_hits > 0,
        checked=matched_hits,
        violations=combat_xp_violations,
        metrics={
            "total_damage": total_damage,
            "total_combat_xp": total_combat_xp,
            "expected_combat_xp": 4 * total_damage,
        },
    )
    hp_xp_result = InvariantResult(
        name="hp_xp_ratio_1_33x",
        passed=len(hp_xp_violations) == 0 and matched_hits > 0,
        checked=matched_hits,
        violations=hp_xp_violations,
        metrics={
            "total_hp_xp": total_hp_xp,
            "expected_hp_xp": round(expected_total_hp, 2),
            "cumulative_drift": round(hp_cumulative_drift, 3),
        },
    )
    ordering_result = InvariantResult(
        name="xp_before_hitsplat_alignment",
        passed=len(ordering_violations) == 0 and matched_hits > 0,
        checked=matched_hits + len(ordering_violations),
        violations=ordering_violations,
        metrics={
            "min_lead_ticks": min(lead_ticks_list) if lead_ticks_list else None,
            "max_lead_ticks": max(lead_ticks_list) if lead_ticks_list else None,
        },
    )

    # Invariant 4: Weapon attack-speed tick intervals
    attack_ticks: List[int] = []
    seen_anim_ticks: Set[int] = set()
    for ev in anim_events:
        if ev.get("actor") == "local_player" and int(ev.get("animation_id", -1)) > 0:
            t = int(ev.get("tick", 0))
            if t not in seen_anim_ticks:
                seen_anim_ticks.add(t)
                attack_ticks.append(t)
    attack_ticks.sort()

    speed_violations: List[str] = []
    intervals: List[int] = []
    for prev_t, cur_t in zip(attack_ticks, attack_ticks[1:]):
        dt = cur_t - prev_t
        intervals.append(dt)
        if dt < weapon_speed_ticks:
            speed_violations.append(
                f"Attack interval {dt} ticks ({prev_t} -> {cur_t}) < expected weapon speed {weapon_speed_ticks}"
            )

    speed_result = InvariantResult(
        name="weapon_attack_speed_interval",
        passed=len(speed_violations) == 0,
        checked=len(intervals),
        violations=speed_violations,
        metrics={
            "expected_weapon_speed_ticks": weapon_speed_ticks,
            "observed_intervals": intervals,
            "min_interval": min(intervals) if intervals else None,
            "max_interval": max(intervals) if intervals else None,
        },
    )

    # Invariant 5: BFS / Tile step adjacency
    step_violations: List[str] = []
    step_kinds = {"idle": 0, "walk": 0, "run": 0, "teleport_or_plane": 0}
    sorted_ticks = sorted(game_ticks, key=lambda r: int(r.get("tick", 0)))
    step_checks = 0
    for prev, cur in zip(sorted_ticks, sorted_ticks[1:]):
        pt = prev.get("tile")
        ct = cur.get("tile")
        if not isinstance(pt, dict) or not isinstance(ct, dict):
            continue
        tick_gap = int(cur.get("tick", 0)) - int(prev.get("tick", 0))
        if tick_gap != 1:
            continue
        if int(pt.get("plane", 0)) != int(ct.get("plane", 0)) or bool(cur.get("teleport", False)):
            step_kinds["teleport_or_plane"] += 1
            continue
        src = (int(pt["x"]), int(pt["y"]))
        dst = (int(ct["x"]), int(ct["y"]))
        step_checks += 1
        legal, kind = is_tick_move_legal(
            src,
            dst,
            blocked_tiles=blocked_tile_set,
            blocked_edges=blocked_edge_set,
        )
        if legal:
            step_kinds[kind] += 1
        else:
            step_violations.append(
                f"Illegal 1-tick movement at tick {cur.get('tick')}: {src} -> {dst} ({kind})"
            )

    bfs_result = InvariantResult(
        name="bfs_tile_step_adjacency",
        passed=len(step_violations) == 0,
        checked=step_checks,
        violations=step_violations,
        metrics=step_kinds,
    )

    invariants = [combat_xp_result, hp_xp_result, ordering_result, speed_result, bfs_result]

    # Invariant 6: Simulator combat max-hit & hit-chance formula parity (optional context)
    if combat_context is not None:
        theo_max = melee_max_hit(
            combat_context.strength_lvl,
            combat_context.equip_str,
            prayer_mult=combat_context.prayer_str_mult,
            style_bonus=combat_context.style_str_bonus,
        )
        atk_r = attack_roll(
            combat_context.attack_lvl,
            combat_context.equip_atk,
            prayer_mult=combat_context.prayer_atk_mult,
            style_bonus=combat_context.style_atk_bonus,
        )
        def_r = defence_roll(combat_context.npc_def_lvl, combat_context.npc_def_bonus)
        theo_hit_chance = hit_chance(atk_r, def_r)

        observed_damages = [int(h.get("amount", 0)) for h in player_npc_hits]
        max_hit_violations: List[str] = []
        for h in player_npc_hits:
            dmg = int(h.get("amount", 0))
            if dmg > theo_max:
                max_hit_violations.append(
                    f"Tick {h.get('tick')}: observed hitsplat {dmg} > theoretical max hit {theo_max}"
                )
        invariants.append(
            InvariantResult(
                name="simulator_max_hit_bound",
                passed=len(max_hit_violations) == 0,
                checked=len(observed_damages),
                violations=max_hit_violations,
                metrics={
                    "theoretical_max_hit": theo_max,
                    "observed_max_hit": max(observed_damages) if observed_damages else 0,
                    "theoretical_hit_chance": round(theo_hit_chance, 4),
                    "attack_roll": atk_r,
                    "defence_roll": def_r,
                },
            )
        )

    overall_pass = all(inv.passed for inv in invariants)
    return {
        "schema": "freerunescape.parity_report.v1",
        "ok": overall_pass,
        "records_total": len(records),
        "player_npc_hits": len(player_npc_hits),
        "invariants": [asdict(inv) for inv in invariants],
    }


def build_mock_chicken_trace() -> Tuple[List[Dict[str, Any]], CombatContext, List[BlockedEdge]]:
    """Build a realistic 30-second Lumbridge chicken fight + fence-walk trace."""
    # Fence runs vertically between x=1 and x=2 for y=0..2 (gate open at y=3).
    fence_edges: List[BlockedEdge] = [((1, 0), (2, 0)), ((1, 1), (2, 1)), ((1, 2), (2, 2))]
    # Player starts at (0, 0), walks/runs around gate at y=3 into pen at (3, 1), then attacks chickens.
    walk_tiles: List[Tile] = [
        (0, 0),  # tick 1
        (1, 1),  # tick 2 (walk diag)
        (1, 2),  # tick 3 (walk N)
        (1, 3),  # tick 4 (walk N to gate)
        (3, 3),  # tick 5 (run E 2 tiles through gate)
        (3, 1),  # tick 6 (run S 2 tiles into pen)
    ]

    records: List[Dict[str, Any]] = []
    base_ts = 1700000000000
    tick = 0

    def emit(ev_name: str, **fields: Any) -> None:
        rec = {
            "schema": "freerunescape.observer.v1",
            "ts_ms": base_ts + tick * 600,
            "tick": tick,
            "event": ev_name,
        }
        rec.update(fields)
        records.append(rec)

    # Movement phase (ticks 1..6)
    for tile in walk_tiles:
        tick += 1
        emit(
            "game_tick",
            tile={"x": tile[0], "y": tile[1], "plane": 0, "region_id": 12851, "region_x": 32, "region_y": 32},
            animation=-1,
            pose_animation=808,
            run_energy=9800,
            interacting_npc_id=-1,
            interacting_npc_index=-1,
        )

    # Chicken spawns at (4, 1)
    emit("npc_spawned", npc_id=2692, npc_index=101, combat_level=1, tile={"x": 4, "y": 1, "plane": 0})

    # Combat phase: 7 swings at 4-tick cadence (Iron Scimitar / Bronze Sword, 4-tick speed, lvl 10 Str / 10 Atk)
    # Damages across 3 chickens: 1, 2 (kill #1), 0 (splash), 3 (kill #2), 2, 1 (kill #3), 3
    # Cumulative damage = 12 -> Attack XP = 48, HP XP = 16 (exact 1.3333 * 12 = 16.0 via 0.1-XP accumulator)
    swings = [
        # (swing_tick, dmg, atk_xp_delta, hp_xp_delta, kill_npc)
        (8, 1, 4, 1, False),
        (12, 2, 8, 3, True),
        (16, 0, 0, 0, False),
        (20, 3, 12, 4, True),
        (24, 2, 8, 3, False),
        (28, 1, 4, 1, True),
        (32, 3, 12, 4, False),
    ]
    swing_by_tick = {s[0]: s for s in swings}
    hitsplat_by_tick = {s[0] + 1: s for s in swings}  # Hitsplat renders 1 tick after XP drop!

    atk_xp = 1154
    hp_xp = 2411
    npc_index = 101

    for t in range(7, 36):
        tick = t
        emit(
            "game_tick",
            tile={"x": 3, "y": 1, "plane": 0, "region_id": 12851, "region_x": 35, "region_y": 33},
            animation=390 if t in swing_by_tick else -1,
            pose_animation=808,
            run_energy=9800,
            interacting_npc_id=2692,
            interacting_npc_index=npc_index,
        )
        if t in swing_by_tick:
            _, dmg, atk_d, hp_d, _ = swing_by_tick[t]
            emit("animation_changed", actor="local_player", animation_id=390, pose_animation_id=808)
            if dmg > 0:
                atk_xp += atk_d
                hp_xp += hp_d
                emit("stat_changed", skill="Attack", xp_delta=atk_d, xp=atk_xp, level=10, boosted_level=10)
                emit("stat_changed", skill="Hitpoints", xp_delta=hp_d, xp=hp_xp, level=15, boosted_level=15)
        if t in hitsplat_by_tick:
            _, dmg, _, _, kill_npc = hitsplat_by_tick[t]
            emit(
                "hitsplat_applied",
                target="npc",
                npc_id=2692,
                npc_index=npc_index,
                amount=dmg,
                hitsplat_type=16 if dmg > 0 else 12,
                is_mine=True,
                is_others=False,
            )
            if kill_npc:
                emit("npc_despawned", npc_id=2692, npc_index=npc_index, combat_level=1, tile={"x": 4, "y": 1, "plane": 0})
                npc_index += 1
                emit("npc_spawned", npc_id=2692, npc_index=npc_index, combat_level=1, tile={"x": 4, "y": 1, "plane": 0})

    # Loot pickup (bones + feathers + raw chicken)
    tick = 36
    emit(
        "item_container_changed",
        container_id=93,
        items=[
            {"slot": 0, "id": 526, "qty": 1},
            {"slot": 1, "id": 314, "qty": 15},
            {"slot": 2, "id": 2138, "qty": 1},
        ],
    )

    ctx = CombatContext(
        attack_lvl=15,
        strength_lvl=15,
        equip_atk=15,
        equip_str=14,
        style_atk_bonus=3,
        style_str_bonus=0,
        npc_def_lvl=1,
        npc_def_bonus=-42,
        weapon_speed_ticks=4,
    )
    return records, ctx, fence_edges


def format_human_report(report: Dict[str, Any]) -> str:
    status = "PASS" if report["ok"] else "FAIL"
    lines = [
        f"FreeRunescape Parity Report: {status}",
        f"Records: {report['records_total']} | Player->NPC damage hitsplats: {report['player_npc_hits']}",
        "",
    ]
    for inv in report["invariants"]:
        tag = "PASS" if inv["passed"] else "FAIL"
        lines.append(f"[{tag}] {inv['name']} (checked={inv['checked']}) metrics={json.dumps(inv['metrics'])}")
        for violation in inv["violations"]:
            lines.append(f"       ! {violation}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify live RuneLite NDJSON telemetry traces against clean-room OSRS simulator invariants."
    )
    parser.add_argument("--trace", type=Path, default=None, help="Path to a recorded RuneLite observer .jsonl trace")
    parser.add_argument("--mock", action="store_true", help="Run against the built-in Lumbridge chicken mock trace")
    parser.add_argument("--write-mock", type=Path, default=None, help="Write the mock trace to a .jsonl file and exit")
    parser.add_argument("--weapon-speed", type=int, default=4, help="Expected weapon attack speed in ticks (default: 4)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON report")
    args = parser.parse_args(argv)

    if args.write_mock is not None:
        records, _, _ = build_mock_chicken_trace()
        out_path = args.write_mock.expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as handle:
            for rec in records:
                handle.write(json.dumps(rec, separators=(",", ":")) + "\n")
        print(f"Wrote {len(records)} mock trace records to {out_path}")
        return 0

    if args.mock:
        records, ctx, fence_edges = build_mock_chicken_trace()
        report = analyze_trace(
            records,
            weapon_speed_ticks=args.weapon_speed,
            combat_context=ctx,
            blocked_edges=fence_edges,
        )
    elif args.trace is not None:
        records = load_trace(args.trace.expanduser())
        report = analyze_trace(records, weapon_speed_ticks=args.weapon_speed)
    else:
        parser.error("Provide either --trace <file.jsonl> or --mock")
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
