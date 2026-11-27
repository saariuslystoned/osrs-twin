"""v0.5 Clean-room OSRS Complete World & Cache Atlas Test Suite.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atlas.builder import build_mock_atlas
from atlas.cli import handle_atlas_mcp_request
from atlas.query import AtlasDB
from atlas.server import create_atlas_server
from decoders import config_decoder


class TestV05Atlas(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls._tmpdir.name) / "mock_atlas.sqlite"
        cls.build_summary = build_mock_atlas(cls.db_path)
        cls.atlas = AtlasDB(cls.db_path)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def test_archive2_extended_underlay_overlay_area_roundtrip(self) -> None:
        out = config_decoder.run_mock()
        self.assertTrue(out["all_roundtrips_ok"])
        self.assertGreaterEqual(out["registry_decoder_supported"], 13)
        for key in ("underlay", "overlay", "area", "item", "npc", "loc", "varbit", "quest_projection"):
            if key == "quest_projection":
                self.assertTrue(out[key]["ok"])
            else:
                self.assertTrue(out["types"][key]["roundtrip_ok"], f"roundtrip failed for {key}")

    def test_mock_atlas_build_and_stats(self) -> None:
        self.assertEqual(self.build_summary["mode"], "mock")
        self.assertEqual(self.build_summary["regions_decoded"], 1)
        self.assertGreaterEqual(self.build_summary["world_pois_stored"], 4)
        stats = self.atlas.get_stats()
        self.assertEqual(stats["schema_version"], "freerunescape.atlas.v1")
        self.assertGreater(stats["db_size_bytes"], 0)
        self.assertIn("bank", stats["poi_counts_by_category"])

    def test_fts_search_and_entity_cross_refs(self) -> None:
        hits = self.atlas.search("Abyssal")
        self.assertTrue(any(h["kind"] == "item" and h["id"] == 4151 for h in hits))

        q_hits = self.atlas.search("Cook's Assistant", kind="quest")
        self.assertTrue(any(h["kind"] == "quest" for h in q_hits))

        # Exact ID lookup
        id_hits = self.atlas.search("4151", kind="item")
        self.assertEqual(id_hits[0]["id"], 4151)

        item = self.atlas.get_entity("item", 4151, include_live_price=True, mock_mode=True)
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(item["name"], "Abyssal whip")
        self.assertIn("live_price", item)
        self.assertEqual(item["live_price"]["high"], 1_650_000)

        quest = self.atlas.get_entity("quest", 17)
        self.assertIsNotNone(quest)
        assert quest is not None
        self.assertEqual(quest["name"], "Cook's Assistant")
        self.assertEqual(quest["start_coord"], {"plane": 0, "x": 3207, "y": 3214})

        vb = self.atlas.get_entity("varbit", 502)
        self.assertIsNotNone(vb)
        assert vb is not None
        self.assertEqual(vb["varp_id"], 101)
        self.assertEqual(vb["bit_width"], 4)

        loc = self.atlas.get_entity("loc", 600)
        self.assertIsNotNone(loc)
        assert loc is not None
        self.assertGreaterEqual(loc["world_placements_total"], 1)

    def test_tile_inspection_safespots_and_nearest_pois(self) -> None:
        # Cow-pen low fence is at local x=10..18, y=10..16 in region 50_50 (min_x=3200, min_z=3200)
        tile = self.atlas.inspect_tile(3210, 3212, plane=0)
        self.assertTrue(tile["found"])
        self.assertEqual(tile["region_key"], "50_50")
        self.assertTrue(tile["player_walkable"])
        self.assertIn("W_W", tile["collision_flag_names"])
        self.assertTrue(tile["safespot"]["safe_1x1"])
        self.assertIsNotNone(tile["nearest_bank"])
        self.assertEqual(tile["nearest_bank"]["name"], "Bank booth")

        banks = self.atlas.nearest_pois(3220, 3220, plane=0, category="bank", limit=5)
        self.assertEqual(len(banks), 1)
        self.assertEqual(banks[0]["x"], 3222)
        self.assertEqual(banks[0]["y"], 3222)

    def test_routing_dps_flips_and_live_companion(self) -> None:
        rt = self.atlas.route("lumbridge_castle", "varrock_square", magic_lvl=25)
        self.assertTrue(rt["found"])
        self.assertIn("varrock_teleport", rt["portals_used"])
        self.assertEqual(rt["total_ticks"], 5)

        dps_m = self.atlas.calc_dps(style="melee", attack_lvl=70, strength_lvl=70, equip_atk=80, equip_str=82, npc_hp=100)
        dps_r = self.atlas.calc_dps(style="ranged", ranged_lvl=70, equip_atk=80, equip_str=60, npc_hp=100)
        dps_g = self.atlas.calc_dps(style="magic", magic_lvl=75, equip_atk=50, spell_base_max_hit=24, npc_hp=100)
        self.assertGreater(dps_m["dps"], 0)
        self.assertGreater(dps_r["dps"], 0)
        self.assertGreater(dps_g["dps"], 0)

        flips = self.atlas.get_flips(budget_gp=10_000_000, mock_mode=True)
        self.assertGreater(len(flips["flips"]), 0)

        live = self.atlas.get_live_companion_state(mock_mode=True)
        self.assertTrue(live["active"])
        self.assertGreater(live["combat_level"], 3)
        self.assertGreaterEqual(live["quests_summary"]["completed"], 1)

    def test_localhost_http_server_and_non_loopback_guard(self) -> None:
        with self.assertRaises(ValueError):
            create_atlas_server(self.db_path, host="0.0.0.0", port=0)

        srv, _ = create_atlas_server(self.db_path, host="127.0.0.1", port=0, mock_mode=True)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/") as r:
                html = r.read().decode("utf-8")
                self.assertIn("FreeRuneScape Atlas", html)
                self.assertNotIn("https://cdn", html.lower())

            for ep in (
                "/api/stats",
                "/api/overview?plane=0",
                "/api/region?rx=50&rz=50&plane=0",
                "/api/search?q=whip",
                "/api/entity?kind=item&id=4151&price=1",
                "/api/tile?x=3210&y=3212&plane=0",
                "/api/nearest?x=3220&y=3220&category=bank",
                "/api/route?from=lumbridge_castle&to=varrock_square&magic=25",
                "/api/dps?style=melee&atk_lvl=70&str_lvl=70",
                "/api/flips?budget=10000000",
                "/api/live",
            ):
                with urllib.request.urlopen(f"{base}{ep}") as resp:
                    self.assertEqual(resp.status, 200, f"HTTP failed for {ep}")
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertIsNotNone(data)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=3.0)

    def test_mcp_jsonrpc_atlas_tools(self) -> None:
        init_resp = handle_atlas_mcp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            self.atlas,
            default_mock_mode=True,
        )
        assert init_resp is not None
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "freerunescape-atlas-mcp")

        list_resp = handle_atlas_mcp_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            self.atlas,
            default_mock_mode=True,
        )
        assert list_resp is not None
        names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertTrue({"atlas_search", "atlas_entity", "atlas_tile", "atlas_nearest_poi", "atlas_world_route", "atlas_live_state", "best_flips"}.issubset(names))

        call_resp = handle_atlas_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "atlas_nearest_poi", "arguments": {"x": 3220, "y": 3220, "category": "bank"}},
            },
            self.atlas,
            default_mock_mode=True,
        )
        assert call_resp is not None
        self.assertFalse(call_resp["result"]["isError"])
        self.assertEqual(call_resp["result"]["structuredContent"][0]["name"], "Bank booth")

    def test_twin_cli_atlas_subcommand(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "twin" / "freerunescape-twin"), "atlas", "--mock"],
            capture_output=True,
            text=True,
            check=True,
        )
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "atlas")
        self.assertEqual(verdict["target"], "osrs-twin-v05")
        self.assertTrue(verdict["pass"])
        self.assertEqual(verdict["reward"], 1.0)


if __name__ == "__main__":
    unittest.main()
