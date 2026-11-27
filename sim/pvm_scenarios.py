"""Clean-room deterministic PvM combat triangle scenarios & evaluator (v0.3).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Evaluates Ranged & Magic safespot kiting (16.16 DDA LoS/LoW + XP-before-hitsplat
+ distance-scaled projectile delays), 1-tick protection prayer flicking vs
exact OSRS prayer-drain resistance, and Shark + same-tick Karambwan combo-eating
against sustained boss bursts.

Uses compiled C11 ``ctypes`` bindings (``sim._c_kernel``) when available with
automatic pure-Python fallback. Strictly offline (``mock_mode=True``).
"""

from __future__ import annotations

import math
import random
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from ._c_kernel import CCollisionMap, CKernel, FrsFoodSpec, load_c_kernel
from .combat import (
    ANGLERFISH_FOOD,
    FIRE_STRIKE_SPELL,
    KARAMBWAN_FOOD,
    SHARK_FOOD,
    TRIDENT_SPELL,
    AttackType,
    FoodSpec,
    PrayerFlag,
    apply_eat_food,
    apply_prayer_damage,
    compute_effective_level,
    compute_magic_attack_roll,
    compute_magic_max_hit,
    compute_npc_defence_roll,
    compute_npc_magic_defence_roll,
    compute_prayer_drain_per_tick,
    compute_projectile_delay_ticks,
    compute_ranged_attack_roll,
    compute_ranged_max_hit,
    roll_combat_hit,
)
from .pathfinding import (
    NPC_SQ_BLOCKED,
    SQ_BLOCKED,
    CollisionFlag,
    Coord,
    TileMap,
    has_line_of_sight,
    has_line_of_walk,
)
from .region_loader import RegionData, build_mock_lumbridge_region


def _get_pvm_kernel(force_python: bool = False) -> Optional[CKernel]:
    if force_python:
        return None
    kernel = load_c_kernel()
    if kernel is not None and kernel.has_pvm_combat():
        return kernel
    return None


def _food_to_c_struct(food: FoodSpec) -> FrsFoodSpec:
    return FrsFoodSpec(
        heal_hp=int(food.heal_hp),
        eat_delay_ticks=int(food.eat_delay_ticks),
        is_karambwan=1 if food.is_karambwan else 0,
        allow_overheal=1 if food.allow_overheal else 0,
    )


def _normalize_attack_type(attack_type: Union[AttackType, int, str]) -> AttackType:
    if isinstance(attack_type, AttackType):
        return attack_type
    if isinstance(attack_type, str):
        norm = attack_type.strip().upper()
        if norm == "MELEE":
            return AttackType.MELEE
        if norm == "RANGED":
            return AttackType.RANGED
        if norm == "MAGIC":
            return AttackType.MAGIC
        raise ValueError(f"Unknown attack_type string: {attack_type!r}")
    return AttackType(int(attack_type))


def _chebyshev(a: Coord, b: Coord) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def _sign(v: int) -> int:
    if v > 0:
        return 1
    if v < 0:
        return -1
    return 0


def _build_default_safespot_map() -> Tuple[TileMap, Coord, Coord]:
    """Build a deterministic 20x16 river + low-fence safespot arena.

    Columns x=8..9 form an impassable river/low-railing barrier (LOC | WR_GRND,
    without VIS_LOC) so neither players nor melee NPCs can walk across, while
    16.16 DDA Line-of-Sight remains open and Line-of-Walk is blocked.
    """
    tmap = TileMap(20, 16)
    for y in range(16):
        for x in (8, 9):
            tmap.add_flag(x, y, CollisionFlag.LOC | CollisionFlag.WR_GRND)
    return tmap, (5, 8), (11, 8)


def _to_tilemap(region_or_map: Union[RegionData, TileMap]) -> TileMap:
    if isinstance(region_or_map, TileMap):
        return region_or_map
    if hasattr(region_or_map, "to_tilemap"):
        return region_or_map.to_tilemap()
    raise TypeError(f"Expected TileMap, RegionData, or None; got {type(region_or_map).__name__}")


def _make_c_colmap(kernel: Optional[CKernel], tmap: TileMap) -> Optional[CCollisionMap]:
    if kernel is None:
        return None
    cmap = kernel.colmap(tmap.width, tmap.height)
    dense = [0] * (tmap.width * tmap.height)
    for x in range(tmap.width):
        base = x * tmap.height
        for y in range(tmap.height):
            dense[base + y] = int(tmap.get_flags(x, y)) & 0xFFFFFFFF
    cmap.load_dense(dense)
    return cmap


def _greedy_npc_step(
    tmap: TileMap,
    cmap: Optional[CCollisionMap],
    npc_pos: Coord,
    target_pos: Coord,
) -> Coord:
    """Standard OSRS melee NPC greedy 1-tile chase (diagonal -> E/W -> N/S)."""
    nx, ny = npc_pos
    sx = _sign(target_pos[0] - nx)
    sy = _sign(target_pos[1] - ny)
    if sx == 0 and sy == 0:
        return npc_pos

    candidates: List[Tuple[int, int]] = []
    if sx != 0 and sy != 0:
        candidates.append((sx, sy))
    if sx != 0:
        candidates.append((sx, 0))
    if sy != 0:
        candidates.append((0, sy))

    for dx, dy in candidates:
        tx, ty = nx + dx, ny + dy
        if (tx, ty) == target_pos:
            continue
        can_step = (
            cmap.can_step_npc(nx, ny, dx, dy)
            if cmap is not None
            else tmap.can_step_npc(nx, ny, dx, dy)
        )
        if can_step:
            return (tx, ty)
    return npc_pos


def _npc_can_melee_player(
    tmap: TileMap,
    cmap: Optional[CCollisionMap],
    npc_pos: Coord,
    player_pos: Coord,
) -> bool:
    """Return True iff melee NPC is cardinally adjacent with an unblocked melee edge."""
    dx = player_pos[0] - npc_pos[0]
    dy = player_pos[1] - npc_pos[1]
    if abs(dx) + abs(dy) != 1:
        return False
    if cmap is not None:
        return cmap.can_step_npc(npc_pos[0], npc_pos[1], dx, dy)
    return tmap.can_step_npc(npc_pos[0], npc_pos[1], dx, dy)


def _greedy_trapped_safespot(
    tmap: TileMap,
    cmap: Optional[CCollisionMap],
    player_pos: Coord,
    npc_pos: Coord,
    *,
    max_steps: int = 16,
) -> bool:
    """Verify melee NPC cannot reach melee range of ``player_pos`` under greedy chase."""
    cur = npc_pos
    for _ in range(max_steps):
        if _npc_can_melee_player(tmap, cmap, cur, player_pos):
            return False
        nxt = _greedy_npc_step(tmap, cmap, cur, player_pos)
        if nxt == cur:
            return True
        cur = nxt
    return not _npc_can_melee_player(tmap, cmap, cur, player_pos)


def _find_verified_safespot_pair(
    tmap: TileMap,
    cmap: Optional[CCollisionMap],
    *,
    max_range: int = 7,
) -> Tuple[Coord, Coord]:
    """Discover a verified ``(player_pos, npc_pos)`` safespot pair on ``tmap``.

    Requires 16.16 DDA ``LoS == True``, ``LoW == False``, walkable endpoints,
    and greedy melee NPC trapped away from player melee reach.
    """
    w, h = tmap.width, tmap.height
    loc_flag = int(CollisionFlag.LOC)
    vis_loc_flag = int(CollisionFlag.VIS_LOC)
    block_all = int(CollisionFlag.BLOCK_ALL)
    walk_walls = 0x000000FF
    vis_walls = 0x0001FE00

    # Collect obstacle anchor tiles that block walk while allowing projectiles.
    anchors: List[Coord] = []
    for x in range(1, w - 1):
        for y in range(1, h - 1):
            f = int(tmap.get_flags(x, y))
            if f == 0 or (f & block_all) or (f & vis_loc_flag):
                continue
            has_low_obj = (f & loc_flag) != 0
            has_low_fence = (f & walk_walls) != 0 and (f & vis_walls) == 0
            if has_low_obj or has_low_fence:
                anchors.append((x, y))

    # Prefer distances in 4..max_range so projectile delay >= 2 ticks, then 2..3.
    preferred_dists = list(range(min(6, max_range), 3, -1)) + [3, 2]
    axes = ((1, 0), (0, 1), (-1, 0), (0, -1))

    for dist in preferred_dists:
        half_a = dist // 2
        half_b = dist - half_a
        for ax, ay in anchors:
            for dx, dy in axes:
                px, py = ax - dx * half_a, ay - dy * half_a
                nx, ny = ax + dx * half_b, ay + dy * half_b
                if not (tmap.in_bounds(px, py) and tmap.in_bounds(nx, ny)):
                    continue
                if (int(tmap.get_flags(px, py)) & SQ_BLOCKED) != 0:
                    continue
                if (int(tmap.get_flags(nx, ny)) & NPC_SQ_BLOCKED) != 0:
                    continue
                los = (
                    cmap.line_of_sight(px, py, nx, ny)
                    if cmap is not None
                    else has_line_of_sight(tmap, (px, py), (nx, ny))
                )
                if not los:
                    continue
                low = (
                    cmap.line_of_walk(px, py, nx, ny)
                    if cmap is not None
                    else has_line_of_walk(tmap, (px, py), (nx, ny))
                )
                if low:
                    continue
                if _greedy_trapped_safespot(tmap, cmap, (px, py), (nx, ny)):
                    return (px, py), (nx, ny)

    raise ValueError("No verified safespot pair (LoS=True, LoW=False, melee-blocked) found on map")


def run_safespot_kiting_scenario(
    region_or_map: Optional[Union[RegionData, TileMap]] = None,
    *,
    attack_type: Union[AttackType, int, str] = AttackType.RANGED,
    ticks: int = 120,
    seed: int = 42,
    force_python: bool = False,
) -> Dict[str, Any]:
    """Run deterministic Ranged or Magic safespot kiting over a river/fence barrier.

    Proves:
      - 16.16 DDA ``LoS == True`` and ``LoW == False`` across the barrier
      - Melee NPC is unable to reach melee range (``damage_taken == 0``)
      - XP is awarded on the exact swing tick ``T`` before the hitsplat lands on
        ``T + projectile_delay(attack_type, chebyshev_dist)``
      - Ranged/Magic agent kills the safespotted melee NPC deterministically
    """
    atype = _normalize_attack_type(attack_type)
    if atype not in (AttackType.RANGED, AttackType.MAGIC):
        raise ValueError("Safespot kiting scenario requires AttackType.RANGED or AttackType.MAGIC")

    ticks = max(20, int(ticks))
    kernel = _get_pvm_kernel(force_python=force_python)
    backend = "c11_ctypes" if kernel is not None else "python_fallback"

    if region_or_map is None:
        tmap, player_pos, npc_spawn = _build_default_safespot_map()
        map_source = "synthetic_river_safespot_20x16"
        cmap = _make_c_colmap(kernel, tmap)
    else:
        tmap = _to_tilemap(region_or_map)
        map_source = getattr(region_or_map, "region_key", f"tilemap_{tmap.width}x{tmap.height}")
        cmap = _make_c_colmap(kernel, tmap)
        weapon_range = TRIDENT_SPELL.range_tiles if atype is AttackType.MAGIC else 7
        player_pos, npc_spawn = _find_verified_safespot_pair(tmap, cmap, max_range=weapon_range)

    try:
        # Verify LoS and LoW (plus C11 vs Python parity when C11 is loaded)
        los_py = has_line_of_sight(tmap, player_pos, npc_spawn)
        low_py = has_line_of_walk(tmap, player_pos, npc_spawn)
        if cmap is not None:
            los_c = cmap.line_of_sight(player_pos[0], player_pos[1], npc_spawn[0], npc_spawn[1])
            low_c = cmap.line_of_walk(player_pos[0], player_pos[1], npc_spawn[0], npc_spawn[1])
            los_ok = los_c and (los_c == los_py)
            low_blocked = (not low_c) and (low_c == low_py)
        else:
            los_ok = los_py
            low_blocked = not low_py

        # Compute combat rolls using C11 when available, else Python fallback
        if atype is AttackType.RANGED:
            # Level 75 Ranged, rapid (+0 style), Rune Crossbow / MSB equivalent
            eff_rng = (
                kernel.combat_effective_level(75, 0, 1.0)
                if kernel is not None
                else compute_effective_level(75, 0, 1.0)
            )
            atk_roll = (
                kernel.combat_ranged_attack_roll(eff_rng, 95, 1.0)
                if kernel is not None
                else compute_ranged_attack_roll(eff_rng, 95, 1.0)
            )
            max_hit = (
                kernel.combat_ranged_max_hit(eff_rng, 75, 1.0)
                if kernel is not None
                else compute_ranged_max_hit(eff_rng, 75, 1.0)
            )
            def_roll = (
                kernel.combat_npc_defence_roll(40, 10)
                if kernel is not None
                else compute_npc_defence_roll(40, 10)
            )
            atk_speed = 4
        else:
            # Level 75 Magic with Trident of the seas + 10% occult damage boost
            eff_mag = (
                kernel.combat_effective_level(75, 0, 1.0)
                if kernel is not None
                else compute_effective_level(75, 0, 1.0)
            )
            atk_roll = (
                kernel.combat_magic_attack_roll(eff_mag, 70, 1.0)
                if kernel is not None
                else compute_magic_attack_roll(eff_mag, 70, 1.0)
            )
            max_hit = (
                kernel.combat_magic_max_hit(TRIDENT_SPELL.base_max_hit, 1.10)
                if kernel is not None
                else compute_magic_max_hit(TRIDENT_SPELL.base_max_hit, 1.10)
            )
            def_roll = (
                kernel.combat_npc_magic_defence_roll(35, 0)
                if kernel is not None
                else compute_npc_magic_defence_roll(35, 0)
            )
            atk_speed = TRIDENT_SPELL.attack_speed_ticks

        rng = random.Random(int(seed) ^ (0xA11CE if atype is AttackType.RANGED else 0xB0B5))

        npc_max_hp = 60
        npc_hp = npc_max_hp
        npc_alive = True
        npc_respawn_tick = -1
        npc_pos = npc_spawn
        npc_atk_cd = 0

        player_atk_cd = 0
        damage_taken = 0
        total_damage_dealt = 0
        swings = 0
        hits_landed = 0
        kills = 0
        xp_combat = 0.0
        xp_hitpoints = 0.0

        # Pending hitsplats: (land_tick, xp_tick, expected_delay, dmg)
        pending: List[Tuple[int, int, int, int]] = []
        delays_observed: List[int] = []
        hitsplat_events_verified = 0
        xp_before_hitsplat_ok = True

        for tick in range(ticks):
            # 1. Respawn NPC if timer elapsed
            if not npc_alive and tick >= npc_respawn_tick:
                npc_alive = True
                npc_hp = npc_max_hp
                npc_pos = npc_spawn
                npc_atk_cd = 0

            # 2. Resolve hitsplats landing on this tick
            still_pending: List[Tuple[int, int, int, int]] = []
            for land_t, xp_t, exp_delay, dmg in pending:
                if land_t == tick:
                    if land_t != xp_t + exp_delay or land_t <= xp_t:
                        xp_before_hitsplat_ok = False
                    hitsplat_events_verified += 1
                    if npc_alive and dmg > 0:
                        applied = min(npc_hp, dmg)
                        npc_hp -= applied
                        total_damage_dealt += applied
                        if npc_hp <= 0:
                            npc_alive = False
                            kills += 1
                            npc_respawn_tick = tick + 10
                else:
                    still_pending.append((land_t, xp_t, exp_delay, dmg))
            pending = still_pending

            # 3. Player ranged/magic attack if off cooldown and LoS open
            if player_atk_cd > 0:
                player_atk_cd -= 1
            if npc_alive and player_atk_cd == 0:
                cur_los = (
                    cmap.line_of_sight(player_pos[0], player_pos[1], npc_pos[0], npc_pos[1])
                    if cmap is not None
                    else has_line_of_sight(tmap, player_pos, npc_pos)
                )
                if cur_los:
                    dist = _chebyshev(player_pos, npc_pos)
                    delay = (
                        kernel.combat_projectile_delay_ticks(int(atype), dist)
                        if kernel is not None
                        else compute_projectile_delay_ticks(atype, dist)
                    )
                    landed, dmg = roll_combat_hit(rng, atk_roll, def_roll, max_hit)
                    swings += 1
                    if landed:
                        hits_landed += 1
                    # XP-before-hitsplat: award XP immediately on swing tick `tick`
                    if dmg > 0:
                        xp_combat += float(4 * dmg)
                        xp_hitpoints += round(dmg * 1.33, 2)
                    delays_observed.append(delay)
                    pending.append((tick + delay, tick, delay, dmg))
                    player_atk_cd = atk_speed

            # 4. Melee NPC greedy chase & retaliation attempt
            if npc_alive:
                if npc_atk_cd > 0:
                    npc_atk_cd -= 1
                if _npc_can_melee_player(tmap, cmap, npc_pos, player_pos):
                    if npc_atk_cd == 0:
                        landed_n, dmg_n = roll_combat_hit(rng, 12000, 4000, 12)
                        if landed_n:
                            damage_taken += dmg_n
                        npc_atk_cd = 4
                else:
                    npc_pos = _greedy_npc_step(tmap, cmap, npc_pos, player_pos)

        passed = (
            los_ok
            and low_blocked
            and damage_taken == 0
            and kills >= 1
            and total_damage_dealt > 0
            and xp_combat > 0.0
            and xp_before_hitsplat_ok
            and hitsplat_events_verified > 0
        )

        return {
            "scenario": "safespot_kiting",
            "attack_type": atype.name,
            "backend": backend,
            "map_source": map_source,
            "ticks": ticks,
            "seed": int(seed),
            "player_pos": list(player_pos),
            "npc_spawn": list(npc_spawn),
            "npc_final_pos": list(npc_pos),
            "distance_initial": _chebyshev(player_pos, npc_spawn),
            "los_verified": los_ok,
            "low_blocked": low_blocked,
            "max_hit": max_hit,
            "attack_roll": atk_roll,
            "npc_defence_roll": def_roll,
            "swings": swings,
            "hits_landed": hits_landed,
            "total_damage_dealt": total_damage_dealt,
            "damage_taken": damage_taken,
            "kills": kills,
            "xp_combat": round(xp_combat, 2),
            "xp_hitpoints": round(xp_hitpoints, 2),
            "projectile_delays_observed": sorted(set(delays_observed)),
            "hitsplat_events_verified": hitsplat_events_verified,
            "xp_before_hitsplat_verified": xp_before_hitsplat_ok,
            "pass": passed,
        }
    finally:
        if cmap is not None:
            cmap.close()


def run_prayer_flick_scenario(
    *,
    ticks: int = 200,
    prayer_level: int = 43,
    prayer_bonus: int = 10,
    flick_1tick: bool = True,
    seed: int = 42,
    force_python: bool = False,
) -> Dict[str, Any]:
    """Simulate 1-tick prayer flicking vs camping Protect from Melee against a melee boss.

    Proves:
      - 1-tick flicking blocks 100% of incoming PvM melee hits while draining 0.0 prayer points
      - Camping drains exact OSRS resistance ``12 / (60 + 2 * max(0, prayer_bonus))`` per tick
    """
    ticks = max(20, int(ticks))
    prayer_level = max(1, int(prayer_level))
    prayer_bonus = int(prayer_bonus)
    kernel = _get_pvm_kernel(force_python=force_python)
    backend = "c11_ctypes" if kernel is not None else "python_fallback"

    pray_flag = PrayerFlag.PROTECT_MELEE
    drain_per_tick = (
        kernel.combat_prayer_drain_per_tick(int(pray_flag), prayer_bonus)
        if kernel is not None
        else compute_prayer_drain_per_tick(pray_flag, prayer_bonus)
    )

    rng = random.Random(int(seed) ^ 0x9E3779B9)
    prayer_points = float(prayer_level)
    hp = 99
    boss_atk_roll = 20000
    player_def_roll = 5000
    boss_max_hit = 24
    boss_speed = 4

    boss_attacks = 0
    boss_hits_landed = 0
    hits_blocked = 0
    raw_damage_blocked = 0
    damage_taken = 0
    active_ticks = 0

    for tick in range(ticks):
        prayer_active = prayer_points > 0.0
        if prayer_active:
            active_ticks += 1
            if not flick_1tick:
                prayer_points = max(0.0, prayer_points - drain_per_tick)

        if tick % boss_speed == 0:
            boss_attacks += 1
            landed, raw_dmg = roll_combat_hit(rng, boss_atk_roll, player_def_roll, boss_max_hit)
            if landed and raw_dmg > 0:
                boss_hits_landed += 1
                active_mask = int(pray_flag) if prayer_active else int(PrayerFlag.NONE)
                mitigated = (
                    kernel.combat_apply_prayer_damage(
                        raw_dmg, int(AttackType.MELEE), active_mask, is_pvp=False
                    )
                    if kernel is not None
                    else apply_prayer_damage(raw_dmg, AttackType.MELEE, active_mask, is_pvp=False)
                )
                if mitigated == 0 and prayer_active:
                    hits_blocked += 1
                    raw_damage_blocked += raw_dmg
                else:
                    damage_taken += mitigated
                    hp = max(0, hp - mitigated)

    prayer_drained = round(float(prayer_level) - prayer_points, 6)
    expected_camp_drain = min(float(prayer_level), active_ticks * drain_per_tick)

    if flick_1tick:
        passed = (
            damage_taken == 0
            and prayer_drained == 0.0
            and boss_hits_landed > 0
            and hits_blocked == boss_hits_landed
            and raw_damage_blocked > 0
            and hp == 99
        )
    else:
        passed = (
            prayer_drained > 0.0
            and abs(prayer_drained - expected_camp_drain) < 1e-4
            and boss_hits_landed > 0
        )

    return {
        "scenario": "prayer_flick",
        "backend": backend,
        "flick_1tick": bool(flick_1tick),
        "ticks": ticks,
        "prayer_level": prayer_level,
        "prayer_bonus": prayer_bonus,
        "seed": int(seed),
        "drain_per_tick": round(drain_per_tick, 6),
        "prayer_points_start": float(prayer_level),
        "prayer_points_end": round(prayer_points, 6),
        "prayer_points_drained": prayer_drained,
        "boss_attacks": boss_attacks,
        "boss_hits_landed": boss_hits_landed,
        "hits_blocked": hits_blocked,
        "raw_damage_blocked": raw_damage_blocked,
        "damage_taken": damage_taken,
        "hp_end": hp,
        "survived": hp > 0,
        "pass": passed,
    }


def _eat_once(
    kernel: Optional[CKernel],
    current_hp: int,
    max_hp: int,
    food: FoodSpec,
) -> Tuple[int, int]:
    if kernel is not None:
        return kernel.combat_eat_food(current_hp, max_hp, _food_to_c_struct(food))
    return apply_eat_food(current_hp, max_hp, food)


def run_combo_eat_survival_scenario(
    *,
    ticks: int = 120,
    boss_max_hit: int = 28,
    seed: int = 42,
    force_python: bool = False,
) -> Dict[str, Any]:
    """Prove Shark (+20 HP, 3t) + same-tick Karambwan (+18 HP, 2t) = +38 HP survives boss bursts.

    Both fighters face the exact same deterministic boss burst stream (every 2 ticks,
    high accuracy, advantage-rolled hits capped at ``boss_max_hit`` so average incoming
    DPS lies strictly between Shark-only's 20 HP / 3t ceiling and Combo-eat's 38 HP / 3t).
    """
    ticks = max(40, int(ticks))
    boss_max_hit = max(16, int(boss_max_hit))
    max_hp = max(72, boss_max_hit * 2 + 16)
    kernel = _get_pvm_kernel(force_python=force_python)
    backend = "c11_ctypes" if kernel is not None else "python_fallback"

    # Generate one shared deterministic boss burst stream for controlled A/B comparison.
    rng = random.Random(int(seed) ^ 0xC0B0EA7)
    boss_stream: List[int] = [0] * ticks
    for t in range(ticks):
        if t % 2 == 0:
            # High-accuracy boss burst hit (two rolls max -> sustained ~9.3 HP/tick at max 28)
            landed, r1 = roll_combat_hit(rng, 32000, 2000, boss_max_hit)
            if landed:
                r2 = rng.randint(0, boss_max_hit)
                boss_stream[t] = max(r1, r2)

    def _simulate(allow_combo: bool) -> Dict[str, Any]:
        hp = max_hp
        eat_cd = 0
        sharks = 0
        karambwans = 0
        combo_eats = 0
        total_healed = 0
        max_single_tick_heal = 0
        total_delay_ticks = 0
        death_tick: Optional[int] = None

        for t in range(ticks):
            if eat_cd > 0:
                eat_cd -= 1

            # Incoming boss damage lands at start of tick
            dmg = boss_stream[t]
            if dmg > 0:
                hp -= dmg
                if hp <= 0:
                    hp = 0
                    death_tick = t
                    break

            # Reactive eating when off standard food cooldown
            if eat_cd == 0:
                healed_this_tick = 0
                if allow_combo and hp <= max_hp - 36:
                    # Same-tick Shark (+20 HP, 3t delay) + Karambwan (+18 HP, 2t delay)
                    hp_after_shark, d1 = _eat_once(kernel, hp, max_hp, SHARK_FOOD)
                    healed_this_tick += hp_after_shark - hp
                    hp = hp_after_shark
                    sharks += 1

                    hp_after_k, d2 = _eat_once(kernel, hp, max_hp, KARAMBWAN_FOOD)
                    healed_this_tick += hp_after_k - hp
                    hp = hp_after_k
                    karambwans += 1
                    combo_eats += 1
                    total_delay_ticks += d1 + d2
                    eat_cd = SHARK_FOOD.eat_delay_ticks
                elif hp <= max_hp - SHARK_FOOD.heal_hp:
                    hp_after_shark, d1 = _eat_once(kernel, hp, max_hp, SHARK_FOOD)
                    healed_this_tick += hp_after_shark - hp
                    hp = hp_after_shark
                    sharks += 1
                    total_delay_ticks += d1
                    eat_cd = SHARK_FOOD.eat_delay_ticks

                total_healed += healed_this_tick
                if healed_this_tick > max_single_tick_heal:
                    max_single_tick_heal = healed_this_tick

        return {
            "survived": death_tick is None and hp > 0,
            "death_tick": death_tick,
            "hp_end": hp,
            "sharks_eaten": sharks,
            "karambwans_eaten": karambwans,
            "combo_eats": combo_eats,
            "total_healed": total_healed,
            "max_single_tick_heal": max_single_tick_heal,
            "total_attack_delay_ticks": total_delay_ticks,
        }

    shark_only = _simulate(allow_combo=False)
    combo_eat = _simulate(allow_combo=True)

    passed = (
        combo_eat["survived"]
        and (not shark_only["survived"])
        and combo_eat["combo_eats"] > 0
        and combo_eat["max_single_tick_heal"] == (SHARK_FOOD.heal_hp + KARAMBWAN_FOOD.heal_hp)
        and shark_only["max_single_tick_heal"] <= SHARK_FOOD.heal_hp
    )

    return {
        "scenario": "combo_eat_survival",
        "backend": backend,
        "ticks": ticks,
        "boss_max_hit": boss_max_hit,
        "max_hp": max_hp,
        "seed": int(seed),
        "total_raw_boss_damage": sum(boss_stream),
        "shark_only": shark_only,
        "combo_eat": combo_eat,
        "shark_only_survived": shark_only["survived"],
        "combo_survived": combo_eat["survived"],
        "pass": passed,
    }


def verify_c11_python_pvm_parity(kernel: Optional[CKernel] = None) -> Dict[str, Any]:
    """Verify exact parity between C11 ``frs_combat_*`` and pure-Python PvM formulas."""
    if kernel is None:
        kernel = _get_pvm_kernel(force_python=False)
    if kernel is None:
        return {
            "c11_available": False,
            "checks_run": 0,
            "mismatches": [],
            "pass": True,
        }

    mismatches: List[str] = []
    checks = 0

    # 1. Ranged max hit & attack roll
    for eff in (1, 50, 99, 112, 120):
        for bonus in (-10, 0, 64, 105, 160):
            for mult in (1.0, 1.15, 1.2):
                checks += 2
                c_mh = kernel.combat_ranged_max_hit(eff, bonus, mult)
                p_mh = compute_ranged_max_hit(eff, bonus, mult)
                if c_mh != p_mh:
                    mismatches.append(f"ranged_max_hit({eff},{bonus},{mult}): C={c_mh} Py={p_mh}")
                c_ar = kernel.combat_ranged_attack_roll(eff, bonus, mult)
                p_ar = compute_ranged_attack_roll(eff, bonus, mult)
                if c_ar != p_ar:
                    mismatches.append(f"ranged_atk_roll({eff},{bonus},{mult}): C={c_ar} Py={p_ar}")

    # 2. Magic max hit, attack roll, NPC magic defence roll
    for base_mh in (0, FIRE_STRIKE_SPELL.base_max_hit, 20, TRIDENT_SPELL.base_max_hit, 35):
        for mult in (1.0, 1.1, 1.15, 1.25):
            checks += 1
            c_m = kernel.combat_magic_max_hit(base_mh, mult)
            p_m = compute_magic_max_hit(base_mh, mult)
            if c_m != p_m:
                mismatches.append(f"magic_max_hit({base_mh},{mult}): C={c_m} Py={p_m}")

    for eff in (1, 75, 99, 115):
        for bonus in (-20, 0, 50, 130):
            for mult in (1.0, 1.15, 1.2):
                checks += 1
                c_ma = kernel.combat_magic_attack_roll(eff, bonus, mult)
                p_ma = compute_magic_attack_roll(eff, bonus, mult)
                if c_ma != p_ma:
                    mismatches.append(f"magic_atk_roll({eff},{bonus},{mult}): C={c_ma} Py={p_ma}")

    for lvl in (0, 1, 50, 99, 250):
        for bonus in (-64, -20, 0, 40, 100):
            checks += 1
            c_md = kernel.combat_npc_magic_defence_roll(lvl, bonus)
            p_md = compute_npc_magic_defence_roll(lvl, bonus)
            if c_md != p_md:
                mismatches.append(f"npc_magic_def({lvl},{bonus}): C={c_md} Py={p_md}")

    # 3. Projectile delays
    for atype in (AttackType.MELEE, AttackType.RANGED, AttackType.MAGIC):
        for dist in (-2, 0, 1, 2, 3, 5, 6, 8, 10):
            checks += 1
            c_d = kernel.combat_projectile_delay_ticks(int(atype), dist)
            p_d = compute_projectile_delay_ticks(atype, dist)
            if c_d != p_d:
                mismatches.append(f"proj_delay({atype.name},{dist}): C={c_d} Py={p_d}")

    # 4. Protection prayers & drain per tick
    prayer_combos = (
        PrayerFlag.NONE,
        PrayerFlag.PROTECT_MELEE,
        PrayerFlag.PROTECT_MISSILES,
        PrayerFlag.PROTECT_MAGIC,
        PrayerFlag.PROTECT_MELEE | PrayerFlag.PIETY,
        PrayerFlag.PROTECT_MISSILES | PrayerFlag.RIGOUR,
        PrayerFlag.PROTECT_MAGIC | PrayerFlag.AUGURY,
        PrayerFlag.EAGLE_EYE | PrayerFlag.MYSTIC_MIGHT,
    )
    for flags in prayer_combos:
        for atype in (AttackType.MELEE, AttackType.RANGED, AttackType.MAGIC):
            for is_pvp in (False, True):
                for raw in (0, 1, 15, 28, 45):
                    checks += 1
                    c_pd = kernel.combat_apply_prayer_damage(raw, int(atype), int(flags), is_pvp)
                    p_pd = apply_prayer_damage(raw, atype, flags, is_pvp)
                    if c_pd != p_pd:
                        mismatches.append(
                            f"apply_prayer({raw},{atype.name},{int(flags)},{is_pvp}): C={c_pd} Py={p_pd}"
                        )
        for pbonus in (-5, 0, 10, 20, 35):
            checks += 1
            c_dr = kernel.combat_prayer_drain_per_tick(int(flags), pbonus)
            p_dr = compute_prayer_drain_per_tick(flags, pbonus)
            if not math.isclose(c_dr, p_dr, rel_tol=1e-12, abs_tol=1e-12):
                mismatches.append(f"prayer_drain({int(flags)},{pbonus}): C={c_dr} Py={p_dr}")

    # 5. Food eating & overheal
    for food in (SHARK_FOOD, KARAMBWAN_FOOD, ANGLERFISH_FOOD):
        c_food = _food_to_c_struct(food)
        for cur_hp, max_hp in ((10, 99), (85, 99), (99, 99), (115, 99), (30, 50)):
            checks += 1
            c_res = kernel.combat_eat_food(cur_hp, max_hp, c_food)
            p_res = apply_eat_food(cur_hp, max_hp, food)
            if c_res != p_res:
                mismatches.append(f"eat_food({food.name},{cur_hp},{max_hp}): C={c_res} Py={p_res}")

    return {
        "c11_available": True,
        "checks_run": checks,
        "mismatches": mismatches,
        "pass": len(mismatches) == 0,
    }


def run_pvm_eval_suite(seed: int = 42, *, force_python: bool = False) -> Dict[str, Any]:
    """Run all 3 PvM combat triangle scenarios + C11-vs-Python parity and return ``freerunescape.twin.v1`` verdict."""
    t0 = time.perf_counter()
    kernel = _get_pvm_kernel(force_python=force_python)
    backend = "c11_ctypes" if kernel is not None else "python_fallback"
    target = "c11-kernel" if kernel is not None else "python-fallback"

    diagnostics: List[Dict[str, Any]] = []

    p0 = time.perf_counter()
    parity = verify_c11_python_pvm_parity(kernel=kernel)
    parity_ms = round((time.perf_counter() - p0) * 1000.0, 4)

    p1 = time.perf_counter()
    ranged_res = run_safespot_kiting_scenario(
        None, attack_type=AttackType.RANGED, ticks=120, seed=seed, force_python=force_python
    )
    lumbridge_region = build_mock_lumbridge_region()
    magic_res = run_safespot_kiting_scenario(
        lumbridge_region, attack_type=AttackType.MAGIC, ticks=120, seed=seed, force_python=force_python
    )
    safespot_ms = round((time.perf_counter() - p1) * 1000.0, 4)

    p2 = time.perf_counter()
    flick_res = run_prayer_flick_scenario(
        ticks=200, prayer_level=43, prayer_bonus=10, flick_1tick=True, seed=seed, force_python=force_python
    )
    camp_res = run_prayer_flick_scenario(
        ticks=200, prayer_level=43, prayer_bonus=10, flick_1tick=False, seed=seed, force_python=force_python
    )
    prayer_ms = round((time.perf_counter() - p2) * 1000.0, 4)

    p3 = time.perf_counter()
    combo_res = run_combo_eat_survival_scenario(
        ticks=120, boss_max_hit=28, seed=seed, force_python=force_python
    )
    combo_ms = round((time.perf_counter() - p3) * 1000.0, 4)

    parity_ok = bool(parity["pass"])
    ranged_ok = bool(ranged_res["pass"])
    magic_ok = bool(magic_res["pass"])
    flick_ok = bool(flick_res["pass"])
    camp_ok = bool(camp_res["pass"]) and (
        camp_res["prayer_points_drained"] > flick_res["prayer_points_drained"]
    )
    combo_ok = bool(combo_res["pass"])

    if not parity_ok:
        diagnostics.append(
            {
                "code": "PVM_PARITY_MISMATCH",
                "severity": "error",
                "field": "parity",
                "message": f"{len(parity['mismatches'])} C11 vs Python formula mismatches",
            }
        )
    if not ranged_ok:
        diagnostics.append(
            {
                "code": "SAFESPOT_RANGED_FAIL",
                "severity": "error",
                "field": "safespot_ranged",
                "message": "Ranged safespot kiting failed zero-damage or kill invariant",
            }
        )
    if not magic_ok:
        diagnostics.append(
            {
                "code": "SAFESPOT_MAGIC_FAIL",
                "severity": "error",
                "field": "safespot_magic",
                "message": "Magic safespot kiting on Lumbridge Courtyard failed invariant",
            }
        )
    if not (flick_ok and camp_ok):
        diagnostics.append(
            {
                "code": "PRAYER_FLICK_FAIL",
                "severity": "error",
                "field": "prayer_flick",
                "message": "1-tick prayer flicking or camping drain resistance check failed",
            }
        )
    if not combo_ok:
        diagnostics.append(
            {
                "code": "COMBO_EAT_FAIL",
                "severity": "error",
                "field": "combo_eat",
                "message": "Shark+Karambwan combo-eat survival check failed",
            }
        )

    all_checks = (parity_ok, ranged_ok, magic_ok, flick_ok, camp_ok, combo_ok)
    passed = all(all_checks)
    if passed:
        reward = 1.0
        fault_reason = None
    else:
        failed_frac = sum(1 for ok in all_checks if not ok) / float(len(all_checks))
        reward = round(-max(0.1, min(1.0, failed_frac)), 4)
        fault_reason = "; ".join(d["message"] for d in diagnostics) or "pvm-eval failed"

    eval_ms = round((time.perf_counter() - t0) * 1000.0, 4)

    return {
        "schema_version": "freerunescape.twin.v1",
        "domain": "pvm-eval",
        "target": target,
        "workload": f"pvm-combat-triangle-v03-seed{int(seed)}",
        "mock_mode": True,
        "pass": passed,
        "reward": reward,
        "fault_reason": fault_reason,
        "eval_ms": eval_ms,
        "checks": {
            "backend": backend,
            "c11_available": parity["c11_available"],
            "c11_python_formula_parity": parity_ok,
            "parity_checks_run": parity["checks_run"],
            "ranged_safespot_pass": ranged_ok,
            "magic_safespot_pass": magic_ok,
            "prayer_flick_pass": flick_ok,
            "prayer_camp_drain_pass": camp_ok,
            "combo_eat_survival_pass": combo_ok,
        },
        "pillars": {
            "formula_parity": {
                "pass": parity_ok,
                "eval_ms": parity_ms,
                "detail": {
                    "c11_available": parity["c11_available"],
                    "checks_run": parity["checks_run"],
                    "mismatch_count": len(parity["mismatches"]),
                },
                "error": None if parity_ok else str(parity["mismatches"][:3]),
            },
            "safespot_kiting": {
                "pass": ranged_ok and magic_ok,
                "eval_ms": safespot_ms,
                "detail": {
                    "ranged_kills": ranged_res["kills"],
                    "ranged_damage_taken": ranged_res["damage_taken"],
                    "ranged_delays": ranged_res["projectile_delays_observed"],
                    "magic_kills": magic_res["kills"],
                    "magic_damage_taken": magic_res["damage_taken"],
                    "magic_delays": magic_res["projectile_delays_observed"],
                },
                "error": None if (ranged_ok and magic_ok) else "safespot invariant failure",
            },
            "prayer_flicking": {
                "pass": flick_ok and camp_ok,
                "eval_ms": prayer_ms,
                "detail": {
                    "flick_damage_taken": flick_res["damage_taken"],
                    "flick_prayer_drained": flick_res["prayer_points_drained"],
                    "flick_raw_blocked": flick_res["raw_damage_blocked"],
                    "camp_prayer_drained": camp_res["prayer_points_drained"],
                    "drain_per_tick": flick_res["drain_per_tick"],
                },
                "error": None if (flick_ok and camp_ok) else "prayer flick invariant failure",
            },
            "combo_eat_survival": {
                "pass": combo_ok,
                "eval_ms": combo_ms,
                "detail": {
                    "combo_survived": combo_res["combo_survived"],
                    "shark_only_survived": combo_res["shark_only_survived"],
                    "shark_only_death_tick": combo_res["shark_only"]["death_tick"],
                    "combo_max_single_tick_heal": combo_res["combo_eat"]["max_single_tick_heal"],
                    "combo_eats": combo_res["combo_eat"]["combo_eats"],
                },
                "error": None if combo_ok else "combo-eat invariant failure",
            },
        },
        "metrics": {
            "backend": backend,
            "seed": int(seed),
            "parity": parity,
            "safespot_ranged": ranged_res,
            "safespot_magic": magic_res,
            "prayer_flick": flick_res,
            "prayer_camp": camp_res,
            "combo_eat_survival": combo_res,
        },
        "diagnostics": diagnostics,
    }
