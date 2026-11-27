#!/usr/bin/env python3
"""Clean-room Archive 5 (Maps & Collision) decoder for OpenRS2 / OSRS caches.

Pure Python 3 standard library implementation supporting:
  - Classic named Archive 5 regions (m{rx}_{rz} / l{rx}_{rz} via DJB2 lookup + optional XTEA)
  - Modern OSRS build-243 unified region groups (group_id = (rx << 8) | rz, multi-file 0=terrain u16, 1=locs)
  - Terrain (4 x 64 x 64) binary decoder & synthetic encoder (both u8 and u16 opcode formats)
  - Map Locations (delta varint loc IDs + delta smart packed coords + type/rot) decoder & encoder
  - Exact 32-bit OSRS 64x64 tile collision flag derivation matching `include/freerunescape.h`
    with bridge plane-shifting, roof/water/ground-decor/wall/pillar bits, gate registration,
    16.16 fixed-point DDA LoS/LoW, and OSRS BFS pathfinding
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import math
import struct
import sys
from enum import IntFlag
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

try:
    from . import openrs2_io
except ImportError:
    _THIS_DIR = str(Path(__file__).resolve().parent)
    if _THIS_DIR not in sys.path:
        sys.path.insert(0, _THIS_DIR)
    import openrs2_io  # type: ignore[no-redef]

ByteReader = openrs2_io.ByteReader
DiskStoreReader = openrs2_io.DiskStoreReader
OpenRS2Client = openrs2_io.OpenRS2Client
FullReferenceTable = openrs2_io.FullReferenceTable
DEFAULT_CACHE_ID = openrs2_io.DEFAULT_CACHE_ID
DEFAULT_RUN_DIR = openrs2_io.DEFAULT_RUN_DIR
COMPRESSION_NONE = openrs2_io.COMPRESSION_NONE
COMPRESSION_GZIP = openrs2_io.COMPRESSION_GZIP
djb2_hash = openrs2_io.djb2_hash
decode_full_reference_table = openrs2_io.decode_full_reference_table
decode_js5_container = openrs2_io.decode_js5_container
decode_js5_container_xtea = openrs2_io.decode_js5_container_xtea
encode_js5_container = openrs2_io.encode_js5_container
extract_disk_zip = openrs2_io.extract_disk_zip
split_js5_group_files = openrs2_io.split_js5_group_files
xtea_encrypt_blocks = openrs2_io.xtea_encrypt_blocks

# ---------------------------------------------------------------------------
# Archive 5 Constants & Render Flags
# ---------------------------------------------------------------------------

ARCHIVE_MAPS = 5
PLANE_COUNT = 4
REGION_SIZE = 64

RENDER_FLAG_BLOCKED = 0x01       # Water / cliff / impassable floor (blocks walking, not projectiles)
RENDER_FLAG_BRIDGE = 0x02        # Bridge tile on plane 1 shifts effective plane down by 1
RENDER_FLAG_ROOF = 0x04          # Roof / indoor flag
RENDER_FLAG_RENDER_LOWER = 0x08  # Render lower plane
RENDER_FLAG_FORCE_LOWEST = 0x10  # Force lowest plane

ROT_WEST = 0
ROT_NORTH = 1
ROT_EAST = 2
ROT_SOUTH = 3

_ROT_TO_SIDE: Dict[int, str] = {
    ROT_WEST: "W",
    ROT_NORTH: "N",
    ROT_EAST: "E",
    ROT_SOUTH: "S",
}

_CORNER_WALL_SIDES: Dict[int, Tuple[str, str]] = {
    ROT_WEST: ("W", "N"),
    ROT_NORTH: ("N", "E"),
    ROT_EAST: ("E", "S"),
    ROT_SOUTH: ("S", "W"),
}


class OSRSCollisionFlag(IntFlag):
    """Canonical 32-bit tile collision flags matching `include/freerunescape.h`."""

    NONE = 0x00000000
    # Walk wall bits (0..7)
    W_NW = 1 << 0
    W_N = 1 << 1
    W_NE = 1 << 2
    W_E = 1 << 3
    W_SE = 1 << 4
    W_S = 1 << 5
    W_SW = 1 << 6
    W_W = 1 << 7
    # Solid object walk block (bit 8)
    LOC = 1 << 8
    # Projectile / sight wall bits (9..16)
    V_NW = 1 << 9
    V_N = 1 << 10
    V_NE = 1 << 11
    V_E = 1 << 12
    V_SE = 1 << 13
    V_S = 1 << 14
    V_SW = 1 << 15
    V_W = 1 << 16
    # Solid object sight/projectile block, terrain, actor, roof & universal bits (17..25)
    VIS_LOC = 1 << 17
    WR_GROUND_DECOR = 1 << 18
    BLOCK_NPC_AND_PLAYERS = 1 << 19
    ROOF = 1 << 20
    WR_GRND = 1 << 21
    BLOCK_ALL = 1 << 24
    NPCS_OR_PLAYERS = 1 << 25

    # Descriptive aliases
    WALL_NORTHWEST = W_NW
    WALL_NORTH = W_N
    WALL_NORTHEAST = W_NE
    WALL_EAST = W_E
    WALL_SOUTHEAST = W_SE
    WALL_SOUTH = W_S
    WALL_SOUTHWEST = W_SW
    WALL_WEST = W_W
    OBJECT = LOC
    BLOCK_OBJECT = LOC
    WALL_NORTHWEST_PROJ = V_NW
    WALL_NORTH_PROJ = V_N
    WALL_NORTHEAST_PROJ = V_NE
    WALL_EAST_PROJ = V_E
    WALL_SOUTHEAST_PROJ = V_SE
    WALL_SOUTH_PROJ = V_S
    WALL_SOUTHWEST_PROJ = V_SW
    WALL_WEST_PROJ = V_W
    OBJECT_PROJ = VIS_LOC
    BLOCK_PROJECTILE = VIS_LOC
    FLOOR_DECORATION = WR_GROUND_DECOR
    FLOOR_BLOCKED = WR_GRND


CollisionFlag = OSRSCollisionFlag

# Composite masks matching `include/freerunescape.h`
COL_WALK_BLOCK_FLAGS = 0x000000FF
COL_VIS_BLOCK_FLAGS = 0x0001FE00
COL_SQ_BLOCKED = 0x01240100      # BLOCK_ALL | WR_GRND | WR_GROUND_DECOR | LOC
COL_NPC_SQ_BLOCKED = 0x01040100  # BLOCK_ALL | WR_GROUND_DECOR | LOC

COL_VIS_N_NON_PC = 0x01020400
COL_VIS_E_NON_PC = 0x01021000
COL_VIS_S_NON_PC = 0x01024000
COL_VIS_W_NON_PC = 0x01030000

COL_LOS_INTERMEDIATE_N = 0x010A0400
COL_LOS_INTERMEDIATE_E = 0x010A1000
COL_LOS_INTERMEDIATE_S = 0x010A4000
COL_LOS_INTERMEDIATE_W = 0x010B0000
COL_LOS_START_BLOCKED = 0x01020000

COL_PL_WALK_NW = 0x01240183
COL_PL_WALK_N = 0x01240102
COL_PL_WALK_NE = 0x0124010E
COL_PL_WALK_E = 0x01240108
COL_PL_WALK_SE = 0x01240138
COL_PL_WALK_S = 0x01240120
COL_PL_WALK_SW = 0x012401E0
COL_PL_WALK_W = 0x01240180

COL_NPC_WALK_NW = 0x01040183
COL_NPC_WALK_N = 0x01040102
COL_NPC_WALK_NE = 0x0104010E
COL_NPC_WALK_E = 0x01040108
COL_NPC_WALK_SE = 0x01040138
COL_NPC_WALK_S = 0x01040120
COL_NPC_WALK_SW = 0x010401E0
COL_NPC_WALK_W = 0x01040180

OSRS_BFS_DIRS: Tuple[Tuple[int, int], ...] = (
    (-1, 0),   # W
    (1, 0),    # E
    (0, -1),   # S
    (0, 1),    # N
    (-1, -1),  # SW
    (1, -1),   # SE
    (-1, 1),   # NW
    (1, 1),    # NE
)


class TileMap:
    """Self-contained 32-bit OSRS collision grid matching `include/freerunescape.h`."""

    def __init__(self, width: int = REGION_SIZE, height: int = REGION_SIZE) -> None:
        self.width = int(width)
        self.height = int(height)
        self._grid: List[List[int]] = [[0 for _ in range(self.height)] for _ in range(self.width)]
        self._gates: Dict[Tuple[int, int], Tuple[str, bool, bool]] = {}

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def get_flags(self, x: int, y: int) -> int:
        if not self.in_bounds(x, y):
            return int(OSRSCollisionFlag.BLOCK_ALL)
        return self._grid[x][y]

    def set_flags(self, x: int, y: int, flags: int) -> None:
        if self.in_bounds(x, y):
            self._grid[x][y] = int(flags) & 0xFFFFFFFF

    def add_flag(self, x: int, y: int, flag: int) -> None:
        if self.in_bounds(x, y):
            self._grid[x][y] |= int(flag) & 0xFFFFFFFF

    def clear_flag(self, x: int, y: int, flag: int) -> None:
        if self.in_bounds(x, y):
            self._grid[x][y] &= ~(int(flag) & 0xFFFFFFFF)

    def add_edge_wall(self, x: int, y: int, side: str, blocks_projectile: bool = True) -> None:
        if side == "W":
            self.add_flag(x, y, OSRSCollisionFlag.W_W)
            self.add_flag(x - 1, y, OSRSCollisionFlag.W_E)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_W)
                self.add_flag(x - 1, y, OSRSCollisionFlag.V_E)
        elif side == "N":
            self.add_flag(x, y, OSRSCollisionFlag.W_N)
            self.add_flag(x, y + 1, OSRSCollisionFlag.W_S)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_N)
                self.add_flag(x, y + 1, OSRSCollisionFlag.V_S)
        elif side == "E":
            self.add_flag(x, y, OSRSCollisionFlag.W_E)
            self.add_flag(x + 1, y, OSRSCollisionFlag.W_W)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_E)
                self.add_flag(x + 1, y, OSRSCollisionFlag.V_W)
        elif side == "S":
            self.add_flag(x, y, OSRSCollisionFlag.W_S)
            self.add_flag(x, y - 1, OSRSCollisionFlag.W_N)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_S)
                self.add_flag(x, y - 1, OSRSCollisionFlag.V_N)
        else:
            raise ValueError(f"Invalid wall side: {side!r}")

    def remove_edge_wall(self, x: int, y: int, side: str) -> None:
        if side == "W":
            self.clear_flag(x, y, OSRSCollisionFlag.W_W | OSRSCollisionFlag.V_W)
            self.clear_flag(x - 1, y, OSRSCollisionFlag.W_E | OSRSCollisionFlag.V_E)
        elif side == "N":
            self.clear_flag(x, y, OSRSCollisionFlag.W_N | OSRSCollisionFlag.V_N)
            self.clear_flag(x, y + 1, OSRSCollisionFlag.W_S | OSRSCollisionFlag.V_S)
        elif side == "E":
            self.clear_flag(x, y, OSRSCollisionFlag.W_E | OSRSCollisionFlag.V_E)
            self.clear_flag(x + 1, y, OSRSCollisionFlag.W_W | OSRSCollisionFlag.V_W)
        elif side == "S":
            self.clear_flag(x, y, OSRSCollisionFlag.W_S | OSRSCollisionFlag.V_S)
            self.clear_flag(x, y - 1, OSRSCollisionFlag.W_N | OSRSCollisionFlag.V_N)
        else:
            raise ValueError(f"Invalid wall side: {side!r}")

    def add_pillar(self, x: int, y: int, rotation: int, blocks_projectile: bool = True) -> None:
        rot = rotation & 3
        if rot == 0:
            self.add_flag(x, y, OSRSCollisionFlag.W_NW)
            self.add_flag(x - 1, y + 1, OSRSCollisionFlag.W_SE)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_NW)
                self.add_flag(x - 1, y + 1, OSRSCollisionFlag.V_SE)
        elif rot == 1:
            self.add_flag(x, y, OSRSCollisionFlag.W_NE)
            self.add_flag(x + 1, y + 1, OSRSCollisionFlag.W_SW)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_NE)
                self.add_flag(x + 1, y + 1, OSRSCollisionFlag.V_SW)
        elif rot == 2:
            self.add_flag(x, y, OSRSCollisionFlag.W_SE)
            self.add_flag(x + 1, y - 1, OSRSCollisionFlag.W_NW)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_SE)
                self.add_flag(x + 1, y - 1, OSRSCollisionFlag.V_NW)
        else:
            self.add_flag(x, y, OSRSCollisionFlag.W_SW)
            self.add_flag(x - 1, y - 1, OSRSCollisionFlag.W_NE)
            if blocks_projectile:
                self.add_flag(x, y, OSRSCollisionFlag.V_SW)
                self.add_flag(x - 1, y - 1, OSRSCollisionFlag.V_NE)

    def set_solid_object(self, x: int, y: int, blocks_projectile: bool = True) -> None:
        self.add_flag(x, y, OSRSCollisionFlag.LOC)
        if blocks_projectile:
            self.add_flag(x, y, OSRSCollisionFlag.VIS_LOC)

    def add_gate(
        self,
        x: int,
        y: int,
        side: str,
        *,
        is_open: bool = False,
        blocks_projectile: bool = False,
    ) -> None:
        self._gates[(x, y)] = (side, is_open, blocks_projectile)
        if not is_open:
            self.add_edge_wall(x, y, side, blocks_projectile=blocks_projectile)

    def set_gate_open(self, coord: Tuple[int, int], is_open: bool) -> None:
        if coord not in self._gates:
            raise KeyError(f"No gate registered at {coord}")
        side, _, blocks_projectile = self._gates[coord]
        self._gates[coord] = (side, is_open, blocks_projectile)
        x, y = coord
        if is_open:
            self.remove_edge_wall(x, y, side)
        else:
            self.add_edge_wall(x, y, side, blocks_projectile=blocks_projectile)

    def can_step(self, x: int, y: int, dx: int, dy: int, *, is_npc: bool = False) -> bool:
        if dx == 0 and dy == 0:
            return self.in_bounds(x, y)
        if abs(dx) > 1 or abs(dy) > 1:
            return False
        nx, ny = x + dx, y + dy
        if not self.in_bounds(x, y) or not self.in_bounds(nx, ny):
            return False

        src = self.get_flags(x, y)
        dst = self.get_flags(nx, ny)

        if is_npc:
            w_n, w_e, w_s, w_w = COL_NPC_WALK_N, COL_NPC_WALK_E, COL_NPC_WALK_S, COL_NPC_WALK_W
            w_nw, w_ne, w_se, w_sw = COL_NPC_WALK_NW, COL_NPC_WALK_NE, COL_NPC_WALK_SE, COL_NPC_WALK_SW
        else:
            w_n, w_e, w_s, w_w = COL_PL_WALK_N, COL_PL_WALK_E, COL_PL_WALK_S, COL_PL_WALK_W
            w_nw, w_ne, w_se, w_sw = COL_PL_WALK_NW, COL_PL_WALK_NE, COL_PL_WALK_SE, COL_PL_WALK_SW

        if dx == -1 and dy == 0:
            return (src & int(OSRSCollisionFlag.W_W)) == 0 and (dst & w_e) == 0
        if dx == 1 and dy == 0:
            return (src & int(OSRSCollisionFlag.W_E)) == 0 and (dst & w_w) == 0
        if dx == 0 and dy == -1:
            return (src & int(OSRSCollisionFlag.W_S)) == 0 and (dst & w_n) == 0
        if dx == 0 and dy == 1:
            return (src & int(OSRSCollisionFlag.W_N)) == 0 and (dst & w_s) == 0

        # Diagonal movement checks destination corner mask, both orthogonal
        # intermediates, source diagonal/cardinal walls, and intermediate edge walls.
        adj_x = self.get_flags(x + dx, y)
        adj_y = self.get_flags(x, y + dy)
        if dx == -1 and dy == -1:  # SW
            return (
                (dst & w_ne) == 0
                and (adj_x & w_e) == 0
                and (adj_y & w_n) == 0
                and (src & int(OSRSCollisionFlag.W_W | OSRSCollisionFlag.W_S | OSRSCollisionFlag.W_SW)) == 0
                and (adj_x & int(OSRSCollisionFlag.W_S)) == 0
                and (adj_y & int(OSRSCollisionFlag.W_W)) == 0
            )
        if dx == 1 and dy == -1:  # SE
            return (
                (dst & w_nw) == 0
                and (adj_x & w_w) == 0
                and (adj_y & w_n) == 0
                and (src & int(OSRSCollisionFlag.W_E | OSRSCollisionFlag.W_S | OSRSCollisionFlag.W_SE)) == 0
                and (adj_x & int(OSRSCollisionFlag.W_S)) == 0
                and (adj_y & int(OSRSCollisionFlag.W_E)) == 0
            )
        if dx == -1 and dy == 1:  # NW
            return (
                (dst & w_se) == 0
                and (adj_x & w_e) == 0
                and (adj_y & w_s) == 0
                and (src & int(OSRSCollisionFlag.W_W | OSRSCollisionFlag.W_N | OSRSCollisionFlag.W_NW)) == 0
                and (adj_x & int(OSRSCollisionFlag.W_N)) == 0
                and (adj_y & int(OSRSCollisionFlag.W_W)) == 0
            )
        # dx == 1 and dy == 1 (NE)
        return (
            (dst & w_sw) == 0
            and (adj_x & w_w) == 0
            and (adj_y & w_s) == 0
            and (src & int(OSRSCollisionFlag.W_E | OSRSCollisionFlag.W_N | OSRSCollisionFlag.W_NE)) == 0
            and (adj_x & int(OSRSCollisionFlag.W_N)) == 0
            and (adj_y & int(OSRSCollisionFlag.W_E)) == 0
        )


def has_line_of_sight(
    tile_map: TileMap,
    start: Tuple[int, int],
    end: Tuple[int, int],
    *,
    symmetric_mode: bool = False,
) -> bool:
    """Bit-exact 16.16 fixed-point DDA Line-of-Sight matching `include/freerunescape.h`."""
    x0, y0 = start
    x1, y1 = end
    if (x0, y0) == (x1, y1):
        return True
    if symmetric_mode and (tile_map.get_flags(x0, y0) & COL_LOS_START_BLOCKED) != 0:
        return False

    dx = x1 - x0
    dy = y1 - y0
    adx = abs(dx)
    ady = abs(dy)
    step_x = 1 if dx > 0 else (-1 if dx < 0 else 0)
    step_y = 1 if dy > 0 else (-1 if dy < 0 else 0)

    exit_x_non_pc = COL_VIS_E_NON_PC if step_x > 0 else COL_VIS_W_NON_PC
    enter_x_inter = COL_LOS_INTERMEDIATE_W if step_x > 0 else COL_LOS_INTERMEDIATE_E
    exit_x_inter = COL_LOS_INTERMEDIATE_E if step_x > 0 else COL_LOS_INTERMEDIATE_W

    exit_y_non_pc = COL_VIS_N_NON_PC if step_y > 0 else COL_VIS_S_NON_PC
    enter_y_inter = COL_LOS_INTERMEDIATE_S if step_y > 0 else COL_LOS_INTERMEDIATE_N
    exit_y_inter = COL_LOS_INTERMEDIATE_N if step_y > 0 else COL_LOS_INTERMEDIATE_S

    if ady < adx:
        slope = (dy << 16) // adx
        y_fp = (y0 << 16) + 0x8000
        cx = x0
        cy = y0
        first = True
        while cx != x1:
            nx = cx + step_x
            ny = (y_fp + slope) >> 16
            y_fp += slope

            if ny == cy:
                if first:
                    if (tile_map.get_flags(cx, cy) & exit_x_non_pc) != 0:
                        return False
                else:
                    if (tile_map.get_flags(cx, cy) & exit_x_inter) != 0:
                        return False
                if nx != x1 and (tile_map.get_flags(nx, ny) & enter_x_inter) != 0:
                    return False
            else:
                # Diagonal minor step: Lua mode takes single L-path (X then Y); symmetric ORs both corners.
                c1_exit = exit_x_non_pc if first else exit_x_inter
                path_xy = (
                    (tile_map.get_flags(cx, cy) & c1_exit) == 0
                    and (tile_map.get_flags(nx, cy) & (enter_x_inter | exit_y_inter)) == 0
                    and (nx == x1 and ny == y1 or (tile_map.get_flags(nx, ny) & enter_y_inter) == 0)
                )
                if not symmetric_mode:
                    if not path_xy:
                        return False
                else:
                    c2_exit = exit_y_non_pc if first else exit_y_inter
                    path_yx = (
                        (tile_map.get_flags(cx, cy) & c2_exit) == 0
                        and (tile_map.get_flags(cx, ny) & (enter_y_inter | exit_x_inter)) == 0
                        and (nx == x1 and ny == y1 or (tile_map.get_flags(nx, ny) & enter_x_inter) == 0)
                    )
                    if not (path_xy or path_yx):
                        return False
            cx, cy = nx, ny
            first = False
        return True

    slope = (dx << 16) // ady
    x_fp = (x0 << 16) + 0x8000
    cx = x0
    cy = y0
    first = True
    while cy != y1:
        ny = cy + step_y
        nx = (x_fp + slope) >> 16
        x_fp += slope

        if nx == cx:
            if first:
                if (tile_map.get_flags(cx, cy) & exit_y_non_pc) != 0:
                    return False
            else:
                if (tile_map.get_flags(cx, cy) & exit_y_inter) != 0:
                    return False
            if ny != y1 and (tile_map.get_flags(nx, ny) & enter_y_inter) != 0:
                return False
        else:
            c1_exit = exit_y_non_pc if first else exit_y_inter
            path_yx = (
                (tile_map.get_flags(cx, cy) & c1_exit) == 0
                and (tile_map.get_flags(cx, ny) & (enter_y_inter | exit_x_inter)) == 0
                and (nx == x1 and ny == y1 or (tile_map.get_flags(nx, ny) & enter_x_inter) == 0)
            )
            if not symmetric_mode:
                if not path_yx:
                    return False
            else:
                c2_exit = exit_x_non_pc if first else exit_x_inter
                path_xy = (
                    (tile_map.get_flags(cx, cy) & c2_exit) == 0
                    and (tile_map.get_flags(nx, cy) & (enter_x_inter | exit_y_inter)) == 0
                    and (nx == x1 and ny == y1 or (tile_map.get_flags(nx, ny) & enter_y_inter) == 0)
                )
                if not (path_yx or path_xy):
                    return False
        cx, cy = nx, ny
        first = False
    return True


def has_line_of_walk(
    tile_map: TileMap,
    start: Tuple[int, int],
    end: Tuple[int, int],
) -> bool:
    """Bit-exact 16.16 fixed-point DDA Line-of-Walk matching `src/frs_collision.c`."""
    x0, y0 = start
    x1, y1 = end
    if (x0, y0) == (x1, y1):
        return True
    if not tile_map.in_bounds(x0, y0) or not tile_map.in_bounds(x1, y1):
        return False

    cx, cy = x0, y0
    dx = x1 - cx
    dy = y1 - cy
    adx = abs(dx)
    ady = abs(dy)
    sx = 1 if dx > 0 else (-1 if dx < 0 else 0)
    sy = 1 if dy > 0 else (-1 if dy < 0 else 0)
    acc = 0x8000

    if ady < adx:
        slope = (ady << 16) // adx
        maj_mask = COL_PL_WALK_E if sx > 0 else COL_PL_WALK_W
        min_mask = COL_PL_WALK_N if sy > 0 else COL_PL_WALK_S
        while cx != x1:
            if (tile_map.get_flags(cx, cy) & maj_mask) != 0:
                return False
            cx += sx
            acc += slope
            if acc > 0xFFFF:
                acc -= 0x10000
                if (tile_map.get_flags(cx, cy) & min_mask) != 0:
                    return False
                cy += sy
    else:
        slope = (adx << 16) // ady
        maj_mask = COL_PL_WALK_N if sy > 0 else COL_PL_WALK_S
        min_mask = COL_PL_WALK_E if sx > 0 else COL_PL_WALK_W
        while cy != y1:
            if (tile_map.get_flags(cx, cy) & maj_mask) != 0:
                return False
            cy += sy
            acc += slope
            if acc > 0xFFFF:
                acc -= 0x10000
                if (tile_map.get_flags(cx, cy) & min_mask) != 0:
                    return False
                cx += sx

    return (tile_map.get_flags(x1, y1) & COL_SQ_BLOCKED) == 0


def osrs_bfs_path(
    tile_map: TileMap,
    start: Tuple[int, int],
    goal: Tuple[int, int],
    *,
    is_npc: bool = False,
    max_search_nodes: int = 4096,
    allow_partial: bool = True,
) -> List[Tuple[int, int]]:
    """Exact OSRS BFS pathfinder (W, E, S, N, SW, SE, NW, NE expansion order)."""
    if start == goal:
        return []
    queue: collections.deque[Tuple[int, int]] = collections.deque([start])
    parent: Dict[Tuple[int, int], Optional[Tuple[int, int]]] = {start: None}
    best = start
    best_dist = abs(start[0] - goal[0]) + abs(start[1] - goal[1])
    visited_count = 0

    while queue and visited_count < max_search_nodes:
        cx, cy = queue.popleft()
        visited_count += 1
        for dx, dy in OSRS_BFS_DIRS:
            nx, ny = cx + dx, cy + dy
            nxt = (nx, ny)
            if nxt in parent:
                continue
            if not tile_map.can_step(cx, cy, dx, dy, is_npc=is_npc):
                continue
            parent[nxt] = (cx, cy)
            if nxt == goal:
                best = nxt
                queue.clear()
                break
            d = abs(nx - goal[0]) + abs(ny - goal[1])
            if d < best_dist:
                best_dist = d
                best = nxt
            queue.append(nxt)

    target = goal if goal in parent else (best if allow_partial and best != start else None)
    if target is None:
        return []

    path: List[Tuple[int, int]] = []
    cur: Optional[Tuple[int, int]] = target
    while cur is not None and cur != start:
        path.append(cur)
        cur = parent[cur]
    path.reverse()
    return path


class MapFormatError(ValueError):
    """Raised when an Archive 5 terrain or location payload is malformed."""


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


def _grid_4x64x64(fill: Any = 0) -> List[List[List[Any]]]:
    return [
        [[fill for _ in range(REGION_SIZE)] for _ in range(REGION_SIZE)]
        for _ in range(PLANE_COUNT)
    ]


@dataclasses.dataclass
class TerrainSquare:
    """Decoded 4 x 64 x 64 OSRS terrain square."""

    region_x: int
    region_z: int
    heights: List[List[List[int]]]
    overlay_ids: List[List[List[int]]]
    overlay_shapes: List[List[List[int]]]
    overlay_rotations: List[List[List[int]]]
    render_flags: List[List[List[int]]]
    underlay_ids: List[List[List[int]]]
    explicit_heights: List[List[List[Optional[int]]]] = dataclasses.field(
        default_factory=lambda: _grid_4x64x64(None)
    )
    format_version: str = "u8"

    @classmethod
    def empty(
        cls,
        region_x: int = 0,
        region_z: int = 0,
        format_version: str = "u8",
    ) -> "TerrainSquare":
        heights = _grid_4x64x64(0)
        for p in range(1, PLANE_COUNT):
            for x in range(REGION_SIZE):
                for y in range(REGION_SIZE):
                    heights[p][x][y] = heights[p - 1][x][y] - 240
        return cls(
            region_x=region_x,
            region_z=region_z,
            heights=heights,
            overlay_ids=_grid_4x64x64(0),
            overlay_shapes=_grid_4x64x64(0),
            overlay_rotations=_grid_4x64x64(0),
            render_flags=_grid_4x64x64(0),
            underlay_ids=_grid_4x64x64(0),
            explicit_heights=_grid_4x64x64(None),
            format_version=format_version,
        )

    def set_explicit_height(self, plane: int, x: int, y: int, raw_height_byte: int) -> None:
        """Set explicit opcode-1 height byte at (plane, x, y) and refresh upper auto-heights."""
        if not 0 <= raw_height_byte <= 255:
            raise ValueError(f"Explicit height byte out of range: {raw_height_byte}")
        self.explicit_heights[plane][x][y] = raw_height_byte
        self.heights[plane][x][y] = 0 if raw_height_byte == 1 else raw_height_byte * 8
        for p in range(plane + 1, PLANE_COUNT):
            if self.explicit_heights[p][x][y] is None:
                self.heights[p][x][y] = self.heights[p - 1][x][y] - 240

    def plane_stats(self, plane: int) -> Dict[str, int]:
        if not 0 <= plane < PLANE_COUNT:
            raise ValueError(f"Plane out of range: {plane}")
        blocked = 0
        bridges = 0
        roofs = 0
        overlays = 0
        underlays = 0
        for x in range(REGION_SIZE):
            for y in range(REGION_SIZE):
                fl = self.render_flags[plane][x][y]
                if fl & RENDER_FLAG_BLOCKED:
                    blocked += 1
                if fl & RENDER_FLAG_BRIDGE:
                    bridges += 1
                if fl & RENDER_FLAG_ROOF:
                    roofs += 1
                if self.overlay_ids[plane][x][y] != 0:
                    overlays += 1
                if self.underlay_ids[plane][x][y] != 0:
                    underlays += 1
        return {
            "blocked_tiles": blocked,
            "bridge_tiles": bridges,
            "roof_tiles": roofs,
            "overlay_tiles": overlays,
            "underlay_tiles": underlays,
        }


@dataclasses.dataclass(frozen=True)
class MapLoc:
    """Single placed map location instance in a 64x64 region."""

    loc_id: int
    plane: int
    x: int
    y: int
    loc_type: int
    rotation: int


@dataclasses.dataclass(frozen=True)
class LocCollisionDef:
    """Minimal Archive 2 location definition metadata needed for collision."""

    size_x: int = 1
    size_y: int = 1
    interact_type: int = 2
    blocks_projectile: bool = True
    is_gate: bool = False


_DEFAULT_LOC_DEF = LocCollisionDef(
    size_x=1,
    size_y=1,
    interact_type=2,
    blocks_projectile=True,
    is_gate=False,
)


@dataclasses.dataclass(frozen=True)
class CollisionSummary:
    """Aggregate metrics produced while building a 64x64 collision map."""

    plane: int
    blocked_terrain_tiles: int
    bridge_shifted_tiles: int
    locs_considered: int
    locs_applied: int
    walls_applied: int
    wall_corners_applied: int
    wall_pillars_applied: int
    solid_objects_applied: int
    ground_decor_blocked: int
    gates_registered: int
    walk_blocked_tiles: int
    projectile_blocked_tiles: int
    walled_tiles: int


@dataclasses.dataclass
class CollisionBuildResult:
    """Combined TileMap, full 64x64 OSRS bitmask grid, and summary metrics."""

    tile_map: Any  # sim/pathfinding.TileMap
    osrs_flags: List[List[int]]
    summary: CollisionSummary


# ---------------------------------------------------------------------------
# Deterministic Perlin-Style Default Height Helper (optional for opcode 0)
# ---------------------------------------------------------------------------


def _noise_hash(x: int, y: int) -> int:
    n = (x + y * 57) & 0xFFFFFFFF
    n = ((n << 13) ^ n) & 0xFFFFFFFF
    t = (n * ((n * n * 15731 + 789221) & 0x7FFFFFFF) + 1376312589) & 0x7FFFFFFF
    return 255 - ((t >> 19) & 0xFF)


def _smoothed_noise(x: int, y: int) -> int:
    corners = (
        _noise_hash(x - 1, y - 1)
        + _noise_hash(x + 1, y - 1)
        + _noise_hash(x - 1, y + 1)
        + _noise_hash(x + 1, y + 1)
    ) // 16
    sides = (
        _noise_hash(x - 1, y)
        + _noise_hash(x + 1, y)
        + _noise_hash(x, y - 1)
        + _noise_hash(x, y + 1)
    ) // 8
    center = _noise_hash(x, y) // 4
    return corners + sides + center


def _cos_interp(a: int, b: int, frac: int, scale: int) -> int:
    angle = math.pi * frac / scale
    f = (1.0 - math.cos(angle)) * 0.5
    return int(a * (1.0 - f) + b * f)


def _interp_noise(x: int, y: int, scale: int) -> int:
    ix, fx = divmod(x, scale)
    iy, fy = divmod(y, scale)
    v1 = _smoothed_noise(ix, iy)
    v2 = _smoothed_noise(ix + 1, iy)
    v3 = _smoothed_noise(ix, iy + 1)
    v4 = _smoothed_noise(ix + 1, iy + 1)
    i1 = _cos_interp(v1, v2, fx, scale)
    i2 = _cos_interp(v3, v4, fx, scale)
    return _cos_interp(i1, i2, fy, scale)


def perlin_tile_height(world_x: int, world_y: int) -> int:
    """Deterministic multi-octave Perlin-style height estimate for plane 0 opcode 0."""
    wx = world_x + 932731
    wy = world_y + 556238
    h = (
        _interp_noise(wx + 45365, wy + 91923, 4)
        - 128
        + ((_interp_noise(wx + 10294, wy + 37821, 2) - 128) >> 1)
        + ((_interp_noise(wx, wy, 1) - 128) >> 2)
    )
    h = int(h * 0.3) + 35
    if h < 10:
        h = 10
    elif h > 60:
        h = 60
    return h * 8


# ---------------------------------------------------------------------------
# Terrain Decoder & Synthetic Encoder (Archive 5: m{rx}_{rz} or File 0)
# ---------------------------------------------------------------------------


def _decode_terrain_with_width(
    payload: bytes,
    opcode_width: int,
    region_x: int = 0,
    region_z: int = 0,
    use_perlin: bool = False,
) -> Tuple[TerrainSquare, int]:
    """Decode a 4x64x64 terrain stream using either 1-byte (classic) or 2-byte (rev 243) opcodes."""
    if opcode_width not in (1, 2):
        raise ValueError(f"Unsupported opcode_width: {opcode_width}")

    reader = ByteReader(payload)
    heights = _grid_4x64x64(0)
    overlay_ids = _grid_4x64x64(0)
    overlay_shapes = _grid_4x64x64(0)
    overlay_rotations = _grid_4x64x64(0)
    render_flags = _grid_4x64x64(0)
    underlay_ids = _grid_4x64x64(0)
    explicit_heights = _grid_4x64x64(None)

    read_op = reader.read_u8 if opcode_width == 1 else reader.read_u16
    read_overlay = reader.read_u8 if opcode_width == 1 else reader.read_u16

    for plane in range(PLANE_COUNT):
        for x in range(REGION_SIZE):
            for y in range(REGION_SIZE):
                while True:
                    op = read_op()
                    if op == 0:
                        if plane == 0:
                            if use_perlin:
                                heights[0][x][y] = perlin_tile_height(
                                    region_x * REGION_SIZE + x,
                                    region_z * REGION_SIZE + y,
                                )
                            else:
                                heights[0][x][y] = 0
                        else:
                            heights[plane][x][y] = heights[plane - 1][x][y] - 240
                        break
                    if op == 1:
                        raw_h = reader.read_u8()
                        explicit_heights[plane][x][y] = raw_h
                        heights[plane][x][y] = 0 if raw_h == 1 else raw_h * 8
                        break
                    if 2 <= op <= 49:
                        overlay_ids[plane][x][y] = read_overlay()
                        overlay_shapes[plane][x][y] = (op - 2) >> 2
                        overlay_rotations[plane][x][y] = (op - 2) & 3
                    elif 50 <= op <= 81:
                        render_flags[plane][x][y] = op - 49
                    else:
                        underlay_ids[plane][x][y] = op - 81

    fmt = "u8" if opcode_width == 1 else "u16"
    square = TerrainSquare(
        region_x=region_x,
        region_z=region_z,
        heights=heights,
        overlay_ids=overlay_ids,
        overlay_shapes=overlay_shapes,
        overlay_rotations=overlay_rotations,
        render_flags=render_flags,
        underlay_ids=underlay_ids,
        explicit_heights=explicit_heights,
        format_version=fmt,
    )
    return square, reader.remaining


def decode_terrain(
    payload: bytes,
    region_x: int = 0,
    region_z: int = 0,
    format_mode: str = "auto",
    use_perlin: bool = False,
) -> TerrainSquare:
    """Decode an Archive 5 terrain payload into a 4x64x64 TerrainSquare.

    Args:
        payload: Decompressed terrain bytes.
        region_x: Region X coordinate (e.g. 50 for Lumbridge).
        region_z: Region Z/Y coordinate (e.g. 50 for Lumbridge).
        format_mode: "auto", "u8" (classic 1-byte opcodes), or "u16" (build-243 2-byte opcodes).
        use_perlin: If True, compute deterministic Perlin-style height on plane 0 opcode 0;
                    if False (default), plane 0 opcode 0 defaults to height 0.
    """
    if format_mode == "u8":
        try:
            sq, rem = _decode_terrain_with_width(payload, 1, region_x, region_z, use_perlin)
        except ValueError as exc:
            raise MapFormatError(f"Failed decoding u8 terrain: {exc}") from exc
        if rem > 1:
            raise MapFormatError(f"Trailing {rem} unparsed bytes in u8 terrain payload")
        return sq

    if format_mode == "u16":
        try:
            sq, rem = _decode_terrain_with_width(payload, 2, region_x, region_z, use_perlin)
        except ValueError as exc:
            raise MapFormatError(f"Failed decoding u16 terrain: {exc}") from exc
        if rem > 1:
            raise MapFormatError(f"Trailing {rem} unparsed bytes in u16 terrain payload")
        return sq

    if format_mode != "auto":
        raise ValueError(f"Invalid format_mode: {format_mode!r}")

    # Auto-detect: try u8 first if payload < 32768, else try u16 first, requiring exact or 1-byte trailer match.
    order = (1, 2) if len(payload) < PLANE_COUNT * REGION_SIZE * REGION_SIZE * 2 else (2, 1)
    last_err: Optional[Exception] = None
    for width in order:
        try:
            sq, rem = _decode_terrain_with_width(payload, width, region_x, region_z, use_perlin)
            if rem in (0, 1):
                return sq
            last_err = MapFormatError(
                f"Width-{width} terrain decode left {rem} trailing bytes"
            )
        except ValueError as exc:
            last_err = exc
    raise MapFormatError(f"Unable to decode terrain payload (len={len(payload)}): {last_err}")


def encode_terrain(
    terrain: TerrainSquare,
    format_mode: Optional[str] = None,
) -> bytes:
    """Encode a TerrainSquare back into an Archive 5 terrain byte stream (u8 or u16)."""
    fmt = format_mode or terrain.format_version or "u8"
    if fmt not in ("u8", "u16"):
        raise ValueError(f"Unsupported terrain format_mode: {fmt!r}")

    out = bytearray()

    def write_op(val: int) -> None:
        if fmt == "u8":
            if not 0 <= val <= 255:
                raise ValueError(f"u8 terrain opcode out of range: {val}")
            out.append(val)
        else:
            if not 0 <= val <= 65535:
                raise ValueError(f"u16 terrain opcode out of range: {val}")
            out.extend(struct.pack(">H", val))

    for plane in range(PLANE_COUNT):
        for x in range(REGION_SIZE):
            for y in range(REGION_SIZE):
                ov = terrain.overlay_ids[plane][x][y]
                shape = terrain.overlay_shapes[plane][x][y]
                rot = terrain.overlay_rotations[plane][x][y]
                if ov != 0 or shape != 0 or rot != 0:
                    if not (0 <= shape <= 11 and 0 <= rot <= 3):
                        raise ValueError(f"Invalid overlay shape/rot: {shape}/{rot}")
                    write_op(2 + (shape << 2) + rot)
                    write_op(ov)

                fl = terrain.render_flags[plane][x][y]
                if fl != 0:
                    if not 1 <= fl <= 32:
                        raise ValueError(f"Render flags out of range (1..32): {fl}")
                    write_op(49 + fl)

                un = terrain.underlay_ids[plane][x][y]
                if un != 0:
                    write_op(81 + un)

                exp_h = terrain.explicit_heights[plane][x][y]
                if exp_h is not None:
                    if not 0 <= exp_h <= 255:
                        raise ValueError(f"Explicit height byte out of range: {exp_h}")
                    write_op(1)
                    out.append(exp_h)
                else:
                    h = terrain.heights[plane][x][y]
                    auto_h = 0 if plane == 0 else terrain.heights[plane - 1][x][y] - 240
                    if h == auto_h:
                        write_op(0)
                    else:
                        if h < 0 or h % 8 != 0 or (h // 8) > 255:
                            raise ValueError(
                                f"Height {h} at ({plane},{x},{y}) not representable as u8*8"
                            )
                        raw_h = 1 if h == 0 else (h // 8)
                        if raw_h == 1 and h == 8:
                            raise ValueError(
                                "Height 8 cannot be encoded with opcode 1 (val==1 decodes to 0)"
                            )
                        write_op(1)
                        out.append(raw_h)

    return bytes(out)


# ---------------------------------------------------------------------------
# Map Locations Decoder & Encoder (Archive 5: l{rx}_{rz} or File 1)
# ---------------------------------------------------------------------------


def _write_u_smart(out: bytearray, val: int) -> None:
    if val < 0 or val > 32767:
        raise ValueError(f"u_smart out of range (0..32767): {val}")
    if val < 128:
        out.append(val)
    else:
        out.extend(struct.pack(">H", val | 0x8000))


def _write_varint_sum(out: bytearray, val: int) -> None:
    if val < 0:
        raise ValueError(f"varint_sum must be non-negative: {val}")
    while val >= 32767:
        _write_u_smart(out, 32767)
        val -= 32767
    _write_u_smart(out, val)


def decode_map_locs(payload: bytes) -> List[MapLoc]:
    """Decode decompressed Archive 5 map location stream into a list of MapLoc entries."""
    reader = ByteReader(payload)
    locs: List[MapLoc] = []
    loc_id = -1

    while reader.remaining > 0:
        try:
            delta_id = reader.read_varint_sum()
        except ValueError as exc:
            raise MapFormatError(f"Truncated loc_id delta: {exc}") from exc
        if delta_id == 0:
            break
        loc_id += delta_id

        pos = 0
        while True:
            try:
                delta_pos = reader.read_u_smart()
            except ValueError as exc:
                raise MapFormatError(f"Truncated loc coord delta for loc_id={loc_id}: {exc}") from exc
            if delta_pos == 0:
                break
            pos += delta_pos - 1
            if pos >= (PLANE_COUNT << 12):
                raise MapFormatError(f"Packed loc coordinate out of range: {pos}")
            plane = (pos >> 12) & 0x03
            x = (pos >> 6) & 0x3F
            y = pos & 0x3F
            try:
                attr = reader.read_u8()
            except ValueError as exc:
                raise MapFormatError(f"Truncated loc attr for loc_id={loc_id}: {exc}") from exc
            loc_type = attr >> 2
            rotation = attr & 0x03
            locs.append(
                MapLoc(
                    loc_id=loc_id,
                    plane=plane,
                    x=x,
                    y=y,
                    loc_type=loc_type,
                    rotation=rotation,
                )
            )

    return locs


def encode_map_locs(locs: Sequence[MapLoc]) -> bytes:
    """Encode MapLoc entries into an Archive 5 delta-compressed location stream."""
    grouped: Dict[int, List[Tuple[int, int]]] = {}
    for loc in locs:
        if loc.loc_id < 0:
            raise ValueError(f"Negative loc_id: {loc.loc_id}")
        if not (0 <= loc.plane < PLANE_COUNT and 0 <= loc.x < REGION_SIZE and 0 <= loc.y < REGION_SIZE):
            raise ValueError(f"Loc coord out of bounds: ({loc.plane}, {loc.x}, {loc.y})")
        if not (0 <= loc.loc_type <= 63 and 0 <= loc.rotation <= 3):
            raise ValueError(f"Invalid loc type/rot: {loc.loc_type}/{loc.rotation}")
        packed_pos = (loc.plane << 12) | (loc.x << 6) | loc.y
        attr = (loc.loc_type << 2) | (loc.rotation & 3)
        grouped.setdefault(loc.loc_id, []).append((packed_pos, attr))

    out = bytearray()
    prev_id = -1
    for loc_id in sorted(grouped.keys()):
        delta_id = loc_id - prev_id
        _write_varint_sum(out, delta_id)
        prev_id = loc_id

        entries = sorted(grouped[loc_id], key=lambda item: item[0])
        prev_pos = 0
        for packed_pos, attr in entries:
            delta_pos = (packed_pos - prev_pos) + 1
            _write_u_smart(out, delta_pos)
            out.append(attr)
            prev_pos = packed_pos
        _write_u_smart(out, 0)

    _write_u_smart(out, 0)
    return bytes(out)


def decode_map_locs_container(
    raw_container: bytes,
    xtea_key: Optional[Sequence[int]] = None,
) -> List[MapLoc]:
    """Decrypt (optional XTEA) + decompress a JS5 container and decode its map locations."""
    ctr = decode_js5_container_xtea(raw_container, key=xtea_key)
    return decode_map_locs(ctr.payload)


def encode_map_locs_container(
    locs: Sequence[MapLoc],
    xtea_key: Optional[Sequence[int]] = None,
    compression: int = COMPRESSION_GZIP,
) -> bytes:
    """Encode MapLoc entries into a JS5 container, optionally encrypting with XTEA."""
    payload = encode_map_locs(locs)
    raw = encode_js5_container(payload, compression_type=compression)
    if xtea_key is None or [w & 0xFFFFFFFF for w in xtea_key] == [0, 0, 0, 0]:
        return raw
    ctype, clen = struct.unpack_from(">BI", raw, 0)
    header_len = 5 if ctype == COMPRESSION_NONE else 9
    body_end = header_len + clen
    enc_body = xtea_encrypt_blocks(raw[5:body_end], xtea_key)
    return raw[:5] + enc_body + raw[body_end:]


# ---------------------------------------------------------------------------
# 64x64 OSRS Tile Collision Bitmask Builder
# ---------------------------------------------------------------------------


def _add_osrs_flag(grid: List[List[int]], x: int, y: int, flag: int) -> None:
    if 0 <= x < REGION_SIZE and 0 <= y < REGION_SIZE:
        grid[x][y] |= flag


def _add_osrs_edge_wall(
    grid: List[List[int]],
    x: int,
    y: int,
    side: str,
    blocks_projectile: bool,
) -> None:
    if side == "W":
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_WEST))
        _add_osrs_flag(grid, x - 1, y, int(OSRSCollisionFlag.WALL_EAST))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_WEST_PROJ))
            _add_osrs_flag(grid, x - 1, y, int(OSRSCollisionFlag.WALL_EAST_PROJ))
    elif side == "N":
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_NORTH))
        _add_osrs_flag(grid, x, y + 1, int(OSRSCollisionFlag.WALL_SOUTH))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_NORTH_PROJ))
            _add_osrs_flag(grid, x, y + 1, int(OSRSCollisionFlag.WALL_SOUTH_PROJ))
    elif side == "E":
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_EAST))
        _add_osrs_flag(grid, x + 1, y, int(OSRSCollisionFlag.WALL_WEST))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_EAST_PROJ))
            _add_osrs_flag(grid, x + 1, y, int(OSRSCollisionFlag.WALL_WEST_PROJ))
    elif side == "S":
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_SOUTH))
        _add_osrs_flag(grid, x, y - 1, int(OSRSCollisionFlag.WALL_NORTH))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_SOUTH_PROJ))
            _add_osrs_flag(grid, x, y - 1, int(OSRSCollisionFlag.WALL_NORTH_PROJ))


def _add_osrs_pillar(
    grid: List[List[int]],
    x: int,
    y: int,
    rotation: int,
    blocks_projectile: bool,
) -> None:
    if rotation == 0:  # NW corner
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_NORTHWEST))
        _add_osrs_flag(grid, x - 1, y + 1, int(OSRSCollisionFlag.WALL_SOUTHEAST))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_NORTHWEST_PROJ))
            _add_osrs_flag(grid, x - 1, y + 1, int(OSRSCollisionFlag.WALL_SOUTHEAST_PROJ))
    elif rotation == 1:  # NE corner
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_NORTHEAST))
        _add_osrs_flag(grid, x + 1, y + 1, int(OSRSCollisionFlag.WALL_SOUTHWEST))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_NORTHEAST_PROJ))
            _add_osrs_flag(grid, x + 1, y + 1, int(OSRSCollisionFlag.WALL_SOUTHWEST_PROJ))
    elif rotation == 2:  # SE corner
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_SOUTHEAST))
        _add_osrs_flag(grid, x + 1, y - 1, int(OSRSCollisionFlag.WALL_NORTHWEST))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_SOUTHEAST_PROJ))
            _add_osrs_flag(grid, x + 1, y - 1, int(OSRSCollisionFlag.WALL_NORTHWEST_PROJ))
    elif rotation == 3:  # SW corner
        _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_SOUTHWEST))
        _add_osrs_flag(grid, x - 1, y - 1, int(OSRSCollisionFlag.WALL_NORTHEAST))
        if blocks_projectile:
            _add_osrs_flag(grid, x, y, int(OSRSCollisionFlag.WALL_SOUTHWEST_PROJ))
            _add_osrs_flag(grid, x - 1, y - 1, int(OSRSCollisionFlag.WALL_NORTHEAST_PROJ))


def build_collision_result(
    terrain: TerrainSquare,
    locs: Optional[Sequence[MapLoc]] = None,
    loc_defs: Optional[Mapping[int, LocCollisionDef]] = None,
    plane: int = 0,
    default_loc_def: Optional[LocCollisionDef] = None,
) -> CollisionBuildResult:
    """Build a 64x64 TileMap + full OSRS collision bitmask grid + summary for `plane` (0..3)."""
    if not 0 <= plane < PLANE_COUNT:
        raise ValueError(f"Plane must be in 0..{PLANE_COUNT - 1}, got {plane}")

    tile_map = TileMap(REGION_SIZE, REGION_SIZE)
    osrs_flags = [[0 for _ in range(REGION_SIZE)] for _ in range(REGION_SIZE)]

    blocked_terrain_tiles = 0
    bridge_shifted_tiles = 0

    # 1. Terrain blocked & roof flags with exact OSRS bridge plane-shift:
    #    If (render_flags[1][x][y] & 0x02) != 0, every source plane shifts down by 1.
    for x in range(REGION_SIZE):
        for y in range(REGION_SIZE):
            is_bridge = bool(terrain.render_flags[1][x][y] & RENDER_FLAG_BRIDGE)
            if is_bridge:
                bridge_shifted_tiles += 1
            for src_plane in range(PLANE_COUNT):
                eff_plane = src_plane - 1 if is_bridge else src_plane
                if eff_plane != plane:
                    continue
                rf = terrain.render_flags[src_plane][x][y]
                if rf & RENDER_FLAG_BLOCKED:
                    # Blocked floor / water (WR_GRND, bit 21) stops player walking, NOT projectiles/NPCs.
                    tile_map.add_flag(x, y, CollisionFlag.WR_GRND)
                    osrs_flags[x][y] |= int(OSRSCollisionFlag.WR_GRND)
                    blocked_terrain_tiles += 1
                if rf & RENDER_FLAG_ROOF:
                    tile_map.add_flag(x, y, CollisionFlag.ROOF)
                    osrs_flags[x][y] |= int(OSRSCollisionFlag.ROOF)

    # 2. Map locations with bridge plane-shift and OSRS loc_type / rotation rules.
    fallback_def = default_loc_def if default_loc_def is not None else _DEFAULT_LOC_DEF
    locs_considered = 0
    locs_applied = 0
    walls_applied = 0
    wall_corners_applied = 0
    wall_pillars_applied = 0
    solid_objects_applied = 0
    ground_decor_blocked = 0
    gates_registered = 0

    for loc in locs or ():
        if not (
            0 <= loc.plane < PLANE_COUNT
            and 0 <= loc.x < REGION_SIZE
            and 0 <= loc.y < REGION_SIZE
        ):
            continue

        is_bridge = bool(terrain.render_flags[1][loc.x][loc.y] & RENDER_FLAG_BRIDGE)
        eff_plane = loc.plane - 1 if is_bridge else loc.plane
        if eff_plane != plane:
            continue

        locs_considered += 1
        ldef = (
            loc_defs[loc.loc_id]
            if (loc_defs is not None and loc.loc_id in loc_defs)
            else fallback_def
        )
        rot = loc.rotation & 3
        ltype = loc.loc_type

        if ltype == 0:
            # Straight wall / fence / door / gate
            if ldef.interact_type != 0:
                side = _ROT_TO_SIDE[rot]
                if ldef.is_gate:
                    tile_map.add_gate(
                        loc.x,
                        loc.y,
                        side,
                        is_open=False,
                        blocks_projectile=ldef.blocks_projectile,
                    )
                    gates_registered += 1
                else:
                    tile_map.add_edge_wall(
                        loc.x,
                        loc.y,
                        side,
                        blocks_projectile=ldef.blocks_projectile,
                    )
                _add_osrs_edge_wall(osrs_flags, loc.x, loc.y, side, ldef.blocks_projectile)
                walls_applied += 1
                locs_applied += 1

        elif ltype in (1, 3):
            # Wall diagonal/square corner pillars (recorded in full 32-bit OSRS bitmask)
            if ldef.interact_type != 0:
                tile_map.add_pillar(loc.x, loc.y, rot, blocks_projectile=ldef.blocks_projectile)
                _add_osrs_pillar(osrs_flags, loc.x, loc.y, rot, ldef.blocks_projectile)
                wall_pillars_applied += 1
                locs_applied += 1

        elif ltype == 2:
            # L-shaped corner wall: blocks two adjacent edges
            if ldef.interact_type != 0:
                side_a, side_b = _CORNER_WALL_SIDES[rot]
                tile_map.add_edge_wall(
                    loc.x, loc.y, side_a, blocks_projectile=ldef.blocks_projectile
                )
                tile_map.add_edge_wall(
                    loc.x, loc.y, side_b, blocks_projectile=ldef.blocks_projectile
                )
                _add_osrs_edge_wall(osrs_flags, loc.x, loc.y, side_a, ldef.blocks_projectile)
                _add_osrs_edge_wall(osrs_flags, loc.x, loc.y, side_b, ldef.blocks_projectile)
                wall_corners_applied += 1
                locs_applied += 1

        elif ltype in (9, 10, 11):
            # Type 9 (diagonal wall) and Types 10/11 (scenery / solid objects)
            if ldef.interact_type != 0:
                if ltype == 9:
                    span_x, span_y = 1, 1
                elif rot in (1, 3):
                    span_x, span_y = ldef.size_y, ldef.size_x
                else:
                    span_x, span_y = ldef.size_x, ldef.size_y

                for dx in range(span_x):
                    for dy in range(span_y):
                        tx, ty = loc.x + dx, loc.y + dy
                        if tile_map.in_bounds(tx, ty):
                            tile_map.set_solid_object(
                                tx, ty, blocks_projectile=ldef.blocks_projectile
                            )
                            osrs_flags[tx][ty] |= int(OSRSCollisionFlag.OBJECT)
                            if ldef.blocks_projectile:
                                osrs_flags[tx][ty] |= int(OSRSCollisionFlag.OBJECT_PROJ)
                solid_objects_applied += 1
                locs_applied += 1

        elif ltype == 22:
            # Ground decoration: blocks walking only when interact_type == 1 (WR_GROUND_DECOR, bit 18)
            if ldef.interact_type == 1:
                tile_map.add_flag(loc.x, loc.y, CollisionFlag.WR_GROUND_DECOR)
                osrs_flags[loc.x][loc.y] |= int(OSRSCollisionFlag.WR_GROUND_DECOR)
                ground_decor_blocked += 1
                locs_applied += 1

    # 3. Compute aggregate 32-bit TileMap bitmask counts.
    walk_blocked = 0
    proj_blocked = 0
    walled = 0
    for x in range(REGION_SIZE):
        for y in range(REGION_SIZE):
            f = tile_map.get_flags(x, y)
            if f & COL_SQ_BLOCKED:
                walk_blocked += 1
            if f & int(CollisionFlag.VIS_LOC):
                proj_blocked += 1
            if f & COL_WALK_BLOCK_FLAGS:
                walled += 1

    summary = CollisionSummary(
        plane=plane,
        blocked_terrain_tiles=blocked_terrain_tiles,
        bridge_shifted_tiles=bridge_shifted_tiles,
        locs_considered=locs_considered,
        locs_applied=locs_applied,
        walls_applied=walls_applied,
        wall_corners_applied=wall_corners_applied,
        wall_pillars_applied=wall_pillars_applied,
        solid_objects_applied=solid_objects_applied,
        ground_decor_blocked=ground_decor_blocked,
        gates_registered=gates_registered,
        walk_blocked_tiles=walk_blocked,
        projectile_blocked_tiles=proj_blocked,
        walled_tiles=walled,
    )
    return CollisionBuildResult(tile_map=tile_map, osrs_flags=osrs_flags, summary=summary)


def build_collision_map(
    terrain: TerrainSquare,
    locs: Optional[Sequence[MapLoc]] = None,
    loc_defs: Optional[Mapping[int, LocCollisionDef]] = None,
    plane: int = 0,
    default_loc_def: Optional[LocCollisionDef] = None,
    with_summary: bool = False,
) -> Union[Any, CollisionBuildResult]:
    """Build a 64x64 TileMap (or CollisionBuildResult when with_summary=True) for `plane`."""
    res = build_collision_result(
        terrain=terrain,
        locs=locs,
        loc_defs=loc_defs,
        plane=plane,
        default_loc_def=default_loc_def,
    )
    return res if with_summary else res.tile_map


# ---------------------------------------------------------------------------
# Archive 5 Region Loader (Classic Named DJB2 & Build-243 Unified Group Layout)
# ---------------------------------------------------------------------------


def region_group_id(region_x: int, region_z: int) -> int:
    """Compute unified Archive 5 region group ID ((rx << 8) | rz)."""
    return ((region_x & 0xFF) << 8) | (region_z & 0xFF)


def fetch_region_data(
    client: OpenRS2Client,
    ref_table: FullReferenceTable,
    region_x: int,
    region_z: int,
    xtea_key: Optional[Sequence[int]] = None,
) -> Tuple[TerrainSquare, List[MapLoc], Dict[str, Any]]:
    """Fetch and decode terrain + locations for (region_x, region_z) from Archive 5.

    Supports both:
      - Named Archive 5 tables (DJB2 lookup for m{rx}_{rz} and l{rx}_{rz})
      - Build-243 unnamed unified tables (group_id = (rx << 8) | rz, file 0 = terrain, file 1 = locs)
    """
    m_name = f"m{region_x}_{region_z}"
    l_name = f"l{region_x}_{region_z}"
    meta: Dict[str, Any] = {
        "region": f"{region_x}_{region_z}",
        "terrain_name": m_name,
        "locs_name": l_name,
        "terrain_djb2": djb2_hash(m_name),
        "locs_djb2": djb2_hash(l_name),
    }

    if ref_table.named:
        m_gid = ref_table.group_id_for_name(m_name)
        if m_gid is None:
            raise KeyError(f"Terrain group {m_name} not found in Archive 5 reference table")
        m_raw = client.fetch_group(ARCHIVE_MAPS, m_gid)
        m_ctr = decode_js5_container(m_raw)
        terrain = decode_terrain(m_ctr.payload, region_x=region_x, region_z=region_z)
        meta["layout"] = "named_djb2"
        meta["terrain_group_id"] = m_gid
        meta["terrain_bytes"] = len(m_ctr.payload)

        locs: List[MapLoc] = []
        l_gid = ref_table.group_id_for_name(l_name)
        meta["locs_group_id"] = l_gid
        if l_gid is not None:
            l_raw = client.fetch_group(ARCHIVE_MAPS, l_gid)
            try:
                locs = decode_map_locs_container(l_raw, xtea_key=xtea_key)
                meta["locs_decoded"] = True
            except Exception:
                meta["locs_decoded"] = False
        return terrain, locs, meta

    gid = region_group_id(region_x, region_z)
    entry = ref_table.groups.get(gid)
    if entry is None:
        raise KeyError(
            f"Unified region group {gid} ({region_x}_{region_z}) not found in Archive 5"
        )
    raw = client.fetch_group(ARCHIVE_MAPS, gid)
    ctr = decode_js5_container(raw)
    files = split_js5_group_files(ctr.payload, entry.file_ids)
    terrain_bytes = files.get(0, b"")
    locs_bytes = files.get(1, b"")

    terrain = decode_terrain(terrain_bytes, region_x=region_x, region_z=region_z)
    locs = decode_map_locs(locs_bytes) if locs_bytes else []

    meta["layout"] = "unified_region_group"
    meta["group_id"] = gid
    meta["file_ids"] = list(entry.file_ids)
    meta["terrain_bytes"] = len(terrain_bytes)
    meta["locs_bytes"] = len(locs_bytes)
    meta["terrain_format"] = terrain.format_version
    meta["locs_decoded"] = True
    return terrain, locs, meta


# ---------------------------------------------------------------------------
# Synthetic Lumbridge-Style Fixture (used by --mock and unit tests)
# ---------------------------------------------------------------------------


def build_synthetic_lumbridge_fixture() -> Tuple[
    TerrainSquare, List[MapLoc], Dict[int, LocCollisionDef]
]:
    """Construct a clean-room synthetic 64x64 Lumbridge-style region:
    - River Lum water strip at x in (30, 31, 32), y in 0..63 (plane 0 blocked)
    - Wooden river bridge at x in (30, 31, 32), y in (31, 32) (plane 1 bridge flag 0x02 + railings)
    - Cow-pen low fence enclosure at x in 10..18, y in 10..16 with a toggleable gate on W edge (10, 13)
    - Solid castle tower enclosure at x in 42..48, y in 20..26 with L-corners & heavy door at (42, 23)
    - Rotated 2x3 solid farmhouse at (20, 40) rot=1 (becomes 3x2 footprint)
    - Ground decoration bush (type 22, interact_type=1) at (25, 25) and walkable flower (interact_type=0) at (26, 25)
    """
    terrain = TerrainSquare.empty(region_x=50, region_z=50, format_version="u8")

    # Terrain heights, underlays, water, and bridge
    for x in range(REGION_SIZE):
        for y in range(REGION_SIZE):
            terrain.underlay_ids[0][x][y] = 48  # Grass
            if x in (30, 31, 32):
                terrain.render_flags[0][x][y] = RENDER_FLAG_BLOCKED
                terrain.overlay_ids[0][x][y] = 24  # Water overlay
                terrain.overlay_shapes[0][x][y] = 0
                terrain.overlay_rotations[0][x][y] = 0
                if y in (31, 32):
                    # Plane 1 bridge shifts plane 0 water to -1 (ignored) and plane 1 deck to plane 0
                    terrain.render_flags[1][x][y] = RENDER_FLAG_BRIDGE
                    terrain.overlay_ids[1][x][y] = 35  # Timber deck overlay

    loc_defs: Dict[int, LocCollisionDef] = {
        100: LocCollisionDef(size_x=1, size_y=1, interact_type=1, blocks_projectile=False, is_gate=False),  # Low fence
        101: LocCollisionDef(size_x=1, size_y=1, interact_type=1, blocks_projectile=False, is_gate=True),   # Cow-pen gate
        200: LocCollisionDef(size_x=1, size_y=1, interact_type=1, blocks_projectile=True, is_gate=False),   # Castle wall
        201: LocCollisionDef(size_x=1, size_y=1, interact_type=1, blocks_projectile=True, is_gate=True),    # Heavy castle door
        202: LocCollisionDef(size_x=1, size_y=1, interact_type=1, blocks_projectile=True, is_gate=False),   # Castle corner pillar
        300: LocCollisionDef(size_x=2, size_y=3, interact_type=2, blocks_projectile=True, is_gate=False),   # Farmhouse (2x3)
        400: LocCollisionDef(size_x=1, size_y=1, interact_type=1, blocks_projectile=False, is_gate=False),  # Bridge railing
        500: LocCollisionDef(size_x=1, size_y=1, interact_type=1, blocks_projectile=False, is_gate=False),  # Blocking ground decor
        501: LocCollisionDef(size_x=1, size_y=1, interact_type=0, blocks_projectile=False, is_gate=False),  # Walkable flowers
    }

    locs: List[MapLoc] = []

    # 1. Cow-pen low fence [10..18] x [10..16], gate on West edge at (10, 13)
    for x in range(10, 19):
        locs.append(MapLoc(loc_id=100, plane=0, x=x, y=10, loc_type=0, rotation=ROT_SOUTH))
        locs.append(MapLoc(loc_id=100, plane=0, x=x, y=16, loc_type=0, rotation=ROT_NORTH))
    for y in range(10, 17):
        if y == 13:
            locs.append(MapLoc(loc_id=101, plane=0, x=10, y=y, loc_type=0, rotation=ROT_WEST))
        else:
            locs.append(MapLoc(loc_id=100, plane=0, x=10, y=y, loc_type=0, rotation=ROT_WEST))
        locs.append(MapLoc(loc_id=100, plane=0, x=18, y=y, loc_type=0, rotation=ROT_EAST))

    # 2. Castle room [42..48] x [20..26] using L-corners (type 2) + straight walls + heavy door at (42, 23)
    locs.append(MapLoc(loc_id=200, plane=0, x=42, y=26, loc_type=2, rotation=0))  # W + N
    locs.append(MapLoc(loc_id=200, plane=0, x=48, y=26, loc_type=2, rotation=1))  # N + E
    locs.append(MapLoc(loc_id=200, plane=0, x=48, y=20, loc_type=2, rotation=2))  # E + S
    locs.append(MapLoc(loc_id=200, plane=0, x=42, y=20, loc_type=2, rotation=3))  # S + W
    for x in range(43, 48):
        locs.append(MapLoc(loc_id=200, plane=0, x=x, y=20, loc_type=0, rotation=ROT_SOUTH))
        locs.append(MapLoc(loc_id=200, plane=0, x=x, y=26, loc_type=0, rotation=ROT_NORTH))
    for y in range(21, 26):
        if y == 23:
            locs.append(MapLoc(loc_id=201, plane=0, x=42, y=y, loc_type=0, rotation=ROT_WEST))
        else:
            locs.append(MapLoc(loc_id=200, plane=0, x=42, y=y, loc_type=0, rotation=ROT_WEST))
        locs.append(MapLoc(loc_id=200, plane=0, x=48, y=y, loc_type=0, rotation=ROT_EAST))

    # 3. Rotated 2x3 farmhouse at (20, 40), rot=1 -> occupies [20..22] x [40..41]
    locs.append(MapLoc(loc_id=300, plane=0, x=20, y=40, loc_type=10, rotation=1))

    # 4. Bridge railings on plane 1 (shifted down to plane 0 via bridge flag)
    for x in (30, 31, 32):
        locs.append(MapLoc(loc_id=400, plane=1, x=x, y=32, loc_type=0, rotation=ROT_NORTH))
        locs.append(MapLoc(loc_id=400, plane=1, x=x, y=31, loc_type=0, rotation=ROT_SOUTH))

    # 5. Ground decorations
    locs.append(MapLoc(loc_id=500, plane=0, x=25, y=25, loc_type=22, rotation=0))
    locs.append(MapLoc(loc_id=501, plane=0, x=26, y=25, loc_type=22, rotation=0))

    return terrain, locs, loc_defs


# ---------------------------------------------------------------------------
# CLI Modes (--mock and --smoke)
# ---------------------------------------------------------------------------


def run_mock() -> Dict[str, Any]:
    """Run synthetic Lumbridge-style encode/decode, collision, and pathfinding checks."""
    terrain, locs, loc_defs = build_synthetic_lumbridge_fixture()

    # Round-trip terrain & XTEA-encrypted map locs
    t_bytes = encode_terrain(terrain, format_mode="u8")
    t_dec = decode_terrain(t_bytes, region_x=50, region_z=50, format_mode="u8")

    xtea_key = (0x12345678, 0x9ABCDEF0, 0x0F1E2D3C, 0x4B5A6978)
    l_ctr = encode_map_locs_container(locs, xtea_key=xtea_key, compression=COMPRESSION_GZIP)
    l_dec = decode_map_locs_container(l_ctr, xtea_key=xtea_key)

    res = build_collision_result(t_dec, l_dec, loc_defs=loc_defs, plane=0)
    tm = res.tile_map

    # 1. Cow-pen fence: walk blocked while gate closed, LoS open over low fence
    pen_closed_path = osrs_bfs_path(tm, (7, 13), (14, 13), allow_partial=False)
    pen_los_over_fence = has_line_of_sight(tm, (7, 13), (14, 13))
    tm.set_gate_open((10, 13), True)
    pen_open_path = osrs_bfs_path(tm, (7, 13), (14, 13), allow_partial=False)

    # 2. Castle heavy door: both walk and LoS blocked until door opens
    castle_closed_path = osrs_bfs_path(tm, (40, 23), (45, 23), allow_partial=False)
    castle_closed_los = has_line_of_sight(tm, (40, 23), (45, 23))
    tm.set_gate_open((42, 23), True)
    castle_open_path = osrs_bfs_path(tm, (40, 23), (45, 23), allow_partial=False)
    castle_open_los = has_line_of_sight(tm, (40, 23), (45, 23))

    # 3. River bridge crossing vs blocked water
    bridge_path = osrs_bfs_path(tm, (28, 32), (34, 32), allow_partial=False)
    water_los = has_line_of_sight(tm, (28, 50), (34, 50))

    passed = (
        len(l_dec) == len(locs)
        and pen_closed_path == []
        and pen_los_over_fence is True
        and len(pen_open_path) > 0
        and pen_open_path[-1] == (14, 13)
        and castle_closed_path == []
        and castle_closed_los is False
        and len(castle_open_path) > 0
        and castle_open_los is True
        and len(bridge_path) > 0
        and bridge_path[-1] == (34, 32)
        and water_los is True
    )

    return {
        "mode": "mock",
        "ok": passed,
        "terrain_encoded_bytes": len(t_bytes),
        "locs_encoded_container_bytes": len(l_ctr),
        "locs_roundtrip_count": len(l_dec),
        "collision_summary": dataclasses.asdict(res.summary),
        "checks": {
            "cow_pen_closed_blocked": pen_closed_path == [],
            "cow_pen_los_over_low_fence": pen_los_over_fence,
            "cow_pen_open_path_len": len(pen_open_path),
            "castle_door_closed_walk_blocked": castle_closed_path == [],
            "castle_door_closed_los_blocked": not castle_closed_los,
            "castle_door_open_path_len": len(castle_open_path),
            "castle_door_open_los_clear": castle_open_los,
            "river_bridge_path_len": len(bridge_path),
            "river_water_los_clear": water_los,
        },
    }


def _find_walkable_pair(tile_map: Any) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
    """Find two well-separated walkable tiles on a real decoded region for BFS smoke check."""
    walkable: List[Tuple[int, int]] = []
    for x in range(8, REGION_SIZE - 8, 2):
        for y in range(8, REGION_SIZE - 8, 2):
            if (tile_map.get_flags(x, y) & COL_SQ_BLOCKED) == 0:
                walkable.append((x, y))
    if len(walkable) < 2:
        return None, None
    start = walkable[0]
    for cand in reversed(walkable):
        if abs(cand[0] - start[0]) + abs(cand[1] - start[1]) >= 12:
            path = osrs_bfs_path(tile_map, start, cand, max_search_nodes=4096, allow_partial=False)
            if path:
                return start, cand
    return start, walkable[-1]


def run_smoke(
    cache_id: int = DEFAULT_CACHE_ID,
    cache_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fetch live Archive 5 ref table + Lumbridge (50_50) & Varrock (50_53) from OpenRS2."""
    client = OpenRS2Client(cache_id=cache_id, cache_dir=cache_dir)
    rt = client.fetch_reference_table(ARCHIVE_MAPS)

    regions_out: Dict[str, Any] = {}
    all_ok = True

    for label, rx, rz in (("lumbridge_50_50", 50, 50), ("varrock_50_53", 50, 53)):
        terrain, locs, meta = fetch_region_data(client, rt, rx, rz)
        # Build plane 0 collision map from real terrain (+ terrain-only BFS check)
        terrain_only = build_collision_result(terrain, locs=None, plane=0)
        start, goal = _find_walkable_pair(terrain_only.tile_map)
        bfs_path = (
            osrs_bfs_path(
                terrain_only.tile_map,
                start,
                goal,
                max_search_nodes=4096,
                allow_partial=False,
            )
            if (start is not None and goal is not None)
            else []
        )
        # Also build combined terrain + real locs collision summary (default loc collision metadata)
        combined = build_collision_result(terrain, locs=locs, plane=0)

        region_ok = len(bfs_path) > 0 and (
            terrain_only.summary.blocked_terrain_tiles > 0
            or combined.summary.locs_applied > 0
        )
        if not region_ok:
            all_ok = False

        regions_out[label] = {
            "meta": meta,
            "plane0_terrain_stats": terrain.plane_stats(0),
            "plane1_terrain_stats": terrain.plane_stats(1),
            "decoded_locs_total": len(locs),
            "terrain_collision_summary": dataclasses.asdict(terrain_only.summary),
            "combined_collision_summary": dataclasses.asdict(combined.summary),
            "bfs_smoke": {
                "start": list(start) if start else None,
                "goal": list(goal) if goal else None,
                "path_steps": len(bfs_path),
                "reached_goal": bool(bfs_path and bfs_path[-1] == goal),
            },
        }

    return {
        "mode": "smoke",
        "ok": all_ok,
        "cache_id": cache_id,
        "archive_5": {
            "protocol": rt.protocol,
            "revision": rt.revision,
            "named": rt.named,
            "group_count": len(rt.groups),
        },
        "regions": regions_out,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean-room OSRS Archive 5 (Maps & Collision) decoder."
    )
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument(
        "--mock",
        action="store_true",
        help="Run offline synthetic Lumbridge-style terrain+loc collision & pathfinding check (default).",
    )
    mode.add_argument(
        "--smoke",
        action="store_true",
        help="Fetch real Archive 5 Lumbridge (50_50) & Varrock (50_53) from OpenRS2 and verify.",
    )
    parser.add_argument(
        "--cache-id",
        type=int,
        default=DEFAULT_CACHE_ID,
        help=f"OpenRS2 cache ID for --smoke (default: {DEFAULT_CACHE_ID}).",
    )
    parser.add_argument(
        "--openrs2",
        "--cache-dir",
        dest="cache_dir",
        type=Path,
        default=None,
        help="Optional local OpenRS2 cache directory (e.g. /tmp/openrs2-cache) for --smoke.",
    )
    args = parser.parse_args(argv)

    result = (
        run_smoke(cache_id=args.cache_id, cache_dir=args.cache_dir)
        if args.smoke
        else run_mock()
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
