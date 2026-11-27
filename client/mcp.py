"""Unified Play + Atlas + Lua 5.1 MCP JSON-RPC 2.0 Server (stdio).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Allows any MCP-capable LLM agent (Claude, Gemini, Codex) to observe and play the
EXACT same local-c11 or self-hosted LostCityRS session alongside the human TUI/HUD.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List

from atlas.cli import ATLAS_MCP_TOOLS, handle_atlas_mcp_request

from .session import PlaySession

PLAY_MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "play_look",
        "description": "Observe the live player state, nearby NPCs, ground items, active Lua 5.1 plugin panels/overlays, and recent events.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "play_walk",
        "description": "Walk/run to world tile `(x, y)` using bit-exact OSRS BFS (local-c11) or `MOVE_GAMECLICK` (LostCityRS).",
        "inputSchema": {
            "type": "object",
            "required": ["x", "y"],
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "run": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "play_go_poi",
        "description": "Find the nearest Atlas POI (e.g. bank, altar, anvil, furnace, tree) and queue walking straight to it.",
        "inputSchema": {
            "type": "object",
            "required": ["target"],
            "properties": {"target": {"type": "string", "minLength": 1}},
        },
    },
    {
        "name": "play_attack",
        "description": "Engage a nearby NPC by ID or name substring (local-c11) or numeric nid (LostCityRS).",
        "inputSchema": {
            "type": "object",
            "required": ["target"],
            "properties": {"target": {"type": "string", "minLength": 1}},
        },
    },
    {
        "name": "play_loot",
        "description": "Pick up the nearest ground item drop into inventory.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "play_tick",
        "description": "Advance (local-c11) or poll (LostCityRS) `n` 600ms game ticks and dispatch `ON_GAME_TICK` to all Lua 5.1 plugins.",
        "inputSchema": {
            "type": "object",
            "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 200, "default": 1}},
        },
    },
    {
        "name": "play_command",
        "description": "Execute any terminal client command (e.g. 'tp varrock', 'route grand_exchange', 'lua reload', 'say ::tele ...').",
        "inputSchema": {
            "type": "object",
            "required": ["command"],
            "properties": {"command": {"type": "string", "minLength": 1}},
        },
    },
    {
        "name": "play_lua_list",
        "description": "List loaded Lua 5.1 plugins, subscriptions, live panels, logs, and errors.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "play_lua_reload",
        "description": "Reload all Lua 5.1 plugins from the plugins directory and re-run `ON_GAME_TICK`.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "play_lua_eval",
        "description": "Evaluate a sandboxed Lua 5.1 snippet inside the live plugin runtime with the `osrs.*` API.",
        "inputSchema": {
            "type": "object",
            "required": ["code"],
            "properties": {"code": {"type": "string", "minLength": 1}},
        },
    },
]

ALL_PLAY_MCP_TOOLS: List[Dict[str, Any]] = PLAY_MCP_TOOLS + ATLAS_MCP_TOOLS


def dispatch_play_mcp_tool(session: PlaySession, name: str, args: Dict[str, Any]) -> Any:
    if name == "play_look":
        return session.get_full_state()
    if name == "play_walk":
        res = session.backend.walk_to(int(args["x"]), int(args["y"]), run=bool(args.get("run", True)))
        session.step_ticks(1)
        return res.to_dict()
    if name == "play_go_poi":
        res = session.go_nearest_poi(str(args["target"]))
        if res.ok:
            session.step_ticks(1)
        return res.to_dict()
    if name == "play_attack":
        res = session.backend.attack(str(args["target"]))
        if res.ok:
            session.step_ticks(1)
        return res.to_dict()
    if name == "play_loot":
        res = session.backend.loot()
        if res.ok:
            session.step_ticks(1)
        return res.to_dict()
    if name == "play_tick":
        return session.step_ticks(int(args.get("n", 1)))
    if name == "play_command":
        return session.execute_command(str(args["command"]))
    if name == "play_lua_list":
        return session.lua.get_snapshot()
    if name == "play_lua_reload":
        loaded = session.lua.discover_and_load_plugins()
        st = session.backend.get_state()
        session._emit_lua_tick(int(st.get("tick", 0)))
        return {"reloaded": sorted(loaded.keys()), "lua": session.lua.get_snapshot()}
    if name == "play_lua_eval":
        return session.lua.eval_code(str(args["code"]))
    resp = handle_atlas_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
        session.atlas,
        default_mock_mode=True,
    )
    if resp and "result" in resp:
        content = resp["result"].get("content") or []
        if content and isinstance(content[0], dict) and "text" in content[0]:
            try:
                return json.loads(content[0]["text"])
            except Exception:
                return content[0]["text"]
        return resp["result"]
    raise ValueError(f"Unknown MCP tool: {name}")


def run_play_mcp_stdio(session: PlaySession) -> int:
    """Serve JSON-RPC 2.0 MCP stdio loop for `PlaySession` + `AtlasDB`."""
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "initialize":
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "freerunescape-play-mcp", "version": "0.6.0"},
                    "capabilities": {"tools": {}},
                },
            }
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": ALL_PLAY_MCP_TOOLS}}
        elif method == "tools/call":
            tname = str(params.get("name", ""))
            targs = params.get("arguments") or {}
            try:
                out = dispatch_play_mcp_tool(session, tname, targs)
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(out, separators=(",", ":"))}]},
                }
            except Exception as exc:
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"isError": True, "content": [{"type": "text", "text": str(exc)}]},
                }
        else:
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        sys.stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    return 0
