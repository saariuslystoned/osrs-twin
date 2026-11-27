"""Clean-room 32-bit OSRS tile collision bitmasks, BFS pathfinding, and 16.16 DDA LoS/LoW."""

from __future__ import annotations

from collections import deque
from enum import IntFlag
from typing import Dict, Iterable, List, Optional, Tuple

Coord = Tuple[int, int]


class CollisionFlag(IntFlag):
    """Canonical 32-bit OSRS per-tile movement, sight, and terrain collision bitmask.

    Bit positions match ``include/freerunescape.h`` 1:1. Backward-compatible
    short aliases (``WALL_NORTH``, ``BLOCK_OBJECT``, ``BLOCK_PROJECTILE``, etc.)
    point directly to the canonical 32-bit flags.
    """

    NONE = 0x00000000

    # Primitive walk wall bits (0..7)
    W_NW = 1 << 0   # 0x00000001
    W_N  = 1 << 1   # 0x00000002
    W_NE = 1 << 2   # 0x00000004
    W_E  = 1 << 3   # 0x00000008
    W_SE = 1 << 4   # 0x00000010
    W_S  = 1 << 5   # 0x00000020
    W_SW = 1 << 6   # 0x00000040
    W_W  = 1 << 7   # 0x00000080

    # Solid object walk block (bit 8)
    LOC = 1 << 8    # 0x00000100

    # Primitive sight / projectile wall bits (9..16)
    V_NW = 1 << 9   # 0x00000200
    V_N  = 1 << 10  # 0x00000400
    V_NE = 1 << 11  # 0x00000800
    V_E  = 1 << 12  # 0x00001000
    V_SE = 1 << 13  # 0x00002000
    V_S  = 1 << 14  # 0x00004000
    V_SW = 1 << 15  # 0x00008000
    V_W  = 1 << 16  # 0x00010000

    # Solid sight/projectile block, terrain, actor, roof & universal bits (17..31)
    VIS_LOC               = 1 << 17  # 0x00020000
    WR_GROUND_DECOR       = 1 << 18  # 0x00040000
    BLOCK_NPC_AND_PLAYERS = 1 << 19  # 0x00080000
    ROOF                  = 1 << 20  # 0x00100000
    WR_GRND               = 1 << 21  # 0x00200000 (player-only floor/water/void)
    RESERVED_22           = 1 << 22  # 0x00400000
    RESERVED_23           = 1 << 23  # 0x00800000
    BLOCK_ALL             = 1 << 24  # 0x01000000 (universal / OOB sentinel)
    NPCS_OR_PLAYERS       = 1 << 25  # 0x02000000

    # Backward-compatible aliases mapped to canonical 32-bit positions
    WALL_NORTH       = W_N
    WALL_EAST        = W_E
    WALL_SOUTH       = W_S
    WALL_WEST        = W_W
    WALL_NORTH_PROJ  = V_N
    WALL_EAST_PROJ   = V_E
    WALL_SOUTH_PROJ  = V_S
    WALL_WEST_PROJ   = V_W
    BLOCK_OBJECT     = LOC
    BLOCK_PROJECTILE = VIS_LOC


# Composite bitmasks matching include/freerunescape.h
WALK_BLOCK_FLAGS = 0x000000FF
VIS_BLOCK_FLAGS  = 0x0001FE00
SQ_BLOCKED       = 0x01240100  # BLOCK_ALL | WR_GRND | WR_GROUND_DECOR | LOC
NPC_SQ_BLOCKED   = 0x01040100  # BLOCK_ALL | WR_GROUND_DECOR | LOC

# Start-tile LoS masks (omit bit 19 BLOCK_NPC_AND_PLAYERS)
VIS_N_NON_PC = 0x01020400
VIS_E_NON_PC = 0x01021000
VIS_S_NON_PC = 0x01024000
VIS_W_NON_PC = 0x01030000

# Intermediate-tile LoS masks (include bit 19 BLOCK_NPC_AND_PLAYERS)
LOS_INTERMEDIATE_N = 0x010A0400
LOS_INTERMEDIATE_E = 0x010A1000
LOS_INTERMEDIATE_S = 0x010A4000
LOS_INTERMEDIATE_W = 0x010B0000
LOS_START_BLOCKED  = 0x01020000  # BLOCK_ALL | VIS_LOC

# Player directional walk composite masks (include WR_GRND)
PL_WALK_NW   = 0x01240183
PL_WALK_N    = 0x01240102
PL_WALK_NE   = 0x0124010E
PL_WALK_E    = 0x01240108
PL_WALK_SE   = 0x01240138
PL_WALK_S    = 0x01240120
PL_WALK_SW   = 0x012401E0
PL_WALK_W    = 0x01240180
PL_WALK_NWSW = 0x012401E3
PL_WALK_NESE = 0x0124013E
PL_WALK_NWNE = 0x0124018F
PL_WALK_SWSE = 0x012401F8

# NPC directional walk composite masks (omit WR_GRND)
NPC_WALK_NW   = 0x01040183
NPC_WALK_N    = 0x01040102
NPC_WALK_NE   = 0x0104010E
NPC_WALK_E    = 0x01040108
NPC_WALK_SE   = 0x01040138
NPC_WALK_S    = 0x01040120
NPC_WALK_SW   = 0x010401E0
NPC_WALK_W    = 0x01040180
NPC_WALK_NWSW = 0x010401E3
NPC_WALK_NESE = 0x0104013E
NPC_WALK_NWNE = 0x0104018F
NPC_WALK_SWSE = 0x010401F8
NPC_WALK_NESW = 0x010401EE

_W_NW = int(CollisionFlag.W_NW)
_W_N  = int(CollisionFlag.W_N)
_W_NE = int(CollisionFlag.W_NE)
_W_E  = int(CollisionFlag.W_E)
_W_SE = int(CollisionFlag.W_SE)
_W_S  = int(CollisionFlag.W_S)
_W_SW = int(CollisionFlag.W_SW)
_W_W  = int(CollisionFlag.W_W)
_V_N  = int(CollisionFlag.V_N)
_V_E  = int(CollisionFlag.V_E)
_V_S  = int(CollisionFlag.V_S)
_V_W  = int(CollisionFlag.V_W)
_BLOCK_ALL = int(CollisionFlag.BLOCK_ALL)

# Exact OSRS BFS neighbor expansion priority:
# Cardinal West -> East -> South -> North, then diagonal SW -> SE -> NW -> NE.
OSRS_BFS_DIRS: Tuple[Tuple[int, int], ...] = (
    (-1, 0),   # West
    (1, 0),    # East
    (0, -1),   # South
    (0, 1),    # North
    (-1, -1),  # South-West
    (1, -1),   # South-East
    (-1, 1),   # North-West
    (1, 1),    # North-East
)


class TileMap:
    """2D discrete 32-bit OSRS collision grid with walls, pillars, fences, gates, and objects."""

    def __init__(self, width: int, height: int) -> None:
        if width <= 0 or height <= 0:
            raise ValueError("Map dimensions must be positive")
        self.width = width
        self.height = height
        self._flags: List[int] = [0] * (width * height)
        # Gates keyed by canonical edge ((x1, y1), (x2, y2)) -> (is_open, blocks_projectile)
        self._gates: Dict[Tuple[Coord, Coord], Tuple[bool, bool]] = {}

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def get_flags(self, x: int, y: int) -> int:
        if not self.in_bounds(x, y):
            return _BLOCK_ALL
        return self._flags[y * self.width + x]

    def set_flags(self, x: int, y: int, flags: int | CollisionFlag) -> None:
        if self.in_bounds(x, y):
            self._flags[y * self.width + x] = int(flags) & 0xFFFFFFFF

    def add_flag(self, x: int, y: int, flag: int | CollisionFlag) -> None:
        if self.in_bounds(x, y):
            self._flags[y * self.width + x] = (self._flags[y * self.width + x] | int(flag)) & 0xFFFFFFFF

    def clear_flag(self, x: int, y: int, flag: int | CollisionFlag) -> None:
        if self.in_bounds(x, y):
            self._flags[y * self.width + x] &= ~int(flag)

    def set_solid_object(self, x: int, y: int, blocks_projectile: bool = True) -> None:
        flag = CollisionFlag.LOC
        if blocks_projectile:
            flag |= CollisionFlag.VIS_LOC
        self.add_flag(x, y, flag)

    def add_edge_wall(
        self,
        x: int,
        y: int,
        side: str,
        blocks_projectile: bool = True,
    ) -> None:
        """Add a bidirectional edge wall or low fence on side N/E/S/W of (x, y)."""
        side_u = side.upper()
        if side_u == "N":
            self.add_flag(x, y, CollisionFlag.W_N)
            self.add_flag(x, y + 1, CollisionFlag.W_S)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_N)
                self.add_flag(x, y + 1, CollisionFlag.V_S)
        elif side_u == "S":
            self.add_flag(x, y, CollisionFlag.W_S)
            self.add_flag(x, y - 1, CollisionFlag.W_N)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_S)
                self.add_flag(x, y - 1, CollisionFlag.V_N)
        elif side_u == "E":
            self.add_flag(x, y, CollisionFlag.W_E)
            self.add_flag(x + 1, y, CollisionFlag.W_W)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_E)
                self.add_flag(x + 1, y, CollisionFlag.V_W)
        elif side_u == "W":
            self.add_flag(x, y, CollisionFlag.W_W)
            self.add_flag(x - 1, y, CollisionFlag.W_E)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_W)
                self.add_flag(x - 1, y, CollisionFlag.V_E)
        else:
            raise ValueError(f"Invalid wall side: {side!r}")

    def remove_edge_wall(self, x: int, y: int, side: str) -> None:
        side_u = side.upper()
        if side_u == "N":
            self.clear_flag(x, y, CollisionFlag.W_N | CollisionFlag.V_N)
            self.clear_flag(x, y + 1, CollisionFlag.W_S | CollisionFlag.V_S)
        elif side_u == "S":
            self.clear_flag(x, y, CollisionFlag.W_S | CollisionFlag.V_S)
            self.clear_flag(x, y - 1, CollisionFlag.W_N | CollisionFlag.V_N)
        elif side_u == "E":
            self.clear_flag(x, y, CollisionFlag.W_E | CollisionFlag.V_E)
            self.clear_flag(x + 1, y, CollisionFlag.W_W | CollisionFlag.V_W)
        elif side_u == "W":
            self.clear_flag(x, y, CollisionFlag.W_W | CollisionFlag.V_W)
            self.clear_flag(x - 1, y, CollisionFlag.W_E | CollisionFlag.V_E)
        else:
            raise ValueError(f"Invalid wall side: {side!r}")

    def add_pillar(
        self,
        x: int,
        y: int,
        rotation: int,
        blocks_projectile: bool = True,
    ) -> None:
        """Add a bidirectional diagonal corner pillar (rot 0=NW, 1=NE, 2=SE, 3=SW)."""
        rot = rotation & 3
        if rot == 0:  # NW
            self.add_flag(x, y, CollisionFlag.W_NW)
            self.add_flag(x - 1, y + 1, CollisionFlag.W_SE)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_NW)
                self.add_flag(x - 1, y + 1, CollisionFlag.V_SE)
        elif rot == 1:  # NE
            self.add_flag(x, y, CollisionFlag.W_NE)
            self.add_flag(x + 1, y + 1, CollisionFlag.W_SW)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_NE)
                self.add_flag(x + 1, y + 1, CollisionFlag.V_SW)
        elif rot == 2:  # SE
            self.add_flag(x, y, CollisionFlag.W_SE)
            self.add_flag(x + 1, y - 1, CollisionFlag.W_NW)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_SE)
                self.add_flag(x + 1, y - 1, CollisionFlag.V_NW)
        else:  # SW
            self.add_flag(x, y, CollisionFlag.W_SW)
            self.add_flag(x - 1, y - 1, CollisionFlag.W_NE)
            if blocks_projectile:
                self.add_flag(x, y, CollisionFlag.V_SW)
                self.add_flag(x - 1, y - 1, CollisionFlag.V_NE)

    def add_fence_rect(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        blocks_projectile: bool = False,
    ) -> None:
        """Enclose rectangle [x0..x1] x [y0..y1] with a fence (walk-blocked, LoS-open by default)."""
        for x in range(x0, x1 + 1):
            self.add_edge_wall(x, y0, "S", blocks_projectile=blocks_projectile)
            self.add_edge_wall(x, y1, "N", blocks_projectile=blocks_projectile)
        for y in range(y0, y1 + 1):
            self.add_edge_wall(x0, y, "W", blocks_projectile=blocks_projectile)
            self.add_edge_wall(x1, y, "E", blocks_projectile=blocks_projectile)

    def add_gate(
        self,
        x: int,
        y: int,
        side: str,
        is_open: bool = False,
        blocks_projectile: bool = False,
    ) -> Tuple[Coord, Coord]:
        """Register a toggleable gate/door on the edge of (x, y)."""
        side_u = side.upper()
        deltas = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}
        if side_u not in deltas:
            raise ValueError(f"Invalid gate side: {side!r}")
        dx, dy = deltas[side_u]
        a = (x, y)
        b = (x + dx, y + dy)
        key = (a, b) if a <= b else (b, a)
        self._gates[key] = (is_open, blocks_projectile)
        if is_open:
            self.remove_edge_wall(x, y, side_u)
        else:
            self.add_edge_wall(x, y, side_u, blocks_projectile=blocks_projectile)
        return key

    def set_gate_open(self, tile: Coord, is_open: bool) -> bool:
        """Set open/closed state for the first gate touching `tile`."""
        for (a, b), (_, blocks_proj) in list(self._gates.items()):
            if tile == a or tile == b:
                self._gates[(a, b)] = (is_open, blocks_proj)
                dx = b[0] - a[0]
                dy = b[1] - a[1]
                side = {(0, 1): "N", (0, -1): "S", (1, 0): "E", (-1, 0): "W"}[(dx, dy)]
                if is_open:
                    self.remove_edge_wall(a[0], a[1], side)
                else:
                    self.add_edge_wall(a[0], a[1], side, blocks_projectile=blocks_proj)
                return True
        return False

    def toggle_gate_near(self, pos: Coord, target: Optional[Coord] = None) -> Optional[bool]:
        """Toggle a gate if `pos` is on or adjacent to either side of a gate."""
        for (a, b), (was_open, blocks_proj) in list(self._gates.items()):
            if target is not None and target not in (a, b):
                continue
            if (
                max(abs(pos[0] - a[0]), abs(pos[1] - a[1])) <= 1
                or max(abs(pos[0] - b[0]), abs(pos[1] - b[1])) <= 1
            ):
                new_state = not was_open
                self._gates[(a, b)] = (new_state, blocks_proj)
                dx = b[0] - a[0]
                dy = b[1] - a[1]
                side = {(0, 1): "N", (0, -1): "S", (1, 0): "E", (-1, 0): "W"}[(dx, dy)]
                if new_state:
                    self.remove_edge_wall(a[0], a[1], side)
                else:
                    self.add_edge_wall(a[0], a[1], side, blocks_projectile=blocks_proj)
                return new_state
        return None

    def can_step(self, x: int, y: int, dx: int, dy: int, *, actor: str = "player") -> bool:
        """Check one-tile OSRS movement using exact 32-bit PL_WALK_* or NPC_WALK_* masks."""
        if dx == 0 and dy == 0:
            return self.in_bounds(x, y)
        if dx < -1 or dx > 1 or dy < -1 or dy > 1:
            return False
        nx, ny = x + dx, y + dy
        if not (self.in_bounds(x, y) and self.in_bounds(nx, ny)):
            return False

        if actor == "player":
            w_n, w_e, w_s, w_w = PL_WALK_N, PL_WALK_E, PL_WALK_S, PL_WALK_W
            w_nw, w_ne, w_se, w_sw = PL_WALK_NW, PL_WALK_NE, PL_WALK_SE, PL_WALK_SW
        elif actor == "npc":
            w_n, w_e, w_s, w_w = NPC_WALK_N, NPC_WALK_E, NPC_WALK_S, NPC_WALK_W
            w_nw, w_ne, w_se, w_sw = NPC_WALK_NW, NPC_WALK_NE, NPC_WALK_SE, NPC_WALK_SW
        else:
            raise ValueError(f"Invalid actor kind: {actor!r} (expected 'player' or 'npc')")

        w = self.width
        flags = self._flags
        src = flags[y * w + x]
        dst = flags[ny * w + nx]

        if dx == -1 and dy == 0:  # West
            return (dst & w_e) == 0 and (src & _W_W) == 0
        if dx == 1 and dy == 0:  # East
            return (dst & w_w) == 0 and (src & _W_E) == 0
        if dx == 0 and dy == -1:  # South
            return (dst & w_n) == 0 and (src & _W_S) == 0
        if dx == 0 and dy == 1:  # North
            return (dst & w_s) == 0 and (src & _W_N) == 0

        if dx == -1 and dy == -1:  # SW
            sx_f = flags[y * w + (x - 1)]
            sy_f = flags[(y - 1) * w + x]
            return (
                (dst & w_ne) == 0
                and (sx_f & w_e) == 0
                and (sy_f & w_n) == 0
                and (src & (_W_W | _W_S | _W_SW)) == 0
                and (sx_f & _W_S) == 0
                and (sy_f & _W_W) == 0
            )
        if dx == 1 and dy == -1:  # SE
            sx_f = flags[y * w + (x + 1)]
            sy_f = flags[(y - 1) * w + x]
            return (
                (dst & w_nw) == 0
                and (sx_f & w_w) == 0
                and (sy_f & w_n) == 0
                and (src & (_W_E | _W_S | _W_SE)) == 0
                and (sx_f & _W_S) == 0
                and (sy_f & _W_E) == 0
            )
        if dx == -1 and dy == 1:  # NW
            sx_f = flags[y * w + (x - 1)]
            sy_f = flags[(y + 1) * w + x]
            return (
                (dst & w_se) == 0
                and (sx_f & w_e) == 0
                and (sy_f & w_s) == 0
                and (src & (_W_W | _W_N | _W_NW)) == 0
                and (sx_f & _W_N) == 0
                and (sy_f & _W_W) == 0
            )
        # NE (dx == 1, dy == 1)
        sx_f = flags[y * w + (x + 1)]
        sy_f = flags[(y + 1) * w + x]
        return (
            (dst & w_sw) == 0
            and (sx_f & w_w) == 0
            and (sy_f & w_s) == 0
            and (src & (_W_E | _W_N | _W_NE)) == 0
            and (sx_f & _W_N) == 0
            and (sy_f & _W_E) == 0
        )

    def can_step_player(self, x: int, y: int, dx: int, dy: int) -> bool:
        return self.can_step(x, y, dx, dy, actor="player")

    def can_step_npc(self, x: int, y: int, dx: int, dy: int) -> bool:
        return self.can_step(x, y, dx, dy, actor="npc")

    def line_of_sight(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        *,
        symmetric_mode: bool = False,
    ) -> bool:
        return has_line_of_sight(self, (x0, y0), (x1, y1), symmetric_mode=symmetric_mode)

    def line_of_walk(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        *,
        actor: str = "player",
    ) -> bool:
        return has_line_of_walk(self, (x0, y0), (x1, y1), actor=actor)


def has_line_of_sight(
    tile_map: TileMap,
    start: Coord,
    target: Coord,
    *,
    symmetric_mode: bool = False,
) -> bool:
    """Bit-exact 16.16 fixed-point DDA line-of-sight matching native OSRS CollisionMap.

    - Peeled first step uses ``VIS_*_NON_PC`` (omits bit 19 ``BLOCK_NPC_AND_PLAYERS``).
    - Intermediate steps include bit 19 (``0x010Axxxx`` / ``0x010B0000``).
    - Target tile is intentionally exempted from ``VIS_LOC`` / ``BLOCK_ALL``.
    - ``symmetric_mode=False`` (default): Lua single L-path (Y-major on 45-degree diagonals).
    - ``symmetric_mode=True``: canonicalized endpoints + ``LOS_START_BLOCKED`` + OR-corner diagonals.
    """
    x0, y0 = start
    x1, y1 = target
    if x0 == x1 and y0 == y1:
        return True
    if not (tile_map.in_bounds(x0, y0) and tile_map.in_bounds(x1, y1)):
        return False

    w = tile_map.width
    flags = tile_map._flags
    cx, cy = x0, y0
    tx, ty = x1, y1

    if symmetric_mode:
        # Canonicalize endpoints first so LoS(A, B) == LoS(B, A) holds unconditionally.
        if cx > tx or (cx == tx and cy > ty):
            cx, cy, tx, ty = tx, ty, cx, cy
        if flags[cy * w + cx] & LOS_START_BLOCKED:
            return False

    dx = tx - cx
    dy = ty - cy
    adx = abs(dx)
    ady = abs(dy)
    sx = 1 if dx > 0 else (-1 if dx < 0 else 0)
    sy = 1 if dy > 0 else (-1 if dy < 0 else 0)

    if symmetric_mode and adx == ady:
        x_start_wall = _V_E if sx > 0 else _V_W
        y_start_wall = _V_N if sy > 0 else _V_S
        x_inter = LOS_INTERMEDIATE_E if sx > 0 else LOS_INTERMEDIATE_W
        y_inter = LOS_INTERMEDIATE_N if sy > 0 else LOS_INTERMEDIATE_S
        first = True
        while cx != tx:
            if first:
                yx_ok = (flags[cy * w + cx] & y_start_wall) == 0 and (
                    flags[(cy + sy) * w + cx] & x_inter
                ) == 0
                xy_ok = (flags[cy * w + cx] & x_start_wall) == 0 and (
                    flags[cy * w + (cx + sx)] & y_inter
                ) == 0
                first = False
            else:
                yx_ok = (flags[cy * w + cx] & y_inter) == 0 and (
                    flags[(cy + sy) * w + cx] & x_inter
                ) == 0
                xy_ok = (flags[cy * w + cx] & x_inter) == 0 and (
                    flags[cy * w + (cx + sx)] & y_inter
                ) == 0
            if not (yx_ok or xy_ok):
                return False
            cx += sx
            cy += sy
        return True

    if ady < adx:
        slope = (ady << 16) // adx
        start_maj = VIS_E_NON_PC if sx > 0 else VIS_W_NON_PC
        inter_maj = LOS_INTERMEDIATE_E if sx > 0 else LOS_INTERMEDIATE_W
        inter_min = LOS_INTERMEDIATE_N if sy > 0 else LOS_INTERMEDIATE_S

        if flags[cy * w + cx] & start_maj:
            return False
        cx += sx
        if slope < 0x8000:
            acc = slope + 0x8000
        else:
            acc = slope - 0x8000
            if flags[cy * w + cx] & inter_min:
                return False
            cy += sy

        while cx != tx:
            if flags[cy * w + cx] & inter_maj:
                return False
            cx += sx
            acc += slope
            if acc > 0xFFFF:
                acc -= 0x10000
                if flags[cy * w + cx] & inter_min:
                    return False
                cy += sy
    else:
        slope = (adx << 16) // ady
        start_maj = VIS_N_NON_PC if sy > 0 else VIS_S_NON_PC
        inter_maj = LOS_INTERMEDIATE_N if sy > 0 else LOS_INTERMEDIATE_S
        inter_min = LOS_INTERMEDIATE_E if sx > 0 else LOS_INTERMEDIATE_W

        if flags[cy * w + cx] & start_maj:
            return False
        cy += sy
        if slope < 0x8000:
            acc = slope + 0x8000
        else:
            acc = slope - 0x8000
            if flags[cy * w + cx] & inter_min:
                return False
            cx += sx

        while cy != ty:
            if flags[cy * w + cx] & inter_maj:
                return False
            cy += sy
            acc += slope
            if acc > 0xFFFF:
                acc -= 0x10000
                if flags[cy * w + cx] & inter_min:
                    return False
                cx += sx

    return True


def has_line_of_walk(
    tile_map: TileMap,
    start: Coord,
    target: Coord,
    *,
    actor: str = "player",
) -> bool:
    """Bit-exact 16.16 fixed-point DDA line-of-walk check with final SQ_BLOCKED check."""
    x0, y0 = start
    x1, y1 = target
    if x0 == x1 and y0 == y1:
        return True
    if not (tile_map.in_bounds(x0, y0) and tile_map.in_bounds(x1, y1)):
        return False

    if actor == "player":
        w_e, w_w, w_n, w_s, sq_blk = PL_WALK_E, PL_WALK_W, PL_WALK_N, PL_WALK_S, SQ_BLOCKED
    elif actor == "npc":
        w_e, w_w, w_n, w_s, sq_blk = (
            NPC_WALK_E,
            NPC_WALK_W,
            NPC_WALK_N,
            NPC_WALK_S,
            NPC_SQ_BLOCKED,
        )
    else:
        raise ValueError(f"Invalid actor kind: {actor!r} (expected 'player' or 'npc')")

    w = tile_map.width
    flags = tile_map._flags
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
        maj_mask = w_e if sx > 0 else w_w
        min_mask = w_n if sy > 0 else w_s
        while cx != x1:
            if flags[cy * w + cx] & maj_mask:
                return False
            cx += sx
            acc += slope
            if acc > 0xFFFF:
                acc -= 0x10000
                if flags[cy * w + cx] & min_mask:
                    return False
                cy += sy
    else:
        slope = (adx << 16) // ady
        maj_mask = w_n if sy > 0 else w_s
        min_mask = w_e if sx > 0 else w_w
        while cy != y1:
            if flags[cy * w + cx] & maj_mask:
                return False
            cy += sy
            acc += slope
            if acc > 0xFFFF:
                acc -= 0x10000
                if flags[cy * w + cx] & min_mask:
                    return False
                cx += sx

    return (flags[y1 * w + x1] & sq_blk) == 0


def osrs_bfs_path_to_any(
    tile_map: TileMap,
    start: Coord,
    goals: Iterable[Coord],
    max_search_nodes: int = 4096,
    allow_partial: bool = False,
    *,
    actor: str = "player",
) -> List[Coord]:
    """Single-pass OSRS BFS to the nearest tile in `goals` (W, E, S, N, SW, SE, NW, NE).

    When ``allow_partial=True`` and no goal is directly reachable, runs the exact OSRS
    post-BFS 21x21 fallback scan (``[goal-10..goal+10]``, ``cost < 100``), breaking ties
    by ``(dist_sq, bfs_cost, x, y)`` so the SW-most tile wins.
    """
    valid_goals = {g for g in goals if tile_map.in_bounds(*g)}
    if not valid_goals or start in valid_goals:
        return []
    if not tile_map.in_bounds(*start):
        return []

    parents: Dict[Coord, Optional[Coord]] = {start: None}
    costs: Dict[Coord, int] = {start: 0}
    queue: deque[Coord] = deque([start])
    found_node: Optional[Coord] = None
    explored = 0
    limit = max_search_nodes if max_search_nodes > 0 else 16384
    can_step = tile_map.can_step_npc if actor == "npc" else tile_map.can_step_player

    while queue and explored < limit:
        cx, cy = queue.popleft()
        explored += 1
        next_cost = costs[(cx, cy)] + 1
        for dx, dy in OSRS_BFS_DIRS:
            nx, ny = cx + dx, cy + dy
            nxt = (nx, ny)
            if nxt in parents:
                continue
            if not can_step(cx, cy, dx, dy):
                continue
            parents[nxt] = (cx, cy)
            costs[nxt] = next_cost
            if nxt in valid_goals:
                found_node = nxt
                break
            queue.append(nxt)
        if found_node is not None:
            break

    target_node = found_node
    if target_node is None and allow_partial:
        # Exact OSRS post-BFS +/-10 scan with cost < 100 and (dist_sq, cost, x, y) tie-break
        min_gx = min(g[0] for g in valid_goals)
        max_gx = max(g[0] for g in valid_goals)
        min_gy = min(g[1] for g in valid_goals)
        max_gy = max(g[1] for g in valid_goals)

        scan_x0 = max(0, min_gx - 10)
        scan_x1 = min(tile_map.width - 1, max_gx + 10)
        scan_y0 = max(0, min_gy - 10)
        scan_y1 = min(tile_map.height - 1, max_gy + 10)

        best_key: Optional[Tuple[int, int]] = None
        best_node: Optional[Coord] = None
        goal_list = list(valid_goals)

        for x in range(scan_x0, scan_x1 + 1):
            for y in range(scan_y0, scan_y1 + 1):
                c = costs.get((x, y))
                if c is None or c >= 100:
                    continue
                min_d2: Optional[int] = None
                for gx, gy in goal_list:
                    if abs(x - gx) <= 10 and abs(y - gy) <= 10:
                        d2 = (x - gx) ** 2 + (y - gy) ** 2
                        if min_d2 is None or d2 < min_d2:
                            min_d2 = d2
                if min_d2 is None:
                    continue
                key = (min_d2, c)
                if best_key is None or key < best_key:
                    best_key = key
                    best_node = (x, y)

        if best_node is not None and best_node != start:
            target_node = best_node

    if target_node is None or target_node == start:
        return []

    path: List[Coord] = []
    cur: Optional[Coord] = target_node
    while cur is not None and cur != start:
        path.append(cur)
        cur = parents[cur]
    path.reverse()
    return path


def osrs_bfs_path(
    tile_map: TileMap,
    start: Coord,
    goal: Coord,
    max_search_nodes: int = 4096,
    allow_partial: bool = True,
    *,
    actor: str = "player",
) -> List[Coord]:
    """Compute shortest tile path using exact OSRS BFS expansion order (W, E, S, N, SW, SE, NW, NE)."""
    return osrs_bfs_path_to_any(
        tile_map,
        start,
        (goal,),
        max_search_nodes=max_search_nodes,
        allow_partial=allow_partial,
        actor=actor,
    )
