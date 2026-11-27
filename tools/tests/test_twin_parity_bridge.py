"""Offline unit tests for tools.twin_parity_bridge (v0.2 live telemetry parity bridge).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Strictly offline (zero network I/O, zero live RuneLite access, zero repo-tree writes).
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tools import twin_parity_bridge


def _create_mock_collision_sqlite(db_path: Path) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.execute(
            """
            CREATE TABLE regions (
                region_key TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                cluster TEXT NOT NULL,
                region_x INTEGER NOT NULL,
                region_z INTEGER NOT NULL,
                group_id INTEGER NOT NULL
            )
            """
        )
        con.executemany(
            "INSERT INTO regions (region_key, label, cluster, region_x, region_z, group_id) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("50_50", "lumbridge", "lumbridge", 50, 50, 12850),
                ("50_51", "lumbridge_north", "lumbridge", 50, 51, 12851),
                ("48_50", "draynor_south", "draynor", 48, 50, 12338),
                ("49_53", "varrock_west", "varrock", 49, 53, 12597),
            ],
        )
        con.commit()
    finally:
        con.close()


class TestXpTableAndRegionDecoding(unittest.TestCase):
    def test_canonical_osrs_xp_table(self) -> None:
        self.assertEqual(twin_parity_bridge.xp_for_level(1), 0)
        self.assertEqual(twin_parity_bridge.xp_for_level(2), 83)
        self.assertEqual(twin_parity_bridge.xp_for_level(10), 1154)
        self.assertEqual(twin_parity_bridge.xp_for_level(15), 2411)
        self.assertEqual(twin_parity_bridge.xp_for_level(99), 13_034_431)

        for lvl in range(1, 100):
            min_xp = twin_parity_bridge.xp_for_level(lvl)
            self.assertEqual(twin_parity_bridge.level_for_xp(min_xp), lvl)
            if lvl > 1:
                self.assertEqual(twin_parity_bridge.level_for_xp(min_xp - 1), lvl - 1)
        self.assertEqual(twin_parity_bridge.level_for_xp(200_000_000), 99)

        for bad_lvl in (0, -1, 100, True):
            with self.assertRaises(ValueError):
                twin_parity_bridge.xp_for_level(bad_lvl)  # type: ignore[arg-type]
        for bad_xp in (-1, float("nan"), float("inf"), False):
            with self.assertRaises(ValueError):
                twin_parity_bridge.level_for_xp(bad_xp)  # type: ignore[arg-type]

    def test_decode_region_id(self) -> None:
        lum = twin_parity_bridge.decode_region_id(12850)
        self.assertEqual(lum["region_x"], 50)
        self.assertEqual(lum["region_z"], 50)
        self.assertEqual(lum["region_key"], "50_50")
        self.assertEqual(lum["bounds"], {"x": [3200, 3263], "z": [3200, 3263]})

        draynor = twin_parity_bridge.decode_region_id(12338)
        self.assertEqual(draynor["region_key"], "48_50")

        origin = twin_parity_bridge.decode_region_id(0)
        self.assertEqual(origin["region_key"], "0_0")
        self.assertEqual(origin["bounds"], {"x": [0, 63], "z": [0, 63]})

        for bad_rid in (-1, 65536, True, "12850"):
            with self.assertRaises(ValueError):
                twin_parity_bridge.decode_region_id(bad_rid)  # type: ignore[arg-type]


class TestLoadersWrappedAndFlat(unittest.TestCase):
    def test_dink_loader_wrapped_and_flat_with_redaction(self) -> None:
        wrapped = {
            "schema_version": "freerunescape.dink.v1",
            "received_at_utc": "2026-01-01T00:00:00Z",
            "event_type": "LOOT",
            "event": {
                "type": "LOOT",
                "playerName": "RawSecretAdventurer",
                "regionId": 12850,
                "discordUser": {"name": "RawDiscordHandle"},
                "embeds": [{"description": "RawSecretAdventurer received loot"}],
                "extra": {
                    "source": "Chicken",
                    "items": [{"id": 526, "name": "Bones", "quantity": 1, "priceEach": 95}],
                },
            },
        }
        flat = {
            "schema_version": "freerunescape.dink.v1",
            "type": "QUEST",
            "playerName": "AnotherPlainName",
            "regionId": 12851,
            "extra": {"questName": "Cook's Assistant", "questPoints": 1},
            "received_at": "2026-01-01T00:00:05Z",
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dink.jsonl"
            p.write_text(json.dumps(wrapped) + "\n" + json.dumps(flat) + "\n", encoding="utf-8")
            loaded = twin_parity_bridge.load_dink_jsonl(p)

        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0]["type"], "LOOT")
        self.assertEqual(loaded[0]["_source_format"], "wrapped")
        self.assertEqual(loaded[1]["type"], "QUEST")
        self.assertEqual(loaded[1]["_source_format"], "flat")

        serialized = json.dumps(loaded)
        self.assertNotIn("RawSecretAdventurer", serialized)
        self.assertNotIn("RawDiscordHandle", serialized)
        self.assertNotIn("AnotherPlainName", serialized)
        self.assertRegex(loaded[0]["playerName"], r"^player_[0-9a-f]{12}$")
        self.assertRegex(loaded[1]["playerName"], r"^player_[0-9a-f]{12}$")

    def test_wikisync_loader_wrapped_loadouts_and_flat(self) -> None:
        wrapped_ws = {
            "schema": "freerunescape.wikisync.v1",
            "source": "wikisync",
            "ts_ms": 1767225600000,
            "data": {
                "_wsType": "GetPlayer",
                "payload": {
                    "loadouts": [
                        {
                            "name": "PlaintextLoadoutRsn",
                            "skills": {"atk": 4, "def": 1, "hp": 11, "str": 5, "magic": 2},
                        }
                    ]
                },
            },
        }
        flat_ws = {
            "username": "FlatPlainRsn",
            "levels": {"Attack": 10, "Hitpoints": 15},
            "quests": {"Cook's Assistant": "FINISHED"},
            "varbits": {"4001": 2},
            "varps": {"29": 2},
        }
        with tempfile.TemporaryDirectory() as tmp:
            p_wrap = Path(tmp) / "ws_wrap.json"
            p_flat = Path(tmp) / "ws_flat.json"
            p_wrap.write_text(json.dumps(wrapped_ws), encoding="utf-8")
            p_flat.write_text(json.dumps(flat_ws), encoding="utf-8")

            s_wrap = twin_parity_bridge.load_wikisync_snapshot(p_wrap)
            s_flat = twin_parity_bridge.load_wikisync_snapshot(p_flat)

        self.assertEqual(s_wrap["source_format"], "wrapped")
        self.assertEqual(s_wrap["levels"]["Attack"], 4)
        self.assertEqual(s_wrap["levels"]["Hitpoints"], 11)
        self.assertEqual(s_wrap["levels"]["Strength"], 5)
        self.assertNotIn("PlaintextLoadoutRsn", json.dumps(s_wrap))

        self.assertEqual(s_flat["source_format"], "flat")
        self.assertEqual(s_flat["levels"]["Attack"], 10)
        self.assertEqual(s_flat["quests"]["Cook's Assistant"], "FINISHED")
        self.assertNotIn("FlatPlainRsn", json.dumps(s_flat))


class TestParityEvaluationAndViolations(unittest.TestCase):
    def test_mock_parity_pass_with_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "collision.sqlite"
            _create_mock_collision_sqlite(db_path)
            verdict = twin_parity_bridge.evaluate_live_parity(sqlite_regions_path=db_path, mock_mode=True)

        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "parity-live")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"], verdict)
        self.assertEqual(verdict["reward"], 1.0)
        self.assertIsNone(verdict["fault_reason"])
        self.assertGreaterEqual(verdict["eval_ms"], 0.0)
        self.assertEqual(len(verdict["checks"]), 6)
        for cname, cdata in verdict["checks"].items():
            self.assertTrue(cdata["pass"], f"{cname} failed: {cdata}")

        region_check = verdict["checks"]["region_mapping_parity"]
        self.assertTrue(region_check["sqlite_available"])
        self.assertEqual(region_check["sqlite_region_count"], 4)
        self.assertIn("50_50", region_check["loaded_in_cache"])
        self.assertIn("50_51", region_check["loaded_in_cache"])
        self.assertEqual(region_check["missing_from_cache"], [])
        self.assertNotIn("MockTwinAdventurer", json.dumps(verdict))

    def test_violation_bad_level_above_99(self) -> None:
        dink, ws, obs = twin_parity_bridge.build_mock_parity_inputs()
        dink[2]["event"]["extra"]["levelledSkills"]["Attack"] = 105
        dink[2]["event"]["extra"]["allSkills"]["Attack"] = 105

        verdict = twin_parity_bridge.evaluate_live_parity(dink, ws, obs, mock_mode=False)
        self.assertFalse(verdict["pass"])
        self.assertLess(verdict["reward"], 0.0)
        self.assertIsNotNone(verdict["fault_reason"])
        self.assertFalse(verdict["checks"]["xp_level_table_parity"]["pass"])

    def test_violation_leaked_webhook_secret_not_echoed(self) -> None:
        dink, ws, obs = twin_parity_bridge.build_mock_parity_inputs()
        leaked_url = "https://discord" + ".com/api/webhooks/1234567890/supersecretvalue"
        dink[0]["event"]["webhook_url"] = leaked_url
        dink[0]["event"]["extra"]["note"] = leaked_url

        verdict = twin_parity_bridge.evaluate_live_parity(dink, ws, obs, mock_mode=False)
        self.assertFalse(verdict["pass"])
        self.assertLess(verdict["reward"], 0.0)
        self.assertFalse(verdict["checks"]["dink_schema_and_redaction"]["pass"])
        # Verdict must NEVER echo the leaked secret value back out.
        serialized = json.dumps(verdict)
        self.assertNotIn("supersecretvalue", serialized)
        self.assertNotIn("discord.com/api/webhooks", serialized)

    def test_violation_bad_xp_after_hitsplat_observer_trace(self) -> None:
        dink, ws, _ = twin_parity_bridge.build_mock_parity_inputs()
        bad_obs = [
            {"tick": 10, "event": "hitsplat_applied", "target": "npc", "amount": 2, "is_mine": True},
            {"tick": 11, "event": "stat_changed", "skill": "Attack", "xp_delta": 8},
            {"tick": 11, "event": "stat_changed", "skill": "Hitpoints", "xp_delta": 3},
        ]
        verdict = twin_parity_bridge.evaluate_live_parity(dink, ws, bad_obs, mock_mode=False)
        self.assertFalse(verdict["pass"])
        self.assertLess(verdict["reward"], 0.0)
        self.assertFalse(verdict["checks"]["observer_twin_invariants"]["pass"])
        self.assertFalse(verdict["checks"]["observer_twin_invariants"]["invariant_pass_map"]["xp_before_hitsplat_alignment"])

    def test_violation_quest_and_varbit_invalid_types(self) -> None:
        dink, ws, obs = twin_parity_bridge.build_mock_parity_inputs()
        ws["data"]["quests"]["Cook's Assistant"] = 0  # Contradicts completed Dink QUEST at final snapshot
        ws["data"]["varbits"]["4001"] = "not_an_int"

        verdict = twin_parity_bridge.evaluate_live_parity(dink, ws, obs, mock_mode=False)
        self.assertFalse(verdict["pass"])
        self.assertFalse(verdict["checks"]["quest_and_varbit_parity"]["pass"])

    def test_live_dink_wikisync_without_observer_skips_observer_cleanly(self) -> None:
        dink, ws, _ = twin_parity_bridge.build_mock_parity_inputs()
        verdict = twin_parity_bridge.evaluate_live_parity(dink, ws, None, mock_mode=False)
        self.assertTrue(verdict["pass"], verdict)
        self.assertEqual(verdict["reward"], 1.0)
        obs_check = verdict["checks"]["observer_twin_invariants"]
        self.assertTrue(obs_check["pass"])
        self.assertTrue(obs_check["skipped"])
        self.assertEqual(obs_check["status"], "skipped_no_observer_trace")
        self.assertEqual(verdict["metrics"]["checks_skipped"], 1)

    def test_emit_trace_bundled_observer_format(self) -> None:
        dink, ws, _ = twin_parity_bridge.build_mock_parity_inputs()
        bundled_obs = [
            {
                "schema_version": "freerunescape.observer.v1",
                "tick": 1,
                "sim_time_ms": 600,
                "player": {"x": 5, "y": 2, "plane": 0},
                "events": [
                    {"type": "ATTACK_SWING", "tick": 1},
                    {"type": "XP_DROP", "tick": 1, "xp_primary": 12.0, "xp_hitpoints": 4.0},
                ],
            },
            {
                "schema_version": "freerunescape.observer.v1",
                "tick": 2,
                "sim_time_ms": 1200,
                "player": {"x": 5, "y": 2, "plane": 0},
                "events": [
                    {"type": "HITSPLAT", "tick": 2, "value_a": 3},
                ],
            },
        ]
        verdict = twin_parity_bridge.evaluate_live_parity(dink, ws, bundled_obs, mock_mode=False)
        self.assertTrue(verdict["pass"], verdict)
        self.assertFalse(verdict["checks"]["observer_twin_invariants"]["skipped"])


class TestCliEntrypoint(unittest.TestCase):
    def test_cli_mock_json(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = twin_parity_bridge.main(["--mock", "--json"])
        self.assertEqual(rc, 0)
        verdict = json.loads(buf.getvalue())
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "parity-live")
        self.assertTrue(verdict["pass"])
        self.assertTrue(verdict["mock_mode"])

    def test_cli_file_inputs_and_sqlite_json(self) -> None:
        dink, ws, _ = twin_parity_bridge.build_mock_parity_inputs()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dink_p = tmp_dir / "dink.jsonl"
            ws_p = tmp_dir / "ws.json"
            sq_p = tmp_dir / "regions.sqlite"
            dink_p.write_text("\n".join(json.dumps(e) for e in dink) + "\n", encoding="utf-8")
            ws_p.write_text(json.dumps(ws), encoding="utf-8")
            _create_mock_collision_sqlite(sq_p)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = twin_parity_bridge.main(
                    ["--dink", str(dink_p), "--wikisync", str(ws_p), "--sqlite", str(sq_p), "--json"]
                )
        self.assertEqual(rc, 0)
        verdict = json.loads(buf.getvalue())
        self.assertFalse(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertTrue(verdict["checks"]["observer_twin_invariants"]["skipped"])
        self.assertTrue(verdict["checks"]["region_mapping_parity"]["sqlite_available"])


if __name__ == "__main__":
    unittest.main()
