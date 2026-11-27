"""End-to-end tests for v0.6: Real Lua 5.1 Plugin Host, Dual-Backend Client & Live HUD.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from atlas.builder import build_mock_atlas
from atlas.query import AtlasDB
from atlas.server import create_atlas_server
from client.backend_local import LocalC11Backend
from client.backend_lostcity import Isaac32, LostCityBackend, MockLostCityServer
from client.mcp import ALL_PLAY_MCP_TOOLS, dispatch_play_mcp_tool
from client.session import PlaySession
from client.tui import render_terminal_frame
from tools.osrs_lua_sdk.lua_engine import LuaPluginHost, find_lua51_binary


class TestV06ClientAndLua(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "mock_atlas.sqlite"
        build_mock_atlas(self.db_path)
        self.atlas = AtlasDB(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_isaac32_deterministic_parity(self) -> None:
        a = Isaac32([1, 2, 3, 4])
        b = Isaac32([1, 2, 3, 4])
        seq_a = [a.next_int() for _ in range(16)]
        seq_b = [b.next_int() for _ in range(16)]
        self.assertEqual(seq_a, seq_b)
        self.assertEqual(len(set(seq_a)), 16)

    def test_lostcity_refuses_non_loopback(self) -> None:
        with self.assertRaises(ValueError):
            LostCityBackend(host="example.com")

    def test_lostcity_loopback_protocol_roundtrip(self) -> None:
        srv = MockLostCityServer()
        srv.start()
        backend = LostCityBackend(
            host="127.0.0.1",
            port=srv.port,
            crc_bytes=bytes(36),
            atlas=self.atlas,
        )
        try:
            res = backend.connect(timeout_sec=3.0)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(backend.connected)
            self.assertEqual(backend.zone_x, 402)
            self.assertEqual(backend.skills["Attack"], 5)

            wres = backend.walk_to(3225, 3218, run=True)
            self.assertTrue(wres.ok)
            sres = backend.say("::tele lumbridge")
            self.assertTrue(sres.ok)
            events = backend.step_ticks(2)
            self.assertTrue(any(e.get("event") == "ON_GAME_TICK" for e in events))
            self.assertGreaterEqual(backend.packets_rx, 3)
            self.assertGreaterEqual(len(srv.received_packets), 2)
        finally:
            backend.close()
            srv.close()

    def test_local_c11_session_tui_mcp_and_http_hud(self) -> None:
        backend = LocalC11Backend(self.atlas, start_x=3222, start_y=3218, seed=42)
        session = PlaySession(atlas=self.atlas, backend=backend, enable_lua=True)
        try:
            # Terminal commands
            r_look = session.execute_command("look")
            self.assertTrue(r_look["ok"])
            r_walk = session.execute_command("walk 3224 3218")
            self.assertTrue(r_walk["ok"])
            r_go = session.execute_command("go bank")
            self.assertTrue(r_go["ok"], r_go["message"])
            r_atk = session.execute_command("attack goblin")
            self.assertTrue(r_atk["ok"])
            session.step_ticks(10)

            frame = render_terminal_frame(session, color=False)
            self.assertIn("FreeRuneScape Terminal Client", frame)
            self.assertIn("@", frame)

            # MCP dispatch
            tool_names = {t["name"] for t in ALL_PLAY_MCP_TOOLS}
            self.assertIn("play_look", tool_names)
            self.assertIn("play_lua_eval", tool_names)
            self.assertIn("atlas_search", tool_names)
            mcp_state = dispatch_play_mcp_tool(session, "play_look", {})
            self.assertEqual(mcp_state["world"]["backend"], "local-c11")

            # Live Web HUD HTTP + POST /api/play/cmd
            httpd, _ = create_atlas_server(self.db_path, host="127.0.0.1", port=0, play_session=session, mock_mode=True)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/play/state", timeout=3) as resp:
                    ps = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(ps["active"])
                    self.assertEqual(ps["world"]["backend"], "local-c11")

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/play/cmd",
                    data=json.dumps({"cmd": "tick 2"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body["result"]["ok"])
                    # Cross-thread persistence check: xp_loot_tracker must run with zero SQLite thread errors
                    xp_plug = body["state"]["lua"]["plugins"].get("xp_loot_tracker")
                    if xp_plug:
                        self.assertFalse(xp_plug.get("errors"), xp_plug.get("errors"))

                # Cross-origin CSRF guard on POST /api/play/cmd
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/play/cmd",
                    data=json.dumps({"cmd": "tick 1"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=3)
                self.assertEqual(ctx.exception.code, 403)
            finally:
                httpd.shutdown()
                httpd.server_close()
        finally:
            session.close()

    def test_real_lua51_plugins_hot_reload_sandbox_and_watchdog(self) -> None:
        if find_lua51_binary() is None:
            self.skipTest("Lua 5.1 binary not installed in this environment")

        pdir = self.tmp_dir / "lua_plugins"
        pdir.mkdir()
        plug_file = pdir / "demo_hot" / "index.lua"
        plug_file.parent.mkdir()
        plug_file.write_text(
            """
            local E = osrs.Events.LuaEventType
            osrs.Persistence.set("ver", "v1", "account")
            osrs.Events.subscribe(function(ev)
              osrs.Overlay.clear()
              osrs.Overlay.drawTile(3222, 3218, "#34d399", "v1")
              osrs.Overlay.setPanel("Demo", { "version=v1 tick=" .. tostring(ev.tick or 0) })
            end, E.ON_GAME_TICK)
            """,
            encoding="utf-8",
        )

        host = LuaPluginHost(plugins_dir=pdir, watchdog_ms=100)
        try:
            self.assertTrue(host.start())
            loaded = host.discover_and_load_plugins()
            self.assertTrue(loaded["demo_hot"]["ok"])

            ev1 = host.emit("ON_GAME_TICK", {"tick": 1})
            self.assertEqual(ev1["fired"], 1)
            self.assertEqual(ev1["plugins"]["demo_hot"]["panels"]["Demo"], ["version=v1 tick=1"])
            self.assertEqual(host.persistence.get("demo_hot", "ver"), "v1")

            # Hot-reload on file save (bump mtime explicitly)
            plug_file.write_text(
                """
                local E = osrs.Events.LuaEventType
                osrs.Events.subscribe(function(ev)
                  osrs.Overlay.clear()
                  osrs.Overlay.setPanel("Demo", { "version=v2 prev=" .. tostring(osrs.Persistence.get("ver")) })
                end, E.ON_GAME_TICK)
                """,
                encoding="utf-8",
            )
            now = time.time() + 5.0
            os.utime(plug_file, (now, now))
            reloaded = host.check_hot_reload()
            self.assertIn("demo_hot", reloaded)
            ev2 = host.emit("ON_GAME_TICK", {"tick": 2})
            self.assertEqual(ev2["plugins"]["demo_hot"]["panels"]["Demo"], ["version=v2 prev=v1"])

            # Sandbox isolation: os & io must be nil, and ephemeral eval must not pollute plugin registry
            sb = host.eval_code("type(os) .. ':' .. type(io)")
            self.assertTrue(sb["ok"])
            self.assertEqual(sb["result"], "nil:nil")
            self.assertNotIn("__repl__", host.get_snapshot()["plugins"])

            # Real Lua 5.1 debug.sethook watchdog aborts infinite loop cleanly
            wd = host.eval_code("while true do end", timeout_ms=40)
            self.assertFalse(wd["ok"])
            self.assertIn("Max pcall time", str(wd.get("error", "")))
        finally:
            host.close()


if __name__ == "__main__":
    unittest.main()
