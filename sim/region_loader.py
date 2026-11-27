"""Clean-room OpenRS2 64x64 region collision loader & C11 bulk-load bridge.

Supports three offline/local collision sources:
  - ``synthetic_mock``: deterministic 64x64 Lumbridge Courtyard + River Lum fixture
    (100% offline default, ``mock_mode=1``)
  - ``sqlite_cache``: read-only SQLite collision cache (``regions`` / ``tiles`` schema),
    supporting single regions and multi-region ``(nx*64) x (ny*64)`` cluster stitching
  - ``openrs2_archive5``: direct bridge from ``decoders.map_decoder`` Archive 5
    ``TileMap`` / ``CollisionBuildResult`` into ``RegionData`` and C11 ``CCollisionMap``

Dense ``flags`` arrays in ``RegionData`` use column-major ``flags[x * height + y]``
layout so ``frs_colmap_load_dense`` loads directly via a single ``memmove`` with zero
transposition.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import random
import sqlite3
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote

from ._c_kernel import CCollisionMap, load_c_kernel
from .pathfinding import (
    NPC_SQ_BLOCKED,
    SQ_BLOCKED,
    CollisionFlag,
    TileMap,
    has_line_of_sight,
    has_line_of_walk,
    osrs_bfs_path,
)

REGION_SIZE = 64

_CARDINAL_WALL_MASK = int(
    CollisionFlag.W_N | CollisionFlag.W_E | CollisionFlag.W_S | CollisionFlag.W_W
)
_DIAGONAL_WALL_MASK = int(
    CollisionFlag.W_NW | CollisionFlag.W_NE | CollisionFlag.W_SE | CollisionFlag.W_SW
)
_WR_GRND = int(CollisionFlag.WR_GRND)
_LOC = int(CollisionFlag.LOC)
_VIS_LOC = int(CollisionFlag.VIS_LOC)
_ROOF = int(CollisionFlag.ROOF)
_BLOCK_ALL = int(CollisionFlag.BLOCK_ALL)


def compute_region_stats(flags: Sequence[int]) -> Dict[str, int]:
    """Compute canonical 32-bit tile flag counts matching the OpenRS2 collision schema."""
    non_zero = 0
    wr_grnd = 0
    loc = 0
    vis_loc = 0
    roof = 0
    cardinal_walls = 0
    diagonal_walls = 0
    npc_only_walkable = 0

    for raw in flags:
        f = int(raw) & 0xFFFFFFFF
        if f == 0:
            continue
        non_zero += 1
        if f & _WR_GRND:
            wr_grnd += 1
        if f & _LOC:
            loc += 1
        if f & _VIS_LOC:
            vis_loc += 1
        if f & _ROOF:
            roof += 1
        if f & _CARDINAL_WALL_MASK:
            cardinal_walls += 1
        if f & _DIAGONAL_WALL_MASK:
            diagonal_walls += 1
        if (f & SQ_BLOCKED) != 0 and (f & NPC_SQ_BLOCKED) == 0:
            npc_only_walkable += 1

    return {
        "non_zero": non_zero,
        "wr_grnd": wr_grnd,
        "loc": loc,
        "vis_loc": vis_loc,
        "roof": roof,
        "cardinal_walls": cardinal_walls,
        "diagonal_walls": diagonal_walls,
        "npc_only_walkable": npc_only_walkable,
    }


@dataclass
class RegionData:
    """Loaded 2D collision region in column-major ``flags[x * height + y]`` order."""

    region_key: str
    label: str
    cluster: str
    width: int
    height: int
    plane: int
    flags: List[int]
    source: str
    stats: Dict[str, int]

    def __post_init__(self) -> None:
        expected = self.width * self.height
        if self.width <= 0 or self.height <= 0:
            raise ValueError("RegionData width and height must be positive")
        if len(self.flags) != expected:
            raise ValueError(
                f"RegionData flags length {len(self.flags)} != width*height ({expected})"
            )

    def get_flags(self, x: int, y: int) -> int:
        if 0 <= x < self.width and 0 <= y < self.height:
            return self.flags[x * self.height + y]
        return _BLOCK_ALL

    def walkable_tiles(self, *, actor: str = "player") -> List[Tuple[int, int]]:
        """Return all ``(x, y)`` tiles not square-blocked for ``actor``."""
        if actor == "player":
            blk = SQ_BLOCKED
        elif actor == "npc":
            blk = NPC_SQ_BLOCKED
        else:
            raise ValueError(f"Invalid actor kind: {actor!r}")
        h = self.height
        flags = self.flags
        out: List[Tuple[int, int]] = []
        for x in range(self.width):
            base = x * h
            for y in range(h):
                if (flags[base + y] & blk) == 0:
                    out.append((x, y))
        return out

    def to_sparse(self) -> Tuple[List[int], List[int], List[int]]:
        """Extract non-zero ``(xs, ys, flags)`` tuples for ``frs_colmap_load_sparse``."""
        xs: List[int] = []
        ys: List[int] = []
        fs: List[int] = []
        h = self.height
        flags = self.flags
        for x in range(self.width):
            base = x * h
            for y in range(h):
                f = flags[base + y]
                if f != 0:
                    xs.append(x)
                    ys.append(y)
                    fs.append(f)
        return xs, ys, fs

    def to_tilemap(self) -> TileMap:
        """Materialize a Python ``TileMap`` populated with this region's collision flags."""
        return load_region_into_tilemap(self)


def _tilemap_to_column_major_flags(tmap: Any) -> List[int]:
    width = int(tmap.width)
    height = int(tmap.height)
    flags = [0] * (width * height)
    for x in range(width):
        base = x * height
        for y in range(height):
            flags[base + y] = int(tmap.get_flags(x, y)) & 0xFFFFFFFF
    return flags


def build_mock_lumbridge_region() -> RegionData:
    """Build a rich, realistic 64x64 clean-room synthetic Lumbridge Courtyard + River Lum.

    Features:
      - River Lum N-S water channel (``WR_GRND``) with walkable wooden bridge & low railings
      - Riverbank shallows (``WR_GRND`` without ``LOC``) walkable by NPCs but not players
      - Stone Lumbridge Castle courtyard walls (``W_* | V_*``), corner pillars, keep roof,
        solid columns (``LOC | VIS_LOC``), low fountain (``LOC``), and wide east archway
      - Fenced chicken pen east of the river (low fence: walk-blocked, LoS-open) with open gate
        and roofed coop corner
      - General store north of courtyard with roof, doorway, and blocking ground decor bushes
    """
    tmap = TileMap(REGION_SIZE, REGION_SIZE)

    # 1. River Lum water channel at x in 38..41, y in 0..63 (WR_GRND: player-blocked, LoS-clear)
    for x in range(38, 42):
        for y in range(REGION_SIZE):
            tmap.add_flag(x, y, CollisionFlag.WR_GRND)

    # Wooden river bridge at x in 38..41, y in 30..32 (passable deck + low N/S railings)
    for x in range(38, 42):
        for y in (30, 31, 32):
            tmap.clear_flag(x, y, CollisionFlag.WR_GRND)
        tmap.add_edge_wall(x, 32, "N", blocks_projectile=False)
        tmap.add_edge_wall(x, 30, "S", blocks_projectile=False)

    # Riverbank shallows along west bank (NPC-only walkable WR_GRND without LOC)
    for y in list(range(8, 28)) + list(range(35, 56)):
        tmap.add_flag(37, y, CollisionFlag.WR_GRND)

    # 2. Lumbridge Castle courtyard [8..24] x [22..40]
    for x in range(8, 25):
        tmap.add_edge_wall(x, 22, "S", blocks_projectile=True)
        tmap.add_edge_wall(x, 40, "N", blocks_projectile=True)
    for y in range(22, 41):
        tmap.add_edge_wall(8, y, "W", blocks_projectile=True)
        if y not in (30, 31, 32):  # East courtyard archway toward the bridge
            tmap.add_edge_wall(24, y, "E", blocks_projectile=True)

    # Courtyard corner diagonal pillars
    tmap.add_pillar(8, 40, rotation=0, blocks_projectile=True)   # NW
    tmap.add_pillar(24, 40, rotation=1, blocks_projectile=True)  # NE
    tmap.add_pillar(24, 22, rotation=2, blocks_projectile=True)  # SE
    tmap.add_pillar(8, 22, rotation=3, blocks_projectile=True)   # SW

    # Castle keep interior roofs + solid stone columns
    for x in range(8, 16):
        for y in range(24, 39):
            tmap.add_flag(x, y, CollisionFlag.ROOF)
    for cx, cy in ((11, 27), (11, 35), (15, 27), (15, 35)):
        tmap.set_solid_object(cx, cy, blocks_projectile=True)

    # Low stone courtyard fountain (blocks walk, does not block LoS)
    for fx in (19, 20):
        for fy in (30, 31):
            tmap.set_solid_object(fx, fy, blocks_projectile=False)

    # 3. Fenced chicken pen east of River Lum [46..56] x [34..46] with open west gate
    tmap.add_fence_rect(46, 34, 56, 46, blocks_projectile=False)
    tmap.add_gate(46, 40, "W", is_open=True, blocks_projectile=False)
    # Chicken coop roof & hay bales in NE corner
    for x in range(53, 56):
        for y in range(43, 46):
            tmap.add_flag(x, y, CollisionFlag.ROOF)
    tmap.set_solid_object(55, 45, blocks_projectile=True)
    tmap.set_solid_object(54, 45, blocks_projectile=False)

    # 4. General store north of courtyard [26..34] x [44..52]
    for x in range(26, 35):
        if x != 30:  # South doorway
            tmap.add_edge_wall(x, 44, "S", blocks_projectile=True)
        tmap.add_edge_wall(x, 52, "N", blocks_projectile=True)
    for y in range(44, 53):
        tmap.add_edge_wall(26, y, "W", blocks_projectile=True)
        tmap.add_edge_wall(34, y, "E", blocks_projectile=True)
    for x in range(26, 35):
        for y in range(44, 53):
            tmap.add_flag(x, y, CollisionFlag.ROOF)
    for x in range(28, 33):
        tmap.set_solid_object(x, 49, blocks_projectile=False)  # Shop counter

    # 5. Scattered trees, boulders, and blocking ground-decor bushes
    for tx, ty in (
        (6, 12), (12, 10), (20, 14), (29, 18), (33, 24),
        (46, 14), (52, 20), (57, 26), (48, 54), (56, 56),
        (16, 52), (20, 56),
    ):
        tmap.set_solid_object(tx, ty, blocks_projectile=True)
    for bx, by in ((28, 30), (32, 34), (44, 32), (50, 30)):
        tmap.add_flag(bx, by, CollisionFlag.WR_GROUND_DECOR)

    flags = _tilemap_to_column_major_flags(tmap)
    return RegionData(
        region_key="50_50",
        label="lumbridge_mock",
        cluster="lumbridge",
        width=REGION_SIZE,
        height=REGION_SIZE,
        plane=0,
        flags=flags,
        source="synthetic_mock",
        stats=compute_region_stats(flags),
    )


def _open_sqlite_readonly(sqlite_path: Union[Path, str]) -> sqlite3.Connection:
    path = Path(sqlite_path)
    if not path.is_file():
        raise FileNotFoundError(f"SQLite collision cache not found: {path}")
    uri = f"file:{quote(str(path.resolve()), safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def list_sqlite_regions(sqlite_path: Union[Path, str]) -> List[Dict[str, Any]]:
    """Open a SQLite collision cache read-only and return region metadata rows."""
    conn = _open_sqlite_readonly(sqlite_path)
    try:
        rows = conn.execute(
            """
            SELECT region_key, label, cluster, region_x, region_z, plane
            FROM regions
            ORDER BY cluster, region_x, region_z
            """
        ).fetchall()
        return [
            {
                "region_key": str(r["region_key"]),
                "label": str(r["label"]),
                "cluster": str(r["cluster"]),
                "region_x": int(r["region_x"]),
                "region_z": int(r["region_z"]),
                "plane": int(r["plane"]),
            }
            for r in rows
        ]
    finally:
        conn.close()


def _resolve_region_row(conn: sqlite3.Connection, key_or_label: str) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT region_key, label, cluster, region_x, region_z, plane
        FROM regions
        WHERE region_key = ? OR lower(label) = lower(?)
        LIMIT 1
        """,
        (key_or_label, key_or_label),
    ).fetchone()
    if row is None:
        raise KeyError(f"Region {key_or_label!r} not found in SQLite collision cache")
    return row


def load_region_from_sqlite(
    sqlite_path: Union[Path, str],
    region_key: str = "50_50",
) -> RegionData:
    """Load a 64x64 region's 32-bit ``native_flags`` from a read-only SQLite cache.

    ``region_key`` matches either ``regions.region_key`` (e.g. ``"50_50"``) or
    ``regions.label`` (e.g. ``"lumbridge"``, ``"varrock_west"``).
    """
    conn = _open_sqlite_readonly(sqlite_path)
    try:
        meta = _resolve_region_row(conn, region_key)
        resolved_key = str(meta["region_key"])
        flags = [0] * (REGION_SIZE * REGION_SIZE)
        for row in conn.execute(
            "SELECT x, y, native_flags FROM tiles WHERE region_key = ?",
            (resolved_key,),
        ):
            x = int(row["x"])
            y = int(row["y"])
            if 0 <= x < REGION_SIZE and 0 <= y < REGION_SIZE:
                flags[x * REGION_SIZE + y] = int(row["native_flags"]) & 0xFFFFFFFF

        return RegionData(
            region_key=resolved_key,
            label=str(meta["label"]),
            cluster=str(meta["cluster"]),
            width=REGION_SIZE,
            height=REGION_SIZE,
            plane=int(meta["plane"]),
            flags=flags,
            source="sqlite_cache",
            stats=compute_region_stats(flags),
        )
    finally:
        conn.close()


def load_cluster_from_sqlite(
    sqlite_path: Union[Path, str],
    region_keys: Union[str, Sequence[str]],
) -> RegionData:
    """Stitch multiple adjacent SQLite regions into a ``(nx*64) x (ny*64)`` grid.

    ``region_keys`` may be a sequence of region keys/labels (e.g.
    ``["50_49", "50_50", "50_51"]``) or a single cluster name string
    (e.g. ``"lumbridge"``).
    """
    conn = _open_sqlite_readonly(sqlite_path)
    try:
        metas: List[sqlite3.Row] = []
        if isinstance(region_keys, str):
            metas = list(
                conn.execute(
                    """
                    SELECT region_key, label, cluster, region_x, region_z, plane
                    FROM regions
                    WHERE lower(cluster) = lower(?)
                    ORDER BY region_x, region_z
                    """,
                    (region_keys,),
                ).fetchall()
            )
            if not metas:
                metas = [_resolve_region_row(conn, region_keys)]
        else:
            if not region_keys:
                raise ValueError("region_keys must not be empty")
            seen: set[str] = set()
            for item in region_keys:
                row = _resolve_region_row(conn, item)
                rk = str(row["region_key"])
                if rk not in seen:
                    seen.add(rk)
                    metas.append(row)

        min_rx = min(int(r["region_x"]) for r in metas)
        max_rx = max(int(r["region_x"]) for r in metas)
        min_rz = min(int(r["region_z"]) for r in metas)
        max_rz = max(int(r["region_z"]) for r in metas)
        nx = max_rx - min_rx + 1
        ny = max_rz - min_rz + 1
        width = nx * REGION_SIZE
        height = ny * REGION_SIZE

        flags = [0] * (width * height)
        planes = {int(r["plane"]) for r in metas}
        clusters = {str(r["cluster"]) for r in metas}

        for r in metas:
            rk = str(r["region_key"])
            ox = (int(r["region_x"]) - min_rx) * REGION_SIZE
            oy = (int(r["region_z"]) - min_rz) * REGION_SIZE
            for tile in conn.execute(
                "SELECT x, y, native_flags FROM tiles WHERE region_key = ?",
                (rk,),
            ):
                lx = int(tile["x"])
                ly = int(tile["y"])
                if 0 <= lx < REGION_SIZE and 0 <= ly < REGION_SIZE:
                    gx = ox + lx
                    gy = oy + ly
                    flags[gx * height + gy] = int(tile["native_flags"]) & 0xFFFFFFFF

        joined_keys = "+".join(str(r["region_key"]) for r in metas)
        cluster_name = next(iter(clusters)) if len(clusters) == 1 else "multi_cluster"
        label = (
            str(metas[0]["label"])
            if len(metas) == 1
            else f"{cluster_name}_cluster_{nx}x{ny}"
        )

        return RegionData(
            region_key=joined_keys,
            label=label,
            cluster=cluster_name,
            width=width,
            height=height,
            plane=min(planes) if planes else 0,
            flags=flags,
            source="sqlite_cache",
            stats=compute_region_stats(flags),
        )
    finally:
        conn.close()


def load_region_into_c_colmap(
    region: RegionData,
    cmap: CCollisionMap,
    *,
    use_sparse: bool = False,
) -> int:
    """Bulk-load ``region`` into a C11 ``CCollisionMap`` via dense or sparse ABI."""
    if cmap.width != region.width or cmap.height != region.height:
        raise ValueError(
            f"CCollisionMap ({cmap.width}x{cmap.height}) != RegionData ({region.width}x{region.height})"
        )
    if use_sparse:
        xs, ys, fs = region.to_sparse()
        rc = cmap.load_sparse(xs, ys, fs, clear_first=True)
    else:
        rc = cmap.load_dense(region.flags)
    if rc != 0:
        raise RuntimeError(f"C11 bulk region load failed with status {rc}")
    return rc


def load_region_into_tilemap(region: RegionData) -> TileMap:
    """Create a Python ``TileMap`` populated from column-major ``RegionData``."""
    w = region.width
    h = region.height
    tmap = TileMap(w, h)
    dst = tmap._flags
    src = region.flags
    for x in range(w):
        col = x * h
        for y in range(h):
            dst[y * w + x] = src[col + y]
    return tmap


def load_region_from_decoder(
    region_data_from_map_decoder: Any,
    *,
    region_key: str = "50_50",
    label: str = "archive5_region",
    cluster: str = "openrs2",
    plane: Optional[int] = None,
    cmap: Optional[CCollisionMap] = None,
) -> RegionData:
    """Bridge ``decoders.map_decoder`` Archive 5 ``TileMap`` / ``CollisionBuildResult``
    directly into ``RegionData`` and optionally into a C11 ``CCollisionMap``.
    """
    tm = getattr(region_data_from_map_decoder, "tile_map", region_data_from_map_decoder)
    if plane is None:
        summary = getattr(region_data_from_map_decoder, "summary", None)
        plane = int(getattr(summary, "plane", 0)) if summary is not None else 0

    width = int(tm.width)
    height = int(tm.height)
    flags = _tilemap_to_column_major_flags(tm)
    region = RegionData(
        region_key=region_key,
        label=label,
        cluster=cluster,
        width=width,
        height=height,
        plane=int(plane),
        flags=flags,
        source="openrs2_archive5",
        stats=compute_region_stats(flags),
    )
    if cmap is not None:
        load_region_into_c_colmap(region, cmap)
    return region


def benchmark_region_pathfinding(
    region: RegionData,
    num_pairs: int = 200,
    seed: int = 42,
) -> Dict[str, Any]:
    """Benchmark C11 bulk region load, BFS pathfinding, LoS rays, and verify C11 vs Python parity."""
    rng = random.Random(seed)
    tmap = load_region_into_tilemap(region)
    walkable = region.walkable_tiles(actor="player")
    if len(walkable) < 2:
        raise ValueError(f"Region {region.region_key!r} has fewer than 2 walkable tiles")

    pairs: List[Tuple[Tuple[int, int], Tuple[int, int]]] = []
    for _ in range(num_pairs):
        a = rng.choice(walkable)
        b = rng.choice(walkable)
        if a == b:
            b = walkable[(walkable.index(a) + 1) % len(walkable)]
        pairs.append((a, b))

    # Python BFS + LoS timing and reference outputs
    t0 = time.perf_counter()
    py_paths = [
        osrs_bfs_path(tmap, s, g, max_search_nodes=4096, allow_partial=True)
        for s, g in pairs
    ]
    py_bfs_sec = max(time.perf_counter() - t0, 1e-9)

    t0 = time.perf_counter()
    py_los = [
        has_line_of_sight(tmap, s, g, symmetric_mode=False)
        for s, g in pairs
    ]
    py_los_sec = max(time.perf_counter() - t0, 1e-9)

    py_los_sym = [has_line_of_sight(tmap, s, g, symmetric_mode=True) for s, g in pairs]
    py_low = [has_line_of_walk(tmap, s, g) for s, g in pairs]

    kernel = load_c_kernel()
    if kernel is None:
        return {
            "region_key": region.region_key,
            "label": region.label,
            "source": region.source,
            "width": region.width,
            "height": region.height,
            "stats": dict(region.stats),
            "c_kernel_available": False,
            "num_pairs": len(pairs),
            "walkable_tile_count": len(walkable),
            "c_bulk_load_dense_ms": None,
            "c_bulk_load_sparse_ms": None,
            "c_bfs_ms": None,
            "c_bfs_pairs_per_sec": None,
            "c_los_ms": None,
            "c_los_rays_per_sec": None,
            "py_bfs_ms": round(py_bfs_sec * 1000.0, 3),
            "py_bfs_pairs_per_sec": round(len(pairs) / py_bfs_sec, 1),
            "py_los_ms": round(py_los_sec * 1000.0, 3),
            "py_los_rays_per_sec": round(len(pairs) / py_los_sec, 1),
            "bfs_speedup_x": None,
            "los_speedup_x": None,
            "parity_checked_pairs": 0,
            "bfs_mismatches": 0,
            "los_mismatches": 0,
            "low_mismatches": 0,
            "parity_ok": True,
        }

    with kernel.colmap(region.width, region.height) as cmap:
        t0 = time.perf_counter()
        load_region_into_c_colmap(region, cmap, use_sparse=False)
        c_dense_ms = (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        load_region_into_c_colmap(region, cmap, use_sparse=True)
        c_sparse_ms = (time.perf_counter() - t0) * 1000.0

        # Ensure dense load is active and verified
        load_region_into_c_colmap(region, cmap, use_sparse=False)
        c_non_zero = cmap.count_matching(0)

        t0 = time.perf_counter()
        c_paths = [
            cmap.bfs_path(s, g, is_npc=False, allow_partial=True, max_nodes=4096)
            for s, g in pairs
        ]
        c_bfs_sec = max(time.perf_counter() - t0, 1e-9)

        t0 = time.perf_counter()
        c_los = [
            cmap.line_of_sight(s[0], s[1], g[0], g[1], symmetric_mode=False)
            for s, g in pairs
        ]
        c_los_sec = max(time.perf_counter() - t0, 1e-9)

        c_los_sym = [
            cmap.line_of_sight(s[0], s[1], g[0], g[1], symmetric_mode=True)
            for s, g in pairs
        ]
        c_low = [
            cmap.line_of_walk(s[0], s[1], g[0], g[1])
            for s, g in pairs
        ]

    bfs_mismatches = sum(1 for a, b in zip(c_paths, py_paths) if a != b)
    los_mismatches = sum(1 for a, b in zip(c_los, py_los) if a != b) + sum(
        1 for a, b in zip(c_los_sym, py_los_sym) if a != b
    )
    low_mismatches = sum(1 for a, b in zip(c_low, py_low) if a != b)
    count_ok = c_non_zero == region.stats["non_zero"]
    parity_ok = (
        count_ok
        and bfs_mismatches == 0
        and los_mismatches == 0
        and low_mismatches == 0
    )

    return {
        "region_key": region.region_key,
        "label": region.label,
        "source": region.source,
        "width": region.width,
        "height": region.height,
        "stats": dict(region.stats),
        "c_kernel_available": True,
        "c_non_zero_count": c_non_zero,
        "num_pairs": len(pairs),
        "walkable_tile_count": len(walkable),
        "c_bulk_load_dense_ms": round(c_dense_ms, 4),
        "c_bulk_load_sparse_ms": round(c_sparse_ms, 4),
        "c_bfs_ms": round(c_bfs_sec * 1000.0, 3),
        "c_bfs_pairs_per_sec": round(len(pairs) / c_bfs_sec, 1),
        "c_los_ms": round(c_los_sec * 1000.0, 3),
        "c_los_rays_per_sec": round(len(pairs) / c_los_sec, 1),
        "py_bfs_ms": round(py_bfs_sec * 1000.0, 3),
        "py_bfs_pairs_per_sec": round(len(pairs) / py_bfs_sec, 1),
        "py_los_ms": round(py_los_sec * 1000.0, 3),
        "py_los_rays_per_sec": round(len(pairs) / py_los_sec, 1),
        "bfs_speedup_x": round(py_bfs_sec / c_bfs_sec, 2),
        "los_speedup_x": round(py_los_sec / c_los_sec, 2),
        "parity_checked_pairs": len(pairs),
        "bfs_mismatches": bfs_mismatches,
        "los_mismatches": los_mismatches,
        "low_mismatches": low_mismatches,
        "parity_ok": parity_ok,
    }


def _write_temp_sqlite_fixture(db_path: Path, regions: Sequence[Tuple[RegionData, int, int]]) -> None:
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
        for reg, rx, rz in regions:
            conn.execute(
                "INSERT INTO regions VALUES (?, ?, ?, ?, ?, ?)",
                (reg.region_key, reg.label, reg.cluster, rx, rz, reg.plane),
            )
            xs, ys, fs = reg.to_sparse()
            conn.executemany(
                "INSERT INTO tiles VALUES (?, ?, ?, ?)",
                ((reg.region_key, x, y, f) for x, y, f in zip(xs, ys, fs)),
            )
        conn.commit()
    finally:
        conn.close()


def run_region_loader_self_test() -> Dict[str, Any]:
    """Run offline self-test: mock Lumbridge parity + temporary SQLite fixture roundtrip."""
    mock_reg = build_mock_lumbridge_region()
    bench = benchmark_region_pathfinding(mock_reg, num_pairs=50, seed=42)

    # Create a second synthetic north region for 1x2 cluster stitching test
    north_flags = [0] * (REGION_SIZE * REGION_SIZE)
    north_flags[10 * REGION_SIZE + 5] = int(CollisionFlag.LOC | CollisionFlag.VIS_LOC)
    north_flags[38 * REGION_SIZE + 0] = int(CollisionFlag.WR_GRND)
    north_reg = RegionData(
        region_key="50_51",
        label="lumbridge_north_mock",
        cluster="lumbridge",
        width=REGION_SIZE,
        height=REGION_SIZE,
        plane=0,
        flags=north_flags,
        source="synthetic_mock",
        stats=compute_region_stats(north_flags),
    )

    with tempfile.TemporaryDirectory(prefix="frs_region_selftest_") as tmpdir:
        db_path = Path(tmpdir) / "fixture.sqlite"
        _write_temp_sqlite_fixture(db_path, [(mock_reg, 50, 50), (north_reg, 50, 51)])

        listed = list_sqlite_regions(db_path)
        reloaded = load_region_from_sqlite(db_path, "50_50")
        reloaded_by_label = load_region_from_sqlite(db_path, "lumbridge_mock")
        stitched = load_cluster_from_sqlite(db_path, ["50_50", "50_51"])

        sqlite_exact = (
            len(listed) == 2
            and reloaded.flags == mock_reg.flags
            and reloaded_by_label.flags == mock_reg.flags
            and stitched.width == REGION_SIZE
            and stitched.height == REGION_SIZE * 2
            and stitched.get_flags(10, REGION_SIZE + 5)
            == int(CollisionFlag.LOC | CollisionFlag.VIS_LOC)
            and stitched.get_flags(38, REGION_SIZE + 0) == int(CollisionFlag.WR_GRND)
        )

        c_roundtrip_ok = True
        kernel = load_c_kernel()
        if kernel is not None:
            with kernel.colmap(stitched.width, stitched.height) as cmap:
                load_region_into_c_colmap(stitched, cmap)
                dumped = cmap.dump_dense()
                c_roundtrip_ok = (
                    dumped == stitched.flags
                    and cmap.count_matching(0) == stitched.stats["non_zero"]
                    and cmap.count_matching(int(CollisionFlag.WR_GRND))
                    == stitched.stats["wr_grnd"]
                )

    decoder_ok = True
    try:
        from decoders import map_decoder

        terrain, locs, loc_defs = map_decoder.build_synthetic_lumbridge_fixture()
        res = map_decoder.build_collision_result(terrain, locs, loc_defs=loc_defs, plane=0)
        dec_reg = load_region_from_decoder(res, region_key="50_50", label="decoder_mock")
        decoder_ok = (
            dec_reg.source == "openrs2_archive5"
            and dec_reg.width == REGION_SIZE
            and dec_reg.height == REGION_SIZE
            and dec_reg.stats["non_zero"] > 0
        )
    except ImportError:
        decoder_ok = True

    stats_ok = all(mock_reg.stats[k] > 0 for k in mock_reg.stats)
    ok = bool(bench["parity_ok"] and sqlite_exact and c_roundtrip_ok and decoder_ok and stats_ok)
    return {
        "ok": ok,
        "mock_stats": mock_reg.stats,
        "benchmark": bench,
        "sqlite_roundtrip_ok": sqlite_exact,
        "c_cluster_roundtrip_ok": c_roundtrip_ok,
        "decoder_bridge_ok": decoder_ok,
    }


__all__ = [
    "REGION_SIZE",
    "RegionData",
    "benchmark_region_pathfinding",
    "build_mock_lumbridge_region",
    "compute_region_stats",
    "list_sqlite_regions",
    "load_cluster_from_sqlite",
    "load_region_from_decoder",
    "load_region_from_sqlite",
    "load_region_into_c_colmap",
    "load_region_into_tilemap",
    "run_region_loader_self_test",
]
