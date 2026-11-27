# freerunescape

Clean-room open-source digital twin, C11/C++17 collision & 600 ms tick kernel, binary cache/CS2 decoders, Lua plugin SDK stubs, and read-only observer tooling for the RuneScape ecosystem (`v0.1`).

## Architecture Overview

```text
include/freerunescape.h   Frozen C11 / C++17 ABI (32-bit flags, 600 ms tick kernel, 0xC0 functor, 5 std140 UBOs)
        │
        ├── src/          Pure C11 runtime -> build/libfreerunescape.a & build/libfreerunescape.frslib
        ├── sim/          Python headless multi-agent simulator with ctypes C11 acceleration + pure-Python fallback
        ├── decoders/     Clean-room JS5, SQLCache, Archive 2/3/5/7, and Archive 12 CS2 decompiler
        ├── tools/        Read-only Dink/WikiSync telemetry bridges, parity verifier, & osrs_lua_sdk (65 events, 39 triggers)
        ├── spec/         Sanitized machine-readable specs (collision flags, Lua registry, RuneTek 7 UBOs/functors, CS2, wire)
        └── twin/         Unified offline CLI (freerunescape-twin) + REWARD-SCHEMA.json (freerunescape.twin.v1)
```

## Quickstart

Zero external Python dependencies (Python 3 stdlib only), strictly offline (`mock_mode=1` by default):

```bash
# Build C11 library + C11/C++17 ABI tests + run all Python tests, self-test, hal-check, and clean-room audit
make verify

# Or build with CMake & CTest
cmake -S . -B build-cmake && cmake --build build-cmake && ctest --test-dir build-cmake --output-on-failure
```

## Unified Digital Twin CLI (`twin/freerunescape-twin`)

| Command | Purpose |
| --- | --- |
| `./twin/freerunescape-twin self-test [--json]` | Proves all 7 pillars (C11/C++17 ABI, 32-bit collision/BFS/DDA LoS+LoW, 600 ms tick combat + XP-before-hitsplat + Varbits, GE 2% tax, JS5/CS2 decoders, Lua SDK + `1000 ms` watchdog, Dink/WikiSync/observer trace parity) |
| `./twin/freerunescape-twin bench [--ticks N] [--agents N] [--json]` | Measures single-agent and 100-agent 600 ms tick throughput (C11 `ctypes` accelerated with Python fallback) |
| `./twin/freerunescape-twin emit-trace [--ticks N] [--out-dir DIR] [--seed N] [--player NAME] [--json]` | Emits reproducible `dink_events.jsonl`, `wikisync_snapshot.json`, and `observer_trace.jsonl` (`freerunescape.observer.v1`) |
| `./twin/freerunescape-twin hal-check [--json]` | Verifies the `0xC0` (192 B, 16 B aligned) RuneTek 7 deferred render functor, 5 core `std140` UBOs, and FNV-1 32-bit block hashes |
| `./twin/freerunescape-twin validate-verdict <FILE \| ->` | Validates emitted JSON/JSONL verdicts against `twin/REWARD-SCHEMA.json` (`freerunescape.twin.v1`) |

## Module Layout

| Path | Description |
| --- | --- |
| `include/freerunescape.h` | Frozen C11 / C++17 public header with compile-time layout `_Static_assert`s |
| `src/` | Pure C11 collision (`frs_collision.c`), combat/GE tax (`frs_combat.c`), Varp/Varbit store (`frs_varstore.c`), and 600 ms tick kernel (`frs_world.c`) |
| `sim/` | Accelerated multi-agent headless simulator (`pathfinding.py`, `combat.py`, `env.py`, `_c_kernel.py`, `benchmark.py`) |
| `decoders/` | Clean-room JS5 container, SQLCache, config/interface/map/model decoders, and Archive 12 CS2 symbolic decompiler |
| `tools/` | Read-only Dink collector, WikiSync tap, parity verifier, session trackers, and `osrs_lua_sdk/` (LuaLS type stubs + `Persistence.db` & `1000 ms` watchdog mock) |
| `spec/` | Sanitized architectural specifications and JSON registries (`lua-collision-flags.json`, `lua-event-registry.json`, `runetek7-ubos.json`, `runetek7-functors.json`) |
| `twin/` | Unified `freerunescape-twin` CLI, `REWARD-SCHEMA.json`, and CLI reference |
| `tests/` | Strict C11 (`test_c11_abi.c`), C++17 (`test_cxx17_abi.cpp`), and offline Python CLI (`test_twin_cli.py`) test suites |
| `scripts/clean-room-audit.sh` | Fail-closed CI audit rejecting proprietary artifacts, host paths, private markers, and credentials |

## Clean-Room & Compliance Boundary (Apache-2.0)

- **100% original clean-room source and behavioral specifications**, licensed under [Apache-2.0](LICENSE).
- **Zero proprietary assets:** no game caches (`.dat2`, `.idx*`, `.jcache`), no shipped binaries (`.app`, `.apk`, `.so`, `.dylib`, `.jar`), no decompiled vendor source, and no credentials or tokens.
- **Strictly compliant & offline-first:** every test and `freerunescape-twin` command defaults to `mock_mode=1` with zero live-server interaction, zero input automation/macroing, and zero auth or anti-cheat bypass.
