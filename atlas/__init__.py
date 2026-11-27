"""Clean-room OSRS Complete World & Cache Atlas library (freerunescape v0.5).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Indexes an entire OpenRS2 game cache (Archive 2 configs, Archive 5 world map
regions, Archive 12 CS2 cross-references) into an FTS5-searchable SQLite Atlas
with C11-verified tile collision, 1x1 & 2x2 safespot maps, world POI spatial
queries, live read-only RuneLite telemetry integration, an interactive zero-CDN
local Web Atlas UI, CLI, and MCP JSON-RPC 2.0 server.
"""

from .schema import ATLAS_SCHEMA_VERSION, init_atlas_db
from .builder import build_atlas_from_disk_store, build_mock_atlas
from .query import AtlasDB

__all__ = [
    "ATLAS_SCHEMA_VERSION",
    "AtlasDB",
    "build_atlas_from_disk_store",
    "build_mock_atlas",
    "init_atlas_db",
]
