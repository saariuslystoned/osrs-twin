# Collision, Line-of-Sight, Line-of-Walk & BFS Pathfinding Specification

Clean-room behavioral specification derived from read-only static analysis of `osclient` (Mach-O `x86_64`, UUID `7215D2F8-C98E-3A9E-AA17-1244C2FDD823`). Machine-readable companion: [lua-collision-flags.json](lua-collision-flags.json).

---

## 1. Lua API Surface & Backing Native Structures

The official Lua 5.1 (`sol2`) collision subsystem exposes two namespaces registered during engine initialization (`fn_1004e2a80`):

1. **`osrs.CollisionFlag`** (`fn_1004c5520`, helper `fn_1004cd4d0`): 56 constant registrations (45 distinct names + 11 duplicate registrations present verbatim in the binary) covering directional walls, sight walls, ground/decor flags, actor occupancy flags, and pre-composed walk/visibility masks.
2. **`osrs.Collision`** (`fn_1004cdce0`): Namespace functions accepting `osrs.MapCoord` (`{plane, x, y}`) alongside the **`osrs.Collision.CollisionMap`** (`jag::oldscape::LuaCollisionMap`) usertype accepting raw 2D integer coordinates on a plane instance.

### 1.1 Native `CollisionMap` Memory Layout

Each plane `p` (`0..3`) owns a `0x28`-byte `CollisionMap` descriptor stored contiguously in an array reachable from the active world state (`client -> world -> collision_maps + p * 0x28`):

| Offset | Type | Field | Role |
|---|---|---|---|
| `+0x00` | `int32` | `base_x` | World-space X origin of the loaded scene grid |
| `+0x04` | `int32` | `base_y` | World-space Y origin of the loaded scene grid |
| `+0x08` | `int32` | `size_x` | Scene grid width in tiles (exclusive upper bound) |
| `+0x0C` | `int32` | `size_y` | Scene grid height in tiles (exclusive upper bound) |
| `+0x20` | `GridHeader*` | `columns` | Pointer to column-major 2D array: `*(uint32*)(*(columns + 0x10 + local_x * 0x18) + local_y * 4)` (`std::vector<std::vector<uint32_t>>`, 24-byte `std::vector` stride per X column) |

### 1.2 Exposed Lua Methods & Wrappers

| Surface | Signature | Wrapper VA | Core VA | Notes |
|---|---|---|---|---|
| `osrs.Collision.lineOfSight` | `(a: MapCoord, b: MapCoord) -> bool` | `0x1004cdc90` | `0x1009c1f00` | Returns `false` if `a.plane != b.plane`; tail-calls `0x1009c1f00(map, a.x, a.y, b.x, b.y, symmetric=false)` |
| `osrs.Collision.lineOfWalk` | `(a: MapCoord, b: MapCoord) -> bool` | `0x1004cdc40` | `0x1009c26d0` | Returns `false` if `a.plane != b.plane`; tail-calls `0x1009c26d0(map, a.x, a.y, b.x, b.y)` |
| `osrs.Collision.getBitFlags` | `(c: MapCoord) -> uint32` | `0x1004d2940` | inline | Reads `map[c.plane].columns[c.x][c.y]` directly (**no bounds check, no `base_x`/`base_y` subtraction**) |
| `CollisionMap:lineOfSight` | `(x0, y0, x1, y1: int) -> bool` | `0x1004cdc10` | `0x1009c1f00` | Tail-calls `0x1009c1f00(self, x0, y0, x1, y1, symmetric=false)` |
| `CollisionMap:lineOfWalk` | `(x0, y0, x1, y1: int) -> bool` | `0x1004cdc00` | `0x1009c26d0` | Tail-calls `0x1009c26d0(self, x0, y0, x1, y1)` |
| `CollisionMap:getBitFlags` | `(x, y: int) -> uint32` | `0x1004cdc20` | inline | Reads `self.columns[x][y]` directly (**no bounds check, no `base_x`/`base_y` subtraction**) |

---

## 2. Bit-Exact 32-Bit Tile Collision Flag Layout

Cross-verified across `fn_1004c5520` (`osrs.CollisionFlag`), `fn_1009c1f00` (`lineOfSight`), `fn_1009c26d0` (`lineOfWalk`), and collision mutators (`0x1009c0530..0x1009c1e60`).

### 2.1 Individual Bit Definitions (`bits 0..31`)

| Bit | Hex Mask | Decimal | Canonical / Exposed Name | Category | Walk Role | Sight/Proj Role | Notes |
|---:|---|---:|---|---|---|---|---|
| 0 | `0x00000001` | 1 | `W_NW` | Walk wall | Blocks NW step | None | Part of `WALK_BLOCK_FLAGS` (`0xFF`) |
| 1 | `0x00000002` | 2 | `W_N` | Walk wall | Blocks N (`+Y`) step | None | Checked by `PL_WALK_N` / `lineOfWalk` |
| 2 | `0x00000004` | 4 | `W_NE` | Walk wall | Blocks NE step | None | Part of `WALK_BLOCK_FLAGS` (`0xFF`) |
| 3 | `0x00000008` | 8 | `W_E` | Walk wall | Blocks E (`+X`) step | None | Checked by `PL_WALK_E` / `lineOfWalk` |
| 4 | `0x00000010` | 16 | `W_SE` | Walk wall | Blocks SE step | None | Part of `WALK_BLOCK_FLAGS` (`0xFF`) |
| 5 | `0x00000020` | 32 | `W_S` | Walk wall | Blocks S (`-Y`) step | None | Checked by `PL_WALK_S` / `lineOfWalk` |
| 6 | `0x00000040` | 64 | `W_SW` | Walk wall | Blocks SW step | None | Part of `WALK_BLOCK_FLAGS` (`0xFF`) |
| 7 | `0x00000080` | 128 | `W_W` | Walk wall | Blocks W (`-X`) step | None | Checked by `PL_WALK_W` / `lineOfWalk` |
| 8 | `0x00000100` | 256 | `LOC` (`BLOCK_OBJECT`) | Solid object | Blocks walk | None | Set/cleared alongside bit 17 on opaque locs (`~0x00020100 = 0xFFFDFEFF`) |
| 9 | `0x00000200` | 512 | `V_NW` | Sight wall | None | Blocks NW sight | Exposed in `osrs.CollisionFlag`; `W_NW << 9` |
| 10 | `0x00000400` | 1024 | `V_N` | Sight wall | None | Blocks N (`+Y`) sight | Exposed; checked by `VIS_N_NON_PC` / `lineOfSight` |
| 11 | `0x00000800` | 2048 | `V_NE` | Sight wall | None | Blocks NE sight | Exposed; `W_NE << 9` |
| 12 | `0x00001000` | 4096 | `V_E` | Sight wall | None | Blocks E (`+X`) sight | Exposed; checked by `VIS_E_NON_PC` / `lineOfSight` |
| 13 | `0x00002000` | 8192 | `V_SE` | Sight wall | None | Blocks SE sight | Exposed; `W_SE << 9` |
| 14 | `0x00004000` | 16384 | `V_S` | Sight wall | None | Blocks S (`-Y`) sight | Exposed; checked by `VIS_S_NON_PC` / `lineOfSight` |
| 15 | `0x00008000` | 32768 | `V_SW` | Sight wall | None | Blocks SW sight | Exposed; `W_SW << 9` |
| 16 | `0x00010000` | 65536 | `V_W` | Sight wall | None | Blocks W (`-X`) sight | Exposed; checked by `VIS_W_NON_PC` / `lineOfSight` |
| 17 | `0x00020000` | 131072 | `VIS_LOC` (`BLOCK_PROJECTILE`) | Solid object | None | Blocks sight/projectiles | Present in all `VIS_*` masks (`0x0102xxxx` / `0x01030000` / `0x010Axxxx` / `0x010B0000`) |
| 18 | `0x00040000` | 262144 | `WR_GROUND_DECOR` | Floor decor | Blocks player & NPC walk | None | Exposed; included in `SQ_BLOCKED`, `PL_WALK_*`, and `NPC_WALK_*` |
| 19 | `0x00080000` | 524288 | `BLOCK_NPC_AND_PLAYERS` | Actor / extra LoS | Blocks actors (not in `PL_WALK_*`) | Blocks **intermediate** LoS tiles | Exposed; **omitted** from start-tile `VIS_*_NON_PC`, **included** in intermediate LoS checks (`0x010Axxxx` / `0x010B0000`) |
| 20 | `0x00100000` | 1048576 | `ROOF` | Metadata | None | None | Exposed; tile covered by roof |
| 21 | `0x00200000` | 2097152 | `WR_GRND` | Floor/terrain | Blocks **player** walk only | None | Exposed; present in `SQ_BLOCKED` & `PL_WALK_*` (`0x012401xx`), **omitted** in `NPC_WALK_*` (`0x010401xx`) |
| 22 | `0x00400000` | 4194304 | `RESERVED_22` | Reserved | Unobserved | Unobserved | Cleared by `0x00FFFFFF` reset mask |
| 23 | `0x00800000` | 8388608 | `RESERVED_23` | Reserved | Unobserved | Unobserved | Cleared by `0x00FFFFFF` reset mask |
| 24 | `0x01000000` | 16777216 | `BLOCK_ALL` (`BLOCK_FULL`) | Universal block | Blocks player & NPC walk | Blocks sight/projectiles | Preserved outside `0x00FFFFFF`; present in every `PL_WALK_*`, `NPC_WALK_*`, `SQ_BLOCKED`, and `VIS_*` mask |
| 25 | `0x02000000` | 33554432 | `NPCS_OR_PLAYERS` | Dynamic entity | Dynamic occupancy only | None | Exposed; tile occupied by an NPC or player |
| 26–31 | `0x04000000`–`0x80000000` | — | `UNUSED_26..31` | Unused | Unobserved | Unobserved | Not referenced by any collision mask |

### 2.2 Complete `osrs.CollisionFlag` Exposed Constant Catalog (`fn_1004c5520`)

All 45 distinct constants exposed in `osrs.CollisionFlag` (note: `fn_1004c5520` executes 56 registration calls because `NPC_WALK_E`, `NPC_WALK_SE`, `NPC_WALK_S`, `NPC_WALK_SW`, `NPC_WALK_W`, `NPC_WALK_NWSW`, `NPC_WALK_NESE`, `NPC_WALK_NWNE`, `NPC_WALK_SWSE` are registered twice and `NPC_WALK_NESW` is registered three times with identical values):

#### Core & Primitive Constants

| Constant Name | Hex | Decimal | Bit Decomposition |
|---|---:|---:|---|
| `WALK_BLOCK_FLAGS` | `0x000000FF` | 255 | `W_NW \| W_N \| W_NE \| W_E \| W_SE \| W_S \| W_SW \| W_W` (bits 0–7) |
| `VIS_BLOCK_FLAGS` | `0x0001FE00` | 130560 | `V_NW \| V_N \| V_NE \| V_E \| V_SE \| V_S \| V_SW \| V_W` (bits 9–16) |
| `V_NW` | `0x00000200` | 512 | bit 9 |
| `V_N` | `0x00000400` | 1024 | bit 10 |
| `V_NE` | `0x00000800` | 2048 | bit 11 |
| `V_E` | `0x00001000` | 4096 | bit 12 |
| `V_SE` | `0x00002000` | 8192 | bit 13 |
| `V_S` | `0x00004000` | 16384 | bit 14 |
| `V_SW` | `0x00008000` | 32768 | bit 15 |
| `V_W` | `0x00010000` | 65536 | bit 16 |
| `WR_GROUND_DECOR` | `0x00040000` | 262144 | bit 18 |
| `BLOCK_NPC_AND_PLAYERS` | `0x00080000` | 524288 | bit 19 |
| `ROOF` | `0x00100000` | 1048576 | bit 20 |
| `WR_GRND` | `0x00200000` | 2097152 | bit 21 |
| `NPCS_OR_PLAYERS` | `0x02000000` | 33554432 | bit 25 |
| `SQ_BLOCKED` | `0x01240100` | 19136768 | `BLOCK_ALL \| WR_GRND \| WR_GROUND_DECOR \| LOC` (bits 8, 18, 21, 24) |

#### Visibility Composite Masks (Start-Tile Non-PC)

| Constant Name | Hex | Decimal | Bit Decomposition |
|---|---:|---:|---|
| `VIS_N_NON_PC` | `0x01020400` | 16909312 | `BLOCK_ALL \| VIS_LOC \| V_N` |
| `VIS_E_NON_PC` | `0x01021000` | 16912384 | `BLOCK_ALL \| VIS_LOC \| V_E` |
| `VIS_S_NON_PC` | `0x01024000` | 16924672 | `BLOCK_ALL \| VIS_LOC \| V_S` |
| `VIS_W_NON_PC` | `0x01030000` | 16973824 | `BLOCK_ALL \| VIS_LOC \| V_W` |

> **Internal intermediate-tile LoS masks** (used inside `fn_1009c1f00`, not directly named in `osrs.CollisionFlag`): `VIS_*_NON_PC | BLOCK_NPC_AND_PLAYERS` (`0x00080000`), yielding:
> - North: `0x010A0400`
> - East: `0x010A1000`
> - South: `0x010A4000`
> - West: `0x010B0000` (compiled in x86-64 as upper-16-bit test `& 0x010B` at byte offset `+2`)

#### Player Walk Composite Masks (`SQ_BLOCKED = 0x01240100` Base)

| Constant Name | Hex | Decimal | Wall Byte (`0xFF`) | Wall Bits |
|---|---:|---:|---:|---|
| `PL_WALK_NW` | `0x01240183` | 19136899 | `0x83` | `W_NW \| W_N \| W_W` |
| `PL_WALK_N` | `0x01240102` | 19136770 | `0x02` | `W_N` |
| `PL_WALK_NE` | `0x0124010E` | 19136782 | `0x0E` | `W_N \| W_NE \| W_E` |
| `PL_WALK_E` | `0x01240108` | 19136776 | `0x08` | `W_E` |
| `PL_WALK_SE` | `0x01240138` | 19136824 | `0x38` | `W_E \| W_SE \| W_S` |
| `PL_WALK_S` | `0x01240120` | 19136800 | `0x20` | `W_S` |
| `PL_WALK_SW` | `0x012401E0` | 19136992 | `0xE0` | `W_S \| W_SW \| W_W` |
| `PL_WALK_W` | `0x01240180` | 19136896 | `0x80` | `W_W` |
| `PL_WALK_NWSW` | `0x012401E3` | 19136995 | `0xE3` | `W_NW \| W_N \| W_S \| W_SW \| W_W` (2xN edge sweep) |
| `PL_WALK_NESE` | `0x0124013E` | 19136830 | `0x3E` | `W_N \| W_NE \| W_E \| W_SE \| W_S` |
| `PL_WALK_NWNE` | `0x0124018F` | 19136911 | `0x8F` | `W_NW \| W_N \| W_NE \| W_E \| W_W` |
| `PL_WALK_SWSE` | `0x012401F8` | 19137016 | `0xF8` | `W_E \| W_SE \| W_S \| W_SW \| W_W` |

#### NPC Walk Composite Masks (`0x01040100` Base — Omits `WR_GRND` Bit 21)

| Constant Name | Hex | Decimal | Wall Byte (`0xFF`) | Wall Bits |
|---|---:|---:|---:|---|
| `NPC_WALK_NW` | `0x01040183` | 17039747 | `0x83` | `W_NW \| W_N \| W_W` |
| `NPC_WALK_N` | `0x01040102` | 17039618 | `0x02` | `W_N` |
| `NPC_WALK_NE` | `0x0104010E` | 17039630 | `0x0E` | `W_N \| W_NE \| W_E` |
| `NPC_WALK_E` | `0x01040108` | 17039624 | `0x08` | `W_E` |
| `NPC_WALK_SE` | `0x01040138` | 17039672 | `0x38` | `W_E \| W_SE \| W_S` |
| `NPC_WALK_S` | `0x01040120` | 17039648 | `0x20` | `W_S` |
| `NPC_WALK_SW` | `0x010401E0` | 17039840 | `0xE0` | `W_S \| W_SW \| W_W` |
| `NPC_WALK_W` | `0x01040180` | 17039744 | `0x80` | `W_W` |
| `NPC_WALK_NWSW` | `0x010401E3` | 17039843 | `0xE3` | `W_NW \| W_N \| W_S \| W_SW \| W_W` |
| `NPC_WALK_NESE` | `0x0104013E` | 17039678 | `0x3E` | `W_N \| W_NE \| W_E \| W_SE \| W_S` |
| `NPC_WALK_NWNE` | `0x0104018F` | 17039759 | `0x8F` | `W_NW \| W_N \| W_NE \| W_E \| W_W` |
| `NPC_WALK_SWSE` | `0x010401F8` | 17039864 | `0xF8` | `W_E \| W_SE \| W_S \| W_SW \| W_W` |
| `NPC_WALK_NESW` | `0x010401EE` | 17039854 | `0xEE` | `W_N \| W_NE \| W_E \| W_S \| W_SW \| W_W` (interior tile for 3x3+ actor) |

---

## 3. Exact Algorithms & Edge Cases

### 3.1 `getBitFlags(x, y)` (`fn_1004cdc20`, `fn_1004d2940`)

- **Behavior**: Direct lookup `columns[x][y]`, returning the raw `uint32` flag word as a Lua number.
- **Coordinate Space**: Local scene tile indices `[0, size_x) x [0, size_y)`. Unlike `lineOfSight` and `lineOfWalk`, `getBitFlags` does **not** subtract `base_x`/`base_y` and performs **no** bounds check.

### 3.2 `lineOfWalk(x0, y0, x1, y1)` (`fn_1009c26d0`)

Clean-room specification of the native 16.16 fixed-point DDA walk-raycast:

1. **Same-tile short-circuit**: If `x0 == x1` and `y0 == y1`, return `true` immediately (skips bounds check and destination check).
2. **Coordinate conversion & bounds**:
   - `tx = x1 - base_x`, `ty = y1 - base_y`. If `tx < 0 || ty < 0 || tx >= size_x || ty >= size_y`, return `false`.
   - `cx = x0 - base_x`, `cy = y0 - base_y`. (**Edge case**: start coordinates are **not** bounds-checked by `fn_1009c26d0`; callers must ensure the start tile lies inside the loaded scene.)
3. **Axis selection**: `adx = |tx - cx|`, `ady = |ty - cy|`.
   - **X-major** iff `ady < adx` (strict inequality).
   - **Y-major** iff `ady >= adx` (exact 45° diagonals `adx == ady` take the **Y-major** branch).
4. **Stepping loop (16.16 fixed-point DDA)**:
   - Initialize `acc = 0x8000` (`0.5` tiles, representing tile-center start).
   - `slope = (minor_delta << 16) // major_delta` (truncating integer division).
   - Repeat while `major_cur != major_dst`:
     1. **Major-axis check on CURRENT tile `(cx, cy)`** using outgoing `PL_WALK_*` mask:
        - `+X`: `0x01240108` (`PL_WALK_E`)
        - `-X`: `0x01240180` (`PL_WALK_W`)
        - `+Y`: `0x01240102` (`PL_WALK_N`)
        - `-Y`: `0x01240120` (`PL_WALK_S`)
        If `(flags[cx][cy] & mask) != 0`, return `false`.
     2. Advance major coordinate by `±1`.
     3. `acc += slope`.
     4. If `acc > 0xFFFF`:
        - `acc -= 0x10000`.
        - **Minor-axis check on the POST-MAJOR tile `(cx, cy)`** using the minor direction's `PL_WALK_*` mask. If non-zero, return `false`.
        - Advance minor coordinate by `±1`.
5. **Target-tile inclusivity**: After reaching `(tx, ty)`, return `(flags[tx][ty] & 0x01240100) == 0` (`SQ_BLOCKED`). Thus the destination tile **must** be walkable (`LOC`, `WR_GROUND_DECOR`, `WR_GRND`, and `BLOCK_ALL` all clear).

> **Corner-rule consequence**: Because each diagonal advance is decomposed into two orthogonal steps (major first, then minor on the intermediate tile), an exact diagonal `(+1, +1)` from `(x, y)` tests **only** the Y-then-X L-path (`(x, y)` exiting North, then `(x, y+1)` exiting East, then `(x+1, y+1)` `SQ_BLOCKED`), **not** the X-then-Y corner `(x+1, y)`.

### 3.3 `lineOfSight(x0, y0, x1, y1)` (`fn_1009c1f00`)

`fn_1009c1f00` accepts a 6th parameter `bool symmetric_mode`. Both Lua wrappers (`0x1004cdc10`, `0x1004cdc90`) **unconditionally pass `symmetric_mode = false` (`0`)**.

#### Common Prologue
1. **Same-tile short-circuit**: If `x0 == x1` and `y0 == y1`, return `true`.
2. **Full bounds check**: Converts both `(x1, y1)` and `(x0, y0)` by subtracting `(base_x, base_y)`. If **either** start or target is outside `[0, size_x) x [0, size_y)`, return `false`.

#### Lua Path (`symmetric_mode == false`)
1. **Axis selection**: `adx = |tx - cx|`, `ady = |ty - cy|`. X-major iff `ady < adx`; Y-major iff `ady >= adx` (diagonals are Y-major).
2. `slope = (minor_delta << 16) // major_delta`.
3. **Peeled first step (start-tile mask WITHOUT bit 19)**:
   - On the start tile `(cx, cy)`, test the outgoing **`VIS_*_NON_PC`** mask (omits `BLOCK_NPC_AND_PLAYERS` `0x80000`):
     - `+X`: `0x01021000` (`VIS_E_NON_PC`), `-X`: `0x01030000` (`VIS_W_NON_PC`)
     - `+Y`: `0x01020400` (`VIS_N_NON_PC`), `-Y`: `0x01024000` (`VIS_S_NON_PC`)
   - If non-zero, return `false`; else advance major coordinate by `±1`.
   - Initial minor carry:
     - If `slope < 0x8000`: `acc = slope + 0x8000` (no minor step yet).
     - Else (`slope >= 0x8000`): `acc = slope - 0x8000`, and immediately test the minor-axis **intermediate** mask (`0x010Axxxx` / `0x010B0000`, **including** `BLOCK_NPC_AND_PLAYERS` `0x80000`) on the new tile `(cx, cy)` before advancing minor coordinate by `±1`.
4. **Main loop (`while major_cur != major_dst`)**:
   - Identical 16.16 fixed-point DDA stepping to `lineOfWalk`, checking the **intermediate** visibility masks (which include `BLOCK_NPC_AND_PLAYERS`):
     - `+X`: `0x010A1000` (`BLOCK_ALL | BLOCK_NPC_AND_PLAYERS | VIS_LOC | V_E`)
     - `-X`: `0x010B0000` (`BLOCK_ALL | BLOCK_NPC_AND_PLAYERS | VIS_LOC | V_W`)
     - `+Y`: `0x010A0400` (`BLOCK_ALL | BLOCK_NPC_AND_PLAYERS | VIS_LOC | V_N`)
     - `-Y`: `0x010A4000` (`BLOCK_ALL | BLOCK_NPC_AND_PLAYERS | VIS_LOC | V_S`)
5. **Target-tile inclusivity**: Returns `true` immediately upon loop exit **without** testing `flags[tx][ty]`! Thus a ray **succeeds** even if the destination tile `(tx, ty)` has `VIS_LOC`, `BLOCK_ALL`, or `BLOCK_NPC_AND_PLAYERS` set, provided every step *before* arriving at `(tx, ty)` was clear.

#### Internal Symmetric Engine Path (`symmetric_mode == true`, unreachable from Lua)
Documented for completeness because it clarifies OSRS's canonical engine LoS rules:
1. Requires `(flags[start] & 0x01020000) == 0` (`BLOCK_ALL | VIS_LOC` clear on start tile).
2. Canonicalizes endpoints so `x_start <= x_end` (and if `x_start == x_end`, `y_start <= y_end`), guaranteeing `LoS(A, B) == LoS(B, A)`.
3. First step checks only the bare directional `V_*` wall bit (`0x1000` East, `0x0400` North, `0x4000` South) without re-testing `0x01020000`.
4. **Exact 45° diagonals (`adx == ady`)**: Tests **OR-corner** semantics on every diagonal cell — if the Y-then-X corner is blocked, falls back to testing the X-then-Y corner before failing!

---

## 4. Parity Diff & Upgrade Notes vs `sim/pathfinding.py`

Comparing `sim/pathfinding.py` against `osclient`'s bit-exact `LuaCollisionMap` reveals **9 concrete parity deltas**:

| # | Area | `sim/pathfinding.py` (Current) | `osclient` Native (`LuaCollisionMap`) | Impact & Upgrade Action |
|---:|---|---|---|---|
| 1 | **Bit positions (`CollisionFlag`)** | Compact 10-bit flags: `WALL_N..W = bits 0..3`, `WALL_*_PROJ = bits 4..7`, `BLOCK_OBJECT = bit 8`, `BLOCK_PROJECTILE = bit 9`. | Canonical 32-bit OSRS layout: `W_NW..W_W = bits 0..7`, `LOC = bit 8`, `V_NW..V_W = bits 9..16`, `VIS_LOC = bit 17`, `WR_GROUND_DECOR = bit 18`, `BLOCK_NPC_AND_PLAYERS = bit 19`, `ROOF = bit 20`, `WR_GRND = bit 21`, `BLOCK_ALL = bit 24`, `NPCS_OR_PLAYERS = bit 25`. | Only bit 8 (`0x100`) matches. Align `CollisionFlag` bit positions to native OSRS layout so cache/world flags import 1:1 without translation. |
| 2 | **Diagonal corner walls** | Absent (4 cardinal walls only). | 4 diagonal walk bits (`W_NW/NE/SE/SW`) + 4 diagonal sight bits (`V_NW/NE/SE/SW`). | Add diagonal bits and update `add_edge_wall` / loc placement to populate corner bits for multi-tile/diagonal locs and pillars. |
| 3 | **Player vs NPC / Decor / Floor / Actor flags** | No `WR_GROUND_DECOR`, `WR_GRND`, `BLOCK_NPC_AND_PLAYERS`, `BLOCK_ALL`, `ROOF`, or `NPCS_OR_PLAYERS`. | Player masks (`0x012401xx`) include `WR_GRND` (`0x200000`); NPC masks (`0x010401xx`) omit `WR_GRND`; dynamic occupancy is bit 25 (`0x02000000`). | Add missing flags and separate player vs NPC walk checks (`PL_WALK_*` vs `NPC_WALK_*`). |
| 4 | **LoS stepping algorithm** | Standard integer Bresenham (`err = dx - dy`) with simultaneous diagonal steps `(step_x, step_y)`. | 16.16 fixed-point DDA (`acc = 0x8000`, `slope = (minor << 16) // major`), decomposing every diagonal advance into sequential major-then-minor orthogonal steps (`ady < adx` X-major, else Y-major). | Replace Bresenham in `has_line_of_sight` with exact 16.16 fixed-point DDA to match OSRS safespot/ranging tile trajectories on shallow slopes (e.g., `(0,0)->(3,2)`, `(0,0)->(4,3)`). |
| 5 | **LoS diagonal corner rule** | `can_projectile_step` requires **BOTH** orthogonal L-corners clear (**AND** semantics). | Lua (`symmetric_mode=false`) tests only the single Y-then-X L-path on `adx == ady`; engine symmetric mode (`true`) uses **OR** semantics (either corner clear suffices). | `sim/pathfinding.py` over-blocks diagonal LoS around 1-tile corners/pillars. Switching to 16.16 DDA (and optional symmetric OR-diagonal mode) fixes safespot parity. |
| 6 | **LoS target-tile inclusivity** | `_cardinal_blocked` tests `dst & BLOCK_PROJECTILE`, so LoS to a solid opaque tile returns `False`. | `fn_1009c1f00` tests tiles being exited and **never** tests `VIS_LOC`/`BLOCK_ALL` on destination `(x1, y1)`. | Stop checking destination solid-object flags on the final arrival tile in LoS so targeting actors/objects on opaque tiles succeeds. |
| 7 | **Start-tile vs intermediate-tile bit 19** | Uniform check on all steps. | First step uses `VIS_*_NON_PC` (ignores `BLOCK_NPC_AND_PLAYERS` bit 19); subsequent steps include bit 19 (`0x010Axxxx`/`0x010B0000`). | Peel the first step in LoS to exclude `BLOCK_NPC_AND_PLAYERS`, matching native `osclient`. |
| 8 | **Missing `lineOfWalk` primitive** | Not implemented (only BFS + LoS). | Native `lineOfWalk` (`fn_1009c26d0`): 16.16 DDA using `PL_WALK_*` (`0x012401xx`) + final `SQ_BLOCKED` (`0x01240100`) target check. | Add `has_line_of_walk(tile_map, start, target)` matching `fn_1009c26d0` for exact Lua/client API parity. |
| 9 | **Out-of-bounds return flags** | `TileMap.get_flags` returns `BLOCK_OBJECT \| BLOCK_PROJECTILE` (`0x300`) when out of bounds. | `lineOfSight` / `lineOfWalk` return `false` on OOB target (and OOB start in `lineOfSight`); `BLOCK_ALL` (`0x01000000`) represents universal/OOB blocking. | Return `BLOCK_ALL` (`0x01000000`) or explicit OOB checks in `TileMap` queries. |

### Note on BFS Pathfinding (`osrs_bfs_path`)
`sim/pathfinding.py`'s `OSRS_BFS_DIRS` expansion priority (`W, E, S, N, SW, SE, NW, NE`) and strict two-corner no-corner-clip check in `TileMap.can_step` remain the right model for OSRS BFS pathfinding (which is distinct from `lineOfWalk`'s single-ray DDA check). Upgrading `CollisionFlag` to the canonical 32-bit bit positions lets both BFS (`PL_WALK_NW/NE/SE/SW`) and DDA (`lineOfWalk`/`lineOfSight`) share one bit-exact tile flag array.
