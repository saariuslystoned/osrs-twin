---@meta
--- Clean-room LuaLS type definitions for the 32-bit `osrs.CollisionFlag` bitmask
--- constants, `osrs.MapCoord`, `osrs.Collision`, and `osrs.Collision.CollisionMap`.
---
--- Exact hex parity with `include/freerunescape.h` and `spec/lua-collision-flags.json`.
---
--- Copyright 2026 FreeRuneScape Contributors
--- SPDX-License-Identifier: Apache-2.0

--- World-space tile coordinate with plane (`0..3`).
---@class osrs.MapCoord
---@field plane integer Plane index (`0..3`).
---@field x integer World X tile coordinate.
---@field y integer World Y tile coordinate.

--- 32-bit tile collision flags and directional composite masks.
--- Includes all 45 distinct constants exposed in `osrs.CollisionFlag` plus the
--- underlying primitive bit definitions matching `include/freerunescape.h`.
---@enum osrs.CollisionFlag
local CollisionFlag = {
    -- Zero / no collision
    NONE = 0x00000000,

    -- Primitive directional walk wall bits (bits 0..7)
    W_NW = 0x00000001,
    W_N = 0x00000002,
    W_NE = 0x00000004,
    W_E = 0x00000008,
    W_SE = 0x00000010,
    W_S = 0x00000020,
    W_SW = 0x00000040,
    W_W = 0x00000080,

    -- Solid object walk block (bit 8)
    LOC = 0x00000100,

    -- Exposed core & directional sight/projectile wall flags (bits 9..16)
    WALK_BLOCK_FLAGS = 0x000000FF,
    VIS_BLOCK_FLAGS = 0x0001FE00,
    V_NW = 0x00000200,
    V_N = 0x00000400,
    V_NE = 0x00000800,
    V_E = 0x00001000,
    V_SE = 0x00002000,
    V_S = 0x00004000,
    V_SW = 0x00008000,
    V_W = 0x00010000,

    -- Solid object sight block, ground decor, actors, roof, floor, universal & dynamic flags (bits 17..25)
    VIS_LOC = 0x00020000,
    WR_GROUND_DECOR = 0x00040000,
    BLOCK_NPC_AND_PLAYERS = 0x00080000,
    ROOF = 0x00100000,
    WR_GRND = 0x00200000,
    BLOCK_ALL = 0x01000000,
    NPCS_OR_PLAYERS = 0x02000000,

    -- Full square block composites
    SQ_BLOCKED = 0x01240100,
    NPC_SQ_BLOCKED = 0x01040100,

    -- Start-tile Line-of-Sight masks (omit bit 19 BLOCK_NPC_AND_PLAYERS)
    VIS_N_NON_PC = 0x01020400,
    VIS_E_NON_PC = 0x01021000,
    VIS_S_NON_PC = 0x01024000,
    VIS_W_NON_PC = 0x01030000,

    -- Intermediate-tile Line-of-Sight masks (include bit 19 BLOCK_NPC_AND_PLAYERS)
    LOS_INTERMEDIATE_N = 0x010A0400,
    LOS_INTERMEDIATE_E = 0x010A1000,
    LOS_INTERMEDIATE_S = 0x010A4000,
    LOS_INTERMEDIATE_W = 0x010B0000,
    LOS_START_BLOCKED = 0x01020000,

    -- Player directional walk composite masks (SQ_BLOCKED = 0x01240100 base; includes WR_GRND bit 21)
    PL_WALK_NW = 0x01240183,
    PL_WALK_N = 0x01240102,
    PL_WALK_NE = 0x0124010E,
    PL_WALK_E = 0x01240108,
    PL_WALK_SE = 0x01240138,
    PL_WALK_S = 0x01240120,
    PL_WALK_SW = 0x012401E0,
    PL_WALK_W = 0x01240180,
    PL_WALK_NWSW = 0x012401E3,
    PL_WALK_NESE = 0x0124013E,
    PL_WALK_NWNE = 0x0124018F,
    PL_WALK_SWSE = 0x012401F8,

    -- NPC directional walk composite masks (0x01040100 base; omits WR_GRND bit 21)
    NPC_WALK_NW = 0x01040183,
    NPC_WALK_N = 0x01040102,
    NPC_WALK_NE = 0x0104010E,
    NPC_WALK_E = 0x01040108,
    NPC_WALK_SE = 0x01040138,
    NPC_WALK_S = 0x01040120,
    NPC_WALK_SW = 0x010401E0,
    NPC_WALK_W = 0x01040180,
    NPC_WALK_NWSW = 0x010401E3,
    NPC_WALK_NESE = 0x0104013E,
    NPC_WALK_NWNE = 0x0104018F,
    NPC_WALK_SWSE = 0x010401F8,
    NPC_WALK_NESW = 0x010401EE,
}

--- Per-plane scene collision grid (`osrs.Collision.CollisionMap`).
---@class osrs.Collision.CollisionMap
local CollisionMap = {}

--- Read raw 32-bit collision flag word at local scene indices `(x, y)`.
--- Note: Operates in local scene coordinates `[0, size_x) x [0, size_y)` without base subtraction.
---@param x integer Local scene X coordinate.
---@param y integer Local scene Y coordinate.
---@return integer flags 32-bit bitmask of `osrs.CollisionFlag` values.
function CollisionMap:getBitFlags(x, y) end

--- 16.16 fixed-point DDA Line-of-Sight raycast between world coordinates `(x0, y0)` and `(x1, y1)`.
--- Uses `VIS_*_NON_PC` on the start tile, intermediate masks (with bit 19) on subsequent tiles,
--- and exempts the final target tile.
---@param x0 integer Source world X coordinate.
---@param y0 integer Source world Y coordinate.
---@param x1 integer Target world X coordinate.
---@param y1 integer Target world Y coordinate.
---@return boolean clear True if unobstructed line-of-sight exists.
function CollisionMap:lineOfSight(x0, y0, x1, y1) end

--- 16.16 fixed-point DDA Line-of-Walk raycast between world coordinates `(x0, y0)` and `(x1, y1)`.
--- Checks `PL_WALK_*` step masks along the ray and `SQ_BLOCKED` (`0x01240100`) on the target tile.
---@param x0 integer Source world X coordinate.
---@param y0 integer Source world Y coordinate.
---@param x1 integer Target world X coordinate.
---@param y1 integer Target world Y coordinate.
---@return boolean clear True if unobstructed straight-line walk path exists.
function CollisionMap:lineOfWalk(x0, y0, x1, y1) end

--- Top-level `osrs.Collision` namespace helpers accepting `osrs.MapCoord`.
---@class osrs.Collision
---@field CollisionMap osrs.Collision.CollisionMap
local Collision = {}

--- Read raw 32-bit collision bit flags at `coord`.
---@param coord osrs.MapCoord
---@return integer flags 32-bit collision bitmask.
function Collision.getBitFlags(coord) end

--- Check 16.16 DDA Line-of-Sight between two `MapCoord`s (returns `false` if planes differ).
---@param a osrs.MapCoord
---@param b osrs.MapCoord
---@return boolean clear
function Collision.lineOfSight(a, b) end

--- Check 16.16 DDA Line-of-Walk between two `MapCoord`s (returns `false` if planes differ).
---@param a osrs.MapCoord
---@param b osrs.MapCoord
---@return boolean clear
function Collision.lineOfWalk(a, b) end

return {
    CollisionFlag = CollisionFlag,
    CollisionMap = CollisionMap,
    Collision = Collision,
}
