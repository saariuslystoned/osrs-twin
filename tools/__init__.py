"""Clean-room OSRS telemetry, market/DPS copilot, parity verifier, and Lua SDK tools.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Strictly read-only passive telemetry & offline simulation tooling:
  - tools.osrs_copilot   : OSRS Wiki GE flip analyzer (2% tax), melee DPS sim, Hiscores parser, MCP server
  - tools.dink_collector : Loopback-only (127.0.0.1) sanitized RuneLite Dink webhook collector
  - tools.wikisync_tap   : Loopback-only (127.0.0.1) read-only WikiSync WebSocket client
  - tools.parity_diff    : Clean-room OSRS trace invariant & XP-before-hitsplat parity verifier
  - tools.track_session  : Read-only F2P quest & 5-bucket engine coverage tracker
  - tools.watch_session  : Read-only live session watcher emitting sanitized deltas & COVERAGE.md
  - tools.osrs_lua_sdk   : LuaLS type stubs, Persistence.db SQLite mock, event bus & 1000 ms watchdog
  - tools.twin_parity_bridge : Live Dink + WikiSync + observer parity bridge emitting freerunescape.twin.v1 verdicts
"""

from __future__ import annotations

__all__ = [
    "dink_collector",
    "osrs_copilot",
    "osrs_lua_sdk",
    "parity_diff",
    "track_session",
    "twin_parity_bridge",
    "watch_session",
    "wikisync_tap",
]
