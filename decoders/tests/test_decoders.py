#!/usr/bin/env python3
"""Offline clean-room unit tests for all `decoders` modules (zero network, zero disk cache)."""

from __future__ import annotations

import ast
import io
import json
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from decoders import (
    config_decoder,
    cs2_decompiler,
    cs2_indexer,
    interface_decoder,
    js5_cs2,
    map_decoder,
    model_decoder,
    openrs2_io,
    run_decoders_self_test,
)


class TestJS5AndSQLCache(unittest.TestCase):
    """JS5 containers, SQLCache envelope, reference tables, XTEA, and ByteReader."""

    def test_js5_container_roundtrip_none_bzip2_gzip(self) -> None:
        payload = b"AAAAABBBBBCCCCCDDDDDEEEEE" * 16

        raw_none = js5_cs2.encode_js5_container(payload, js5_cs2.COMPRESSION_NONE)
        ctr_none = js5_cs2.decode_js5_container(raw_none)
        self.assertEqual(ctr_none.compression_name, "none")
        self.assertEqual(ctr_none.payload, payload)
        self.assertIsNone(ctr_none.revision)

        raw_bz2 = js5_cs2.encode_js5_container(payload, js5_cs2.COMPRESSION_BZIP2, revision=42)
        self.assertNotEqual(raw_bz2[9:13], b"BZh1")  # wire header stripped
        ctr_bz2 = js5_cs2.decode_js5_container(raw_bz2)
        self.assertEqual(ctr_bz2.compression_name, "bzip2")
        self.assertEqual(ctr_bz2.payload, payload)
        self.assertEqual(ctr_bz2.revision, 42)

        raw_gz_0 = js5_cs2.encode_js5_container(payload, js5_cs2.COMPRESSION_GZIP, revision=None)
        raw_gz_1 = js5_cs2.encode_js5_container(payload, js5_cs2.COMPRESSION_GZIP, revision=1337)
        ctr_gz_0 = js5_cs2.decode_js5_container(raw_gz_0)
        ctr_gz_1 = js5_cs2.decode_js5_container(raw_gz_1)
        self.assertEqual(ctr_gz_0.payload, payload)
        self.assertEqual(ctr_gz_1.payload, payload)
        self.assertEqual(ctr_gz_1.revision, 1337)
        self.assertEqual(ctr_gz_0.crc32, ctr_gz_1.crc32)  # CRC excludes 2-byte trailer

    def test_js5_invalid_containers_rejected(self) -> None:
        with self.assertRaises(js5_cs2.JS5FormatError):
            js5_cs2.decode_js5_container(b"\x00\x00")
        with self.assertRaises(js5_cs2.JS5FormatError):
            js5_cs2.decode_js5_container(struct.pack(">BI", 9, 0))
        with self.assertRaises(js5_cs2.JS5FormatError):
            js5_cs2.decode_js5_container(struct.pack(">BI", js5_cs2.COMPRESSION_NONE, 10) + b"ab")
        with self.assertRaises(js5_cs2.JS5FormatError):
            js5_cs2.decode_js5_container(
                js5_cs2.encode_js5_container(b"abc", js5_cs2.COMPRESSION_NONE) + b"\xff"
            )

    def test_sqlcache_envelope_and_sqlite_roundtrip(self) -> None:
        raw_data = b"clean-room-sqlcache-entry-" * 12
        wrapped = js5_cs2.encode_sqlcache_blob(raw_data, compress=True)
        self.assertTrue(wrapped.startswith(js5_cs2.SQLCACHE_ZLB_MAGIC))
        unwrapped, was_zlb = js5_cs2.decode_sqlcache_blob(wrapped)
        self.assertTrue(was_zlb)
        self.assertEqual(unwrapped, raw_data)

        plain, was_zlb_plain = js5_cs2.decode_sqlcache_blob(raw_data)
        self.assertFalse(was_zlb_plain)
        self.assertEqual(plain, raw_data)

        # Corrupt ZLB length triggers JS5FormatError
        bad_len = js5_cs2.SQLCACHE_ZLB_MAGIC + struct.pack(">I", len(raw_data) + 5) + wrapped[8:]
        with self.assertRaises(js5_cs2.JS5FormatError):
            js5_cs2.decode_sqlcache_blob(bad_len)

        # Full SQLCache SQLite roundtrip in TemporaryDirectory
        with tempfile.TemporaryDirectory(prefix="frs_sqlcache_") as td:
            db_file = Path(td) / "js5-12.jcache"
            with js5_cs2.SQLCache(db_file) as sc:
                meta = sc.metadata()
                self.assertEqual(meta["application_id"], js5_cs2.SQLCACHE_APPLICATION_ID)
                self.assertEqual(meta["user_version"], js5_cs2.SQLCACHE_USER_VERSION)
                sc.write_group(-1, b"ref-table-payload", version=243, compress=True)
                sc.write_group(10, raw_data, version=7, compress=True)
                sc.write_group(11, b"raw-uncompressed", version=8, compress=False)
                self.assertEqual(sc.list_group_ids(), [10, 11])

            # Re-open existing DB and validate schema header + entries
            with js5_cs2.SQLCache(db_file) as sc2:
                idx_entry = sc2.read_group(-1)
                self.assertIsNotNone(idx_entry)
                assert idx_entry is not None
                self.assertEqual(idx_entry.data, b"ref-table-payload")
                self.assertTrue(idx_entry.zlb_compressed)

                g10 = sc2.read_group(10)
                self.assertIsNotNone(g10)
                assert g10 is not None
                self.assertEqual(g10.data, raw_data)
                self.assertEqual(g10.version, 7)

                g11 = sc2.read_group(11)
                self.assertIsNotNone(g11)
                assert g11 is not None
                self.assertEqual(g11.data, b"raw-uncompressed")
                self.assertFalse(g11.zlb_compressed)

                self.assertTrue(sc2.delete_group(11))
                self.assertIsNone(sc2.read_group(11))

    def test_master_index_reference_table_multifile_and_xtea(self) -> None:
        master = js5_cs2.decode_master_index(struct.pack(">IIII", 0x11223344, 5, 0xAABBCCDD, 99))
        self.assertEqual(len(master), 2)
        self.assertEqual((master[1].archive_id, master[1].crc32, master[1].revision), (1, 0xAABBCCDD, 99))

        # Protocol-7 named reference table with 2 groups
        ref = bytearray()
        ref.append(7)
        ref.extend(struct.pack(">I", 243))
        ref.append(0x01)  # named
        ref.extend(struct.pack(">H", 2))
        ref.extend(struct.pack(">HH", 0, 5))
        h0 = openrs2_io.djb2_hash("m50_50")
        h1 = openrs2_io.djb2_hash("l50_50")
        ref.extend(struct.pack(">ii", h0, h1))
        ref.extend(struct.pack(">II", 0xDEADBEEF, 0xCAFEBABE))
        ref.extend(struct.pack(">II", 10, 11))
        ref.extend(struct.pack(">HH", 1, 2))
        ref.extend(struct.pack(">HHH", 0, 0, 1))
        ref.extend(struct.pack(">iii", 1, 2, 3))

        full_rt = openrs2_io.decode_full_reference_table(bytes(ref))
        self.assertEqual(full_rt.group_id_for_name("m50_50"), 0)
        self.assertEqual(full_rt.group_id_for_name("l50_50"), 5)
        self.assertEqual(full_rt.groups[5].file_ids, (0, 1))

        # Multi-file pack/split
        packed = openrs2_io.pack_js5_group_files([(0, b"alpha"), (3, b"beta-123"), (7, b"gamma")])
        unpacked = openrs2_io.split_js5_group_files(packed, [0, 3, 7])
        self.assertEqual(unpacked, {0: b"alpha", 3: b"beta-123", 7: b"gamma"})

        # XTEA block roundtrip (non-multiple-of-8 tail preserved)
        key = (0x12345678, 0x9ABCDEF0, 0x0F1E2D3C, 0x4B5A6978)
        plain = b"0123456789abcdefghijk"
        enc = openrs2_io.xtea_encrypt_blocks(plain, key)
        self.assertNotEqual(enc, plain)
        self.assertEqual(openrs2_io.xtea_decrypt_blocks(enc, key), plain)


class TestArchive2Configs(unittest.TestCase):
    """Archive 2 config decoders: items, NPCs, locs, enums, varbits, varps, structs, params, DBTables."""

    def test_registry_41_groups_and_all_roundtrips(self) -> None:
        self.assertEqual(len(config_decoder.ARCHIVE_2_SUBTYPES), 41)
        res = config_decoder.run_mock()
        self.assertTrue(res["all_roundtrips_ok"])
        self.assertTrue(res["quest_projection"]["ok"])
        self.assertEqual(res["quest_projection"]["name"], "Cook's Assistant")

    def test_varbit_mask_and_individual_configs(self) -> None:
        fx = config_decoder.build_synthetic_fixtures()
        for key, enc_fn, dec_fn, id_attr in (
            ("item", config_decoder.encode_item, config_decoder.decode_item, "item_id"),
            ("npc", config_decoder.encode_npc, config_decoder.decode_npc, "npc_id"),
            ("loc", config_decoder.encode_loc, config_decoder.decode_loc, "loc_id"),
            ("enum", config_decoder.encode_enum, config_decoder.decode_enum, "enum_id"),
            ("varbit", config_decoder.encode_varbit, config_decoder.decode_varbit, "varbit_id"),
            ("varp", config_decoder.encode_varp, config_decoder.decode_varp, "varp_id"),
            ("param", config_decoder.encode_param, config_decoder.decode_param, "param_id"),
            ("struct", config_decoder.encode_struct, config_decoder.decode_struct, "struct_id"),
            ("dbtable", config_decoder.encode_dbtable, config_decoder.decode_dbtable, "table_id"),
        ):
            orig = fx[key]
            raw = enc_fn(orig)
            dec = dec_fn(getattr(orig, id_attr), raw)
            self.assertEqual(dec, orig, f"Roundtrip mismatch for Archive 2 {key}")


class TestArchive3Interfaces(unittest.TestCase):
    """Archive 3 IF1/IF3 widget decoders and CS2 hook triggers."""

    def test_if3_if1_roundtrip_and_cs2_links(self) -> None:
        res = interface_decoder.run_mock()
        self.assertEqual(res["errors"], 0)
        self.assertGreater(res["if3_count"], 0)
        self.assertGreater(res["if1_count"], 0)
        self.assertGreater(res["cs2_hooks_total"], 0)

        w = interface_decoder.WidgetConfig(
            interface_id=465,
            child_id=7,
            packed_id=interface_decoder.pack_widget_id(465, 7),
            is_if3=True,
            widget_type=0,
            on_load=(5001, "init"),
            on_var_transmit=(5002, 4397),
            var_transmit_triggers=(4397, 4439),
        )
        raw = interface_decoder.encode_if3_widget(w)
        dec = interface_decoder.decode_widget(raw, 465, 7)
        self.assertEqual(dec, w)
        links = interface_decoder.extract_widget_cs2_links([dec])
        by_hook = {h: (sid, tr) for _, h, sid, tr in links}
        self.assertEqual(by_hook["on_var_transmit"], (5002, (4397, 4439)))


class TestArchive5MapsAndCollision(unittest.TestCase):
    """Archive 5 terrain, locs, bridge height shift, and 32-bit collision flags matching include/freerunescape.h."""

    def test_32bit_collision_constants_match_c_header(self) -> None:
        CF = map_decoder.OSRSCollisionFlag
        self.assertEqual(int(CF.W_NW), 0x00000001)
        self.assertEqual(int(CF.W_W), 0x00000080)
        self.assertEqual(int(CF.LOC), 0x00000100)
        self.assertEqual(int(CF.V_NW), 0x00000200)
        self.assertEqual(int(CF.V_W), 0x00010000)
        self.assertEqual(int(CF.VIS_LOC), 0x00020000)
        self.assertEqual(int(CF.WR_GROUND_DECOR), 0x00040000)
        self.assertEqual(int(CF.BLOCK_NPC_AND_PLAYERS), 0x00080000)
        self.assertEqual(int(CF.ROOF), 0x00100000)
        self.assertEqual(int(CF.WR_GRND), 0x00200000)
        self.assertEqual(int(CF.BLOCK_ALL), 0x01000000)
        self.assertEqual(int(CF.NPCS_OR_PLAYERS), 0x02000000)
        self.assertEqual(
            map_decoder.COL_SQ_BLOCKED,
            int(CF.BLOCK_ALL | CF.WR_GRND | CF.WR_GROUND_DECOR | CF.LOC),
        )
        self.assertEqual(
            map_decoder.COL_PL_WALK_N ^ map_decoder.COL_NPC_WALK_N,
            int(CF.WR_GRND),
        )

    def test_terrain_u8_u16_roundtrip_and_bridge_roof_flags(self) -> None:
        for mode in ("u8", "u16"):
            t = map_decoder.TerrainSquare.empty(region_x=50, region_z=50, format_version=mode)
            t.set_explicit_height(0, 5, 6, 25)
            t.render_flags[0][10][10] = map_decoder.RENDER_FLAG_BLOCKED
            t.render_flags[0][12][12] = map_decoder.RENDER_FLAG_ROOF
            t.render_flags[0][15][15] = map_decoder.RENDER_FLAG_BLOCKED
            t.render_flags[1][15][15] = map_decoder.RENDER_FLAG_BRIDGE
            if mode == "u16":
                t.overlay_ids[0][4][8] = 625
                t.underlay_ids[0][4][8] = 410

            raw = map_decoder.encode_terrain(t, format_mode=mode)
            dec = map_decoder.decode_terrain(raw, region_x=50, region_z=50, format_mode="auto")
            self.assertEqual(dec.format_version, mode)
            self.assertEqual(dec.heights[0][5][6], 200)
            self.assertEqual(dec.heights[1][5][6], -40)

            res = map_decoder.build_collision_result(dec, locs=[], plane=0)
            # Water tile (10,10) has WR_GRND: blocks player, allows NPC
            self.assertTrue(res.osrs_flags[10][10] & int(map_decoder.OSRSCollisionFlag.WR_GRND))
            self.assertFalse(res.tile_map.can_step(9, 10, 1, 0, is_npc=False))
            self.assertTrue(res.tile_map.can_step(9, 10, 1, 0, is_npc=True))
            # Roof tile (12,12) preserves ROOF bit 20 without blocking walking
            self.assertTrue(res.osrs_flags[12][12] & int(map_decoder.OSRSCollisionFlag.ROOF))
            self.assertTrue(res.tile_map.can_step(11, 12, 1, 0, is_npc=False))
            # Bridge tile (15,15) shifts plane 0 water to -1 so plane 0 deck is walkable
            self.assertEqual(res.osrs_flags[15][15] & int(map_decoder.OSRSCollisionFlag.WR_GRND), 0)
            self.assertTrue(res.tile_map.can_step(14, 15, 1, 0, is_npc=False))

    def test_lumbridge_mock_collision_bfs_los_and_low(self) -> None:
        res = map_decoder.run_mock()
        self.assertTrue(res["ok"])
        self.assertTrue(res["checks"]["cow_pen_closed_blocked"])
        self.assertTrue(res["checks"]["cow_pen_los_over_low_fence"])
        self.assertTrue(res["checks"]["castle_door_closed_los_blocked"])
        self.assertTrue(res["checks"]["castle_door_open_los_clear"])
        self.assertGreater(res["checks"]["river_bridge_path_len"], 0)
        self.assertTrue(res["checks"]["river_water_los_clear"])

        # Verify line_of_walk over bridge vs blocked water
        terrain, locs, loc_defs = map_decoder.build_synthetic_lumbridge_fixture()
        col = map_decoder.build_collision_result(terrain, locs, loc_defs=loc_defs, plane=0)
        self.assertTrue(map_decoder.has_line_of_walk(col.tile_map, (28, 32), (34, 32)))
        self.assertFalse(map_decoder.has_line_of_walk(col.tile_map, (28, 50), (34, 50)))

    def test_collision_and_low_parity_with_c11_spec(self) -> None:
        CF = map_decoder.OSRSCollisionFlag

        # (a) Same-tile line_of_walk returns True even on a blocked tile
        tm = map_decoder.TileMap(8, 8)
        tm.add_flag(4, 4, CF.LOC)
        self.assertTrue(map_decoder.has_line_of_walk(tm, (4, 4), (4, 4)))

        # (b) Exact 16.16 DDA L-path: (2,2)->(3,3) is Y-major (ady >= adx), so it steps
        #     (2,2)->(2,3)->(3,3); blocking (3,2) alone must NOT block LoW, whereas blocking
        #     (2,3) MUST block LoW.
        tm_low = map_decoder.TileMap(8, 8)
        tm_low.add_flag(3, 2, CF.LOC)
        self.assertTrue(map_decoder.has_line_of_walk(tm_low, (2, 2), (3, 3)))
        tm_low2 = map_decoder.TileMap(8, 8)
        tm_low2.add_flag(2, 3, CF.LOC)
        self.assertFalse(map_decoder.has_line_of_walk(tm_low2, (2, 2), (3, 3)))

        # (c) Diagonal can_step checks single-sided intermediate-tile edge walls on all 4 diagonals
        for (dx, dy, adj_x_pos, adj_x_flag, adj_y_pos, adj_y_flag) in (
            (1, 1, (3, 2), CF.W_N, (2, 3), CF.W_E),    # NE
            (-1, 1, (1, 2), CF.W_N, (2, 3), CF.W_W),   # NW
            (1, -1, (3, 2), CF.W_S, (2, 1), CF.W_E),   # SE
            (-1, -1, (1, 2), CF.W_S, (2, 1), CF.W_W),  # SW
        ):
            t1 = map_decoder.TileMap(8, 8)
            t1.add_flag(*adj_x_pos, adj_x_flag)
            self.assertFalse(t1.can_step(2, 2, dx, dy, is_npc=False))
            self.assertFalse(t1.can_step(2, 2, dx, dy, is_npc=True))

            t2 = map_decoder.TileMap(8, 8)
            t2.add_flag(*adj_y_pos, adj_y_flag)
            self.assertFalse(t2.can_step(2, 2, dx, dy, is_npc=False))
            self.assertFalse(t2.can_step(2, 2, dx, dy, is_npc=True))


class TestArchive7Models(unittest.TestCase):
    """Archive 7 3D model decoders (legacy, new_v1, extended_v2, skeletal_v3) & OBJ export."""

    def test_all_four_model_formats_and_obj_export(self) -> None:
        res = model_decoder.run_mock()
        self.assertEqual(res["errors"], 0)
        self.assertEqual(res["formats_tested"], 4)
        for fmt in (
            model_decoder.FORMAT_LEGACY,
            model_decoder.FORMAT_NEW_V1,
            model_decoder.FORMAT_EXTENDED_V2,
            model_decoder.FORMAT_SKELETAL_V3,
        ):
            self.assertIn(fmt, res["format_results"])
            self.assertGreater(res["format_results"][fmt]["vertices"], 0)
            self.assertGreater(res["format_results"][fmt]["faces"], 0)

        m = model_decoder.build_mock_cube(99, model_decoder.FORMAT_SKELETAL_V3)
        raw = model_decoder.encode_model(m)
        dec = model_decoder.decode_model(raw, model_id=99)
        self.assertEqual(dec.format_version, model_decoder.FORMAT_SKELETAL_V3)
        self.assertEqual(dec.vertices, m.vertices)
        self.assertEqual(dec.faces, m.faces)
        obj = dec.to_wavefront_obj()
        self.assertIn("v ", obj)
        self.assertIn("f ", obj)


class TestArchive12CS2(unittest.TestCase):
    """Archive 12 CS2 exact wire widths, indexer, and symbolic stack decompiler."""

    def test_exact_cs2_operand_widths(self) -> None:
        for op in (21, 38, 39, 62, 63):
            self.assertEqual(js5_cs2.operand_kind_for_opcode(op), js5_cs2.OP_BYTE)
            self.assertEqual(cs2_indexer.operand_kind_b243(op), js5_cs2.OP_BYTE)
        self.assertEqual(js5_cs2.operand_kind_for_opcode(3), js5_cs2.OP_STRING)
        self.assertEqual(cs2_indexer.operand_kind_b243(3), js5_cs2.OP_STRING)
        self.assertEqual(js5_cs2.operand_kind_for_opcode(61), js5_cs2.OP_LONG)
        self.assertEqual(cs2_indexer.operand_kind_b243(61), js5_cs2.OP_LONG)
        for op in (0, 1, 2, 6, 25, 27, 40, 60):
            self.assertEqual(js5_cs2.operand_kind_for_opcode(op), js5_cs2.OP_INT)
            self.assertEqual(cs2_indexer.operand_kind_b243(op), js5_cs2.OP_INT)
        for op in (100, 200, 2003, 4000):
            self.assertEqual(js5_cs2.operand_kind_for_opcode(op), js5_cs2.OP_BYTE)
            self.assertEqual(cs2_indexer.operand_kind_b243(op), js5_cs2.OP_BYTE)

    def test_cs2_16byte_footer_wire_roundtrip_and_disassembly(self) -> None:
        insns = [
            (0, 42),
            (3, "lumbridge"),
            (61, 10**12),
            (62, 0),
            (63, 0),
            (39, 0),
            (39, 0),
            (60, 0),
            (0, 100),
            (6, 2),
            (0, 200),
            (4000, 0),
            (21, 0),
        ]
        raw = js5_cs2.encode_cs2_script(
            insns,
            name="demo_wire",
            local_int_count=2,
            local_obj_count=1,
            local_long_count=1,
            int_arg_count=1,
            switch_tables=[{42: 2, 7: 4}],
            header_format="modern_16",
        )
        script = js5_cs2.decode_cs2_script(raw)
        self.assertEqual(script.header_format, "modern_16")
        self.assertEqual(script.instruction_count, len(insns))
        self.assertEqual(script.instructions[2].operand, 10**12)
        self.assertEqual(script.instructions[3].mnemonic, "POP_LONG_DISCARD")
        self.assertEqual(script.instructions[4].mnemonic, "PUSH_CONST_NULL")
        self.assertEqual(script.branch_targets, [10, 12])
        self.assertTrue(script.stack_summary.known_only)
        dis = js5_cs2.disassemble_cs2(script)
        self.assertIn("PUSH_CONST_LONG", dis)
        self.assertIn("POP_LONG_DISCARD", dis)
        self.assertIn("PUSH_CONST_NULL", dis)

    def test_cs2_indexer_mock_sqlite_in_tempdir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frs_cs2_idx_") as td:
            db_path = Path(td) / "cs2_mock.sqlite"
            res = cs2_indexer.run_mock_mode(db_path=db_path)
            scripts_stats = res["stats"]["scripts"]
            self.assertEqual(scripts_stats["decode_errors"], 0)
            self.assertEqual(scripts_stats["decoded_ok"], 3)
            self.assertEqual(scripts_stats["stub_placeholder"], 1)
            vb_q = res["sample_queries"]["varbit_4104"]
            self.assertIn(100, [r["script_id"] for r in vb_q["refs"]])
            iface_q = res["sample_queries"]["interface_541"]
            self.assertIn(100, [r["script_id"] for r in iface_q["widget_refs"]])

    def test_cs2_symbolic_decompiler_mock_and_pseudocode(self) -> None:
        res = cs2_decompiler.run_mock()
        self.assertTrue(res["all_ok"])
        self.assertGreaterEqual(len(res["scripts"]), 3)

        # Direct symbolic decompile check with opcode 61 (int64) and 62 (POP_LONG_DISCARD)
        payload = js5_cs2.encode_cs2_script(
            [
                (25, 4397),
                (0, 2),
                (8, 2),
                (61, 9000000000),
                (62, 0),
                (0, 1),
                (21, 0),
            ],
            name="ge_guard_test",
            local_int_count=0,
            local_long_count=0,
        )
        dec = cs2_decompiler.decompile_cs2_script(payload, script_id=777)
        self.assertTrue(dec.decompile_ok)
        self.assertIn(4397, dec.varbit_reads)
        code = cs2_decompiler.render_pseudocode(dec)
        self.assertIn("script_777", code)
        self.assertIn("varbit[4397]", code)


class TestPackageIntegrationAndHygiene(unittest.TestCase):
    """Unified self-test, CLI offline defaults, and pure-stdlib hygiene."""

    def test_run_decoders_self_test_passes(self) -> None:
        r = run_decoders_self_test()
        self.assertTrue(r["pass"], r)
        self.assertEqual(r["mock_mode"], 1)
        expected_checks = {
            "js5_and_sqlcache",
            "archive_2_configs",
            "archive_3_interfaces",
            "archive_5_maps_and_collision",
            "archive_7_models",
            "archive_12_cs2_index",
            "archive_12_cs2_decompile",
        }
        self.assertEqual(set(r["checks"].keys()), expected_checks)
        for name, detail in r["checks"].items():
            self.assertTrue(detail["pass"], f"Self-test check failed: {name}: {detail}")

    def test_cli_entrypoints_default_to_offline_mock_mode(self) -> None:
        for mod in (
            js5_cs2,
            config_decoder,
            interface_decoder,
            map_decoder,
            model_decoder,
            cs2_indexer,
            cs2_decompiler,
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = mod.main([])
            self.assertEqual(rc, 0, f"{mod.__name__}.main([]) returned {rc}")
            parsed = json.loads(buf.getvalue())
            self.assertIsInstance(parsed, dict)

    def test_pure_stdlib_imports_only(self) -> None:
        decoders_dir = Path(__file__).resolve().parent.parent
        allowed_local = {
            "decoders",
            "js5_cs2",
            "openrs2_io",
            "config_decoder",
            "interface_decoder",
            "map_decoder",
            "model_decoder",
            "cs2_indexer",
            "cs2_decompiler",
        }
        stdlib = set(sys.stdlib_module_names)
        for py_file in sorted(decoders_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertIn(
                            top,
                            stdlib | allowed_local,
                            f"Non-stdlib import {top!r} in {py_file.name}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        top = node.module.split(".")[0]
                        self.assertIn(
                            top,
                            stdlib | allowed_local,
                            f"Non-stdlib from-import {top!r} in {py_file.name}",
                        )


if __name__ == "__main__":
    unittest.main()
