"""Terminal-Native ANSI Minimap & Interactive REPL Client (`client/tui.py`).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import sys
from typing import Any, Dict, List, Tuple

from sim.pathfinding import SQ_BLOCKED, WALK_BLOCK_FLAGS, CollisionFlag

from .session import PlaySession

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
GOLD = "\033[33m"
CYAN = "\033[36m"
GREEN = "\033[32m"
RED = "\033[31m"
MAGENTA = "\033[35m"
BLUE = "\033[34m"
GRAY = "\033[90m"


def _c(text: str, code: str, *, color: bool) -> str:
    return f"{code}{text}{RESET}" if color else text


def render_terminal_frame(
    session: PlaySession,
    *,
    radius_x: int = 14,
    radius_y: int = 7,
    color: bool = True,
) -> str:
    """Render a compact ANSI minimap + live Lua plugin panels + event feed."""
    full = session.get_full_state()
    w = full["world"]
    p = w["player"]
    px, py, plane = int(p["x"]), int(p["y"]), int(p.get("plane", 0))
    ox, oy, grid = session.backend.get_viewport_grid(radius_x=radius_x, radius_y=radius_y)

    npc_map: Dict[Tuple[int, int], Dict[str, Any]] = {
        (int(n["x"]), int(n["y"])): n for n in w.get("npcs") or [] if n.get("alive", True)
    }
    drop_set = {(int(g["x"]), int(g["y"])) for g in w.get("ground_items") or []}
    path_set = {(int(pt[0]), int(pt[1])) for pt in p.get("path_queue") or []}

    lua_tile_map: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for t in (full["lua"]["overlays"].get("tiles") or []):
        lua_tile_map[(int(t["x"]), int(t["y"]))] = t

    header = (
        f"FreeRuneScape Terminal Client | backend={w['backend']} | tick={w['tick']} | "
        f"pos=({px},{py},P{plane}) [{w['area_label']}] | HP {p['hp']}/{p['max_hp']} | "
        f"Lua={full['lua']['lua_version']} ({len(full['lua']['plugins'])} plugins)"
    )

    map_lines: List[str] = []
    map_lines.append("+" + "-" * (radius_x * 2 + 1) + "+")
    # North is +y (top row)
    for row_idx in range(len(grid) - 1, -1, -1):
        wy = oy + row_idx
        row_chars: List[str] = []
        for col_idx, flag in enumerate(grid[row_idx]):
            wx = ox + col_idx
            coord = (wx, wy)
            if wx == px and wy == py:
                row_chars.append(_c("@", BOLD + GOLD, color=color))
            elif coord in npc_map:
                ch = (npc_map[coord].get("name") or "N")[0].upper()
                row_chars.append(_c(ch, BOLD + RED, color=color))
            elif coord in drop_set:
                row_chars.append(_c("*", BOLD + MAGENTA, color=color))
            elif coord in path_set:
                row_chars.append(_c("o", GOLD, color=color))
            elif coord in lua_tile_map:
                lbl = lua_tile_map[coord].get("label", "")
                if lbl == "Bank":
                    row_chars.append(_c("$", BOLD + GOLD, color=color))
                elif lbl == "Altar":
                    row_chars.append(_c("+", BOLD + MAGENTA, color=color))
                elif lbl == "2x2":
                    row_chars.append(_c(":", CYAN, color=color))
                else:
                    row_chars.append(_c("·", GREEN, color=color))
            elif flag & int(CollisionFlag.BLOCK_ALL):
                row_chars.append(_c("~", BLUE, color=color))
            elif flag & SQ_BLOCKED:
                row_chars.append(_c("#", GRAY, color=color))
            elif flag & WALK_BLOCK_FLAGS:
                row_chars.append(_c("|", DIM, color=color))
            else:
                row_chars.append(_c(".", DIM, color=color))
        map_lines.append("|" + "".join(row_chars) + "|")
    map_lines.append("+" + "-" * (radius_x * 2 + 1) + "+")
    map_lines.append("Legend: @ You  G/C NPC  * Drop  o Path  ·/: Lua Safespot  $/+ POI  # Wall  ~ Water")

    # Side column: Lua plugin panels + nearby NPCs + recent chat
    side_lines: List[str] = []
    for panel in full["lua"]["panels"]:
        side_lines.append(_c(f"[{panel['title']}]", BOLD + CYAN, color=color))
        for ln in panel.get("lines") or []:
            side_lines.append(f"  {ln}")
    if not side_lines:
        side_lines.append(_c("[Lua 5.1 Plugins]", BOLD + CYAN, color=color))
        side_lines.append(f"  {len(full['lua']['plugins'])} loaded (no panels yet)")

    live_npcs = [n for n in (w.get("npcs") or []) if n.get("alive", True)]
    if live_npcs:
        side_lines.append(_c("[Nearby NPCs]", BOLD + RED, color=color))
        for n in live_npcs[:4]:
            dist = max(abs(int(n["x"]) - px), abs(int(n["y"]) - py))
            side_lines.append(f"  {n['name']} ({n['id']}) HP {n['hp']}/{n['max_hp']} @({n['x']},{n['y']}) [{dist}t]")

    out: List[str] = [
        _c("=" * min(110, len(header) + 2), DIM, color=color),
        _c(header, BOLD + GOLD, color=color),
        _c("=" * min(110, len(header) + 2), DIM, color=color),
    ]
    total_rows = max(len(map_lines), len(side_lines))
    for i in range(total_rows):
        left = map_lines[i] if i < len(map_lines) else " " * (radius_x * 2 + 3)
        right = side_lines[i] if i < len(side_lines) else ""
        if i == len(map_lines) - 1:
            out.append(left)
        else:
            out.append(f"{left}  {right}")

    chat = (w.get("chat_log") or [])[-4:]
    if chat:
        out.append(_c("Events:", BOLD, color=color))
        for ln in chat:
            out.append(f"  {ln}")
    return "\n".join(out)


def run_interactive_tui(session: PlaySession, *, color: bool = True) -> int:
    """Run the interactive `frs>` terminal client loop."""
    print(render_terminal_frame(session, color=color))
    print("Type 'help' for commands, 'quit' to exit.")
    while True:
        try:
            line = input("\nfrs> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            session.step_ticks(1)
            print(render_terminal_frame(session, color=color))
            continue
        if line.lower() in ("quit", "exit", "q"):
            return 0
        for sub in [s.strip() for s in line.split(";") if s.strip()]:
            res = session.execute_command(sub)
            tag = _c("OK", GREEN, color=color) if res.get("ok") else _c("ERR", RED, color=color)
            if res.get("message"):
                print(f"[{tag}] {res['message']}")
        print(render_terminal_frame(session, color=color))
