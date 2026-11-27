# freerunescape

Clean-room open-source digital twin, C11/C++17 collision & 600 ms tick kernel, PvM combat triangle, multi-region world-graph router, OpenRS2 64x64 region map loader, binary cache/CS2 decoders, Lua plugin SDK stubs, RL/GRPO + Copilot evaluation harness, multi-core Google Colab sweep runner, live telemetry parity bridge, and interactive 2D HTML5 Canvas replay viewer (`v0.3`).

## Architecture Overview

```text
include/freerunescape.h   Frozen C11 / C++17 ABI v0.3 (32-bit flags, PvM combat triangle, world-graph router, 600 ms tick kernel, 0xC0 functor, 5 std140 UBOs)
        │
        ├── src/          Pure C11 runtime -> build/libfreerunescape.a & build/libfreerunescape.frslib
        ├── sim/          Python headless multi-agent simulator, PvM scenarios, world router, OpenRS2 region loader, & RL/GRPO + Copilot eval harness
        ├── decoders/     Clean-room JS5, SQLCache, Archive 2/3/5/7, and Archive 12 CS2 decompiler
        ├── tools/        Read-only Dink/WikiSync telemetry bridges, live parity bridge, Copilot MCP, & osrs_lua_sdk (65 events, 39 triggers)
        ├── spec/         Sanitized machine-readable specs (collision flags, Lua registry, RuneTek 7 UBOs/functors, CS2, wire)
        └── twin/         Unified offline CLI (freerunescape-twin), Colab multi-core sweep (colab_sweep.py), 2D Canvas Viewer (viewer.py), & REWARD-SCHEMA.json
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
| `./twin/freerunescape-twin eval-rl [--ticks N] [--agents N] [--sqlite PATH] [--region 50_50] [--seed N] [--json]` | Evaluates 4 deterministic RL/GRPO policies (`random`, `nearest_greedy`, `los_kiter`, `scripted_optimal`) on synthetic or OpenRS2 64x64 regions + validates OSRS Copilot GE tax & 2,000-swing combat DPS Monte Carlo parity |
| `./twin/freerunescape-twin parity-live [--dink PATH] [--wikisync PATH] [--observer PATH] [--sqlite PATH] [--mock] [--json]` | Validates live or mock Dink JSONL, WikiSync snapshots, observer traces, region ID mappings, GE 2% tax, and XP-before-hitsplat invariants |
| `./twin/freerunescape-twin render-viewer [--ticks N] [--agents N] [--out PATH] [--sqlite PATH] [--region 50_50] [--seed N] [--json]` | Generates a zero-dependency single-file HTML5 Canvas interactive 2D replay viewer with collision layers, BFS paths, 16.16 DDA LoS rays, XP/hitsplat popups, and hover tile flag inspector |
| `./twin/freerunescape-twin pvm-eval [--seed N] [--json]` | Evaluates the v0.3 PvM Combat Triangle (ranged/magic safespot kiting, 1-tick prayer flicking, Shark+Karambwan combo-eating survival, and C11-vs-Python formula parity) |
| `./twin/freerunescape-twin sweep [--workers N] [--scenarios N] [--ticks N] [--sqlite PATH] [--out-dir DIR] [--emit-notebook PATH] [--seed N] [--json]` | Runs a multi-core `ProcessPoolExecutor` scenario sweep across PvM combat, 16.16 DDA safespot discovery & navigation, and world-graph routing; writes deterministic JSONL/CSV and optionally generates a Google Colab `.ipynb` quickstart notebook |
| `./twin/freerunescape-twin validate-verdict <FILE \| ->` | Validates emitted JSON/JSONL verdicts against `twin/REWARD-SCHEMA.json` (`freerunescape.twin.v1`) |

## v0.3 Highlights

- **PvM Combat Triangle (`src/frs_combat.c`, `sim/combat.py`, `sim/pvm_scenarios.py`):** Full C11 & Python formulas for Ranged and Magic max hits, attack rolls, NPC magic defence rolls, distance-scaled projectile travel delays, PvM (100% block) vs PvP (40% reduction) protection prayers, OSRS prayer drain resistance & 1-tick prayer flicking, plus Shark + same-tick Karambwan combo-eating and anglerfish overheal caps.
- **Multi-Region World Graph Router (`src/frs_world_graph.c`, `sim/world_router.py`):** Deterministic C11 Dijkstra hybrid world router combining exact `frs_colmap_bfs_path` collision segments with Agility shortcuts, Magic global teleports, quest Varbit gates (`frs_varstore_t`), Fairy Rings, Spirit Trees, and multi-plane castle staircases.
- **Multi-Core Colab Sweep & `.ipynb` Notebook Generator (`twin/colab_sweep.py`):** Fans PvM Combat Triangle, 16.16 DDA safespot discovery (`LoS == True`, `LoW == False`, melee chase blocked) on synthetic or OpenRS2 SQLite regions, and multi-bracket world-graph routing across CPU cores; emits deterministic `sweep_results.jsonl` + `sweep_summary.csv` and a clean nbformat v4 Google Colab Quickstart notebook with inline HTML5 Canvas viewer rendering (`IPython.display.HTML('<iframe srcdoc=...>')`).

## v0.2 Highlights

- **OpenRS2 64x64 Region Loading (`src/frs_collision.c`, `sim/region_loader.py`):** Bulk dense/sparse C11 collision map loading (`frs_colmap_load_dense`, `frs_colmap_load_sparse`, `frs_colmap_dump_dense`, `frs_colmap_count_matching`), read-only SQLite region loading & multi-region cluster stitching, plus built-in 64x64 offline synthetic Lumbridge region.
- **RL / GRPO & Copilot MCP Eval (`sim/rl_eval.py`):** Deterministic 4-policy evaluation (`random`, `nearest_greedy`, `los_kiter`, `scripted_optimal`) verifying policy ordering invariants (`scripted_optimal` & `nearest_greedy` outperform `random`) alongside OSRS Copilot `best_flips` GE tax checks and 2,000-swing `sim_dps` Monte Carlo parity (within 3-sigma).
- **Live Telemetry Parity Bridge (`tools/twin_parity_bridge.py`):** 6-check offline & live read-only verifier bridging Dink JSONL, WikiSync JSON snapshots, OpenRS2 region IDs, GE tax, and observer trace invariants with automatic player pseudonymization and secret redaction checks.
- **Interactive 2D HTML5 Canvas Twin Viewer (`twin/viewer.py`):** Zero-CDN single-file replay bundle rendering 32-bit collision tiles (`WR_GRND` water/void, NPC-only shallows, `LOC`/`VIS_LOC` solid objects, `ROOF` overlays, cardinal & diagonal walls/fences), multi-agent BFS paths, green/red LoS rays, tick-`T` XP drops vs tick-`T+1` hitsplats, playback controls, and hover tile flag inspector.

## Module Layout

| Path | Description |
| --- | --- |
| `include/freerunescape.h` | Frozen C11 / C++17 v0.3 public header with compile-time layout `_Static_assert`s |
| `src/` | Pure C11 collision + bulk region loader (`frs_collision.c`), PvM combat triangle & GE tax (`frs_combat.c`), world-graph router (`frs_world_graph.c`), Varp/Varbit store (`frs_varstore.c`), and 600 ms tick kernel (`frs_world.c`) |
| `sim/` | Accelerated multi-agent headless simulator (`pathfinding.py`, `combat.py`, `pvm_scenarios.py`, `world_router.py`, `env.py`, `_c_kernel.py`, `region_loader.py`, `rl_eval.py`, `benchmark.py`) |
| `decoders/` | Clean-room JS5 container, SQLCache, config/interface/map/model decoders, and Archive 12 CS2 symbolic decompiler |
| `tools/` | Read-only Dink collector, WikiSync tap, `twin_parity_bridge.py`, `osrs_copilot.py` MCP server, parity verifier, session trackers, and `osrs_lua_sdk/` (LuaLS type stubs + `Persistence.db` & `1000 ms` watchdog mock) |
| `spec/` | Sanitized architectural specifications and JSON registries (`lua-collision-flags.json`, `lua-event-registry.json`, `runetek7-ubos.json`, `runetek7-functors.json`) |
| `twin/` | Unified `freerunescape-twin` CLI, multi-core Colab sweep (`colab_sweep.py`), self-contained 2D HTML5 Canvas `viewer.py`, `REWARD-SCHEMA.json`, and CLI reference |
| `tests/` | Strict C11 (`test_c11_abi.c`), C++17 (`test_cxx17_abi.cpp`), v0.1 CLI (`test_twin_cli.py`), v0.2 (`test_v02_features.py`), and v0.3 (`test_v03_features.py`) test suites |
| `scripts/clean-room-audit.sh` | Fail-closed CI audit rejecting proprietary artifacts, host paths, private markers, and credentials |

## Clean-Room & Compliance Boundary (Apache-2.0)

- **100% original clean-room source and behavioral specifications**, licensed under [Apache-2.0](LICENSE).
- **Zero proprietary assets:** no game caches (`.dat2`, `.idx*`, `.jcache`), no shipped binaries (`.app`, `.apk`, `.so`, `.dylib`, `.jar`), no decompiled vendor source, and no credentials or tokens.
- **Strictly compliant & offline-first:** every test and `freerunescape-twin` command defaults to `mock_mode=1` with zero live-server interaction, zero input automation/macroing, and zero auth or anti-cheat bypass.
