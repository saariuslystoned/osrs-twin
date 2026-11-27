"""Clean-room 600ms-tick movement-continuity simulator, lookahead tuner & RL micro-benchmark.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Simulates OSRS hop-based continuous movement over either a real OpenRS2 Atlas
SQLite collision database (read-only) or a built-in deterministic synthetic mock
Atlas (offline default, ``mock_mode=1``). Zero third-party dependencies (Python
3.12+ stdlib; optional NumPy acceleration for the ``OSRSVecEnv`` micro-policy
benchmark via ``sim.rl_train``).
"""

from __future__ import annotations

import ctypes
import heapq
import json
import math
import random
import sqlite3
import struct
import tempfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .pathfinding import (
    OSRS_BFS_DIRS,
    PL_WALK_E,
    PL_WALK_N,
    PL_WALK_NE,
    PL_WALK_NW,
    PL_WALK_S,
    PL_WALK_SE,
    PL_WALK_SW,
    PL_WALK_W,
    SQ_BLOCKED,
    CollisionFlag,
    TileMap,
)

TICK_MS = 600
TICK_SECONDS = 0.6

LOOKAHEAD_PROFILE_SCHEMA = "freerunescape.lookahead_profile.v1"
VERDICT_SCHEMA_VERSION = "freerunescape.twin.v1"

DEFAULT_LEAD_TILES: Tuple[int, ...] = (2, 3, 4, 5, 6, 7, 8)
DEFAULT_HOP_TILES: Tuple[int, ...] = (10, 12, 14)
DEFAULT_LATENCIES_MS: Tuple[int, ...] = (150, 400, 800)
STOP_AND_GO_LATENCY_MS = 4000
STOP_AND_GO_HOP_TILES = 12

# Bit masks for source-tile wall exit checks (bits 0..7 in include/freerunescape.h)
_W_NW = int(CollisionFlag.W_NW)
_W_N = int(CollisionFlag.W_N)
_W_NE = int(CollisionFlag.W_NE)
_W_E = int(CollisionFlag.W_E)
_W_SE = int(CollisionFlag.W_SE)
_W_S = int(CollisionFlag.W_S)
_W_SW = int(CollisionFlag.W_SW)
_W_W = int(CollisionFlag.W_W)
_BLOCK_ALL = int(CollisionFlag.BLOCK_ALL)

Coord2D = Tuple[int, int]
Coord3D = Tuple[int, int, int]


@dataclass(frozen=True)
class QuestLeg:
    """Named point-to-point navigation leg on a single plane."""

    name: str
    start: Coord3D
    end: Coord3D


# Canonical F2P quest navigation legs across Lumbridge, Draynor, Wizards' Tower,
# Varrock, Grand Exchange, and Falador (all on plane 0).
F2P_QUEST_LEGS: Tuple[QuestLeg, ...] = (
    QuestLeg("lumbridge->draynor", (3222, 3218, 0), (3093, 3244, 0)),
    QuestLeg("lumbridge->wizards_tower", (3222, 3218, 0), (3109, 3168, 0)),
    QuestLeg("lumbridge->varrock", (3222, 3218, 0), (3213, 3424, 0)),
    QuestLeg("varrock->grand_exchange", (3213, 3424, 0), (3165, 3487, 0)),
    QuestLeg("falador->draynor", (2965, 3379, 0), (3093, 3244, 0)),
)

# Deterministic offline mock quest legs on MockCollisionGrid (192x128 tiles).
MOCK_QUEST_LEGS: Tuple[QuestLeg, ...] = (
    QuestLeg("mock_courtyard->mock_west_road", (168, 30, 0), (18, 96, 0)),
    QuestLeg("mock_south_bridge->mock_north_gate", (24, 16, 0), (170, 110, 0)),
    QuestLeg("mock_east_plaza->mock_market", (174, 108, 0), (32, 26, 0)),
)


# =============================================================================
# Collision Grid Backends (Read-Only OpenRS2 Atlas SQLite & Built-In Mock)
# =============================================================================


class BaseCollisionGrid:
    """Minimal 32-bit OSRS player-walk collision grid with A* pathfinding."""

    source_name: str = "base"

    def get_flag(self, x: int, y: int, plane: int = 0) -> int:
        raise NotImplementedError

    def nearest_walkable(self, x: int, y: int, plane: int = 0, max_radius: int = 8) -> Coord2D:
        if (self.get_flag(x, y, plane) & SQ_BLOCKED) == 0:
            return (x, y)
        for r in range(1, max_radius + 1):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if abs(dx) != r and abs(dy) != r:
                        continue
                    if (self.get_flag(x + dx, y + dy, plane) & SQ_BLOCKED) == 0:
                        return (x + dx, y + dy)
        return (x, y)

    def can_step_player(self, x: int, y: int, dx: int, dy: int, plane: int = 0) -> bool:
        """Exact 32-bit OSRS player movement check matching ``sim.pathfinding.TileMap``."""
        src = self.get_flag(x, y, plane)
        dst = self.get_flag(x + dx, y + dy, plane)

        if dx == -1 and dy == 0:
            return (dst & PL_WALK_E) == 0 and (src & _W_W) == 0
        if dx == 1 and dy == 0:
            return (dst & PL_WALK_W) == 0 and (src & _W_E) == 0
        if dx == 0 and dy == -1:
            return (dst & PL_WALK_N) == 0 and (src & _W_S) == 0
        if dx == 0 and dy == 1:
            return (dst & PL_WALK_S) == 0 and (src & _W_N) == 0

        sx_f = self.get_flag(x + dx, y, plane)
        sy_f = self.get_flag(x, y + dy, plane)
        if dx == -1 and dy == -1:
            return (
                (dst & PL_WALK_NE) == 0
                and (sx_f & PL_WALK_E) == 0
                and (sy_f & PL_WALK_N) == 0
                and (src & (_W_W | _W_S | _W_SW)) == 0
                and (sx_f & _W_S) == 0
                and (sy_f & _W_W) == 0
            )
        if dx == 1 and dy == -1:
            return (
                (dst & PL_WALK_NW) == 0
                and (sx_f & PL_WALK_W) == 0
                and (sy_f & PL_WALK_N) == 0
                and (src & (_W_E | _W_S | _W_SE)) == 0
                and (sx_f & _W_S) == 0
                and (sy_f & _W_E) == 0
            )
        if dx == -1 and dy == 1:
            return (
                (dst & PL_WALK_SE) == 0
                and (sx_f & PL_WALK_E) == 0
                and (sy_f & PL_WALK_S) == 0
                and (src & (_W_W | _W_N | _W_NW)) == 0
                and (sx_f & _W_N) == 0
                and (sy_f & _W_W) == 0
            )
        # NE (dx == 1, dy == 1)
        return (
            (dst & PL_WALK_SW) == 0
            and (sx_f & PL_WALK_W) == 0
            and (sy_f & PL_WALK_S) == 0
            and (src & (_W_E | _W_N | _W_NE)) == 0
            and (sx_f & _W_N) == 0
            and (sy_f & _W_E) == 0
        )

    def find_path(
        self,
        start: Coord2D,
        goal: Coord2D,
        *,
        plane: int = 0,
        max_nodes: int = 80_000,
    ) -> List[Coord2D]:
        """Exact shortest 8-directional OSRS tile path via Chebyshev-admissible A*."""
        sx, sy = self.nearest_walkable(int(start[0]), int(start[1]), plane)
        gx, gy = self.nearest_walkable(int(goal[0]), int(goal[1]), plane)
        s_pt = (sx, sy)
        g_pt = (gx, gy)
        if s_pt == g_pt:
            return []

        h0 = max(abs(gx - sx), abs(gy - sy))
        pq: List[Tuple[int, int, int, Coord2D]] = [(h0, 0, 0, s_pt)]
        g_score: Dict[Coord2D, int] = {s_pt: 0}
        parent: Dict[Coord2D, Optional[Coord2D]] = {s_pt: None}
        explored = 0
        tie_counter = 0

        while pq and explored < max_nodes:
            _, g_cur, _, cur = heapq.heappop(pq)
            if g_cur > g_score.get(cur, 1 << 30):
                continue
            if cur == g_pt:
                out: List[Coord2D] = []
                node: Optional[Coord2D] = cur
                while node is not None and node != s_pt:
                    out.append(node)
                    node = parent[node]
                out.reverse()
                return out

            explored += 1
            cx, cy = cur
            ng = g_cur + 1
            for dx, dy in OSRS_BFS_DIRS:
                nxt = (cx + dx, cy + dy)
                if ng < g_score.get(nxt, 1 << 30) and self.can_step_player(cx, cy, dx, dy, plane):
                    g_score[nxt] = ng
                    parent[nxt] = cur
                    tie_counter += 1
                    h = max(abs(gx - nxt[0]), abs(gy - nxt[1]))
                    heapq.heappush(pq, (ng + h, ng, tie_counter, nxt))

        return []

    def close(self) -> None:
        return None


class AtlasCollisionGrid(BaseCollisionGrid):
    """Read-only lazy-loading 64x64 region collision grid over OpenRS2 ``atlas.sqlite``."""

    source_name = "openrs2_atlas_sqlite"

    def __init__(self, db_path: Union[str, Path]) -> None:
        self.db_path = Path(db_path)
        if not self.db_path.is_file():
            raise FileNotFoundError(f"Atlas SQLite database not found: {self.db_path}")
        self._conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        self._cache: Dict[Tuple[int, int, int], Optional[Tuple[int, ...]]] = {}

    def _load_region(self, rx: int, rz: int, plane: int) -> Optional[Tuple[int, ...]]:
        key = (rx, rz, plane)
        if key in self._cache:
            return self._cache[key]
        rid = ((rx & 0xFF) << 8) | (rz & 0xFF)
        row = self._conn.execute(
            "SELECT col_flags_zlib FROM regions WHERE region_id = ? AND plane = ?",
            (rid, int(plane)),
        ).fetchone()
        if row is None or row[0] is None:
            self._cache[key] = None
            return None
        flags = struct.unpack("<4096I", zlib.decompress(row[0]))
        self._cache[key] = flags
        return flags

    def get_flag(self, x: int, y: int, plane: int = 0) -> int:
        rx, rz = x >> 6, y >> 6
        flags = self._load_region(rx, rz, plane)
        if flags is None:
            return _BLOCK_ALL
        return flags[(x & 63) * 64 + (y & 63)]

    def loaded_region_count(self) -> int:
        return sum(1 for v in self._cache.values() if v is not None)

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass


class MockCollisionGrid(BaseCollisionGrid):
    """Deterministic clean-room 192x128 synthetic Atlas map (walls, river/bridge, fences)."""

    source_name = "mock_atlas"

    def __init__(self, width: int = 192, height: int = 128) -> None:
        self.width = int(width)
        self.height = int(height)
        tm = TileMap(self.width, self.height)

        # River running vertically along x = 94..98 with two bridges (y = 42..46 and y = 84..88)
        for y in range(self.height):
            if (42 <= y <= 46) or (84 <= y <= 88):
                continue
            for rx in range(94, 99):
                tm.add_flag(rx, y, CollisionFlag.WR_GRND)

        # Courtyard wall enclosure around (136..176, 18..56) with west and north openings
        for x in range(136, 177):
            if not (152 <= x <= 156):
                tm.add_edge_wall(x, 56, "N", blocks_projectile=True)
            tm.add_edge_wall(x, 18, "S", blocks_projectile=True)
        for y in range(18, 57):
            if not (34 <= y <= 38):
                tm.add_edge_wall(136, y, "W", blocks_projectile=True)
            tm.add_edge_wall(176, y, "E", blocks_projectile=True)

        # Western village fence + scattered trees/rocks
        tm.add_fence_rect(44, 52, 68, 72, blocks_projectile=False)
        for ox, oy in (
            (116, 40), (117, 40), (116, 41),
            (122, 74), (123, 74), (122, 75),
            (78, 36), (79, 36), (80, 36),
            (58, 92), (59, 92), (60, 93),
            (148, 86), (149, 86), (150, 86),
        ):
            tm.set_solid_object(ox, oy, blocks_projectile=True)

        self._tm = tm

    def get_flag(self, x: int, y: int, plane: int = 0) -> int:
        if plane != 0 or not self._tm.in_bounds(x, y):
            return _BLOCK_ALL
        return self._tm.get_flags(x, y)


def _synthetic_chebyshev_path(start: Coord2D, end: Coord2D) -> List[Coord2D]:
    """Build a collision-free shortest 8-directional tile path between two coordinates."""
    cx, cy = int(start[0]), int(start[1])
    gx, gy = int(end[0]), int(end[1])
    path: List[Coord2D] = []
    while cx != gx or cy != gy:
        dx = 1 if gx > cx else (-1 if gx < cx else 0)
        dy = 1 if gy > cy else (-1 if gy < cy else 0)
        cx += dx
        cy += dy
        path.append((cx, cy))
    return path


# =============================================================================
# 600ms-Tick Continuous Movement & Lookahead Simulator
# =============================================================================


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (max(0.0, min(100.0, pct)) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(ordered[lo])
    frac = pos - lo
    return float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac)


def _sample_click_delay_ticks(latency_ms: float, rng: random.Random) -> int:
    """Convert RPC/click/LLM latency into server ticks until the walk packet applies.

    Models the real OSRS + external-bridge pipeline:
      1. Asynchronous observation phase within a 600ms server tick: uniform [100, 500] ms
         (300ms mean half-tick poll phase).
      2. Client frame & server walk-packet queue margin: 150 ms.
      3. Realistic right-skewed RPC/click latency jitter: 85% in [0.85, 1.15]x nominal,
         15% tail spike in [1.35, 1.95]x nominal.
      4. Server next-tick packet processing: packets arriving during (T*600, (T+1)*600]
         execute at the start of tick T+1, so ``delay_ticks = floor(total_ms / 600) + 1``.
    """
    obs_phase_ms = rng.uniform(100.0, 500.0)
    client_queue_ms = 150.0
    if rng.random() < 0.85:
        mult = rng.uniform(0.85, 1.15)
    else:
        mult = rng.uniform(1.35, 1.95)
    total_ms = obs_phase_ms + client_queue_ms + max(0.0, float(latency_ms)) * mult
    return max(1, int(math.floor(total_ms / float(TICK_MS))) + 1)


def _choose_minimap_hop_target(
    full_path: Sequence[Coord2D],
    cur_idx: int,
    hop_len: int,
) -> int:
    """Pick the farthest route index within OSRS minimap Chebyshev radius ``hop_len``."""
    goal_idx = len(full_path) - 1
    if cur_idx < 0:
        return min(hop_len - 1, goal_idx)
    cx, cy = full_path[cur_idx]
    upper = min(goal_idx, cur_idx + hop_len + 4)
    best = min(goal_idx, cur_idx + 1)
    for idx in range(cur_idx + 1, upper + 1):
        px, py = full_path[idx]
        if max(abs(px - cx), abs(py - cy)) <= hop_len:
            best = idx
    return best


def simulate_leg_movement(
    full_path: Sequence[Coord2D],
    *,
    lead_tiles: int = 5,
    hop_tiles: int = 12,
    latency_ms: float = 400.0,
    running: bool = True,
    seed: int = 42,
    leg_name: str = "leg",
) -> Dict[str, Any]:
    """Simulate 600ms-tick hop-based navigation with pre-arrival lookahead or stop-and-go.

    Parameters
    ----------
    full_path:
        Ordered list of collision-valid tiles from start (exclusive) to goal (inclusive).
    lead_tiles:
        Pre-arrival re-click threshold. ``0`` models stop-and-go arrival wait (re-click
        triggers only once ``dest_remaining == 0``). ``> 0`` triggers the next hop click
        as soon as ``dest_remaining <= lead_tiles``.
    hop_tiles:
        Maximum minimap click hop length ahead of the player's current route index.
    latency_ms:
        Nominal round-trip click/RPC (or LLM turn) latency in milliseconds.
    running:
        ``True`` = 2 tiles/tick (run); ``False`` = 1 tile/tick (walk).
    seed:
        Deterministic PRNG seed for tick-phase & latency jitter sampling.
    """
    path_len = len(full_path)
    speed = 2 if running else 1
    hop_len = max(1, int(hop_tiles))
    lead = max(0, int(lead_tiles))
    optimal_ticks = math.ceil(path_len / float(speed)) if path_len > 0 else 0
    optimal_s = round(optimal_ticks * TICK_SECONDS, 3)

    if path_len == 0:
        return {
            "leg": leg_name,
            "path_tiles": 0,
            "running": bool(running),
            "speed_tiles_per_tick": speed,
            "lead_tiles": lead,
            "hop_tiles": hop_len,
            "latency_ms": float(latency_ms),
            "moving_ticks": 0,
            "idle_ticks": 0,
            "total_ticks": 0,
            "moving_ratio": 1.0,
            "stops_gt1s": 0,
            "inter_hop_gap_p50_s": 0.0,
            "inter_hop_gap_max_s": 0.0,
            "total_s": 0.0,
            "optimal_s": 0.0,
            "efficiency_pct": 100.0,
            "clicks_issued": 0,
            "hops_completed": 0,
        }

    rng = random.Random(seed)
    goal_idx = path_len - 1
    # cur_idx = -1 means standing on the start tile before full_path[0].
    cur_idx = -1

    # Issue the initial walk click at t=0 -> player starts moving on tick 1 with hop 0.
    active_target_idx = _choose_minimap_hop_target(full_path, cur_idx, hop_len)
    clicks_issued = 1
    hops_completed = 0

    # Pending in-flight click: (apply_tick, target_idx)
    pending_click: Optional[Tuple[int, int]] = None

    tick = 0
    moving_ticks = 0
    idle_ticks = 0
    current_idle_run = 0
    inter_hop_gaps_s: List[float] = []
    idle_episodes_s: List[float] = []
    # Track whether we have already waited at least 1 hop transition
    hop_transition_idle_ticks = 0
    awaiting_next_hop_motion = False

    max_ticks = max(500, optimal_ticks * 25 + 200)

    while cur_idx < goal_idx and tick < max_ticks:
        tick += 1

        # 1. Server processes any walk click arriving on or before this tick.
        if pending_click is not None and tick >= pending_click[0]:
            _, new_target = pending_click
            pending_click = None
            if new_target > active_target_idx:
                active_target_idx = new_target
            hops_completed += 1
            if awaiting_next_hop_motion:
                inter_hop_gaps_s.append(round(hop_transition_idle_ticks * TICK_SECONDS, 3))
                hop_transition_idle_ticks = 0
                awaiting_next_hop_motion = False
            else:
                # Seamless pre-arrival handoff: zero idle gap between hops!
                inter_hop_gaps_s.append(0.0)

        # 2. Player executes OSRS movement (2 tiles/tick run, 1 tile/tick walk).
        remaining_in_hop = max(0, active_target_idx - cur_idx)
        step = min(speed, remaining_in_hop)
        if step > 0:
            cur_idx += step
            moving_ticks += 1
            if current_idle_run > 0:
                idle_episodes_s.append(round(current_idle_run * TICK_SECONDS, 3))
                current_idle_run = 0
        else:
            idle_ticks += 1
            current_idle_run += 1
            if awaiting_next_hop_motion:
                hop_transition_idle_ticks += 1

        if cur_idx >= goal_idx:
            break

        # 3. Post-tick client observation & lookahead re-click trigger.
        dest_remaining = max(0, active_target_idx - cur_idx)
        if dest_remaining == 0 and active_target_idx < goal_idx:
            awaiting_next_hop_motion = True

        if pending_click is None and active_target_idx < goal_idx and dest_remaining <= lead:
            next_target = _choose_minimap_hop_target(full_path, cur_idx, hop_len)
            if next_target > active_target_idx:
                delay_ticks = _sample_click_delay_ticks(latency_ms, rng)
                pending_click = (tick + delay_ticks, next_target)
                clicks_issued += 1

    if current_idle_run > 0:
        idle_episodes_s.append(round(current_idle_run * TICK_SECONDS, 3))

    total_ticks = max(1, tick)
    moving_ratio = round(moving_ticks / float(total_ticks), 4)
    total_s = round(total_ticks * TICK_SECONDS, 3)
    efficiency_pct = round(min(100.0, (100.0 * optimal_s / total_s) if total_s > 0 else 100.0), 2)
    stops_gt1s = sum(1 for gap in idle_episodes_s if gap > 1.0)
    gap_p50_s = round(_percentile(inter_hop_gaps_s, 50.0), 3) if inter_hop_gaps_s else 0.0
    gap_max_s = round(max(inter_hop_gaps_s), 3) if inter_hop_gaps_s else 0.0

    return {
        "leg": leg_name,
        "path_tiles": path_len,
        "running": bool(running),
        "speed_tiles_per_tick": speed,
        "lead_tiles": lead,
        "hop_tiles": hop_len,
        "latency_ms": float(latency_ms),
        "moving_ticks": moving_ticks,
        "idle_ticks": idle_ticks,
        "total_ticks": total_ticks,
        "moving_ratio": moving_ratio,
        "stops_gt1s": stops_gt1s,
        "inter_hop_gap_p50_s": gap_p50_s,
        "inter_hop_gap_max_s": gap_max_s,
        "total_s": total_s,
        "optimal_s": optimal_s,
        "efficiency_pct": efficiency_pct,
        "clicks_issued": clicks_issued,
        "hops_completed": hops_completed,
    }


def _aggregate_leg_metrics(
    per_leg: Sequence[Mapping[str, Any]],
    *,
    lead_tiles: int,
    hop_tiles: int,
    latency_ms: float,
    running: bool,
) -> Dict[str, Any]:
    """Aggregate per-leg simulation metrics into a single config summary."""
    total_moving_ticks = sum(int(r["moving_ticks"]) for r in per_leg)
    total_idle_ticks = sum(int(r["idle_ticks"]) for r in per_leg)
    total_ticks = sum(int(r["total_ticks"]) for r in per_leg)
    total_path_tiles = sum(int(r["path_tiles"]) for r in per_leg)
    total_stops_gt1s = sum(int(r["stops_gt1s"]) for r in per_leg)
    total_clicks = sum(int(r["clicks_issued"]) for r in per_leg)
    total_s = round(sum(float(r["total_s"]) for r in per_leg), 3)
    optimal_s = round(sum(float(r["optimal_s"]) for r in per_leg), 3)
    p50_vals = [float(r["inter_hop_gap_p50_s"]) for r in per_leg]
    max_vals = [float(r["inter_hop_gap_max_s"]) for r in per_leg]

    moving_ratio = round(total_moving_ticks / float(max(1, total_ticks)), 4)
    efficiency_pct = round(min(100.0, (100.0 * optimal_s / total_s) if total_s > 0 else 100.0), 2)

    return {
        "lead_tiles": int(lead_tiles),
        "hop_tiles": int(hop_tiles),
        "latency_ms": float(latency_ms),
        "running": bool(running),
        "legs_count": len(per_leg),
        "path_tiles": total_path_tiles,
        "moving_ticks": total_moving_ticks,
        "idle_ticks": total_idle_ticks,
        "total_ticks": total_ticks,
        "moving_ratio": moving_ratio,
        "stops_gt1s": total_stops_gt1s,
        "inter_hop_gap_p50_s": round(_percentile(p50_vals, 50.0), 3),
        "inter_hop_gap_max_s": round(max(max_vals) if max_vals else 0.0, 3),
        "total_s": total_s,
        "optimal_s": optimal_s,
        "efficiency_pct": efficiency_pct,
        "clicks_issued": total_clicks,
        "clicks_per_100_tiles": round(
            (100.0 * total_clicks / float(total_path_tiles)) if total_path_tiles > 0 else 0.0, 2
        ),
    }


def _select_optimal_config(configs: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Select the highest-continuity, lowest-click-churn config from a sweep slice.

    Selection rule:
      1. Find maximum ``efficiency_pct`` among candidates with minimum ``stops_gt1s``.
      2. Keep candidates within 0.35% of that max efficiency and within 0.005 of max
         ``moving_ratio`` (avoiding diminishing-return over-clicking).
      3. Among near-optimal candidates, pick minimal ``inter_hop_gap_max_s``, then
         minimal ``clicks_issued`` (equivalently largest effective stride ``hop_tiles - lead_tiles``),
         then smallest ``lead_tiles``.
    """
    if not configs:
        raise ValueError("Cannot select optimal config from empty sweep")

    min_stops = min(int(c["stops_gt1s"]) for c in configs)
    tier1 = [c for c in configs if int(c["stops_gt1s"]) == min_stops]
    best_eff = max(float(c["efficiency_pct"]) for c in tier1)
    best_mr = max(float(c["moving_ratio"]) for c in tier1)
    near_best = [
        c
        for c in tier1
        if float(c["efficiency_pct"]) >= best_eff - 0.35 and float(c["moving_ratio"]) >= best_mr - 0.005
    ]
    chosen = min(
        near_best,
        key=lambda c: (
            float(c["inter_hop_gap_max_s"]),
            int(c["clicks_issued"]),
            int(c["lead_tiles"]),
            -int(c["hop_tiles"]),
        ),
    )
    return dict(chosen)


# =============================================================================
# Full Sweep & Lookahead Profile Generator
# =============================================================================


def resolve_legs_and_paths(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
) -> Tuple[str, List[Tuple[QuestLeg, List[Coord2D]]], Dict[str, Any]]:
    """Load collision grid (real OpenRS2 Atlas SQLite or built-in mock) and solve quest legs."""
    use_mock = bool(mock or db_path is None)
    t0 = time.perf_counter()
    grid: BaseCollisionGrid
    if use_mock:
        grid = MockCollisionGrid()
        legs = list(MOCK_QUEST_LEGS)
        mode = "mock"
    else:
        grid = AtlasCollisionGrid(Path(db_path))  # type: ignore[arg-type]
        legs = list(F2P_QUEST_LEGS)
        mode = "atlas"

    solved: List[Tuple[QuestLeg, List[Coord2D]]] = []
    try:
        for leg in legs:
            path = grid.find_path(
                (leg.start[0], leg.start[1]),
                (leg.end[0], leg.end[1]),
                plane=leg.start[2],
            )
            if not path:
                raise RuntimeError(f"No walkable collision path for leg {leg.name} ({leg.start} -> {leg.end})")
            solved.append((leg, path))
        regions_loaded = grid.loaded_region_count() if isinstance(grid, AtlasCollisionGrid) else 6
    finally:
        grid.close()

    meta = {
        "mode": mode,
        "collision_source": grid.source_name,
        "legs_solved": len(solved),
        "total_path_tiles": sum(len(p) for _, p in solved),
        "regions_loaded": regions_loaded,
        "pathfind_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "legs": [
            {
                "name": leg.name,
                "start": list(leg.start),
                "end": list(leg.end),
                "path_tiles": len(path),
                "optimal_run_s": round(math.ceil(len(path) / 2.0) * TICK_SECONDS, 3),
                "optimal_walk_s": round(len(path) * TICK_SECONDS, 3),
            }
            for leg, path in solved
        ],
    }
    return mode, solved, meta


def run_movement_sweep(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
    target_latency_ms: int = 400,
    lead_tiles_grid: Sequence[int] = DEFAULT_LEAD_TILES,
    hop_tiles_grid: Sequence[int] = DEFAULT_HOP_TILES,
    latencies_ms: Sequence[int] = DEFAULT_LATENCIES_MS,
    stop_and_go_latency_ms: int = STOP_AND_GO_LATENCY_MS,
    seed: int = 42,
) -> Dict[str, Any]:
    """Run full stop-and-go vs continuous-lookahead sweep and emit ``lookahead_profile``."""
    mode, solved, map_meta = resolve_legs_and_paths(db_path=db_path, mock=mock)

    # Ensure target_latency_ms is present in the swept latencies.
    lat_list = sorted({int(x) for x in latencies_ms} | {int(target_latency_ms)})

    # 1. Stop-and-go baselines (lead_tiles=0, latency_ms=4000ms LLM arrival-wait)
    baseline_run_legs: List[Dict[str, Any]] = []
    baseline_walk_legs: List[Dict[str, Any]] = []
    for idx, (leg, path) in enumerate(solved):
        baseline_run_legs.append(
            simulate_leg_movement(
                path,
                lead_tiles=0,
                hop_tiles=STOP_AND_GO_HOP_TILES,
                latency_ms=float(stop_and_go_latency_ms),
                running=True,
                seed=seed + idx * 101,
                leg_name=leg.name,
            )
        )
        baseline_walk_legs.append(
            simulate_leg_movement(
                path,
                lead_tiles=0,
                hop_tiles=STOP_AND_GO_HOP_TILES,
                latency_ms=float(stop_and_go_latency_ms),
                running=False,
                seed=seed + idx * 101 + 17,
                leg_name=leg.name,
            )
        )

    baseline_run = _aggregate_leg_metrics(
        baseline_run_legs,
        lead_tiles=0,
        hop_tiles=STOP_AND_GO_HOP_TILES,
        latency_ms=float(stop_and_go_latency_ms),
        running=True,
    )
    baseline_run["per_leg"] = baseline_run_legs

    baseline_walk = _aggregate_leg_metrics(
        baseline_walk_legs,
        lead_tiles=0,
        hop_tiles=STOP_AND_GO_HOP_TILES,
        latency_ms=float(stop_and_go_latency_ms),
        running=False,
    )
    baseline_walk["per_leg"] = baseline_walk_legs

    # 2. Full lookahead grid sweep across (running, latency_ms, hop_tiles, lead_tiles)
    sweep_rows: List[Dict[str, Any]] = []
    by_lat_mode: Dict[Tuple[int, bool], List[Dict[str, Any]]] = {}

    for running in (True, False):
        for lat_ms in lat_list:
            bucket: List[Dict[str, Any]] = []
            for hop_t in hop_tiles_grid:
                for lead_t in lead_tiles_grid:
                    if int(lead_t) >= int(hop_t):
                        continue
                    leg_results = [
                        simulate_leg_movement(
                            path,
                            lead_tiles=int(lead_t),
                            hop_tiles=int(hop_t),
                            latency_ms=float(lat_ms),
                            running=running,
                            seed=seed + idx * 101,
                            leg_name=leg.name,
                        )
                        for idx, (leg, path) in enumerate(solved)
                    ]
                    agg = _aggregate_leg_metrics(
                        leg_results,
                        lead_tiles=int(lead_t),
                        hop_tiles=int(hop_t),
                        latency_ms=float(lat_ms),
                        running=running,
                    )
                    sweep_rows.append(agg)
                    bucket.append(agg)
            by_lat_mode[(int(lat_ms), running)] = bucket

    # 3. Compute optimal per-latency lookahead table & recommended profile
    per_latency: Dict[str, Dict[str, Any]] = {}
    for lat_ms in lat_list:
        best_run = _select_optimal_config(by_lat_mode[(lat_ms, True)])
        best_walk = _select_optimal_config(by_lat_mode[(lat_ms, False)])
        per_latency[str(lat_ms)] = {
            "latency_ms": lat_ms,
            "run": best_run,
            "walk": best_walk,
        }

    target_entry = per_latency[str(int(target_latency_ms))]
    rec_run = target_entry["run"]
    rec_walk = target_entry["walk"]

    # Capture per-leg detail for the recommended run config at target_latency_ms
    recommended_run_per_leg = [
        simulate_leg_movement(
            path,
            lead_tiles=int(rec_run["lead_tiles"]),
            hop_tiles=int(rec_run["hop_tiles"]),
            latency_ms=float(target_latency_ms),
            running=True,
            seed=seed + idx * 101,
            leg_name=leg.name,
        )
        for idx, (leg, path) in enumerate(solved)
    ]

    lookahead_profile: Dict[str, Any] = {
        "schema": LOOKAHEAD_PROFILE_SCHEMA,
        "tick_ms": TICK_MS,
        "mode": mode,
        "collision_source": map_meta["collision_source"],
        "default_latency_ms": int(target_latency_ms),
        "lead_tiles_run": int(rec_run["lead_tiles"]),
        "lead_tiles_walk": int(rec_walk["lead_tiles"]),
        "hop_tiles": int(rec_run["hop_tiles"]),
        "recommended": {
            "lead_tiles_run": int(rec_run["lead_tiles"]),
            "lead_tiles_walk": int(rec_walk["lead_tiles"]),
            "hop_tiles": int(rec_run["hop_tiles"]),
            "hop_tiles_walk": int(rec_walk["hop_tiles"]),
            "moving_ratio_run": rec_run["moving_ratio"],
            "moving_ratio_walk": rec_walk["moving_ratio"],
            "stops_gt1s_run": rec_run["stops_gt1s"],
            "stops_gt1s_walk": rec_walk["stops_gt1s"],
            "inter_hop_gap_p50_s_run": rec_run["inter_hop_gap_p50_s"],
            "inter_hop_gap_max_s_run": rec_run["inter_hop_gap_max_s"],
            "total_s_run": rec_run["total_s"],
            "optimal_s_run": rec_run["optimal_s"],
            "efficiency_pct_run": rec_run["efficiency_pct"],
            "efficiency_pct_walk": rec_walk["efficiency_pct"],
            "speedup_vs_stop_and_go": round(
                baseline_run["total_s"] / max(0.001, float(rec_run["total_s"])), 2
            ),
        },
        "per_latency": per_latency,
        "baseline_stop_and_go": {
            "lead_tiles": 0,
            "hop_tiles": STOP_AND_GO_HOP_TILES,
            "latency_ms": int(stop_and_go_latency_ms),
            "moving_ratio": baseline_run["moving_ratio"],
            "stops_gt1s": baseline_run["stops_gt1s"],
            "inter_hop_gap_p50_s": baseline_run["inter_hop_gap_p50_s"],
            "inter_hop_gap_max_s": baseline_run["inter_hop_gap_max_s"],
            "total_s": baseline_run["total_s"],
            "optimal_s": baseline_run["optimal_s"],
            "efficiency_pct": baseline_run["efficiency_pct"],
        },
    }

    return {
        "mode": mode,
        "map_meta": map_meta,
        "target_latency_ms": int(target_latency_ms),
        "baseline_stop_and_go_run": baseline_run,
        "baseline_stop_and_go_walk": baseline_walk,
        "recommended_run_per_leg": recommended_run_per_leg,
        "lookahead_profile": lookahead_profile,
        "sweep_configs_evaluated": len(sweep_rows),
        "sweep_rows": sweep_rows,
    }


# =============================================================================
# Counterfactual Comparison Against Live Recorded Traces
# =============================================================================


def _unpack_tile(tile: Union[Coord2D, Coord3D], default_plane: int = 0) -> Coord3D:
    if len(tile) == 3:
        return (int(tile[0]), int(tile[1]), int(tile[2]))
    return (int(tile[0]), int(tile[1]), int(default_plane))


def counterfactual_from_trace(
    actual_elapsed_s: float,
    actual_moving_s: float,
    start_tile: Union[Coord2D, Coord3D],
    end_tile: Union[Coord2D, Coord3D],
    atlas_db: Optional[Union[str, Path]] = None,
    *,
    running: bool = True,
    lead_tiles: int = 5,
    hop_tiles: int = 14,
    latency_ms: float = 400.0,
    plane: int = 0,
    seed: int = 42,
) -> Dict[str, Any]:
    """Compare a live stop-and-go leg trace against the twin's continuous-lookahead prediction."""
    sx, sy, sp = _unpack_tile(start_tile, plane)
    gx, gy, gp = _unpack_tile(end_tile, sp)
    eff_plane = sp if sp == gp else plane

    collision_source = "synthetic_chebyshev"
    path: List[Coord2D] = []
    if atlas_db is not None:
        grid = AtlasCollisionGrid(atlas_db)
        try:
            path = grid.find_path((sx, sy), (gx, gy), plane=eff_plane)
            collision_source = grid.source_name
        finally:
            grid.close()

    if not path:
        path = _synthetic_chebyshev_path((sx, sy), (gx, gy))
        if atlas_db is not None:
            collision_source = "synthetic_chebyshev_fallback"

    pred = simulate_leg_movement(
        path,
        lead_tiles=lead_tiles,
        hop_tiles=hop_tiles,
        latency_ms=latency_ms,
        running=running,
        seed=seed,
        leg_name=f"({sx},{sy})->({gx},{gy})",
    )

    elapsed = max(0.0, float(actual_elapsed_s))
    moving = max(0.0, min(elapsed, float(actual_moving_s)))
    idle = round(max(0.0, elapsed - moving), 3)
    actual_ratio = round((moving / elapsed) if elapsed > 0.0 else 0.0, 4)
    actual_eff = round(min(100.0, (100.0 * float(pred["optimal_s"]) / elapsed) if elapsed > 0.0 else 0.0), 2)

    pred_s = float(pred["total_s"])
    time_saved_s = round(elapsed - pred_s, 3)
    speedup_x = round((elapsed / pred_s) if pred_s > 0.0 else 1.0, 3)
    elapsed_reduction_pct = round((100.0 * time_saved_s / elapsed) if elapsed > 0.0 else 0.0, 2)
    ratio_gain = round(float(pred["moving_ratio"]) - actual_ratio, 4)

    return {
        "start_tile": [sx, sy, eff_plane],
        "end_tile": [gx, gy, eff_plane],
        "collision_source": collision_source,
        "path_tiles": len(path),
        "optimal_s": pred["optimal_s"],
        "actual": {
            "elapsed_s": round(elapsed, 3),
            "moving_s": round(moving, 3),
            "idle_s": idle,
            "moving_ratio": actual_ratio,
            "efficiency_pct": actual_eff,
        },
        "predicted_lookahead": {
            "lead_tiles": int(lead_tiles),
            "hop_tiles": int(hop_tiles),
            "latency_ms": float(latency_ms),
            "running": bool(running),
            "total_s": pred["total_s"],
            "moving_ratio": pred["moving_ratio"],
            "stops_gt1s": pred["stops_gt1s"],
            "inter_hop_gap_p50_s": pred["inter_hop_gap_p50_s"],
            "inter_hop_gap_max_s": pred["inter_hop_gap_max_s"],
            "efficiency_pct": pred["efficiency_pct"],
        },
        "delta": {
            "time_saved_s": time_saved_s,
            "speedup_x": speedup_x,
            "moving_ratio_gain": ratio_gain,
            "elapsed_reduction_pct": elapsed_reduction_pct,
        },
    }


# =============================================================================
# Deterministic OSRSVecEnv Tactical Micro-Policy Benchmark
# =============================================================================


def _evaluate_random_legal_baseline(
    *,
    num_envs: int,
    eval_ticks: int,
    seed: int,
) -> Dict[str, Any]:
    """Evaluate a deterministic uniform-random legal-action policy on ``OSRSVecEnv``."""
    from .rl_train import _create_vec_env, _get_action_masks_flat
    from .vec_env import ACT_COUNT, ACT_NOOP, FRS_VEC_OBS_DIM

    rng = random.Random(seed + 7919)
    env = _create_vec_env(
        num_envs=num_envs,
        base_seed=seed,
        max_ticks_per_episode=max(eval_ticks + 16, 128),
    )
    try:
        obs_buf = env.reset(base_seed=seed)
        total_rewards = [0.0] * num_envs
        max_kills = [0.0] * num_envs
        actions = (ctypes.c_int32 * num_envs)()

        for _ in range(eval_ticks):
            masks = _get_action_masks_flat(env, obs_buf)
            for i in range(num_envs):
                m_off = i * ACT_COUNT
                legal = [a for a in range(ACT_COUNT) if masks[m_off + a]]
                actions[i] = legal[rng.randrange(len(legal))] if legal else ACT_NOOP
            obs_buf, rew_buf, _ = env.step(actions, steps=1)
            for i in range(num_envs):
                total_rewards[i] += float(rew_buf[i])
                k = float(obs_buf[i * FRS_VEC_OBS_DIM + 4])
                if k > max_kills[i]:
                    max_kills[i] = k

        return {
            "mean_reward": round(sum(total_rewards) / float(num_envs), 6),
            "mean_kills": round(sum(max_kills) / float(num_envs), 6),
        }
    finally:
        env.close()


def run_rl_micro_benchmark(
    *,
    envs: int = 16,
    updates: int = 5,
    horizon: int = 32,
    backend: Optional[str] = None,
    seed: int = 42,
    inference_iters: int = 1000,
) -> Dict[str, Any]:
    """Run a fast deterministic ``OSRSVecEnv`` tactical micro-policy train + inference bench."""
    from .rl_train import (
        TrainedPolicy,
        _create_vec_env,
        _get_action_masks_flat,
        _has_numpy,
        train_rl_policy,
    )
    from .vec_env import ACT_COUNT, FRS_VEC_OBS_DIM

    chosen_backend = backend if backend is not None else ("numpy" if _has_numpy() else "stdlib")
    t0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="frs_rl_micro_") as tmp_dir:
        policy_path = Path(tmp_dir) / "micro_policy.json"
        try:
            verdict = train_rl_policy(
                algo="ppo",
                backend=chosen_backend,
                num_envs=int(envs),
                updates=int(updates),
                horizon=int(horizon),
                lr=0.05,
                seed=int(seed),
                save_policy_path=policy_path,
                eval_envs=int(envs),
                eval_ticks=64,
            )
        except RuntimeError as exc:
            return {
                "available": False,
                "pass": False,
                "backend": chosen_backend,
                "error": str(exc),
                "eval_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        policy = TrainedPolicy.load(policy_path)
        eval_seed = int(seed) + 10000
        rand_base = _evaluate_random_legal_baseline(
            num_envs=int(envs),
            eval_ticks=64,
            seed=eval_seed,
        )

        # Measure pure-stdlib deterministic per-step policy.act() inference latency
        env = _create_vec_env(num_envs=1, base_seed=eval_seed, max_ticks_per_episode=128)
        sample_obs: List[List[float]] = []
        sample_masks: List[List[int]] = []
        try:
            obs_buf = env.reset(base_seed=eval_seed)
            act_arr = (ctypes.c_int32 * 1)()
            for _ in range(32):
                masks = _get_action_masks_flat(env, obs_buf)
                o_row = [float(obs_buf[j]) for j in range(FRS_VEC_OBS_DIM)]
                m_row = [int(masks[a]) for a in range(ACT_COUNT)]
                sample_obs.append(o_row)
                sample_masks.append(m_row)
                act, _ = policy.act(o_row, action_mask=m_row, deterministic=True)
                act_arr[0] = act
                obs_buf, _, _ = env.step(act_arr, steps=1)
        finally:
            env.close()

        lat_ms_samples: List[float] = []
        n_samples = len(sample_obs)
        iters = max(100, int(inference_iters))
        for k in range(iters):
            o_row = sample_obs[k % n_samples]
            m_row = sample_masks[k % n_samples]
            ti0 = time.perf_counter()
            policy.act(o_row, action_mask=m_row, deterministic=True)
            lat_ms_samples.append((time.perf_counter() - ti0) * 1000.0)

    metrics = verdict["metrics"]
    trained_rew = float(metrics["final_eval_reward"])
    zero_rew = float(metrics["initial_eval_reward"])
    rand_rew = float(rand_base["mean_reward"])
    delta_vs_random = round(trained_rew - rand_rew, 6)
    delta_vs_zero = round(trained_rew - zero_rew, 6)

    mean_inf_ms = round(sum(lat_ms_samples) / float(len(lat_ms_samples)), 5)
    p50_inf_ms = round(_percentile(lat_ms_samples, 50.0), 5)
    p95_inf_ms = round(_percentile(lat_ms_samples, 95.0), 5)
    max_inf_ms = round(max(lat_ms_samples), 5)

    sub_ms_ok = mean_inf_ms < 1.0 and p95_inf_ms < 1.0
    beats_random = delta_vs_random > 0.0
    beats_zero = delta_vs_zero > 0.0

    return {
        "available": True,
        "pass": bool(sub_ms_ok and beats_random and beats_zero),
        "backend": metrics["backend"],
        "arch": metrics["arch"],
        "envs": int(envs),
        "updates": int(updates),
        "horizon": int(horizon),
        "seed": int(seed),
        "train_env_steps": int(metrics["total_env_steps"]),
        "env_steps_per_sec": float(metrics["env_steps_per_sec"]),
        "realtime_speedup_x": float(metrics["realtime_speedup_x"]),
        "random_baseline_reward": rand_rew,
        "random_baseline_kills": float(rand_base["mean_kills"]),
        "untrained_zero_reward": round(zero_rew, 6),
        "trained_policy_reward": round(trained_rew, 6),
        "trained_policy_kills": float(metrics["final_kills"]),
        "reward_delta_vs_random": delta_vs_random,
        "reward_delta_vs_zero": delta_vs_zero,
        "inference_iters": iters,
        "inference_ms_mean": mean_inf_ms,
        "inference_ms_p50": p50_inf_ms,
        "inference_ms_p95": p95_inf_ms,
        "inference_ms_max": max_inf_ms,
        "sub_1ms_inference": sub_ms_ok,
        "beats_random_baseline": beats_random,
        "eval_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


# =============================================================================
# Verdict Builder (`freerunescape.twin.v1`)
# =============================================================================


def run_movement_bench_verdict(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
    latency_ms: int = 400,
    with_rl: bool = False,
    out_profile: Optional[Union[str, Path]] = None,
    seed: int = 42,
) -> Dict[str, Any]:
    """Execute the movement-continuity sweep (and optional RL micro-bench) as a twin verdict."""
    t0 = time.perf_counter()
    use_mock = bool(mock or db_path is None)

    sweep = run_movement_sweep(
        db_path=None if use_mock else db_path,
        mock=use_mock,
        target_latency_ms=int(latency_ms),
        seed=int(seed),
    )
    profile = sweep["lookahead_profile"]
    rec = profile["recommended"]
    base = profile["baseline_stop_and_go"]

    profile_written: Optional[str] = None
    profile_ok = True
    if out_profile is not None:
        out_p = Path(out_profile)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
        profile_written = str(out_p)
        profile_ok = out_p.is_file()

    rl_result: Optional[Dict[str, Any]] = None
    if with_rl:
        rl_result = run_rl_micro_benchmark(envs=16, updates=5, seed=int(seed))

    checks: Dict[str, Any] = {
        "legs_solved": sweep["map_meta"]["legs_solved"] >= 1,
        "lookahead_moving_ratio_gt_0_90": float(rec["moving_ratio_run"]) > 0.90,
        "baseline_stop_and_go_lt_0_60": float(base["moving_ratio"]) < 0.60,
        "lookahead_beats_baseline_gap": float(rec["inter_hop_gap_max_s_run"]) < float(base["inter_hop_gap_max_s"]),
        "lookahead_beats_baseline_total_s": float(rec["total_s_run"]) < float(base["total_s"]),
        "lookahead_zero_stops_gt1s": int(rec["stops_gt1s_run"]) == 0,
        "profile_schema_valid": profile.get("schema") == LOOKAHEAD_PROFILE_SCHEMA,
        "profile_written": profile_ok,
    }
    if rl_result is not None:
        checks["rl_micro_available"] = bool(rl_result.get("available"))
        checks["rl_sub_1ms_inference"] = bool(rl_result.get("sub_1ms_inference"))
        checks["rl_beats_random_baseline"] = bool(rl_result.get("beats_random_baseline"))

    passed = all(bool(v) for v in checks.values())
    diagnostics: List[Dict[str, Any]] = []
    if not passed:
        failed_keys = [k for k, v in checks.items() if not v]
        diagnostics.append(
            {
                "code": "MOVEMENT_BENCH_CHECK_FAILED",
                "severity": "error",
                "field": ",".join(failed_keys),
                "message": f"Failed movement-bench checks: {', '.join(failed_keys)}",
            }
        )

    eff_norm = min(1.0, max(0.1, float(rec["efficiency_pct_run"]) / 100.0))
    reward = round(eff_norm, 4) if passed else -0.5

    return {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "domain": "movement-bench",
        "target": "osrs-twin-v05",
        "workload": f"movement-continuity-{'mock' if use_mock else 'openrs2-f2p'}-lat{int(latency_ms)}ms",
        "mock_mode": use_mock,
        "pass": passed,
        "reward": reward,
        "fault_reason": None if passed else diagnostics[0]["message"],
        "eval_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        "checks": checks,
        "metrics": {
            "mode": sweep["mode"],
            "map": sweep["map_meta"],
            "sweep_configs_evaluated": sweep["sweep_configs_evaluated"],
            "baseline_stop_and_go_run": {
                k: v for k, v in sweep["baseline_stop_and_go_run"].items() if k != "per_leg"
            },
            "baseline_stop_and_go_per_leg": sweep["baseline_stop_and_go_run"]["per_leg"],
            "recommended_run_per_leg": sweep["recommended_run_per_leg"],
            "lookahead_profile": profile,
            "out_profile_path": profile_written,
            "rl_micro_benchmark": rl_result,
        },
        "diagnostics": diagnostics,
    }


__all__ = [
    "DEFAULT_HOP_TILES",
    "DEFAULT_LATENCIES_MS",
    "DEFAULT_LEAD_TILES",
    "F2P_QUEST_LEGS",
    "LOOKAHEAD_PROFILE_SCHEMA",
    "MOCK_QUEST_LEGS",
    "STOP_AND_GO_HOP_TILES",
    "STOP_AND_GO_LATENCY_MS",
    "TICK_MS",
    "TICK_SECONDS",
    "AtlasCollisionGrid",
    "BaseCollisionGrid",
    "MockCollisionGrid",
    "QuestLeg",
    "counterfactual_from_trace",
    "resolve_legs_and_paths",
    "run_movement_bench_verdict",
    "run_movement_sweep",
    "run_rl_micro_benchmark",
    "simulate_leg_movement",
]
