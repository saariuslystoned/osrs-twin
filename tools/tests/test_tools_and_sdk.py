"""Comprehensive offline unit tests for promoted tools, osrs_lua_sdk, and spec/ integrity.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Runs 100% offline with zero network calls, zero live RuneLite access, and zero writes
inside the repository tree.
"""

from __future__ import annotations

import io
import json
import re
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from tools import (
    dink_collector,
    osrs_copilot,
    osrs_lua_sdk,
    parity_diff,
    track_session,
    watch_session,
    wikisync_tap,
)
from tools.osrs_lua_sdk import (
    ALL_COLLISION_FLAGS,
    CLIENT_TRIGGER_TYPES,
    DEFAULT_WATCHDOG_MS,
    EXPOSED_COLLISION_FLAGS,
    GAME_STATE_TRIGGERS,
    LUA_EVENT_TYPES,
    SDK_DIR,
    LuaEventBusMock,
    PersistenceDBMock,
    WatchdogTimeoutError,
    parse_lua_enum_table,
    run_lua_sdk_self_test,
    run_with_watchdog,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_DIR = REPO_ROOT / "spec"
HEADER_PATH = REPO_ROOT / "include" / "freerunescape.h"


def _fnv1_32(name: str) -> int:
    h = 0x811C9DC5
    for byte in name.encode("utf-8"):
        h = ((h * 0x01000193) & 0xFFFFFFFF) ^ byte
    return h


class TestOsrsCopilot(unittest.TestCase):
    def test_ge_tax_rules(self) -> None:
        self.assertEqual(osrs_copilot.compute_ge_tax(0), 0)
        self.assertEqual(osrs_copilot.compute_ge_tax(49), 0)
        self.assertEqual(osrs_copilot.compute_ge_tax(50), 1)
        self.assertEqual(osrs_copilot.compute_ge_tax(99), 1)
        self.assertEqual(osrs_copilot.compute_ge_tax(1000), 20)
        self.assertEqual(osrs_copilot.compute_ge_tax(500_000_000), 5_000_000)
        # Old School Bond exemption by ID or name
        self.assertEqual(osrs_copilot.compute_ge_tax(14_000_000, item_id=13190), 0)
        self.assertEqual(osrs_copilot.compute_ge_tax(14_000_000, item_name="Old school bond"), 0)

    def test_best_flips_mock_offline(self) -> None:
        res = osrs_copilot.best_flips(budget_gp=10_000_000, min_volume_1h=100, max_results=5, mock_mode=True)
        self.assertTrue(res["mock_mode"])
        self.assertEqual(res["source"], "mock_fixture")
        self.assertGreater(len(res["flips"]), 0)
        for flip in res["flips"]:
            self.assertGreater(flip["net_margin_gp"], 0)
            self.assertLessEqual(flip["capital_required_gp"], 10_000_000)

    def test_sim_dps_and_hiscores_mock(self) -> None:
        dps = osrs_copilot.sim_dps(
            attack_lvl=60,
            strength_lvl=60,
            equip_atk=67,
            equip_str=66,
            attack_speed_ticks=4,
            npc_def_lvl=1,
            npc_def_bonus=-42,
            npc_hp=3,
            stance="aggressive",
        )
        self.assertGreater(dps["max_hit"], 0)
        self.assertGreater(dps["hit_chance"], 0.9)
        self.assertGreater(dps["dps"], 0.0)

        hs = osrs_copilot.player_hiscores("MockTester", mock_mode=True)
        self.assertEqual(hs["skill_count"], 25)
        self.assertEqual(hs["activity_count"], 92)
        self.assertTrue(any(s["name"] == "Sailing" for s in hs["skills"]))

    def test_mcp_jsonrpc_handlers_offline(self) -> None:
        init = osrs_copilot.handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertIsNotNone(init)
        self.assertEqual(init["result"]["serverInfo"]["name"], "osrs-copilot-mcp")

        listed = osrs_copilot.handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in listed["result"]["tools"]}
        self.assertEqual(tool_names, {"best_flips", "sim_dps", "player_hiscores"})

        call = osrs_copilot.handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "best_flips", "arguments": {"budget_gp": 5_000_000}},
            },
            default_mock_mode=True,
        )
        self.assertFalse(call["result"]["isError"])
        self.assertTrue(call["result"]["structuredContent"]["mock_mode"])


class TestDinkCollector(unittest.TestCase):
    def test_mock_and_sanitization(self) -> None:
        ev = dink_collector.mock_dink_event()
        self.assertEqual(ev["schema_version"], "freerunescape.dink.v1")
        self.assertEqual(ev["event_type"], "LOOT")
        self.assertRegex(ev["event"]["playerName"], r"^player_[0-9a-f]{12}$")

        dirty = {
            "type": "LEVEL",
            "playerName": "SecretPlayer",
            "webhook_url": "https://discord.com/api/webhooks/123456/secret",
            "access_token": "super-secret",
            "extra": {
                "note": "visit 192.168.1.42 or https://discord.com/api/webhooks/99/abc",
                "level": 10,
            },
        }
        clean = dink_collector.sanitize_dink_payload(dirty, redact_player=True)
        serialized = json.dumps(clean)
        self.assertNotIn("SecretPlayer", serialized)
        self.assertNotIn("super-secret", serialized)
        self.assertNotIn("192.168.1.42", serialized)
        self.assertNotIn("discord.com/api/webhooks", serialized)

    def test_multipart_extraction_and_loopback_enforcement(self) -> None:
        boundary = "----TestBoundary123"
        payload = json.dumps({"type": "QUEST", "playerName": "Tester", "extra": {"questName": "Cook's Assistant"}})
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="payload_json"\r\n'
            "Content-Type: application/json\r\n\r\n"
            f"{payload}\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        extracted = dink_collector.extract_dink_json(f"multipart/form-data; boundary={boundary}", body)
        self.assertEqual(extracted["type"], "QUEST")

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                dink_collector.create_dink_server(Path(tmp) / "out.jsonl", host="0.0.0.0", port=0)

            out_jsonl = Path(tmp) / "dink.jsonl"
            log_buf = io.StringIO()
            server = dink_collector.create_dink_server(out_jsonl, host="127.0.0.1", port=0, log_stream=log_buf)
            port = server.server_port
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2.0) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(health["ok"])
                    self.assertTrue(health["read_only"])

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/webhook",
                    data=payload.encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    post_res = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(post_res["ok"])
                    self.assertEqual(post_res["event_type"], "QUEST")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2.0)

            lines = out_jsonl.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            stored = json.loads(lines[0])
            self.assertNotIn("Tester", json.dumps(stored))


class TestWikiSyncAndParityDiff(unittest.TestCase):
    def test_wikisync_mock_and_ws_helpers(self) -> None:
        snap = wikisync_tap.mock_wikisync_snapshot(include_player_hash=True)
        self.assertEqual(snap["schema"], "freerunescape.wikisync.v1")
        self.assertNotIn("MockLumbridgeTester", json.dumps(snap))
        self.assertIn("player_hash", snap["data"])

        req_bytes, sec_key = wikisync_tap.build_handshake_request("127.0.0.1", 37767)
        self.assertIn(b"Origin: http://localhost", req_bytes)
        accept = wikisync_tap.compute_accept_key(sec_key)
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("ascii")
        self.assertTrue(wikisync_tap.verify_handshake_response(resp, sec_key))

        frame = wikisync_tap.encode_ws_frame(b'{"_wsType":"GetPlayer"}', masked=True)
        self.assertEqual(frame[0], 0x81)

        guide = wikisync_tap.format_dink_setup_guide()
        self.assertIn("tools.dink_collector", guide)
        self.assertNotIn("../copilot-mcp", guide)

    def test_parity_diff_mock_and_violation_detection(self) -> None:
        records, ctx, fence_edges = parity_diff.build_mock_chicken_trace()
        report = parity_diff.analyze_trace(records, weapon_speed_ticks=4, combat_context=ctx, blocked_edges=fence_edges)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["schema"], "freerunescape.parity_report.v1")
        self.assertEqual(len(report["invariants"]), 6)

        # Inject an XP-after-hitsplat violation
        bad_records = [
            {"tick": 10, "event": "hitsplat_applied", "target": "npc", "amount": 2, "is_mine": True},
            {"tick": 11, "event": "stat_changed", "skill": "Attack", "xp_delta": 8},
            {"tick": 11, "event": "stat_changed", "skill": "Hitpoints", "xp_delta": 3},
        ]
        bad_report = parity_diff.analyze_trace(bad_records)
        self.assertFalse(bad_report["ok"])
        ordering = next(i for i in bad_report["invariants"] if i["name"] == "xp_before_hitsplat_alignment")
        self.assertFalse(ordering["passed"])


class TestTrackAndWatchSession(unittest.TestCase):
    def test_track_session_mock_report_and_markdown(self) -> None:
        report = track_session.build_session_report(mock=True)
        self.assertEqual(report["schema"], track_session.SCHEMA_VERSION)
        self.assertEqual(len(report["quests"]), 8)
        self.assertEqual(len(report["coverage"]), 5)

        md = track_session.render_coverage_markdown(report)
        self.assertIn("tools.track_session", md)
        self.assertNotIn("quest-copilot/", md)

    def test_watch_session_mock_once_and_ttl_cache(self) -> None:
        now = [100.0]
        cache = watch_session.GEPrepCache(ttl_seconds=300.0, mock_mode=True, clock=lambda: now[0])
        first = cache.get()
        self.assertFalse(first["cache_hit"])
        self.assertEqual(cache.refresh_count, 1)
        now[0] += 60.0
        second = cache.get()
        self.assertTrue(second["cache_hit"])
        self.assertEqual(cache.refresh_count, 1)
        now[0] += 300.0
        third = cache.get()
        self.assertFalse(third["cache_hit"])
        self.assertEqual(cache.refresh_count, 2)

        with tempfile.TemporaryDirectory() as tmp:
            deltas_path = Path(tmp) / "session-deltas.jsonl"
            cov_path = Path(tmp) / "COVERAGE.md"
            log_buf = io.StringIO()
            watcher = watch_session.SessionWatcher(
                deltas_jsonl=deltas_path,
                coverage_md=cov_path,
                mock=True,
                ge_cache=cache,
                log_stream=log_buf,
            )
            r1 = watcher.poll_once()
            self.assertTrue(r1["changed"])
            self.assertEqual(r1["delta"]["schema"], watch_session.DELTA_SCHEMA_VERSION)
            self.assertEqual(r1["delta"]["kind"], "baseline")
            self.assertTrue(cov_path.exists())
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

            # Second identical poll emits no redundant delta
            r2 = watcher.poll_once()
            self.assertFalse(r2["changed"])
            self.assertEqual(len(deltas_path.read_text(encoding="utf-8").strip().splitlines()), 1)


class TestOsrsLuaSdk(unittest.TestCase):
    def test_luals_stubs_counts_and_header_parity(self) -> None:
        events_lua = SDK_DIR / "osrs_events.lua"
        collision_lua = SDK_DIR / "osrs_collision.lua"
        persistence_lua = SDK_DIR / "osrs_persistence.lua"
        init_lua = SDK_DIR / "init.lua"

        for p in (events_lua, collision_lua, persistence_lua, init_lua):
            text = p.read_text(encoding="utf-8")
            self.assertIn("---@meta", text, f"{p.name} missing ---@meta")

        # 65 LuaEventType, 5 GameStateTrigger, 39 ClientTriggerType
        parsed_events = parse_lua_enum_table(events_lua, "LuaEventType")
        parsed_states = parse_lua_enum_table(events_lua, "GameStateTrigger")
        parsed_triggers = parse_lua_enum_table(events_lua, "ClientTriggerType")

        self.assertEqual(len(parsed_events), 65)
        self.assertEqual(parsed_events["NULL_EVENT"], -1)
        self.assertEqual(parsed_events["COUNT"], 63)
        self.assertEqual(parsed_events, LUA_EVENT_TYPES)
        self.assertEqual(len(parsed_states), 5)
        self.assertEqual(parsed_states, GAME_STATE_TRIGGERS)
        self.assertEqual(len(parsed_triggers), 39)
        self.assertEqual(parsed_triggers, CLIENT_TRIGGER_TYPES)

        # 32-bit CollisionFlag parity
        parsed_flags = parse_lua_enum_table(collision_lua, "CollisionFlag")
        self.assertEqual(len(EXPOSED_COLLISION_FLAGS), 45)
        for name, expected_val in ALL_COLLISION_FLAGS.items():
            self.assertEqual(parsed_flags.get(name), expected_val, f"CollisionFlag.{name} mismatch")

        # Cross-check against frozen C11 header include/freerunescape.h
        header = HEADER_PATH.read_text(encoding="utf-8")
        c_events = {
            m.group(1): int(m.group(2), 0)
            for m in re.finditer(r"FRS_LUA_EVENT_([A-Z0-9_]+)\s*=\s*(-?\d+)", header)
        }
        self.assertEqual(len(c_events), 65)
        self.assertEqual(c_events, parsed_events)

        for name, expected_val in EXPOSED_COLLISION_FLAGS.items():
            pat = re.compile(rf"#define\s+FRS_COL_{name}\s+\(\(frs_collision_flag_t\)(?:0x([0-9A-Fa-f]+)u|\(1u\s*<<\s*(\d+)\))\)")
            m = pat.search(header)
            self.assertIsNotNone(m, f"FRS_COL_{name} missing from include/freerunescape.h")
            c_val = int(m.group(1), 16) if m.group(1) else (1 << int(m.group(2)))
            self.assertEqual(c_val, expected_val, f"FRS_COL_{name} hex mismatch with osrs_collision.lua")

        # Persistence & init stub API checks
        pers_text = persistence_lua.read_text(encoding="utf-8")
        for fn_name in ("Persistence.get", "Persistence.set", "Persistence.delete", "Persistence.keys", "Persistence.transaction"):
            self.assertIn(fn_name, pers_text)
        self.assertIn("WATCHDOG_DEFAULT_MS = 1000", init_lua.read_text(encoding="utf-8"))

    def test_persistence_db_mock_in_memory(self) -> None:
        db = PersistenceDBMock()
        try:
            self.assertIsNone(db.get("plug_a", "missing"))
            self.assertEqual(db.get("plug_a", "missing", default="fallback"), "fallback")
            db.set("plug_a", "k1", "v1")
            db.set("plug_a", "k2", "v2")
            db.set("plug_a", "k1", "v1_updated")
            db.set("plug_b", "k1", "other_plugin")
            db.set("plug_a", "k1", "global_val", scope="global")

            self.assertEqual(db.get("plug_a", "k1"), "v1_updated")
            self.assertEqual(db.get("plug_a", "k1", scope="global"), "global_val")
            self.assertEqual(db.get("plug_b", "k1"), "other_plugin")
            self.assertEqual(db.keys("plug_a", prefix="k"), ["k1", "k2"])

            with self.assertRaises(RuntimeError):
                with db.transaction():
                    db.set("plug_a", "tx_key", "temp")
                    raise RuntimeError("boom")
            self.assertIsNone(db.get("plug_a", "tx_key"))

            with db.transaction():
                db.set("plug_a", "tx_key", "committed")
            self.assertEqual(db.get("plug_a", "tx_key"), "committed")

            self.assertTrue(db.delete("plug_a", "k2"))
            self.assertFalse(db.delete("plug_a", "k2"))
            self.assertEqual(db.delete_plugin("plug_a"), 2)
            self.assertEqual(db.keys("plug_a"), [])
            self.assertEqual(db.get("plug_b", "k1"), "other_plugin")

            with self.assertRaises(ValueError):
                db.get("plug_a", "k1", scope="invalid")
        finally:
            db.close()

    def test_event_bus_bounds_and_watchdog_1000ms(self) -> None:
        self.assertEqual(DEFAULT_WATCHDOG_MS, 1000)

        bus = LuaEventBusMock()
        received: list[int] = []

        def handler(payload: int) -> int:
            received.append(payload)
            return payload + 1

        # Accept entire valid global range 0..62
        handles = [bus.subscribe(handler, eid) for eid in range(0, 63)]
        self.assertEqual(len(set(handles)), 63)
        # Deduplication returns existing handle
        self.assertEqual(bus.subscribe(handler, 44), handles[44])

        # Reject -1 (NULL_EVENT) and >= 63 (COUNT)
        for bad_id in (-10, -1, 63, 64, 999):
            with self.assertRaises(ValueError):
                bus.subscribe(handler, bad_id)
            with self.assertRaises(ValueError):
                bus.emit(bad_id, 1)

        res = bus.emit(44, 10, timeout_ms=50)
        self.assertEqual(res, [11])
        self.assertEqual(received, [10])

        self.assertTrue(bus.unsubscribe(handler, 44))
        self.assertFalse(bus.unsubscribe(handler, 44))

        # Watchdog: fast callback passes
        self.assertEqual(run_with_watchdog(lambda a, b: a + b, 3, 4, timeout_ms=50), 7)

        # Watchdog: runaway CPU loop aborts cleanly
        def runaway_loop() -> None:
            n = 0
            while True:
                n += 1

        t0 = time.monotonic()
        with self.assertRaises(WatchdogTimeoutError):
            run_with_watchdog(runaway_loop, timeout_ms=25)
        self.assertLess((time.monotonic() - t0) * 1000.0, 500.0)

        # Watchdog: blocking sleep aborts cleanly
        t1 = time.monotonic()
        with self.assertRaises(WatchdogTimeoutError):
            run_with_watchdog(time.sleep, 2.0, timeout_ms=30)
        self.assertLess((time.monotonic() - t1) * 1000.0, 500.0)

        # Watchdog: invalid timeout rejected
        with self.assertRaises(ValueError):
            run_with_watchdog(lambda: 1, timeout_ms=0)

    def test_run_lua_sdk_self_test(self) -> None:
        result = run_lua_sdk_self_test()
        self.assertTrue(result["pass"], result)
        for check_name in (
            "lua_events_65",
            "game_state_triggers_5",
            "client_triggers_39",
            "collision_flags_32bit",
            "spec_json_parity",
            "persistence_db_mock",
            "event_bus_bounds",
            "watchdog_1000ms",
        ):
            self.assertIn(check_name, result["checks"])
            self.assertTrue(result["checks"][check_name]["pass"], result["checks"][check_name])


class TestSpecJsonAndDocsIntegrity(unittest.TestCase):
    def test_spec_markdown_files_present(self) -> None:
        required_docs = (
            "README.md",
            "01-collision-and-pathfinding.md",
            "02-lua-plugin-sdk-and-events.md",
            "03-runetek7-hal-and-ubos.md",
            "04-cs2-vm-and-js5-cache.md",
            "05-wire-protocol-and-observer.md",
        )
        for name in required_docs:
            p = SPEC_DIR / name
            self.assertTrue(p.exists(), f"Missing spec/{name}")
            self.assertGreater(p.stat().st_size, 200, f"Spec {name} unexpectedly small")

    def test_lua_collision_flags_json_schema(self) -> None:
        data = json.loads((SPEC_DIR / "lua-collision-flags.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["constants"]), 45)
        self.assertEqual(len(data["bit_definitions"]), 32)
        self.assertEqual([b["bit"] for b in data["bit_definitions"]], list(range(32)))
        self.assertEqual(int(data["constants"]["SQ_BLOCKED"]["hex"], 16), 0x01240100)
        self.assertEqual(int(data["constants"]["WR_GRND"]["hex"], 16), 0x00200000)

    def test_lua_event_registry_json_schema(self) -> None:
        data = json.loads((SPEC_DIR / "lua-event-registry.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["events"]), 65)
        self.assertEqual(sum(1 for e in data["events"] if e["exposed"]), 36)
        self.assertEqual(len(data["game_state_triggers"]), 5)
        self.assertEqual(len(data["client_trigger_types"]), 39)

    def test_runetek7_ubos_and_functors_json_schema(self) -> None:
        ubos = json.loads((SPEC_DIR / "runetek7-ubos.json").read_text(encoding="utf-8"))
        self.assertEqual(len(ubos["ubos"]), 31)
        by_name = {u["name"]: u for u in ubos["ubos"]}
        expected_core_5 = {
            "ViewTransforms": (400, 0x376F8FC1),
            "ModelConsts": (96, 0x013430AC),
            "TerrainConsts": (128, 0x9A1F3608),
            "WaterShaderConsts": (64, 0x88F8D181),
            "SunlightShadows": (720, 0x36F51266),
        }
        for ubo_name, (expected_size, expected_hash) in expected_core_5.items():
            entry = by_name[ubo_name]
            self.assertEqual(entry["std140_size_bytes"], expected_size)
            self.assertEqual(entry["std140_align_bytes"], 16)
            self.assertEqual(int(entry["name_hash_hex"], 16), expected_hash)
            self.assertEqual(_fnv1_32(ubo_name), expected_hash)

        functors = json.loads((SPEC_DIR / "runetek7-functors.json").read_text(encoding="utf-8"))
        self.assertEqual(functors["functor_abi"]["size_bytes"], 192)
        self.assertEqual(functors["functor_abi"]["alignment"], 16)
        self.assertEqual(len(functors["functors"]), 53)
        self.assertEqual(functors["metadata"]["total_sites"], 183)


if __name__ == "__main__":
    unittest.main()
