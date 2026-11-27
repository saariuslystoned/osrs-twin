# FreeRuneScape Digital Twin CLI (`twin/`)

Unified offline verifier, benchmark runner, HAL layout checker, trace emitter, vectorized PPO/GRPO RL trainer, RL/GRPO + Copilot evaluator, live telemetry parity bridge, PvM combat triangle evaluator, multi-core Google Colab sweep runner, and interactive 2D HTML5 Canvas trained-policy replay viewer (`v0.4`, `schema_version: "freerunescape.twin.v1"`).

- **Zero required external dependencies:** Python 3 standard library + `ctypes` C11 shared library (`build/libfreerunescape.frslib`); `train-rl` automatically uses PyTorch or NumPy when installed and falls back cleanly to pure stdlib.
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

# 8. Evaluate v0.3 PvM Combat Triangle (ranged/magic safespots, 1-tick prayer flick, combo-eat)
./twin/freerunescape-twin pvm-eval --seed 42
./twin/freerunescape-twin pvm-eval --seed 42 --json

# 9. Run multi-core Google Colab scenario sweep (+ optional C11 OSRSVecEnv scale burst & .ipynb notebook)
./twin/freerunescape-twin sweep --workers 4 --scenarios 24 --ticks 120 --out-dir /tmp/freerunescape-sweep
./twin/freerunescape-twin sweep --workers 4 --scenarios 64 --vec-envs 512 --emit-notebook /tmp/freerunescape-colab.ipynb --json

# 10. Train a vectorized PPO or GRPO RL policy on C11 OSRSVecEnv & render trained policy replay
./twin/freerunescape-twin train-rl --algo ppo --backend auto --envs 128 --updates 20 --horizon 32 \
  --save-policy /tmp/freerunescape-rl/policy.json --render-replay /tmp/freerunescape-rl/trained_replay.html
./twin/freerunescape-twin train-rl --algo grpo --backend stdlib --envs 32 --updates 15 --horizon 24 --json

# 11. Replay any saved freerunescape.policy.v1 checkpoint in the 2D HTML5 Canvas Policy Telemetry Viewer
./twin/freerunescape-twin replay-policy --policy /tmp/freerunescape-rl/policy.json --ticks 120 \
  --out /tmp/freerunescape-rl/trained_replay.html --json

# 12. Validate any emitted verdict JSON/JSONL against REWARD-SCHEMA.json
./twin/freerunescape-twin self-test --json | ./twin/freerunescape-twin validate-verdict -
./twin/freerunescape-twin pvm-eval --json | ./twin/freerunescape-twin validate-verdict -
./twin/freerunescape-twin sweep --workers 2 --scenarios 12 --vec-envs 64 --json | ./twin/freerunescape-twin validate-verdict -
./twin/freerunescape-twin train-rl --backend stdlib --envs 32 --updates 15 --horizon 24 --json | ./twin/freerunescape-twin validate-verdict -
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

## v0.4 Additions

- **`train-rl` (`sim/rl_train.py`):** Vectorized PPO & GRPO trainer over C11 pthreads `OSRSVecEnv` (`frs_vec_env_t`) with legal action masking (`frs_vec_env_get_action_masks`) and automatic `torch` (MPS/CUDA/CPU) / `numpy` / pure-`stdlib` backend selection. Saves portable `freerunescape.policy.v1` JSON checkpoints and optionally renders a trained-policy 2D HTML5 Canvas replay (`--render-replay`, `domain: "train-rl"`, `target: "osrs-twin-v04"`).
- **`replay-policy` (`twin/viewer.py`):** Runs any `freerunescape.policy.v1` checkpoint deterministically tick-by-tick on `OSRSVecEnv` (default arena, synthetic Lumbridge `--region 50_50`, or OpenRS2 SQLite `--sqlite`), recording `snapshot_world(0)` entities, LoS rays, chosen action names, per-action probabilities, cumulative reward, XP deltas, and kills into a self-contained zero-CDN HTML5 Canvas bundle featuring the **Policy Telemetry Panel** (live action probability bars + SVG RL training reward curve sparkline; `domain: "replay-policy"`, `target: "osrs-twin-v04"`).
- **`sweep --vec-envs N` & Colab RL Cell (`twin/colab_sweep.py`):** Runs a live C11 pthreads `OSRSVecEnv` shared-map scale burst inside `sweep` reporting `vec_env_agent_ticks_per_sec` & `vec_env_realtime_speedup_x`, and adds a dedicated v0.4 Colab Quickstart notebook cell that runs `train-rl --algo ppo --envs 512 --updates 20 --render-replay /tmp/trained_replay.html` and embeds the replay inline via `IPython.display.HTML('<iframe srcdoc=...>')`.

## v0.3 Additions

- **`pvm-eval` (`sim/pvm_scenarios.py`):** Evaluates the full PvM Combat Triangle (ranged & magic max-hit/accuracy/projectile delays, PvM vs PvP protection prayers, OSRS prayer drain resistance & 1-tick prayer flicking, Shark + same-tick Karambwan combo-eating & anglerfish overheal) with C11-vs-Python parity checks (`domain: "pvm-eval"`).
- **`sweep` (`twin/colab_sweep.py`):** Multi-core `ProcessPoolExecutor` scenario sweep runner (with safe sequential fallback) spanning 3 families — PvM Combat Triangle sweeps, systematic 16.16 DDA safespot discovery (`LoS == True`, `LoW == False`, melee chase blocked) & navigation on synthetic or OpenRS2 SQLite regions, and multi-region World-Graph routing across skill/varbit brackets. Writes deterministic `sweep_results.jsonl` + `sweep_summary.csv` and optionally emits a clean nbformat v4 Google Colab Quickstart `.ipynb` notebook (`--emit-notebook`) that builds `libfreerunescape`, runs `self-test`/`bench`/`sweep`, and displays the 2D Canvas viewer inline via `IPython.display.HTML('<iframe srcdoc=...>')`.

## v0.2 Additions

- **`eval-rl` (`sim/rl_eval.py`):** Evaluates `random`, `nearest_greedy`, `los_kiter`, and `scripted_optimal` policies on either the synthetic Lumbridge Chicken Pen or a loaded OpenRS2 64x64 `RegionData` map, checks policy ordering invariants, and validates `tools.osrs_copilot` GE 2% tax and 2,000-swing DPS Monte Carlo parity within 3-sigma.
- **`parity-live` (`tools/twin_parity_bridge.py`):** Runs 6 parity checks across Dink JSONL (wrapped or flat), WikiSync JSON snapshots, OpenRS2 region ID decoding (`region_id -> rx_rz`), GE 2% tax, and observer trace invariants.
- **`render-viewer` (`twin/viewer.py`):** Emits an offline single-file HTML5 Canvas interactive 2D replay bundle (`file://` compatible, zero CDN/external URLs) displaying 32-bit tile flags (`WR_GRND`, NPC-only shallows, `LOC`/`VIS_LOC`, `ROOF`, cardinal/diagonal walls), BFS paths, LoS rays, tick-`T` XP drops vs tick-`T+1` hitsplats, playback speed/scrubber controls, layer toggles, live event feed, and hover tile flag inspector.
