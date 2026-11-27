"""Zero-CDN Localhost Web Atlas HTTP Server (127.0.0.1 only, Python 3 stdlib).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

from .query import AtlasDB
from .ui import ATLAS_HTML


def make_atlas_handler(
    atlas: AtlasDB,
    *,
    runs_dir: Optional[Path] = None,
    mock_mode: bool = False,
    play_session: Optional[Any] = None,
):
    """Build a ThreadingHTTPServer handler class bound to `atlas`."""

    class AtlasRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Keep terminal clean while playing

        def _send_json(self, obj: Any, status: int = 200) -> None:
            payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _send_html(self, html: str, status: int = 200) -> None:
            payload = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            def qstr(k: str, default: str = "") -> str:
                vals = qs.get(k)
                return vals[0] if vals else default

            def qint(k: str, default: int = 0) -> int:
                vals = qs.get(k)
                if not vals or not vals[0]:
                    return default
                return int(vals[0])

            try:
                if path in ("/", "/index.html"):
                    self._send_html(ATLAS_HTML)
                    return

                if path == "/api/stats":
                    self._send_json(atlas.get_stats())
                    return

                if path == "/api/overview":
                    self._send_json(atlas.get_world_overview(plane=qint("plane", 0)))
                    return

                if path == "/api/region":
                    detail = atlas.get_region_detail(
                        rx=qint("rx", 50), rz=qint("rz", 50), plane=qint("plane", 0)
                    )
                    if detail is None:
                        self._send_json({"error": "region_not_found"}, status=404)
                        return
                    self._send_json(detail)
                    return

                if path == "/api/search":
                    q = qstr("q", "")
                    kind = qstr("kind", "") or None
                    limit = qint("limit", 30)
                    self._send_json(atlas.search(q, kind=kind, limit=limit))
                    return

                if path == "/api/entity":
                    kind = qstr("kind", "")
                    eid = qint("id", -1)
                    inc_price = qstr("price", "0") in ("1", "true", "yes")
                    ent = atlas.get_entity(
                        kind, eid, include_live_price=inc_price, mock_mode=mock_mode
                    )
                    if ent is None:
                        self._send_json({"error": "entity_not_found"}, status=404)
                        return
                    self._send_json(ent)
                    return

                if path == "/api/tile":
                    self._send_json(
                        atlas.inspect_tile(
                            world_x=qint("x", 3222),
                            world_y=qint("y", 3218),
                            plane=qint("plane", 0),
                        )
                    )
                    return

                if path == "/api/nearest":
                    cat = qstr("category", "") or None
                    nm = qstr("name", "") or None
                    self._send_json(
                        atlas.nearest_pois(
                            world_x=qint("x", 3222),
                            world_y=qint("y", 3218),
                            plane=qint("plane", 0),
                            category=cat,
                            name_query=nm,
                            limit=qint("limit", 15),
                        )
                    )
                    return

                if path == "/api/route":
                    self._send_json(
                        atlas.route(
                            qstr("from", "lumbridge_castle"),
                            qstr("to", "grand_exchange"),
                            agility_lvl=qint("agility", 1),
                            magic_lvl=qint("magic", 1),
                            running=qstr("running", "1") != "0",
                        )
                    )
                    return

                if path == "/api/dps":
                    style = qstr("style", "melee")
                    atk_lvl = qint("atk_lvl", 40)
                    str_lvl = qint("str_lvl", 40)
                    self._send_json(
                        atlas.calc_dps(
                            style=style,
                            attack_lvl=atk_lvl,
                            strength_lvl=str_lvl,
                            ranged_lvl=atk_lvl,
                            magic_lvl=atk_lvl,
                            equip_atk=qint("eq_atk", 45),
                            equip_str=qint("eq_str", 44),
                            attack_speed_ticks=qint("speed", 4),
                            spell_base_max_hit=str_lvl,
                            npc_def_lvl=qint("npc_def", 20),
                            npc_def_bonus=qint("npc_def_bonus", 0),
                            npc_hp=qint("npc_hp", 35),
                        )
                    )
                    return

                if path == "/api/flips":
                    self._send_json(
                        atlas.get_flips(
                            budget_gp=qint("budget", 1_000_000),
                            min_volume_1h=qint("min_vol", 200),
                            max_results=qint("max", 12),
                            mock_mode=mock_mode,
                        )
                    )
                    return

                if path == "/api/live":
                    self._send_json(
                        atlas.get_live_companion_state(runs_dir=runs_dir, mock_mode=mock_mode)
                    )
                    return

                if path == "/api/play/state":
                    if play_session is None:
                        self._send_json({"active": False})
                    else:
                        snap = play_session.get_full_state()
                        snap["active"] = True
                        self._send_json(snap)
                    return

                self._send_json({"error": "not_found", "path": path}, status=HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if play_session is None:
                    self._send_json({"ok": False, "error": "play_session_inactive"}, status=HTTPStatus.BAD_REQUEST)
                    return
                origin = self.headers.get("Origin")
                if origin:
                    op = urllib.parse.urlparse(origin)
                    if op.hostname not in ("127.0.0.1", "localhost", "::1"):
                        self._send_json({"ok": False, "error": "cross_origin_forbidden"}, status=HTTPStatus.FORBIDDEN)
                        return
                clen = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(min(clen, 65536)) if clen > 0 else b"{}"
                body = json.loads(raw.decode("utf-8")) if raw else {}

                if path == "/api/play/cmd":
                    res = play_session.execute_command(str(body.get("cmd", "")))
                    snap = play_session.get_full_state()
                    snap["active"] = True
                    self._send_json({"result": res, "state": snap})
                    return

                if path == "/api/play/lua/reload":
                    res = play_session.execute_command("lua reload")
                    snap = play_session.get_full_state()
                    snap["active"] = True
                    self._send_json({"result": res, "state": snap})
                    return

                if path == "/api/play/lua/eval":
                    res = play_session.lua.eval_code(str(body.get("code", "")))
                    self._send_json(res)
                    return

                self._send_json({"error": "not_found", "path": path}, status=HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    return AtlasRequestHandler


def create_atlas_server(
    db_path: Union[str, Path],
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    runs_dir: Optional[Union[str, Path]] = None,
    mock_mode: bool = False,
    play_session: Optional[Any] = None,
) -> Tuple[ThreadingHTTPServer, AtlasDB]:
    """Create a localhost-only ThreadingHTTPServer for the interactive Web Atlas."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"Atlas server only binds to localhost loopback, got host={host!r}")
    atlas = AtlasDB(db_path)
    rdir = Path(runs_dir) if runs_dir is not None else None
    handler_cls = make_atlas_handler(atlas, runs_dir=rdir, mock_mode=mock_mode, play_session=play_session)
    server = ThreadingHTTPServer((host, int(port)), handler_cls)
    return server, atlas
