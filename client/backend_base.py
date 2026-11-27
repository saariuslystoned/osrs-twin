"""Backend-agnostic protocol and snapshot DTOs for FreeRuneScape playable client.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class ActionResult:
    ok: bool
    action: str
    message: str
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "message": self.message,
            "data": self.data,
        }


class WorldBackend(ABC):
    """Abstract playable world backend shared by LocalC11Backend and LostCityBackend."""

    backend_name: str = "unknown"

    @abstractmethod
    def get_state(self) -> Dict[str, Any]:
        """Return canonical JSON-serializable world snapshot."""

    @abstractmethod
    def walk_to(self, x: int, y: int, *, run: bool = True) -> ActionResult:
        """Queue movement toward `(x, y)`."""

    @abstractmethod
    def attack(self, target: str) -> ActionResult:
        """Engage an NPC by ID or substring name."""

    @abstractmethod
    def loot(self) -> ActionResult:
        """Pick up the nearest reachable ground item."""

    @abstractmethod
    def say(self, text: str) -> ActionResult:
        """Send chat or local cheat command."""

    @abstractmethod
    def step_ticks(self, n: int = 1) -> List[Dict[str, Any]]:
        """Advance or poll `n` game ticks, returning emitted event dicts."""

    @abstractmethod
    def get_collision_flag(self, x: int, y: int, plane: int = 0) -> int:
        """Return 32-bit OSRS collision bitmask for `(x, y, plane)`."""

    @abstractmethod
    def line_of_sight(self, x1: int, y1: int, x2: int, y2: int, plane: int = 0) -> bool:
        """Check 16.16 fixed-point DDA line-of-sight."""

    @abstractmethod
    def line_of_walk(self, x1: int, y1: int, x2: int, y2: int, plane: int = 0) -> bool:
        """Check unobstructed projectile/walk ray."""

    @abstractmethod
    def is_safespot(self, x: int, y: int, plane: int = 0) -> Dict[str, Any]:
        """Return `{safe_1x1, safe_2x2, target_score}` for `(x, y, plane)`."""

    def get_viewport_grid(self, radius_x: int = 12, radius_y: int = 7) -> Tuple[int, int, List[List[int]]]:
        """Return `(origin_x, origin_y, rows_y_by_x)` of 32-bit collision flags around player."""
        st = self.get_state()
        p = st["player"]
        px, py, plane = int(p["x"]), int(p["y"]), int(p.get("plane", 0))
        ox = px - radius_x
        oy = py - radius_y
        grid: List[List[int]] = []
        for dy in range(radius_y * 2 + 1):
            row: List[int] = []
            wy = oy + dy
            for dx in range(radius_x * 2 + 1):
                row.append(self.get_collision_flag(ox + dx, wy, plane))
            grid.append(row)
        return ox, oy, grid

    def close(self) -> None:
        return None
