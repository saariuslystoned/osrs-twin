# FreeRuneScape Digital Twin CLI (`twin/`)

Unified offline verifier, benchmark runner, HAL layout checker, trace emitter, RL/GRPO + Copilot evaluator, live telemetry parity bridge, and interactive 2D HTML5 Canvas replay viewer (`v0.2`, `schema_version: "freerunescape.twin.v1"`).

- **Zero external dependencies:** Python 3 standard library only (`ctypes` accelerates via `build/libfreerunescape.frslib` when compiled, with graceful fallback).
- **100% offline (`mock_mode=1` default):** zero network calls, zero live game interaction, zero proprietary assets.
- **Structured verdicts:** every `--json` output conforms to [REWARD-SCHEMA.json](REWARD-SCHEMA.json) (`freerunescape.twin.v1`).

## Subcommands

```bash
# 1. Prove all 7 clean-room pillars in one command
./twin/freerunescape-twin self-test
./twin/freerunescape-twin self-test --json

# 2. Benchmark single-agent and 100-agent 600 ms tick throughput
./twin/freerunescape-twin bench --ticks 2000 --agents 100
./twin/freerunescape-twin bench --json

# 3. Emit deterministic real-format Dink, WikiSync, and observer traces
./twin/freerunescape-twin emit-trace --ticks 40 --out-dir /tmp/freerunescape-trace --seed 42
./twin/freerunescape-twin emit-trace --ticks 40 --out-dir /tmp/freerunescape-trace --json

# 4. Validate 0xC0 deferred render functor & 5 core std140 UBOs + FNV-1 hashes
./twin/freerunescape-twin hal-check
./twin/freerunescape-twin hal-check --json

# 5. Evaluate 4 deterministic RL/GRPO policies + Copilot GE tax & 2,000-swing DPS Monte Carlo
./twin/freerunescape-twin eval-rl --ticks 300 --agents 2 --seed 42
./twin/freerunescape-twin eval-rl --sqlite /tmp/f2p_collision_cache.sqlite --region 50_50 --json

# 6. Verify mock or live read-only Dink JSONL, WikiSync snapshot, observer trace & region mapping
./twin/freerunescape-twin parity-live --mock --json
./twin/freerunescape-twin parity-live --dink /tmp/dink.jsonl --wikisync /tmp/wikisync.json --sqlite /tmp/f2p_collision_cache.sqlite --json

# 7. Render a zero-dependency single-file HTML5 Canvas 2D Twin Replay Viewer
./twin/freerunescape-twin render-viewer --ticks 120 --agents 4 --out /tmp/freerunescape-viewer/index.html
./twin/freerunescape-twin render-viewer --sqlite /tmp/f2p_collision_cache.sqlite --region 50_50 --out /tmp/freerunescape-viewer/lumbridge.html --json

# 8. Validate any emitted verdict JSON/JSONL against REWARD-SCHEMA.json
./twin/freerunescape-twin self-test --json | ./twin/freerunescape-twin validate-verdict -
./twin/freerunescape-twin eval-rl --json | ./twin/freerunescape-twin validate-verdict -
```

## 7-Pillar `self-test` Coverage

| # | Pillar | What Is Verified |
| --- | --- | --- |
| 1 | `c11_cxx17_abi` | `build/test_c11_abi`, `build/test_cxx17_abi`, `build/libfreerunescape.frslib` `ctypes` ABI, header checks |
| 2 | `collision_bfs_dda` | 32-bit flags, player vs NPC `WR_GRND` (bit 21), bit 19 LoS asymmetry, target inclusivity, `lineOfWalk`, BFS no-corner-clip |
| 3 | `tick_combat_varstore` | Deterministic 600 ms ticks, XP-before-hitsplat ordering (`T` -> `T+1`), Varp & Varbit bit-slice roundtrip |
| 4 | `ge_tax` | Grand Exchange 2% tax floor, `< 50 gp` exemption, `5,000,000 gp` cap |
| 5 | `js5_cs2_decoders` | Clean-room JS5 container / SQLCache / Archive 2,3,5,7 / Archive 12 CS2 decode & symbolic decompile |
| 6 | `lua_sdk_watchdog` | 65 Lua events, 39 triggers, `Persistence.db` in-memory mock, `1000 ms` execution watchdog |
| 7 | `trace_emitter_parity` | Dink JSONL, WikiSync JSON, and `freerunescape.observer.v1` JSONL generation + schema & combat XP parity |

## v0.2 Additions

- **`eval-rl` (`sim/rl_eval.py`):** Evaluates `random`, `nearest_greedy`, `los_kiter`, and `scripted_optimal` policies on either the synthetic Lumbridge Chicken Pen or a loaded OpenRS2 64x64 `RegionData` map, checks policy ordering invariants, and validates `tools.osrs_copilot` GE 2% tax and 2,000-swing DPS Monte Carlo parity within 3-sigma.
- **`parity-live` (`tools/twin_parity_bridge.py`):** Runs 6 parity checks across Dink JSONL (wrapped or flat), WikiSync JSON snapshots, OpenRS2 region ID decoding (`region_id -> rx_rz`), GE 2% tax, and observer trace invariants.
- **`render-viewer` (`twin/viewer.py`):** Emits an offline single-file HTML5 Canvas interactive 2D replay bundle (`file://` compatible, zero CDN/external URLs) displaying 32-bit tile flags (`WR_GRND`, NPC-only shallows, `LOC`/`VIS_LOC`, `ROOF`, cardinal/diagonal walls), BFS paths, LoS rays, tick-`T` XP drops vs tick-`T+1` hitsplats, playback speed/scrubber controls, layer toggles, live event feed, and hover tile flag inspector.
