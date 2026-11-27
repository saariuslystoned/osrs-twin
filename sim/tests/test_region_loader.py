"""Unit tests for v0.2 C11 bulk collision-map API and OpenRS2 region loader."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sqlite3
import tempfile
import unittest

import sim
from sim._c_kernel import c_kernel_available, load_c_kernel
from sim.pathfinding import (
    CollisionFlag,
    has_line_of_sight,
    osrs_bfs_path,
)
from sim.region_loader import (
    REGION_SIZE,
    RegionData,
    benchmark_region_pathfinding,
    build_mock_lumbridge_region,
    compute_region_stats,
    list_sqlite_regions,
    load_cluster_from_sqlite,
    load_region_from_decoder,
    load_region_from_sqlite,
    load_region_into_c_colmap,
    load_region_into_tilemap,
    run_region_loader_self_test,
)


def _create_fixture_db(
    db_path: Path,
    entries: list[tuple[RegionData, int, int]],
) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE regions (
                region_key TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                cluster TEXT NOT NULL,
                region_x INTEGER NOT NULL,
                region_z INTEGER NOT NULL,
                plane INTEGER NOT NULL
            );
            CREATE TABLE tiles (
                region_key TEXT NOT NULL,
                x INTEGER NOT NULL,
                y INTEGER NOT NULL,
                native_flags INTEGER NOT NULL,
                PRIMARY KEY (region_key, x, y)
            );
            """
        )
        for region, rx, rz in entries:
            conn.execute(
                "INSERT INTO regions VALUES (?, ?, ?, ?, ?, ?)",
                (region.region_key, region.label, region.cluster, rx, rz, region.plane),
            )
            xs, ys, fs = region.to_sparse()
            conn.executemany(
                "INSERT INTO tiles VALUES (?, ?, ?, ?)",
                ((region.region_key, x, y, f) for x, y, f in zip(xs, ys, fs)),
            )
        conn.commit()
    finally:
        conn.close()


class TestC11BulkColmapAPI(unittest.TestCase):
    @unittest.skipUnless(c_kernel_available(), "C11 shared kernel not built")
    def test_dense_load_dump_and_count_matching(self) -> None:
        kernel = load_c_kernel()
        assert kernel is not None

        w, h = 8, 6
        flags = [0] * (w * h)
        # Column-major indexing: x * h + y
        flags[0 * h + 0] = int(CollisionFlag.WR_GRND)
        flags[2 * h + 3] = int(CollisionFlag.LOC | CollisionFlag.VIS_LOC)
        flags[7 * h + 5] = int(CollisionFlag.ROOF | CollisionFlag.W_N)
        flags[4 * h + 1] = int(CollisionFlag.WR_GRND | CollisionFlag.ROOF)

        with kernel.colmap(w, h) as cmap:
            self.assertEqual(cmap.load_dense(flags), 0)
            self.assertEqual(cmap.get_flags(0, 0), int(CollisionFlag.WR_GRND))
            self.assertEqual(
                cmap.get_flags(2, 3), int(CollisionFlag.LOC | CollisionFlag.VIS_LOC)
            )
            self.assertEqual(
                cmap.get_flags(7, 5), int(CollisionFlag.ROOF | CollisionFlag.W_N)
            )
            self.assertEqual(cmap.dump_dense(), flags)

            self.assertEqual(cmap.count_matching(0), 4)
            self.assertEqual(cmap.count_matching(int(CollisionFlag.WR_GRND)), 2)
            self.assertEqual(cmap.count_matching(int(CollisionFlag.ROOF)), 2)
            self.assertEqual(cmap.count_matching(int(CollisionFlag.LOC)), 1)
            self.assertEqual(cmap.count_matching(int(CollisionFlag.W_S)), 0)

    @unittest.skipUnless(c_kernel_available(), "C11 shared kernel not built")
    def test_sparse_load_clear_and_overlay(self) -> None:
        kernel = load_c_kernel()
        assert kernel is not None

        with kernel.colmap(10, 10) as cmap:
            cmap.set_flags(9, 9, int(CollisionFlag.ROOF))
            rc = cmap.load_sparse(
                [1, 2, 3],
                [4, 5, 6],
                [
                    int(CollisionFlag.WR_GRND),
                    int(CollisionFlag.LOC),
                    int(CollisionFlag.W_E),
                ],
                clear_first=True,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(cmap.get_flags(9, 9), 0)
            self.assertEqual(cmap.get_flags(1, 4), int(CollisionFlag.WR_GRND))
            self.assertEqual(cmap.get_flags(2, 5), int(CollisionFlag.LOC))
            self.assertEqual(cmap.get_flags(3, 6), int(CollisionFlag.W_E))
            self.assertEqual(cmap.count_matching(0), 3)

            # Overlay without clearing preserves prior flags
            rc2 = cmap.load_sparse(
                [9],
                [9],
                [int(CollisionFlag.VIS_LOC)],
                clear_first=False,
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(cmap.get_flags(1, 4), int(CollisionFlag.WR_GRND))
            self.assertEqual(cmap.get_flags(9, 9), int(CollisionFlag.VIS_LOC))
            self.assertEqual(cmap.count_matching(0), 4)

            # count=0 with clear_first=True clears cleanly
            self.assertEqual(cmap.load_sparse([], [], [], clear_first=True), 0)
            self.assertEqual(cmap.count_matching(0), 0)

    @unittest.skipUnless(c_kernel_available(), "C11 shared kernel not built")
    def test_c11_bulk_error_handling(self) -> None:
        kernel = load_c_kernel()
        assert kernel is not None
        lib = kernel.lib

        # NULL map checks
        dummy_u32 = (ctypes.c_uint32 * 4)(1, 2, 3, 4)
        dummy_u16 = (ctypes.c_uint16 * 1)(0)
        self.assertEqual(lib.frs_colmap_load_dense(None, dummy_u32, 4), -1)
        self.assertEqual(lib.frs_colmap_dump_dense(None, dummy_u32, 4), -1)
        self.assertEqual(
            lib.frs_colmap_load_sparse(None, dummy_u16, dummy_u16, dummy_u32, 1, 1), -1
        )
        self.assertEqual(lib.frs_colmap_count_matching(None, 0), 0)

        with kernel.colmap(4, 4) as cmap:
            # Count mismatch & NULL buffer checks
            self.assertEqual(cmap.load_dense([0] * 15), -1)
            self.assertEqual(cmap.load_dense([0] * 17), -1)
            self.assertEqual(cmap.load_dense([]), -1)
            self.assertEqual(lib.frs_colmap_load_dense(cmap._ptr, None, 16), -1)
            self.assertEqual(lib.frs_colmap_dump_dense(cmap._ptr, None, 16), -1)
            self.assertEqual(lib.frs_colmap_dump_dense(cmap._ptr, dummy_u32, 4), -1)

            # Sparse NULL pointers when count > 0
            self.assertEqual(
                lib.frs_colmap_load_sparse(cmap._ptr, None, dummy_u16, dummy_u32, 1, 0),
                -1,
            )
            self.assertEqual(
                lib.frs_colmap_load_sparse(cmap._ptr, dummy_u16, None, dummy_u32, 1, 0),
                -1,
            )
            self.assertEqual(
                lib.frs_colmap_load_sparse(cmap._ptr, dummy_u16, dummy_u16, None, 1, 0),
                -1,
            )

            # Sparse OOB leaves existing map untouched (atomic validation)
            cmap.set_flags(1, 1, int(CollisionFlag.LOC))
            self.assertEqual(
                cmap.load_sparse([1, 4], [1, 0], [0, int(CollisionFlag.ROOF)], clear_first=True),
                -3,
            )
            self.assertEqual(
                cmap.load_sparse([0], [4], [int(CollisionFlag.ROOF)], clear_first=True),
                -3,
            )
            self.assertEqual(
                cmap.load_sparse([-1], [0], [int(CollisionFlag.ROOF)], clear_first=True),
                -3,
            )
            self.assertEqual(cmap.get_flags(1, 1), int(CollisionFlag.LOC))

            with self.assertRaises(ValueError):
                cmap.load_sparse([0, 1], [0], [1, 2])


class TestRegionLoader(unittest.TestCase):
    def test_sim_exports_region_loader(self) -> None:
        self.assertIs(sim.region_loader.RegionData, RegionData)
        self.assertIs(sim.build_mock_lumbridge_region, build_mock_lumbridge_region)

    def test_mock_lumbridge_region_semantics_and_parity(self) -> None:
        region = build_mock_lumbridge_region()
        self.assertEqual(region.width, REGION_SIZE)
        self.assertEqual(region.height, REGION_SIZE)
        self.assertEqual(region.source, "synthetic_mock")
        self.assertEqual(len(region.flags), REGION_SIZE * REGION_SIZE)

        for key in (
            "non_zero",
            "wr_grnd",
            "loc",
            "vis_loc",
            "roof",
            "cardinal_walls",
            "diagonal_walls",
            "npc_only_walkable",
        ):
            self.assertGreater(region.stats[key], 0, f"Expected non-zero stat {key}")

        tmap = load_region_into_tilemap(region)

        # River Lum water at (39, 15) blocks players, allows NPCs, allows LoS across river
        self.assertFalse(tmap.can_step_player(37, 15, 1, 0))
        self.assertTrue(tmap.can_step_npc(37, 15, 1, 0))
        self.assertTrue(has_line_of_sight(tmap, (35, 15), (43, 15)))

        # Bridge at y=31 lets players path from Lumbridge courtyard into open chicken pen
        bridge_path = osrs_bfs_path(tmap, (18, 31), (50, 40), allow_partial=False)
        self.assertGreater(len(bridge_path), 0)
        self.assertEqual(bridge_path[-1], (50, 40))

        # Chicken pen fence blocks direct walk from south but keeps LoS clear
        self.assertFalse(tmap.can_step_player(50, 33, 0, 1))
        self.assertTrue(has_line_of_sight(tmap, (50, 32), (50, 38)))

        # Benchmark & verify 100% C11 vs Python parity on 100 sampled pairs
        bench = benchmark_region_pathfinding(region, num_pairs=100, seed=42)
        self.assertTrue(bench["parity_ok"])
        self.assertEqual(bench["bfs_mismatches"], 0)
        self.assertEqual(bench["los_mismatches"], 0)
        self.assertEqual(bench["low_mismatches"], 0)
        if c_kernel_available():
            self.assertTrue(bench["c_kernel_available"])
            self.assertEqual(bench["c_non_zero_count"], region.stats["non_zero"])
            self.assertGreater(bench["c_bfs_pairs_per_sec"], 0.0)
            self.assertGreater(bench["c_los_rays_per_sec"], 0.0)

    def test_sqlite_single_region_and_cluster_stitching(self) -> None:
        base = build_mock_lumbridge_region()

        # Build 3 neighboring synthetic regions forming a 2x2 grid: (50,50), (51,50), (50,51), (51,51)
        def _make_neighbor(key: str, label: str, marker_tile: tuple[int, int], flag: int) -> RegionData:
            flags = [0] * (REGION_SIZE * REGION_SIZE)
            flags[marker_tile[0] * REGION_SIZE + marker_tile[1]] = flag
            return RegionData(
                region_key=key,
                label=label,
                cluster="lumbridge",
                width=REGION_SIZE,
                height=REGION_SIZE,
                plane=0,
                flags=flags,
                source="synthetic_mock",
                stats=compute_region_stats(flags),
            )

        east = _make_neighbor("51_50", "lumbridge_east", (2, 31), int(CollisionFlag.LOC))
        north = _make_neighbor("50_51", "lumbridge_north", (10, 4), int(CollisionFlag.ROOF))
        ne = _make_neighbor("51_51", "lumbridge_ne", (5, 5), int(CollisionFlag.WR_GRND))

        with tempfile.TemporaryDirectory(prefix="frs_sqlite_test_") as tmpdir:
            db_path = Path(tmpdir) / "test_cache.sqlite"
            _create_fixture_db(
                db_path,
                [
                    (base, 50, 50),
                    (east, 51, 50),
                    (north, 50, 51),
                    (ne, 51, 51),
                ],
            )

            listed = list_sqlite_regions(db_path)
            self.assertEqual(len(listed), 4)
            self.assertEqual({r["region_key"] for r in listed}, {"50_50", "51_50", "50_51", "51_51"})

            # Load by region_key and by label (case-insensitive)
            by_key = load_region_from_sqlite(db_path, "50_50")
            by_label = load_region_from_sqlite(db_path, "LUMBRIDGE_MOCK")
            self.assertEqual(by_key.source, "sqlite_cache")
            self.assertEqual(by_key.flags, base.flags)
            self.assertEqual(by_label.flags, base.flags)
            self.assertEqual(by_key.stats, base.stats)

            with self.assertRaises(KeyError):
                load_region_from_sqlite(db_path, "99_99")
            with self.assertRaises(FileNotFoundError):
                list_sqlite_regions(Path(tmpdir) / "missing.sqlite")

            # Stitch 2x2 cluster -> 128x128
            stitched = load_cluster_from_sqlite(db_path, ["50_50", "51_50", "50_51", "51_51"])
            self.assertEqual(stitched.width, 128)
            self.assertEqual(stitched.height, 128)
            self.assertEqual(stitched.get_flags(39, 15), int(CollisionFlag.WR_GRND))
            self.assertEqual(stitched.get_flags(64 + 2, 31), int(CollisionFlag.LOC))
            self.assertEqual(stitched.get_flags(10, 64 + 4), int(CollisionFlag.ROOF))
            self.assertEqual(stitched.get_flags(64 + 5, 64 + 5), int(CollisionFlag.WR_GRND))

            # Stitch by cluster name string matches same 128x128 grid
            by_cluster = load_cluster_from_sqlite(db_path, "lumbridge")
            self.assertEqual(by_cluster.flags, stitched.flags)

            # Verify C11 bulk load + cross-region-boundary BFS parity on stitched 128x128 map
            if c_kernel_available():
                kernel = load_c_kernel()
                assert kernel is not None
                tmap = load_region_into_tilemap(stitched)
                with kernel.colmap(stitched.width, stitched.height) as cmap:
                    load_region_into_c_colmap(stitched, cmap)
                    self.assertEqual(cmap.dump_dense(), stitched.flags)
                    self.assertEqual(cmap.count_matching(0), stitched.stats["non_zero"])
                    # Path crosses from 50_50 (60, 31) into 51_50 (68, 31) around solid at (66, 31)
                    c_path = cmap.bfs_path((60, 31), (68, 31), allow_partial=False)
                    py_path = osrs_bfs_path(tmap, (60, 31), (68, 31), allow_partial=False)
                    self.assertEqual(c_path, py_path)
                    self.assertGreater(len(c_path), 0)
                    self.assertEqual(c_path[-1], (68, 31))

    def test_decoder_bridge_to_region_and_c11(self) -> None:
        from decoders import map_decoder

        terrain, locs, loc_defs = map_decoder.build_synthetic_lumbridge_fixture()
        result = map_decoder.build_collision_result(terrain, locs, loc_defs=loc_defs, plane=0)

        # Bridge from CollisionBuildResult AND directly from map_decoder.TileMap
        reg_from_res = load_region_from_decoder(result, region_key="50_50", label="dec_res")
        reg_from_tm = load_region_from_decoder(result.tile_map, region_key="50_50", label="dec_tm")

        self.assertEqual(reg_from_res.source, "openrs2_archive5")
        self.assertEqual(reg_from_res.flags, reg_from_tm.flags)
        self.assertEqual(reg_from_res.stats["non_zero"], reg_from_tm.stats["non_zero"])
        self.assertGreater(reg_from_res.stats["wr_grnd"], 0)
        self.assertGreater(reg_from_res.stats["loc"], 0)

        if c_kernel_available():
            kernel = load_c_kernel()
            assert kernel is not None
            with kernel.colmap(REGION_SIZE, REGION_SIZE) as cmap:
                load_region_from_decoder(result, cmap=cmap)
                self.assertEqual(cmap.dump_dense(), reg_from_res.flags)
                # Bridge crossing at y=32 works in C11 exactly as in map_decoder
                c_path = cmap.bfs_path((28, 32), (34, 32), allow_partial=False)
                self.assertGreater(len(c_path), 0)
                self.assertEqual(c_path[-1], (34, 32))
                # Water LoS clear in C11
                self.assertTrue(cmap.line_of_sight(28, 50, 34, 50))

    def test_self_test_entrypoint(self) -> None:
        report = run_region_loader_self_test()
        self.assertTrue(report["ok"], f"Self-test failed: {report}")
        self.assertTrue(report["sqlite_roundtrip_ok"])
        self.assertTrue(report["c_cluster_roundtrip_ok"])
        self.assertTrue(report["decoder_bridge_ok"])


if __name__ == "__main__":
    unittest.main()
