# `tools/` — Clean-Room Telemetry, Copilot, Parity & Lua SDK

Strictly read-only, Python 3 stdlib-only tools for offline simulation, passive local RuneLite observation, parity verification, and Lua 5.1 plugin SDK development.

Every module supports offline deterministic execution (`--mock` / `mock_mode=True`) with zero live network or client dependencies. Runtime output defaults to `/tmp/freerunescape-runs/` (overridable via `FREERUNESCAPE_RUNS_DIR` or CLI flags) so the repository tree stays clean.

## Modules

| Module | Role | Offline Quickstart |
| --- | --- | --- |
| `tools/osrs_copilot.py` | GE flip ranker (exact 2% tax, `<50 gp` & bonds exempt, 5M cap), melee DPS/TTK calculator, public Hiscores parser, and stdio MCP JSON-RPC 2.0 server | `python3 -m tools.osrs_copilot --mock flips` |
| `tools/dink_collector.py` | Loopback-only (`127.0.0.1`) sanitized webhook recorder for RuneLite Dink JSON/multipart POSTs | `python3 -m tools.dink_collector --mock` |
| `tools/wikisync_tap.py` | Loopback-only (`127.0.0.1:37767..37776`) RFC 6455 WebSocket client for RuneLite WikiSync | `python3 -m tools.wikisync_tap --mock` |
| `tools/parity_diff.py` | Verifies observer traces against 4x combat XP, 1.333x HP XP, XP-before-hitsplat ordering, weapon cadence, BFS step legality, and max-hit bounds | `python3 -m tools.parity_diff --mock --json` |
| `tools/track_session.py` | Read-only F2P quest & 5-bucket engine coverage tracker combining WikiSync + Dink traces | `python3 -m tools.track_session --mock --json` |
| `tools/watch_session.py` | Polling session watcher with 5-minute GE prep cache, sanitized `session-deltas.jsonl`, and atomic `COVERAGE.md` refresh | `python3 -m tools.watch_session --mock --once --deltas-jsonl /tmp/freerunescape-runs/deltas.jsonl --coverage-md /tmp/freerunescape-runs/COVERAGE.md` |
| `tools/osrs_lua_sdk/` | Clean-room LuaLS `.lua` type stubs (65 `LuaEventType`, 5 `GameStateTrigger`, 39 `ClientTriggerType`, 32-bit `CollisionFlag`, `Persistence.db`) + Python mock runtime & 1000 ms watchdog | `python3 -c "from tools.osrs_lua_sdk import run_lua_sdk_self_test; print(run_lua_sdk_self_test())"` |

## Testing

```bash
python3 -m unittest discover -s tools/tests -p 'test_*.py' -v
```

## Clean-Room & Safety Boundaries

- **Zero gameplay automation**: no input synthesis, memory injection, or client modification.
- **Zero credentials or cookies**: all live endpoints are loopback-only or cookie-free public APIs.
- **Privacy by default**: player display names are pseudonymized or omitted, and tokens/IPs/webhooks/host paths are scrubbed.
