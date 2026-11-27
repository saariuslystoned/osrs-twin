---@meta
--- Root LuaLS entry point for the clean-room `osrs` Lua 5.1 Plugin SDK.
---
--- Add `tools/osrs_lua_sdk` to `workspace.library` in `.luarc.json` to enable
--- full autocomplete and type checking for OSRS Lua plugins.
---
--- Copyright 2026 FreeRuneScape Contributors
--- SPDX-License-Identifier: Apache-2.0

--- Runtime utility helpers exposed at `osrs.Utils`.
---@class osrs.Utils
local Utils = {}

--- Return monotonic client time in milliseconds.
---@return integer ms
function Utils.getTime() end

--- Print a formatted diagnostic message to the plugin console.
---@param fmt string
---@param ... any
function Utils.printf(fmt, ...) end

--- Return the per-plane `CollisionMap` array (`[0..3]`).
---@return table<integer, osrs.Collision.CollisionMap>
function Utils.getCollisionMaps() end

--- Register a callback invoked when the active plugin is disabled or unloaded.
---@param callback fun()
function Utils.registerDisableCallback(callback) end

--- Root `osrs` API namespace.
---@class osrs
---@field Events osrs.Events Global event bus + `LuaEventType` (65 entries) + `GameStateTrigger` (5 entries).
---@field HookReq osrs.HookReq Event hook request class (`isMouseEvent`, `eventOpBase`, `trigger`).
---@field ClientTriggerType table<string, osrs.ClientTriggerType> 39 client trigger IDs (`10..86`).
---@field CollisionFlag table<string, osrs.CollisionFlag> 32-bit tile collision flags & walk/sight masks.
---@field Collision osrs.Collision World-space & per-plane `CollisionMap` queries (`getBitFlags`, `lineOfSight`, `lineOfWalk`).
---@field Persistence osrs.Persistence Dual-scope SQLite `Persistence.db` (`PluginData`) key-value API.
---@field Utils osrs.Utils Runtime utilities & collision map accessor.
---@field WATCHDOG_DEFAULT_MS integer Default per-pcall execution watchdog budget (`1000` ms).
osrs = {
    WATCHDOG_DEFAULT_MS = 1000,
}

return osrs
