"""Clean-room dual-backend playable Terminal / RPC / MCP Client for FreeRuneScape.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Strictly for local/offline `freerunescape` C11 worlds and self-hosted open-source
MIT LostCityRS servers — zero live Jagex server connections.
"""

from __future__ import annotations

from .backend_base import ActionResult, WorldBackend
from .backend_local import LocalC11Backend
from .backend_lostcity import Isaac32, LostCityBackend, MockLostCityServer
from .session import PlaySession

__all__ = [
    "ActionResult",
    "Isaac32",
    "LocalC11Backend",
    "LostCityBackend",
    "MockLostCityServer",
    "PlaySession",
    "WorldBackend",
]
