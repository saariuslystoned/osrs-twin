---@meta
--- Clean-room LuaLS type definitions for the OSRS Lua 5.1 Event Bus,
--- GameStateTrigger, ClientTriggerType, HookReq, and Component hooks.
---
--- Copyright 2026 FreeRuneScape Contributors
--- SPDX-License-Identifier: Apache-2.0

--- Canonical 65-entry LuaEventType enum (-1..63).
--- Global event bus (`osrs.Events.subscribe`) accepts IDs 0..62 and rejects
--- `-1` (`NULL_EVENT`) and `>= 63` (`COUNT`).
--- Component hooks (`Component:subscribe`) resolve IDs 2..60 (36 exposed slots).
---@enum osrs.LuaEventType
local LuaEventType = {
    NULL_EVENT = -1,
    POINTER_MOVE = 0,
    POINTER_PRESS = 1,
    POINTER_RELEASE = 2,
    POINTER_DRAG = 3,
    POINTER_CANCEL = 4,
    KEYBOARD_INPUT_FOCUS_CHANGE = 5,
    TEXT_COMMAND_RECEIVED = 6,
    WHEEL_SCROLL = 7,
    KEY_DOWN = 8,
    KEY_UP = 9,
    KEY_TYPE = 10,
    ON_VAR_TRANSMIT = 11,
    ON_INV_TRANSMIT = 12,
    ON_STAT_TRANSMIT = 13,
    ON_CHAT_TRANSMIT = 14,
    ON_FRIEND_TRANSMIT = 15,
    ON_STOCK_TRANSMIT = 16,
    ON_ACTIVE_OFFERS_TRANSMIT = 17,
    ON_CLAN_RECORD_TRANSMIT = 18,
    ON_CLAN_CHANNEL_TRANSMIT = 19,
    ON_FRIEND_CHANNEL_TRANSMIT = 20,
    ON_TARGET_ENTER = 21,
    ON_TARGET_LEAVE = 22,
    ON_NPC_OP = 23,
    ON_LOC_OP = 24,
    ON_TILE_OP = 25,
    ON_PLAYER_OP = 26,
    ON_OBJ_OP = 27,
    ON_COMPONENT_OP = 28,
    ON_RUN_ENERGY_TRANSMIT = 29,
    ON_RUN_WEIGHT_TRANSMIT = 30,
    ON_REBOOT_TIMER_TRANSMIT = 31,
    ON_DIALOG_ABORT = 32,
    ON_SUB_CHANGE = 33,
    ON_MAP_REBUILD_PRE = 34,
    ON_MAP_REBUILD_POST = 35,
    ON_MINIMENU_REBUILD = 36,
    ON_MINIMENU_CLICK = 37,
    ON_CLIENTSCRIPT = 38,
    ON_GAME_STATE_CHANGED = 39,
    ON_LOC_LOAD = 40,
    ON_LOC_UNLOAD = 41,
    ON_NPC_LOAD = 42,
    ON_NPC_UNLOAD = 43,
    ON_GAME_TICK = 44,
    ON_SCREEN_RESIZE = 45,
    ON_VARBIT_UPDATE = 46,
    ON_IF_LOAD = 47,
    ON_IF_CLICK = 48,
    ON_IF_CLICK_REPEAT = 49,
    ON_IF_HOLD = 50,
    ON_IF_MOUSEOVER = 51,
    ON_IF_MOUSEREPEAT = 52,
    ON_IF_MOUSELEAVE = 53,
    ON_IF_DRAG = 54,
    ON_IF_DRAG_COMPLETE = 55,
    ON_IF_OP = 56,
    ON_IF_OPT = 57,
    ON_IF_TIMER = 58,
    ON_IF_MISC_TRANSMIT = 59,
    ON_IF_COMPONENT_CHANGED = 60,
    ON_PERF_CAPTURE_START = 61,
    ON_PERF_CAPTURE_END = 62,
    COUNT = 63,
}

--- Game state lifecycle trigger values emitted by `ON_GAME_STATE_CHANGED` (39).
---@enum osrs.GameStateTrigger
local GameStateTrigger = {
    ENTER_TITLE_STATE = 0,
    ENTER_LOADING_STATE = 1,
    ENTER_WORLD_STATE = 2,
    LEAVE_WORLD_STATE = 3,
    ENTER_WORLD_HOP_STATE = 4,
}

--- Client/CS2 hook trigger types exposed on `osrs.HookReq.trigger` (39 entries, IDs 10..86).
---@enum osrs.ClientTriggerType
local ClientTriggerType = {
    OPWORLDMAPELEMENT1 = 10,
    OPWORLDMAPELEMENT2 = 11,
    OPWORLDMAPELEMENT3 = 12,
    OPWORLDMAPELEMENT4 = 13,
    OPWORLDMAPELEMENT5 = 14,
    WORLDMAPELEMENTMOUSEOVER = 15,
    WORLDMAPELEMENTMOUSELEAVE = 16,
    WORLDMAPELEMENTMOUSEREPEAT = 17,
    INV_CHANGED = 18,
    GCLIENTCLICKNPC = 30,
    GCLIENTCLICKLOC = 31,
    GCLIENTCLICKOBJ = 32,
    GCLIENTCLICKPLAYER = 33,
    GCLIENTCLICKTILE = 34,
    LOADNPC = 35,
    UNLOADNPC = 36,
    LOADLOC = 37,
    LOCCHANGE = 38,
    LOADOBJ = 39,
    UNLOADOBJ = 40,
    LOADPLAYER = 41,
    UNLOADPLAYER = 42,
    UPDATEOBJSTACK = 45,
    UPDATEOBJCOUNT = 46,
    COORDDESTINATION = 47,
    COORDMOUSEOVER = 48,
    PLAYERROUTEUPDATE = 49,
    NPCROUTEUPDATE = 50,
    PROC = 73,
    CLIENTSCRIPT = 76,
    HELDOBJOVERLAY = 77,
    ONCLICKLOC = 78,
    ONCLICKOBJ = 79,
    ONCLICKNPC = 80,
    ONCLICKPLAYER = 81,
    ONMINIMENUOPEN = 82,
    ONMINIMENUCLOSE = 83,
    GROUPCHANGE = 85,
    INTERPOLATE = 86,
}

--- Event hook request payload passed to Lua event callbacks.
---@class osrs.HookReq
---@field isMouseEvent boolean Whether this hook originated from a pointer/mouse action.
---@field eventOpBase string Base target/option label associated with the interaction.
---@field trigger osrs.ClientTriggerType Client trigger code identifying the hook origin.

---@alias osrs.EventCallback fun(event: table|osrs.HookReq|nil)
---@alias osrs.SubscriptionHandle integer

--- Global event bus exposed at `osrs.Events`.
--- Note: At runtime the table maps both `name -> id` and `id -> name` for every `LuaEventType`.
---@class osrs.Events
---@field GameStateTrigger table<string, osrs.GameStateTrigger>
---@field NULL_EVENT osrs.LuaEventType
---@field POINTER_MOVE osrs.LuaEventType
---@field POINTER_PRESS osrs.LuaEventType
---@field POINTER_RELEASE osrs.LuaEventType
---@field POINTER_DRAG osrs.LuaEventType
---@field POINTER_CANCEL osrs.LuaEventType
---@field KEYBOARD_INPUT_FOCUS_CHANGE osrs.LuaEventType
---@field TEXT_COMMAND_RECEIVED osrs.LuaEventType
---@field WHEEL_SCROLL osrs.LuaEventType
---@field KEY_DOWN osrs.LuaEventType
---@field KEY_UP osrs.LuaEventType
---@field KEY_TYPE osrs.LuaEventType
---@field ON_VAR_TRANSMIT osrs.LuaEventType
---@field ON_INV_TRANSMIT osrs.LuaEventType
---@field ON_STAT_TRANSMIT osrs.LuaEventType
---@field ON_CHAT_TRANSMIT osrs.LuaEventType
---@field ON_FRIEND_TRANSMIT osrs.LuaEventType
---@field ON_STOCK_TRANSMIT osrs.LuaEventType
---@field ON_ACTIVE_OFFERS_TRANSMIT osrs.LuaEventType
---@field ON_CLAN_RECORD_TRANSMIT osrs.LuaEventType
---@field ON_CLAN_CHANNEL_TRANSMIT osrs.LuaEventType
---@field ON_FRIEND_CHANNEL_TRANSMIT osrs.LuaEventType
---@field ON_TARGET_ENTER osrs.LuaEventType
---@field ON_TARGET_LEAVE osrs.LuaEventType
---@field ON_NPC_OP osrs.LuaEventType
---@field ON_LOC_OP osrs.LuaEventType
---@field ON_TILE_OP osrs.LuaEventType
---@field ON_PLAYER_OP osrs.LuaEventType
---@field ON_OBJ_OP osrs.LuaEventType
---@field ON_COMPONENT_OP osrs.LuaEventType
---@field ON_RUN_ENERGY_TRANSMIT osrs.LuaEventType
---@field ON_RUN_WEIGHT_TRANSMIT osrs.LuaEventType
---@field ON_REBOOT_TIMER_TRANSMIT osrs.LuaEventType
---@field ON_DIALOG_ABORT osrs.LuaEventType
---@field ON_SUB_CHANGE osrs.LuaEventType
---@field ON_MAP_REBUILD_PRE osrs.LuaEventType
---@field ON_MAP_REBUILD_POST osrs.LuaEventType
---@field ON_MINIMENU_REBUILD osrs.LuaEventType
---@field ON_MINIMENU_CLICK osrs.LuaEventType
---@field ON_CLIENTSCRIPT osrs.LuaEventType
---@field ON_GAME_STATE_CHANGED osrs.LuaEventType
---@field ON_LOC_LOAD osrs.LuaEventType
---@field ON_LOC_UNLOAD osrs.LuaEventType
---@field ON_NPC_LOAD osrs.LuaEventType
---@field ON_NPC_UNLOAD osrs.LuaEventType
---@field ON_GAME_TICK osrs.LuaEventType
---@field ON_SCREEN_RESIZE osrs.LuaEventType
---@field ON_VARBIT_UPDATE osrs.LuaEventType
---@field ON_IF_LOAD osrs.LuaEventType
---@field ON_IF_CLICK osrs.LuaEventType
---@field ON_IF_CLICK_REPEAT osrs.LuaEventType
---@field ON_IF_HOLD osrs.LuaEventType
---@field ON_IF_MOUSEOVER osrs.LuaEventType
---@field ON_IF_MOUSEREPEAT osrs.LuaEventType
---@field ON_IF_MOUSELEAVE osrs.LuaEventType
---@field ON_IF_DRAG osrs.LuaEventType
---@field ON_IF_DRAG_COMPLETE osrs.LuaEventType
---@field ON_IF_OP osrs.LuaEventType
---@field ON_IF_OPT osrs.LuaEventType
---@field ON_IF_TIMER osrs.LuaEventType
---@field ON_IF_MISC_TRANSMIT osrs.LuaEventType
---@field ON_IF_COMPONENT_CHANGED osrs.LuaEventType
---@field ON_PERF_CAPTURE_START osrs.LuaEventType
---@field ON_PERF_CAPTURE_END osrs.LuaEventType
---@field COUNT osrs.LuaEventType
local Events = {}

--- Subscribe a Lua callback to a global event ID (`0..62`).
--- Deduplicates identical `(callback, eventType)` pairs and returns the existing handle.
--- Raises an error on invalid event IDs (`< 0` or `>= 63`).
---@param callback osrs.EventCallback
---@param eventType osrs.LuaEventType
---@return osrs.SubscriptionHandle handle Monotonic 64-bit subscription handle.
function Events.subscribe(callback, eventType) end

--- Unsubscribe by subscription handle or by `(callback, eventType)` pair.
---@overload fun(handle: osrs.SubscriptionHandle): boolean
---@overload fun(callback: osrs.EventCallback, eventType: osrs.LuaEventType): boolean
---@param handleOrCallback osrs.SubscriptionHandle|osrs.EventCallback
---@param eventType? osrs.LuaEventType
---@return boolean removed True if an active subscription was removed.
function Events.unsubscribe(handleOrCallback, eventType) end

--- Interface/widget component hook handle supporting the 36 exposed component events (`2..60`).
---@class osrs.IfComponent
local IfComponent = {}

--- Subscribe a callback to an exposed component hook slot (`2..60`).
---@param eventType osrs.LuaEventType
---@param callback osrs.EventCallback
function IfComponent:subscribe(eventType, callback) end

--- Unsubscribe a previously registered callback from a component hook slot.
---@param eventType osrs.LuaEventType
---@param callback osrs.EventCallback
function IfComponent:unsubscribe(eventType, callback) end

return {
    LuaEventType = LuaEventType,
    GameStateTrigger = GameStateTrigger,
    ClientTriggerType = ClientTriggerType,
    Events = Events,
    IfComponent = IfComponent,
}
