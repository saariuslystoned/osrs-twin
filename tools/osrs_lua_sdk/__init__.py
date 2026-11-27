"""Clean-room OSRS Lua 5.1 Plugin SDK stubs & offline Python mock runtime.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

from .lua_engine import (
    DEFAULT_PLUGINS_DIR,
    RUNTIME_LUA,
    LuaPluginHost,
    find_lua51_binary,
)
from .runtime_mock import (
    ALL_COLLISION_FLAGS,
    CLIENT_TRIGGER_TYPE_COUNT,
    CLIENT_TRIGGER_TYPES,
    DEFAULT_WATCHDOG_MS,
    EXPOSED_COLLISION_FLAG_COUNT,
    EXPOSED_COLLISION_FLAGS,
    GAME_STATE_TRIGGER_COUNT,
    GAME_STATE_TRIGGERS,
    LUA_EVENT_GLOBAL_MAX,
    LUA_EVENT_GLOBAL_MIN,
    LUA_EVENT_TOTAL_COUNT,
    LUA_EVENT_TYPES,
    PRIMITIVE_AND_INTERNAL_COLLISION_FLAGS,
    SDK_DIR,
    LuaEventBusMock,
    PersistenceDBMock,
    WatchdogTimeoutError,
    parse_lua_enum_table,
    run_lua_sdk_self_test,
    run_with_watchdog,
)

__all__ = [
    "ALL_COLLISION_FLAGS",
    "CLIENT_TRIGGER_TYPE_COUNT",
    "CLIENT_TRIGGER_TYPES",
    "DEFAULT_PLUGINS_DIR",
    "DEFAULT_WATCHDOG_MS",
    "RUNTIME_LUA",
    "LuaPluginHost",
    "find_lua51_binary",
    "EXPOSED_COLLISION_FLAG_COUNT",
    "EXPOSED_COLLISION_FLAGS",
    "GAME_STATE_TRIGGER_COUNT",
    "GAME_STATE_TRIGGERS",
    "LUA_EVENT_GLOBAL_MAX",
    "LUA_EVENT_GLOBAL_MIN",
    "LUA_EVENT_TOTAL_COUNT",
    "LUA_EVENT_TYPES",
    "PRIMITIVE_AND_INTERNAL_COLLISION_FLAGS",
    "SDK_DIR",
    "LuaEventBusMock",
    "PersistenceDBMock",
    "WatchdogTimeoutError",
    "parse_lua_enum_table",
    "run_lua_sdk_self_test",
    "run_with_watchdog",
]
