# `tools/osrs_lua_sdk/` — Clean-Room LuaLS Type Stubs & Python Mock Runtime

Clean-room LuaLS (`---@meta`) type definitions and an offline Python 3 stdlib mock runtime for the embedded Lua 5.1 OSRS plugin API.

## LuaLS Type Stubs

Add `tools/osrs_lua_sdk` to `.luarc.json` under `workspace.library` for full IDE autocompletion and static checking:

```json
{
  "$schema": "https://raw.githubusercontent.com/LuaLS/vscode-lua/master/setting/schema.json",
  "runtime.version": "Lua 5.1",
  "workspace.library": ["tools/osrs_lua_sdk"]
}
```

| File | Contents |
| --- | --- |
| `init.lua` | Root `osrs` namespace entry stub (`osrs.Events`, `osrs.CollisionFlag`, `osrs.Collision`, `osrs.Persistence`, `osrs.Utils`, `WATCHDOG_DEFAULT_MS = 1000`) |
| `osrs_events.lua` | All **65** `LuaEventType` (`-1..63`), **5** `GameStateTrigger` (`0..4`), **39** `ClientTriggerType` (`10..86`), `osrs.HookReq`, `osrs.Events.subscribe`/`unsubscribe`, and `osrs.IfComponent` |
| `osrs_collision.lua` | Canonical 32-bit `osrs.CollisionFlag` hex constants matching `include/freerunescape.h` & `spec/lua-collision-flags.json`, `osrs.MapCoord`, and `osrs.Collision.CollisionMap` (`getBitFlags`, `lineOfSight`, `lineOfWalk`) |
| `osrs_persistence.lua` | Dual-scope SQLite `Persistence.db` (`PluginData`) key-value API (`get`, `set`, `delete`, `keys`, `transaction`) and `osrs.SqlResult` |

## Python Mock Runtime & Self-Test

`runtime_mock.py` provides an offline clean-room test harness (zero disk `.db` writes, zero network):

- **`PersistenceDBMock`**: In-memory SQLite (`:memory:`) implementing the `PluginData(pluginName, plugKey, plugValue)` schema with `get`, `set`, `delete`, `keys`, `delete_plugin`, `wipe_all`, and atomic `transaction()` rollback semantics across `"account"` and `"global"` scopes.
- **`LuaEventBusMock`**: Validates global event IDs `0..62` (rejecting `-1` `NULL_EVENT` and `>= 63` `COUNT`), deduplicates `(callback, event_id)` subscriptions, returns monotonic handles, and executes callbacks under the watchdog.
- **`run_with_watchdog`**: Enforces the configurable execution time budget (default `1000 ms`, matching `FRS_LUA_WATCHDOG_DEFAULT_MS`) and cleanly aborts runaway callbacks with `WatchdogTimeoutError`.
- **`run_lua_sdk_self_test()`**: Self-contained verification hook consumed by `twin/freerunescape-twin self-test`.

```bash
python3 -c 'from tools.osrs_lua_sdk import run_lua_sdk_self_test; r = run_lua_sdk_self_test(); assert r["pass"], r; print(r)'
```
