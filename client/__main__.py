"""CLI Entry Point for FreeRuneScape Dual-Backend Playable Client (`python3 -m client`).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from atlas.builder import build_mock_atlas
from atlas.query import AtlasDB
from atlas.server import create_atlas_server

from .backend_local import LANDMARKS, LocalC11Backend
from .backend_lostcity import LostCityBackend
from .mcp import run_play_mcp_stdio
from .session import PlaySession, parse_rsa_public_pem
from .tui import render_terminal_frame, run_interactive_tui

DEFAULT_ATLAS_DB = Path("/tmp/freerunescape-atlas/atlas.sqlite")


def _open_atlas(db_path: Optional[Path], use_mock: bool) -> tuple[AtlasDB, Optional[tempfile.TemporaryDirectory[str]]]:
    if not use_mock and db_path is not None and db_path.is_file():
        return AtlasDB(db_path), None
    if not use_mock and db_path is None and DEFAULT_ATLAS_DB.is_file():
        return AtlasDB(DEFAULT_ATLAS_DB), None
    tmp = tempfile.TemporaryDirectory()
    mock_db = Path(tmp.name) / "mock_atlas.sqlite"
    build_mock_atlas(mock_db)
    return AtlasDB(mock_db), tmp


def build_session_from_args(ns: argparse.Namespace) -> tuple[PlaySession, Optional[tempfile.TemporaryDirectory[str]]]:
    atlas, tmp = _open_atlas(ns.db, ns.mock)
    if ns.backend == "lostcity":
        rsa_mod = None
        rsa_exp = None
        if ns.lostcity_pubkey and Path(ns.lostcity_pubkey).is_file():
            rsa_mod, rsa_exp = parse_rsa_public_pem(Path(ns.lostcity_pubkey))
        backend = LostCityBackend(
            host=ns.lostcity_host,
            port=ns.lostcity_port,
            web_port=ns.lostcity_web_port,
            username=ns.username,
            password=ns.password,
            revision=ns.lostcity_rev,
            rsa_exp=rsa_exp,
            rsa_mod=rsa_mod,
            atlas=atlas,
        )
        conn_res = backend.connect()
        if not conn_res.ok and not ns.allow_disconnected:
            print(f"[warn] {conn_res.message}", file=sys.stderr)
    else:
        sx, sy, sp = LANDMARKS.get(ns.landmark.lower(), (3222, 3218, 0))
        backend = LocalC11Backend(atlas, start_x=sx, start_y=sy, plane=sp, player_name=ns.username)
    session = PlaySession(
        atlas=atlas,
        backend=backend,
        plugins_dir=ns.plugins_dir,
        enable_lua=not ns.no_lua,
    )
    return session, tmp


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m client",
        description="FreeRuneScape Terminal + RPC + MCP Playable Client & Live Lua 5.1 Plugin Sandbox",
    )
    parser.add_argument("--backend", choices=["local-c11", "lostcity"], default="local-c11")
    parser.add_argument("--db", type=Path, default=None, help="Path to Atlas SQLite (defaults to /tmp/freerunescape-atlas/atlas.sqlite or mock)")
    parser.add_argument("--mock", action="store_true", help="Force built-in offline mock Atlas")
    parser.add_argument("--landmark", default="lumbridge", help="Spawn landmark for local-c11 (lumbridge, varrock, grand_exchange, falador...)")
    parser.add_argument("--plugins-dir", type=Path, default=None, help="Directory of Lua 5.1 plugins (hot-reloaded on save)")
    parser.add_argument("--no-lua", action="store_true", help="Disable Lua 5.1 plugin host")
    parser.add_argument("--username", default="poc")
    parser.add_argument("--password", default="1")
    parser.add_argument("--lostcity-host", default="127.0.0.1")
    parser.add_argument("--lostcity-port", type=int, default=43594)
    parser.add_argument("--lostcity-web-port", type=int, default=8888)
    parser.add_argument("--lostcity-rev", type=int, default=274)
    parser.add_argument("--lostcity-pubkey", type=Path, default=Path("/tmp/lostcity/engine/data/config/public.pem"))
    parser.add_argument("--allow-disconnected", action="store_true")

    sub = parser.add_subparsers(dest="mode", required=True)

    p_tui = sub.add_parser("tui", help="Launch interactive Terminal client (with optional live Web HUD)")
    p_tui.add_argument("--hud-port", type=int, default=0, help="If >0, also serve live Atlas + Lua HUD on 127.0.0.1:<port>")
    p_tui.add_argument("--no-color", action="store_true")

    p_cmd = sub.add_parser("cmd", help="Run semicolon-separated commands non-interactively and print frame/JSON")
    p_cmd.add_argument("commands", help="Commands to execute, e.g. 'look; go bank; tick 4; lua list'")
    p_cmd.add_argument("--json", action="store_true")
    p_cmd.add_argument("--no-color", action="store_true")

    p_srv = sub.add_parser("serve", help="Run live loopback Atlas Web HUD + Play RPC + Lua 5.1 Plugin Sandbox")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--tick-ms", type=int, default=600, help="Auto-tick interval in ms (0 disables auto-ticker)")

    sub.add_parser("mcp", help="Run unified Play + Atlas + Lua 5.1 MCP JSON-RPC 2.0 stdio server")

    ns = parser.parse_args(argv)
    session, tmp = build_session_from_args(ns)
    try:
        if ns.mode == "cmd":
            results = []
            for part in [s.strip() for s in ns.commands.split(";") if s.strip()]:
                results.append(session.execute_command(part))
            if ns.json:
                print(json.dumps({"results": results, "state": session.get_full_state()}, indent=2))
            else:
                for r in results:
                    print(f"[{'OK' if r['ok'] else 'ERR'}] {r['message']}")
                print(render_terminal_frame(session, color=not ns.no_color))
            return 0 if all(r.get("ok") for r in results) else 1

        if ns.mode == "mcp":
            return run_play_mcp_stdio(session)

        if ns.mode == "serve":
            if ns.tick_ms > 0:
                session.start_background_ticker(ns.tick_ms)
            srv, _ = create_atlas_server(
                session.atlas.db_path,
                host=ns.host,
                port=ns.port,
                play_session=session,
                mock_mode=ns.mock,
            )
            print(f"FreeRuneScape Live Play + Lua 5.1 HUD serving at http://{ns.host}:{ns.port}/ (backend={session.backend.backend_name})")
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                return 0
            finally:
                srv.server_close()
            return 0

        if ns.mode == "tui":
            srv = None
            if ns.hud_port > 0:
                import threading

                srv, _ = create_atlas_server(
                    session.atlas.db_path,
                    host="127.0.0.1",
                    port=ns.hud_port,
                    play_session=session,
                    mock_mode=ns.mock,
                )
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                print(f"Live Web HUD + Lua Overlays: http://127.0.0.1:{ns.hud_port}/")
            try:
                return run_interactive_tui(session, color=not ns.no_color)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
        return 2
    finally:
        session.close()
        if tmp is not None:
            tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
