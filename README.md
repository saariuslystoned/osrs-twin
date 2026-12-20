# freerunescape

Clean-room open-source digital twin, C11/C++17 collision/safespot & 600 ms tick kernel, Complete OSRS World & Cache Atlas (`atlas/`), zero-copy pthreads vectorized RL environment (`OSRSVecEnv`), vectorized PPO & GRPO trainer, PvM combat triangle, multi-region world-graph router, OpenRS2 map/config/CS2 decoders, Lua plugin SDK stubs, live telemetry parity bridge, and interactive zero-CDN HTML5 Canvas Web Atlas & policy replay viewer (`v0.5`).

## Architecture Overview

```text
include/freerunescape.h   Frozen C11 / C++17 ABI v0.5 (32-bit flags, C11 safespot/component scanner, PvM combat triangle, world-graph router, pthreads vec-env + batch RL, 0xC0 functor, 5 std140 UBOs)
        │
        ├── src/          Pure C11 runtime -> build/libfreerunescape.a & build/libfreerunescape.frslib
        ├── atlas/        Complete OSRS World & Cache SQLite+FTS5 Atlas, C11 safespot indexer, zero-CDN 127.0.0.1 Web HUD, CLI & MCP server
        ├── sim/          Python headless multi-agent simulator, OSRSVecEnv, PPO/GRPO RL trainer, PvM scenarios, world router, OpenRS2 region loader, & RL/Copilot eval harness
        ├── decoders/     Clean-room JS5, SQLCache, Archive 2 (13 config groups incl. Underlay/Overlay/Area/Quests), Archive 3/5/7, and Archive 12 CS2 decompiler
        ├── tools/        Read-only Dink/WikiSync telemetry bridges, live parity bridge, Copilot MCP, & osrs_lua_sdk (65 events, 39 triggers)
        ├── spec/         Sanitized machine-readable specs (collision flags, Lua registry, RuneTek 7 UBOs/functors, CS2, wire)
        └── twin/         Unified offline CLI (freerunescape-twin), Colab multi-core sweep (colab_sweep.py), 2D Canvas + Policy Telemetry Viewer (viewer.py), & REWARD-SCHEMA.json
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
| `./twin/freerunescape-twin sweep [--workers N] [--scenarios N] [--ticks N] [--vec-envs N] [--sqlite PATH] [--out-dir DIR] [--emit-notebook PATH] [--seed N] [--json]` | Runs a multi-core `ProcessPoolExecutor` scenario sweep across PvM combat, 16.16 DDA safespot discovery & navigation, and world-graph routing, plus an optional C11 pthreads `OSRSVecEnv` scale burst (`--vec-envs N`); writes deterministic JSONL/CSV and optionally generates a Google Colab `.ipynb` quickstart notebook |
| `./twin/freerunescape-twin train-rl [--algo ppo\|grpo] [--backend auto\|torch\|numpy\|stdlib] [--envs N] [--updates N] [--horizon N] [--sqlite PATH] [--region 50_50] [--save-policy PATH] [--render-replay PATH] [--seed N] [--json]` | Trains a real PPO or GRPO RL policy across parallel C11 `OSRSVecEnv` worlds with legal action masking, exports a portable `freerunescape.policy.v1` JSON checkpoint, and optionally renders a 2D HTML5 Canvas trained-policy replay |
| `./twin/freerunescape-twin replay-policy --policy PATH [--ticks N] [--sqlite PATH] [--region 50_50] [--out PATH] [--seed N] [--json]` | Loads a `freerunescape.policy.v1` checkpoint, executes it deterministically on `OSRSVecEnv`, and emits a self-contained single-file 2D HTML5 Canvas replay with Policy Telemetry Panel (live action probability bars + RL training reward sparkline) |
| `./twin/freerunescape-twin atlas [--disk-dir DIR] [--cs2-index PATH] [--db PATH] [--mock] [--json]` | Builds and verifies the v0.5 Complete OSRS World & Cache SQLite+FTS5 Atlas (`osrs-twin-v05`) |
| `./twin/freerunescape-twin validate-verdict <FILE \| ->` | Validates emitted JSON/JSONL verdicts against `twin/REWARD-SCHEMA.json` (`freerunescape.twin.v1`) |

## v0.5 Highlights

- **C11 Spatial Safespot & Component Engine (`include/freerunescape.h`, `src/frs_collision.c`):** Adds `frs_colmap_compute_safespots` (exact OSRS 1×1 barrier & 2×2 corner-trap greedy-chase + 16.16 DDA LoS scanner, including multi-tile internal wall-straddle checks) and `frs_colmap_walkable_components` (directional flood-fill island labeling).
- **Extended Archive 2 Decoders (`decoders/config_decoder.py`):** Adds 100%-coverage binary decoders & encoders for Group 1 (`UnderlayConfig`), Group 4 (`OverlayConfig`), and Group 35 (`AreaConfig`) — 13 decoded config groups total.
- **Complete World & Cache Atlas (`atlas/`):** Indexes an entire OpenRS2 disk store (Items, NPCs, Locs, Quests, Varbits, Varps, Enums, Structs, Params, Areas, all DBTables/DBRows, CS2 cross-references, and all Archive 5 map regions across planes `0..3` with real RGB terrain rasters, 32-bit collision flags, C11 safespot heatmaps, and global functional world POIs) into an FTS5-searchable SQLite Atlas (`atlas.sqlite`) served via a zero-CDN `127.0.0.1` interactive Web Atlas HUD, CLI (`python3 -m atlas`), and JSON-RPC 2.0 MCP server (`python3 -m atlas mcp`).

## v0.4 Highlights

- **Zero-Copy C11 Batch RL ABI (`include/freerunescape.h`, `src/frs_vec_env.c`, `sim/vec_env.py`):** Adds `frs_vec_env_get_action_masks`, `frs_vec_env_rollout_linear_policy` (deterministic pthreads rollout with legal action masking), `frs_vec_env_snapshot_world`, walkable spawning on external OpenRS2 regions (`OSRSVecEnv.from_region`), and zero-copy NumPy/PyTorch buffer views (`obs_numpy`, `actions_numpy`, `rewards_numpy`, `dones_numpy`, `action_masks_numpy`).
- **Vectorized PPO & GRPO RL Trainer (`sim/rl_train.py`, `twin/freerunescape-twin train-rl`):** Trains real RL policies directly over `OSRSVecEnv` with legal action masking across three backends (`torch` MLP Actor-Critic on MPS/CUDA/CPU, vectorized `numpy`, and zero-dependency pure-`stdlib`), exporting portable `freerunescape.policy.v1` JSON checkpoints executable anywhere in pure stdlib.
- **Trained-Policy 2D HTML5 Canvas Replay Viewer (`twin/viewer.py`, `twin/freerunescape-twin replay-policy`):** Extends the offline zero-CDN HTML5 Canvas viewer with `record_policy_replay`, `write_policy_replay_bundle`, and a live **Policy Telemetry Panel** displaying chosen action, per-action probability bars (`NOOP` / `WALK_*` / `ATTACK_NEAREST`), cumulative reward/kills, and an SVG sparkline of the RL training reward curve.
- **Colab `OSRSVecEnv` Scale Burst & RL Training Cell (`twin/colab_sweep.py`):** Adds `--vec-envs N` throughput benchmarking to `sweep` and a dedicated Colab notebook cell running `train-rl --algo ppo --envs 512 --updates 20 --render-replay /tmp/trained_replay.html` with inline `IPython.display.HTML('<iframe srcdoc=...>')` playback.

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
| `include/freerunescape.h` | Frozen C11 / C++17 v0.4 public header with compile-time layout `_Static_assert`s |
| `src/` | Pure C11 collision + bulk region loader (`frs_collision.c`), PvM combat triangle & GE tax (`frs_combat.c`), world-graph router (`frs_world_graph.c`), Varp/Varbit store (`frs_varstore.c`), 600 ms tick kernel (`frs_world.c`), and pthreads batch RL vec-env (`frs_vec_env.c`) |
| `sim/` | Accelerated multi-agent headless simulator (`pathfinding.py`, `combat.py`, `pvm_scenarios.py`, `world_router.py`, `env.py`, `_c_kernel.py`, `region_loader.py`, `vec_env.py`, `rl_train.py`, `rl_eval.py`, `benchmark.py`) |
| `decoders/` | Clean-room JS5 container, SQLCache, config/interface/map/model decoders, and Archive 12 CS2 symbolic decompiler |
| `tools/` | Read-only Dink collector, WikiSync tap, `twin_parity_bridge.py`, `osrs_copilot.py` MCP server, parity verifier, session trackers, and `osrs_lua_sdk/` (LuaLS type stubs + `Persistence.db` & `1000 ms` watchdog mock) |
| `spec/` | Sanitized architectural specifications and JSON registries (`lua-collision-flags.json`, `lua-event-registry.json`, `runetek7-ubos.json`, `runetek7-functors.json`) |
| `twin/` | Unified `freerunescape-twin` CLI, multi-core Colab sweep (`colab_sweep.py`), self-contained 2D HTML5 Canvas + Policy Telemetry `viewer.py`, `REWARD-SCHEMA.json`, and CLI reference |
| `tests/` | Strict C11 (`test_c11_abi.c`), C++17 (`test_cxx17_abi.cpp`), scale benchmark (`bench_scale.c`), vec-env (`test_vec_env.py`), v0.1 CLI (`test_twin_cli.py`), v0.2 (`test_v02_features.py`), v0.3 (`test_v03_features.py`), and v0.4 (`test_v04_features.py`) test suites |
| `scripts/clean-room-audit.sh` | Fail-closed CI audit rejecting proprietary artifacts, host paths, private markers, and credentials |

## Open Dataset & Zero-Risk Synthetic Contributions (`182,676` Turns)

Use `osrs-twin` to generate **zero-account-risk synthetic trajectories** and contribute them via 1-command Hugging Face Community PR to **[`freesilicon/osrs-agent-corpus`](https://huggingface.co/datasets/freesilicon/osrs-agent-corpus)** (Apache-2.0, `v8` + `v7` splits, pairs with [`osrs-terminal`](https://github.com/saariuslystoned/osrs-terminal) and [`osrs-player`](https://github.com/saariuslystoned/osrs-player)).

## Clean-Room & Compliance Boundary (Apache-2.0)

- **100% original clean-room source and behavioral specifications**, licensed under [Apache-2.0](LICENSE).
- **Zero proprietary assets:** no game caches (`.dat2`, `.idx*`, `.jcache`), no shipped binaries (`.app`, `.apk`, `.so`, `.dylib`, `.jar`), no decompiled vendor source, and no credentials or tokens.
- **Strictly compliant & offline-first:** every test and `freerunescape-twin` command defaults to `mock_mode=1` with zero live-server interaction, zero input automation/macroing, and zero auth or anti-cheat bypass.
