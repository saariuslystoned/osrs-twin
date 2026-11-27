"""CLI & MCP JSON-RPC 2.0 Server for the FreeRuneScape Complete World Atlas.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from tools import osrs_copilot

from .builder import build_atlas_from_disk_store, build_mock_atlas
from .query import AtlasDB
from .server import create_atlas_server

DEFAULT_ATLAS_DB = Path("/tmp/freerunescape-atlas/atlas.sqlite")
DEFAULT_RUNS_DIR = Path("/tmp/freerunescape-runs")

# =============================================================================
# MCP JSON-RPC 2.0 Tools (Atlas + Live Companion + Copilot)
# =============================================================================

ATLAS_MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "atlas_search",
        "description": "Instant FTS5 search across every OSRS Item, NPC, Object/Loc, Quest, Varbit, Enum, Map Area, Region, Clue/Boss/Music DBRow, and CS2 script in the local Atlas.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "minLength": 1},
                "kind": {
                    "type": "string",
                    "enum": ["item", "npc", "loc", "quest", "varbit", "varp", "enum", "area", "region", "dbrow", "cs2"],
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
        },
    },
    {
        "name": "atlas_entity",
        "description": "Inspect full decoded cache fields and cross-references (world placements, CS2 varbit callers, quest prereqs, optional live GE price) for an entity by kind and ID.",
        "inputSchema": {
            "type": "object",
            "required": ["kind", "id"],
            "properties": {
                "kind": {"type": "string"},
                "id": {"type": "integer"},
                "include_live_price": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "atlas_tile",
        "description": "Inspect exact 32-bit OSRS tile collision flags, C11 1x1 & 2x2 safespot verdict, nearby placed objects, and nearest bank/altar for any world (x, y, plane).",
        "inputSchema": {
            "type": "object",
            "required": ["x", "y"],
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "plane": {"type": "integer", "minimum": 0, "maximum": 3, "default": 0},
            },
        },
    },
    {
        "name": "atlas_nearest_poi",
        "description": "Find the nearest Bank, Altar, Anvil, Furnace, Range, Fairy Ring, Spirit Tree, Teleport, Shortcut, Dungeon, Tree, or Mining Rock across the entire OSRS world.",
        "inputSchema": {
            "type": "object",
            "required": ["x", "y"],
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "plane": {"type": "integer", "minimum": 0, "maximum": 3, "default": 0},
                "category": {"type": "string"},
                "name_query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
        },
    },
    {
        "name": "atlas_world_route",
        "description": "Compute fastest tick-accurate multi-region OSRS route using C11 WorldGraph (Magic teleports, Agility shortcuts, Fairy Rings, Spirit Trees).",
        "inputSchema": {
            "type": "object",
            "required": ["start", "goal"],
            "properties": {
                "start": {"type": "string"},
                "goal": {"type": "string"},
                "magic_lvl": {"type": "integer", "minimum": 1, "maximum": 99, "default": 1},
                "agility_lvl": {"type": "integer", "minimum": 1, "maximum": 99, "default": 1},
                "running": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "atlas_live_state",
        "description": "Read sanitized live RuneLite telemetry (Dink + WikiSync) merged with all Atlas Quests to show current region, skills, combat level, ready quests, and recent drops.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    *osrs_copilot.MCP_TOOLS,
]


def handle_atlas_mcp_request(
    msg: Dict[str, Any],
    atlas: AtlasDB,
    *,
    runs_dir: Optional[Path] = None,
    default_mock_mode: bool = False,
) -> Optional[Dict[str, Any]]:
    """Process one JSON-RPC 2.0 MCP message against `atlas` + `osrs_copilot`."""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or (req_id is None and str(method).startswith("notifications/")):
        return None

    def ok(result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok(
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "freerunescape-atlas-mcp", "version": "0.5.0"},
            }
        )
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": ATLAS_MCP_TOOLS})
    if method == "tools/call":
        tname = params.get("name")
        args = params.get("arguments") or {}
        if tname in ("best_flips", "sim_dps", "player_hiscores"):
            return osrs_copilot.handle_mcp_request(msg, default_mock_mode=default_mock_mode)
        try:
            if tname == "atlas_search":
                res: Any = atlas.search(
                    str(args["query"]),
                    kind=args.get("kind"),
                    limit=int(args.get("limit", 20)),
                )
            elif tname == "atlas_entity":
                res = atlas.get_entity(
                    str(args["kind"]),
                    int(args["id"]),
                    include_live_price=bool(args.get("include_live_price", False)),
                    mock_mode=default_mock_mode,
                )
                if res is None:
                    res = {"found": False}
            elif tname == "atlas_tile":
                res = atlas.inspect_tile(
                    int(args["x"]), int(args["y"]), plane=int(args.get("plane", 0))
                )
            elif tname == "atlas_nearest_poi":
                res = atlas.nearest_pois(
                    int(args["x"]),
                    int(args["y"]),
                    plane=int(args.get("plane", 0)),
                    category=args.get("category"),
                    name_query=args.get("name_query"),
                    limit=int(args.get("limit", 10)),
                )
            elif tname == "atlas_world_route":
                res = atlas.route(
                    str(args["start"]),
                    str(args["goal"]),
                    magic_lvl=int(args.get("magic_lvl", 1)),
                    agility_lvl=int(args.get("agility_lvl", 1)),
                    running=bool(args.get("running", True)),
                )
            elif tname == "atlas_live_state":
                res = atlas.get_live_companion_state(runs_dir=runs_dir, mock_mode=default_mock_mode)
            else:
                return err(-32601, f"Unknown tool: {tname}")
            return ok(
                {
                    "content": [{"type": "text", "text": json.dumps(res, indent=2)}],
                    "structuredContent": res,
                    "isError": False,
                }
            )
        except Exception as exc:
            return ok({"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True})

    return err(-32601, f"Method not found: {method}")


def run_atlas_mcp_stdio(
    atlas: AtlasDB,
    *,
    runs_dir: Optional[Path] = None,
    default_mock_mode: bool = False,
) -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        line = stdin.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue
        use_cl = False
        if stripped.lower().startswith(b"content-length:"):
            use_cl = True
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin.read(length)
        else:
            body = stripped
        try:
            msg = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            resp: Optional[Dict[str, Any]] = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        else:
            resp = handle_atlas_mcp_request(
                msg, atlas, runs_dir=runs_dir, default_mock_mode=default_mock_mode
            )
        if resp is None:
            continue
        encoded = json.dumps(resp).encode("utf-8")
        if use_cl:
            stdout.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
        else:
            stdout.write(encoded + b"\n")
        stdout.flush()
    return 0


def _parse_region_filter(raw: Optional[str]) -> Optional[Set[Tuple[int, int]]]:
    if not raw:
        return None
    out: Set[Tuple[int, int]] = set()
    for part in raw.split(","):
        p = part.strip()
        if not p:
            continue
        rx_s, rz_s = p.split("_", 1)
        out.add((int(rx_s), int(rz_s)))
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="freerunescape-atlas",
        description="Clean-room Complete OSRS World & Cache Atlas (Builder, Local Web HUD, CLI, MCP)",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_build = sub.add_parser("build", help="Index an OpenRS2 disk store (or --mock) into atlas.sqlite")
    p_build.add_argument("--disk-dir", type=Path, default=None, help="Path to OpenRS2 disk/ store containing main_file_cache.dat2")
    p_build.add_argument("--output", type=Path, default=DEFAULT_ATLAS_DB)
    p_build.add_argument("--cs2-index", type=Path, default=None, help="Optional cs2_index.sqlite for CS2 cross-references")
    p_build.add_argument("--planes", default="0,1,2,3", help="Comma-separated planes to index (default: 0,1,2,3)")
    p_build.add_argument("--regions", default=None, help="Optional comma-separated rx_rz filter (e.g. 50_50,50_51)")
    p_build.add_argument("--max-regions", type=int, default=None)
    p_build.add_argument("--safespot-range", type=int, default=7)
    p_build.add_argument("--mock", action="store_true", help="Build offline deterministic synthetic Atlas")
    p_build.add_argument("--quiet", action="store_true")

    p_serve = sub.add_parser("serve", help="Start the local 127.0.0.1 Interactive Web Atlas HUD")
    p_serve.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    p_serve.add_argument("--mock", action="store_true")

    p_search = sub.add_parser("search", help="Instant FTS5 search across all indexed OSRS entities")
    p_search.add_argument("query")
    p_search.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)
    p_search.add_argument("--kind", default=None)
    p_search.add_argument("--limit", type=int, default=20)

    p_ent = sub.add_parser("entity", help="Deep inspect any entity (item/npc/loc/quest/varbit/varp/enum/area/region/dbrow/cs2)")
    p_ent.add_argument("kind")
    p_ent.add_argument("id", type=int)
    p_ent.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)
    p_ent.add_argument("--price", action="store_true")
    p_ent.add_argument("--mock", action="store_true")

    p_tile = sub.add_parser("tile", help="Inspect exact tile collision flags, safespot status & nearby POIs")
    p_tile.add_argument("x", type=int)
    p_tile.add_argument("y", type=int)
    p_tile.add_argument("--plane", type=int, default=0)
    p_tile.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)

    p_near = sub.add_parser("nearest", help="Find nearest functional POIs (bank, altar, anvil, fairy_ring, etc.)")
    p_near.add_argument("--x", type=int, required=True)
    p_near.add_argument("--y", type=int, required=True)
    p_near.add_argument("--plane", type=int, default=0)
    p_near.add_argument("--category", default=None)
    p_near.add_argument("--name", default=None)
    p_near.add_argument("--limit", type=int, default=10)
    p_near.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)

    p_route = sub.add_parser("route", help="Compute fastest multi-region route via C11 WorldGraph")
    p_route.add_argument("start")
    p_route.add_argument("goal")
    p_route.add_argument("--magic", type=int, default=1)
    p_route.add_argument("--agility", type=int, default=1)
    p_route.add_argument("--walk", action="store_true")
    p_route.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)

    p_now = sub.add_parser("now", help="Show live read-only RuneLite companion status & ready quests")
    p_now.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)
    p_now.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    p_now.add_argument("--mock", action="store_true")

    p_stats = sub.add_parser("stats", help="Show Atlas database counts and metadata")
    p_stats.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)

    p_mcp = sub.add_parser("mcp", help="Run Atlas + Copilot MCP JSON-RPC 2.0 server over stdio")
    p_mcp.add_argument("--db", type=Path, default=DEFAULT_ATLAS_DB)
    p_mcp.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    p_mcp.add_argument("--mock", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "build":
        if args.mock or args.disk_dir is None:
            summary = build_mock_atlas(args.output, safespot_range=args.safespot_range)
        else:
            planes = [int(p.strip()) for p in str(args.planes).split(",") if p.strip()]
            summary = build_atlas_from_disk_store(
                args.disk_dir,
                args.output,
                planes=planes,
                region_filter=_parse_region_filter(args.regions),
                max_regions=args.max_regions,
                cs2_index_path=args.cs2_index,
                safespot_range=args.safespot_range,
                verbose=not args.quiet,
            )
        print(json.dumps(summary, indent=2))
        return 0

    if args.cmd == "serve":
        srv, _ = create_atlas_server(
            args.db,
            host=args.host,
            port=args.port,
            runs_dir=args.runs_dir,
            mock_mode=args.mock,
        )
        print(f"FreeRuneScape Atlas live at http://{args.host}:{args.port}/ (Ctrl-C to stop)", flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
        return 0

    if args.cmd == "search":
        atlas = AtlasDB(args.db)
        print(json.dumps(atlas.search(args.query, kind=args.kind, limit=args.limit), indent=2))
        return 0

    if args.cmd == "entity":
        atlas = AtlasDB(args.db)
        ent = atlas.get_entity(args.kind, args.id, include_live_price=args.price, mock_mode=args.mock)
        print(json.dumps(ent or {"found": False}, indent=2))
        return 0 if ent is not None else 1

    if args.cmd == "tile":
        atlas = AtlasDB(args.db)
        print(json.dumps(atlas.inspect_tile(args.x, args.y, plane=args.plane), indent=2))
        return 0

    if args.cmd == "nearest":
        atlas = AtlasDB(args.db)
        print(
            json.dumps(
                atlas.nearest_pois(
                    args.x,
                    args.y,
                    plane=args.plane,
                    category=args.category,
                    name_query=args.name,
                    limit=args.limit,
                ),
                indent=2,
            )
        )
        return 0

    if args.cmd == "route":
        atlas = AtlasDB(args.db)
        print(
            json.dumps(
                atlas.route(
                    args.start,
                    args.goal,
                    magic_lvl=args.magic,
                    agility_lvl=args.agility,
                    running=not args.walk,
                ),
                indent=2,
            )
        )
        return 0

    if args.cmd == "now":
        atlas = AtlasDB(args.db)
        print(
            json.dumps(
                atlas.get_live_companion_state(runs_dir=args.runs_dir, mock_mode=args.mock),
                indent=2,
            )
        )
        return 0

    if args.cmd == "stats":
        atlas = AtlasDB(args.db)
        print(json.dumps(atlas.get_stats(), indent=2))
        return 0

    if args.cmd == "mcp":
        atlas = AtlasDB(args.db)
        return run_atlas_mcp_stdio(atlas, runs_dir=args.runs_dir, default_mock_mode=args.mock)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
