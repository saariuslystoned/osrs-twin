# `spec/` — Clean-Room Architectural Specifications & Machine-Readable Tables

Strictly clean-room behavioral specifications and JSON catalogs for `freerunescape-twin` v0.1. Every specification cross-references the frozen C11/C++17 ABI in [`../include/freerunescape.h`](../include/freerunescape.h) and contains zero proprietary binaries, caches, host paths, or credentials.

## Specification Index

| Document | Machine-Readable Companion | Scope |
| --- | --- | --- |
| [`01-collision-and-pathfinding.md`](01-collision-and-pathfinding.md) | [`lua-collision-flags.json`](lua-collision-flags.json) | Bit-exact 32-bit `CollisionFlag` layout (`bits 0..31`), player (`WR_GRND`) vs NPC walk masks, 16.16 fixed-point DDA `lineOfSight` & `lineOfWalk`, and canonical OSRS BFS expansion order |
| [`02-lua-plugin-sdk-and-events.md`](02-lua-plugin-sdk-and-events.md) | [`lua-event-registry.json`](lua-event-registry.json) | Embedded Lua 5.1 plugin architecture, 65-entry `LuaEventType` (`-1..63`), 5 `GameStateTrigger`, 39 `ClientTriggerType`, `1000 ms` execution watchdog, and SQLite `Persistence.db` (`PluginData`) dual-scope contract |
| [`03-runetek7-hal-and-ubos.md`](03-runetek7-hal-and-ubos.md) | [`runetek7-ubos.json`](runetek7-ubos.json), [`runetek7-functors.json`](runetek7-functors.json) | `0xC0` (192-byte, 16-byte aligned) deferred render functor ABI (53 distinct functors / 183 sites), 25+6 `std140` UBO layouts & FNV-1 32-bit block hashes, and Apple Silicon Metal/MoltenVK HAL blueprint |
| [`04-cs2-vm-and-js5-cache.md`](04-cs2-vm-and-js5-cache.md) | — | Per-archive SQLite `SQLCache` (`.jcache`, `ZLB\x01` envelope), JS5 container & reference table wire format, and CS2 stack-VM limits (`1000/50/5000/10`) & bytecode semantics |
| [`05-wire-protocol-and-observer.md`](05-wire-protocol-and-observer.md) | — | TCP `:43594` ISAAC framing, `BitBuf`, 4-pass GPI, `NPC_INFO` small/large, `ZoneProt` deltas, and passive observer JSONL trace schemas (`freerunescape.observer.v1`, `dink.v1`, `wikisync.v1`) |

## Schema Integrity

All JSON catalogs in `spec/` are validated offline by `tools/tests/test_tools_and_sdk.py` and cross-checked against `include/freerunescape.h` and `tools/osrs_lua_sdk/`.
