"""Full OpenRS2 Cache -> SQLite + FTS5 Atlas Builder (stdlib + optional C11 kernel).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Decodes all 13 supported Archive 2 config groups (underlays, overlays, locs,
enums, NPCs, items, params, varbits, varps, structs, world map areas, DBRows,
DBTables + all DBTable 0 Quests), all Archive 5 world map regions across planes
0..3 with exact 32-bit OSRS collision flags, real RGB terrain rasters, C11
1x1/2x2 safespot bitmasks, walkable island components, and global functional
world POI spatial records, plus optional Archive 12 CS2 cross-references.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import json
import sqlite3
import struct
import time
import zlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

from decoders import config_decoder, map_decoder, openrs2_io
from sim._c_kernel import load_c_kernel

from .schema import ATLAS_SCHEMA_VERSION, STAT_ID_TO_NAME, init_atlas_db

# =============================================================================
# Optional C11 Spatial Analysis Acceleration (with Pure-Python Parity Fallback)
# =============================================================================

_C_ATLAS_READY: Set[int] = set()


def _configure_c_atlas_lib() -> Optional[ctypes.CDLL]:
    kernel = load_c_kernel()
    if kernel is None:
        return None
    lib = kernel.lib
    if not hasattr(lib, "frs_colmap_compute_safespots"):
        return None
    lid = id(lib)
    if lid not in _C_ATLAS_READY:
        c_vp = ctypes.c_void_p
        c_u32 = ctypes.c_uint32
        c_i32 = ctypes.c_int32
        c_int = ctypes.c_int
        lib.frs_colmap_create.argtypes = [c_u32, c_u32]
        lib.frs_colmap_create.restype = c_vp
        lib.frs_colmap_destroy.argtypes = [c_vp]
        lib.frs_colmap_destroy.restype = None
        lib.frs_colmap_load_dense.argtypes = [c_vp, ctypes.POINTER(c_u32), c_u32]
        lib.frs_colmap_load_dense.restype = c_int
        lib.frs_colmap_compute_safespots.argtypes = [
            c_vp,
            c_i32,
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.POINTER(c_u32),
            ctypes.POINTER(c_u32),
        ]
        lib.frs_colmap_compute_safespots.restype = c_int
        lib.frs_colmap_walkable_components.argtypes = [
            c_vp,
            ctypes.POINTER(c_i32),
            ctypes.POINTER(c_u32),
        ]
        lib.frs_colmap_walkable_components.restype = c_int
        _C_ATLAS_READY.add(lid)
    return lib


class _CRegionAnalyzer:
    """Reusable 64x64 C11 CollisionMap analyzer for zero-allocation region scans."""

    def __init__(self, max_range: int = 7) -> None:
        self.max_range = int(max_range)
        self._lib = _configure_c_atlas_lib()
        self._cmap: Any = None
        self._flags_buf = (ctypes.c_uint32 * 4096)()
        self._safe_buf = (ctypes.c_uint8 * 4096)()
        self._comp_buf = (ctypes.c_int32 * 4096)()
        if self._lib is not None:
            self._cmap = self._lib.frs_colmap_create(64, 64)

    @property
    def uses_c11(self) -> bool:
        return self._lib is not None and self._cmap is not None

    def close(self) -> None:
        if self._lib is not None and self._cmap is not None:
            self._lib.frs_colmap_destroy(self._cmap)
            self._cmap = None

    def __enter__(self) -> "_CRegionAnalyzer":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def analyze_64x64(
        self, osrs_flags: Sequence[Sequence[int]]
    ) -> Tuple[bytes, int, int, int]:
        """Return (safespot_4096_bytes_xmajor, safespot_1x1_count, safespot_2x2_count, comp_count)."""
        if self.uses_c11:
            buf = self._flags_buf
            idx = 0
            for x in range(64):
                col = osrs_flags[x]
                for y in range(64):
                    buf[idx] = col[y] & 0xFFFFFFFF
                    idx += 1
            rc_load = self._lib.frs_colmap_load_dense(self._cmap, buf, 4096)
            if rc_load != 0:
                raise RuntimeError(f"frs_colmap_load_dense failed: {rc_load}")
            c1 = ctypes.c_uint32(0)
            c2 = ctypes.c_uint32(0)
            rc_safe = self._lib.frs_colmap_compute_safespots(
                self._cmap, self.max_range, self._safe_buf, ctypes.byref(c1), ctypes.byref(c2)
            )
            if rc_safe != 0:
                raise RuntimeError(f"frs_colmap_compute_safespots failed: {rc_safe}")
            n_comps = ctypes.c_uint32(0)
            rc_comp = self._lib.frs_colmap_walkable_components(
                self._cmap, self._comp_buf, ctypes.byref(n_comps)
            )
            if rc_comp != 0:
                raise RuntimeError(f"frs_colmap_walkable_components failed: {rc_comp}")
            return bytes(self._safe_buf), int(c1.value), int(c2.value), int(n_comps.value)

        return _analyze_64x64_python_fallback(osrs_flags)


def _analyze_64x64_python_fallback(
    osrs_flags: Sequence[Sequence[int]],
) -> Tuple[bytes, int, int, int]:
    """Fast pure-Python barrier safespot & component fallback when C11 lib is unbuilt."""
    sq_blocked = int(map_decoder.COL_SQ_BLOCKED)
    vis_loc = int(map_decoder.OSRSCollisionFlag.VIS_LOC)
    card_w = (
        int(map_decoder.OSRSCollisionFlag.W_W),
        int(map_decoder.OSRSCollisionFlag.W_E),
        int(map_decoder.OSRSCollisionFlag.W_S),
        int(map_decoder.OSRSCollisionFlag.W_N),
    )
    card_v = (
        int(map_decoder.OSRSCollisionFlag.V_W),
        int(map_decoder.OSRSCollisionFlag.V_E),
        int(map_decoder.OSRSCollisionFlag.V_S),
        int(map_decoder.OSRSCollisionFlag.V_N),
    )
    dirs = ((-1, 0), (1, 0), (0, -1), (0, 1))
    out = bytearray(4096)
    c1 = 0
    c2 = 0
    for x in range(64):
        for y in range(64):
            f = osrs_flags[x][y]
            if f & sq_blocked:
                continue
            barrier = False
            for d in range(4):
                if (f & card_w[d]) and not (f & card_v[d]):
                    barrier = True
                    break
                nx, ny = x + dirs[d][0], y + dirs[d][1]
                if 0 <= nx < 64 and 0 <= ny < 64:
                    nf = osrs_flags[nx][ny]
                    if (nf & sq_blocked) and not (nf & vis_loc):
                        barrier = True
                        break
            if barrier:
                out[x * 64 + y] = 0x01 | 0x02 | 0x04 | (4 << 3)
                c1 += 1
                c2 += 1
    # Count rough walkable components
    seen = bytearray(4096)
    comps = 0
    for x in range(64):
        for y in range(64):
            idx = x * 64 + y
            if seen[idx] or (osrs_flags[x][y] & sq_blocked):
                continue
            comps += 1
            stack = [(x, y)]
            seen[idx] = 1
            while stack:
                cx, cy = stack.pop()
                for dx, dy in dirs:
                    nx, ny = cx + dx, cy + dy
                    if 0 <= nx < 64 and 0 <= ny < 64:
                        nidx = nx * 64 + ny
                        if not seen[nidx] and not (osrs_flags[nx][ny] & sq_blocked):
                            seen[nidx] = 1
                            stack.append((nx, ny))
    return bytes(out), c1, c2, comps


# =============================================================================
# Functional POI Classifier
# =============================================================================

def classify_loc_poi(cfg: config_decoder.LocConfig) -> Optional[str]:
    """Classify an Archive 2 LocConfig into a functional world POI category, or None."""
    raw_name = (cfg.name or "").strip()
    if not raw_name or raw_name.lower() == "null":
        return None
    name = raw_name.lower()
    acts = {a.lower() for a in cfg.actions if a}

    if "bank" in acts or "collect" in acts or "grand exchange" in name or "bank booth" in name or "bank chest" in name or "deposit box" in name or "bank deposit" in name:
        return "bank"
    if "fairy ring" in name or "zanaris" in acts or ("configure" in acts and "ring" in name):
        return "fairy_ring"
    if "spirit tree" in name:
        return "spirit_tree"
    if "pray" in acts or "pray-at" in acts or "craft-rune" in acts or "altar" in name:
        return "altar"
    if "smith" in acts or "anvil" in name:
        return "anvil"
    if "smelt" in acts or "furnace" in name:
        return "furnace"
    if "cook" in acts or "cooking range" in name or name in ("range", "stove", "clay oven"):
        return "range"
    if "spin" in acts or "spinning wheel" in name or "pottery wheel" in name or "loom" in name:
        return "spinning_wheel"
    if "obelisk" in name or "portal" in name or "teleport" in acts or "charter" in acts or "travel" in acts:
        return "teleport"
    if "squeeze-through" in acts or "climb-over" in acts or "jump" in acts or "balance" in acts or "stepping stone" in name or "crumbling wall" in name or "underwall tunnel" in name:
        return "shortcut"
    if "trapdoor" in name or "cave" in name or "dungeon" in name or "crevice" in name or "tunnel" in name or "enter" in acts:
        return "dungeon"
    if "climb-up" in acts or "climb-down" in acts or "climb" in acts or "staircase" in name or "stairs" in name or "ladder" in name:
        return "stairs_ladder"
    if "steal-from" in acts or "stall" in name:
        return "shop_stall"
    if "rake" in acts or "inspect" in acts and ("patch" in name or "compost" in name):
        return "farming"
    if "chop down" in acts or "chop" in acts:
        return "tree"
    if "mine" in acts:
        return "rock"
    if "open" in acts or "close" in acts:
        if any(k in name for k in ("door", "gate", "stile", "barrier")):
            return "door_gate"
    if acts - {"examine"}:
        if any(k in name for k in ("tannery", "workbench", "lectern", "sawmill", "sandpit", "flax", "mill", "hopper", "well", "fountain")):
            return "crafting"
    return None


# =============================================================================
# Terrain RGB Rasterizer (Real OpenRS2 Underlay & Overlay Colors)
# =============================================================================

_TEXTURE_FALLBACK_RGB: Dict[int, Tuple[int, int, int]] = {
    1: (30, 88, 138),   # Classic water texture
    24: (34, 98, 148),  # River water
    25: (140, 128, 112),
    31: (186, 70, 24),  # Lava
    40: (176, 62, 20),  # Lava alt
}


def _unpack_rgb(val: int) -> Tuple[int, int, int]:
    return ((val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF)


def build_region_terrain_rgb(
    terrain: map_decoder.TerrainSquare,
    plane: int,
    underlays: Mapping[int, config_decoder.UnderlayConfig],
    overlays: Mapping[int, config_decoder.OverlayConfig],
    osrs_flags: Sequence[Sequence[int]],
) -> Tuple[bytes, int, int, int, int, int, int, int]:
    """Render a 64x64 X-major RGB raster and compute tile statistics for `plane`.

    Returns:
        (rgb_bytes_12288, walkable, water, walls, solids, avg_r, avg_g, avg_b)
    """
    rgb_buf = bytearray(64 * 64 * 3)
    walkable = 0
    water = 0
    walls = 0
    solids = 0
    r_sum = g_sum = b_sum = color_cnt = 0

    sq_blocked = int(map_decoder.COL_SQ_BLOCKED)
    wr_grnd = int(map_decoder.OSRSCollisionFlag.WR_GRND)
    walk_walls = int(map_decoder.COL_WALK_BLOCK_FLAGS)
    loc_bit = int(map_decoder.OSRSCollisionFlag.LOC)
    roof_bit = int(map_decoder.OSRSCollisionFlag.ROOF)
    bridge_rf = map_decoder.RENDER_FLAG_BRIDGE

    rf_p1 = terrain.render_flags[1]
    for x in range(64):
        f_col = osrs_flags[x]
        base_x = x * 64
        for y in range(64):
            fl = f_col[y]
            if (fl & sq_blocked) == 0:
                walkable += 1
            if fl & wr_grnd:
                water += 1
            if fl & walk_walls:
                walls += 1
            if fl & loc_bit:
                solids += 1

            is_bridge = bool(rf_p1[x][y] & bridge_rf)
            src_plane = plane + 1 if (is_bridge and plane < 3) else plane

            ov_id = terrain.overlay_ids[src_plane][x][y]
            un_id = terrain.underlay_ids[src_plane][x][y]

            r = g = b = 0
            has_color = False
            if ov_id > 0:
                ov = overlays.get(ov_id - 1) or overlays.get(ov_id)
                if ov is not None:
                    eff = ov.effective_rgb
                    if eff > 0 and eff != 0xFF00FF:
                        r, g, b = _unpack_rgb(eff)
                        has_color = True
                    elif ov.texture_id in _TEXTURE_FALLBACK_RGB:
                        r, g, b = _TEXTURE_FALLBACK_RGB[ov.texture_id]
                        has_color = True
                    elif ov.texture_id >= 0:
                        r, g, b = (52, 92, 130) if (fl & wr_grnd) else (120, 114, 102)
                        has_color = True
            if not has_color and un_id > 0:
                un = underlays.get(un_id - 1) or underlays.get(un_id)
                if un is not None and un.rgb > 0:
                    r, g, b = _unpack_rgb(un.rgb)
                    has_color = True

            if not has_color:
                if fl & wr_grnd:
                    r, g, b = (24, 62, 104)
                    has_color = True
                elif plane == 0:
                    r, g, b = (22, 28, 36)
                else:
                    r, g, b = (0, 0, 0)

            # Subtle visual distinction for water, bridges, roofs, and solid scenery
            if fl & wr_grnd and not is_bridge:
                r = (r * 2 + 24) // 3
                g = (g * 2 + 78) // 3
                b = min(255, (b * 2 + 138) // 3)
            elif is_bridge and plane == 0:
                r = min(255, (r + 148) // 2)
                g = min(255, (g + 114) // 2)
                b = min(255, (b + 74) // 2)
            elif fl & roof_bit:
                r = min(255, int(r * 0.85 + 28))
                g = min(255, int(g * 0.85 + 24))
                b = min(255, int(b * 0.85 + 22))

            off = (base_x + y) * 3
            rgb_buf[off] = r
            rgb_buf[off + 1] = g
            rgb_buf[off + 2] = b
            if has_color:
                r_sum += r
                g_sum += g
                b_sum += b
                color_cnt += 1

    if color_cnt > 0:
        avg_r, avg_g, avg_b = r_sum // color_cnt, g_sum // color_cnt, b_sum // color_cnt
    else:
        avg_r, avg_g, avg_b = (20, 26, 34)
    return bytes(rgb_buf), walkable, water, walls, solids, avg_r, avg_g, avg_b


def _pack_u32_grid(osrs_flags: Sequence[Sequence[int]]) -> bytes:
    """Pack 64x64 X-major uint32 collision flags into 16,384 little-endian bytes."""
    flat = [osrs_flags[x][y] & 0xFFFFFFFF for x in range(64) for y in range(64)]
    return struct.pack("<4096I", *flat)


def _summarize_dbrow(row: config_decoder.DBRowConfig) -> Tuple[str, str]:
    """Extract a clean primary label and compact searchable text summary from a DBRow."""
    strs: List[str] = []
    for cid in sorted(row.columns.keys()):
        col = row.columns[cid]
        for tup in col.values:
            for v in tup:
                if isinstance(v, str):
                    cleaned = v.replace("<br>", " ").strip()
                    if cleaned and cleaned not in strs:
                        strs.append(cleaned)
    primary = strs[0][:120] if strs else f"DBRow #{row.row_id} (table {row.table_id})"
    summary = " | ".join(strs[:4])[:360] if strs else f"table={row.table_id} cols={len(row.columns)}"
    return primary, summary


def _serialize_dbrow_cols(row: config_decoder.DBRowConfig) -> str:
    payload: Dict[str, Any] = {}
    for cid, col in sorted(row.columns.items()):
        payload[str(cid)] = [list(t) for t in col.values]
    return json.dumps(payload, separators=(",", ":"))


# =============================================================================
# Core Atlas Insertion Helpers (Shared by Disk Store Builder & Mock Builder)
# =============================================================================


def _populate_configs_and_fts(
    conn: sqlite3.Connection,
    *,
    underlays: Mapping[int, config_decoder.UnderlayConfig],
    overlays: Mapping[int, config_decoder.OverlayConfig],
    areas: Mapping[int, config_decoder.AreaConfig],
    items: Mapping[int, config_decoder.ItemConfig],
    npcs: Mapping[int, config_decoder.NpcConfig],
    locs: Mapping[int, config_decoder.LocConfig],
    varbits: Mapping[int, config_decoder.VarbitConfig],
    varps: Mapping[int, config_decoder.VarpConfig],
    enums: Mapping[int, config_decoder.EnumConfig],
    structs: Mapping[int, config_decoder.StructConfig],
    params: Mapping[int, config_decoder.ParamConfig],
    dbtables: Mapping[int, config_decoder.DBTableConfig],
    dbrows: Mapping[int, config_decoder.DBRowConfig],
) -> Dict[str, int]:
    cur = conn.cursor()
    fts_rows: List[Tuple[str, int, str, str, str]] = []

    cur.executemany(
        "INSERT OR REPLACE INTO underlays (id, rgb, rgb_hex) VALUES (?, ?, ?)",
        [(u.underlay_id, u.rgb, u.rgb_hex) for u in underlays.values()],
    )
    cur.executemany(
        "INSERT OR REPLACE INTO overlays (id, rgb, rgb_hex, secondary_rgb, texture_id, hide_underlay) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (o.overlay_id, o.rgb, o.rgb_hex, o.secondary_rgb, o.texture_id, int(o.hide_underlay))
            for o in overlays.values()
        ],
    )
    area_rows = []
    for a in areas.values():
        clean = a.clean_name
        acts = [x for x in a.actions if x]
        area_rows.append(
            (a.area_id, a.name, clean, a.sprite_id, a.color_hex, a.text_size, a.category, json.dumps(acts))
        )
        if clean:
            fts_rows.append(("area", a.area_id, clean, f"Map Area #{a.area_id}", " ".join(acts)))
    cur.executemany(
        "INSERT OR REPLACE INTO areas (id, name, clean_name, sprite_id, color_hex, text_size, category, actions_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        area_rows,
    )

    item_rows = []
    for it in items.values():
        acts = [x for x in it.actions if x]
        gacts = [x for x in it.ground_actions if x]
        ha = int(it.cost * 6 // 10) if it.cost > 0 else 0
        la = int(it.cost * 4 // 10) if it.cost > 0 else 0
        item_rows.append(
            (
                it.item_id,
                it.name,
                it.examine or "",
                it.cost,
                ha,
                la,
                int(it.ge_tradeable),
                int(it.members),
                int(it.stackable),
                it.weight,
                it.wear_pos1,
                it.category,
                it.note_id,
                it.note_template,
                it.placeholder_id,
                json.dumps(acts),
                json.dumps(gacts),
                json.dumps({str(k): v for k, v in it.params.items()}, separators=(",", ":")),
            )
        )
        if it.name and it.name.lower() != "null" and it.note_template == -1 and it.placeholder_template == -1:
            sub = f"Item #{it.item_id} | {'P2P' if it.members else 'F2P'}{' | GE' if it.ge_tradeable else ''} | HA {ha:,}gp"
            fts_rows.append(("item", it.item_id, it.name, sub, f"{it.examine or ''} {' '.join(acts)}"))
    cur.executemany(
        """INSERT OR REPLACE INTO items
           (id, name, examine, cost, high_alch, low_alch, ge_tradeable, members, stackable,
            weight, wear_pos1, category, note_id, note_template, placeholder_id,
            actions_json, ground_actions_json, params_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        item_rows,
    )

    npc_rows = []
    for n in npcs.values():
        acts = [x for x in n.actions if x]
        npc_rows.append(
            (
                n.npc_id,
                n.name,
                n.combat_level,
                n.size,
                json.dumps(n.stats),
                json.dumps(acts),
                n.category,
                n.varbit_id,
                n.varp_id,
                json.dumps(n.transforms),
                int(n.clickable),
                int(n.is_follower),
                json.dumps({str(k): v for k, v in n.params.items()}, separators=(",", ":")),
            )
        )
        if n.name and n.name.lower() != "null":
            lvl = f"Lvl {n.combat_level}" if n.combat_level > 0 else "Non-combat"
            sub = f"NPC #{n.npc_id} | {lvl} | {n.size}x{n.size}"
            fts_rows.append(("npc", n.npc_id, n.name, sub, " ".join(acts)))
    cur.executemany(
        """INSERT OR REPLACE INTO npcs
           (id, name, combat_level, size, stats_json, actions_json, category,
            varbit_id, varp_id, transforms_json, clickable, follower, params_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        npc_rows,
    )

    loc_rows = []
    for lc in locs.values():
        acts = [x for x in lc.actions if x]
        loc_rows.append(
            (
                lc.loc_id,
                lc.name,
                lc.size_x,
                lc.size_y,
                lc.interact_type,
                int(lc.blocks_projectile),
                lc.wall_or_door,
                int(lc.is_door_or_gate),
                json.dumps(acts),
                lc.category,
                lc.map_area_id,
                lc.varbit_id,
                lc.varp_id,
                json.dumps(lc.transforms),
                json.dumps({str(k): v for k, v in lc.params.items()}, separators=(",", ":")),
            )
        )
        if lc.name and lc.name.lower() != "null":
            sub = f"Object #{lc.loc_id} | {lc.size_x}x{lc.size_y} | {'Blocks LoS' if lc.blocks_projectile else 'Shoot-over'}"
            fts_rows.append(("loc", lc.loc_id, lc.name, sub, " ".join(acts)))
    cur.executemany(
        """INSERT OR REPLACE INTO locs
           (id, name, size_x, size_y, interact_type, blocks_projectile, wall_or_door,
            is_door_or_gate, actions_json, category, map_area_id, varbit_id, varp_id,
            transforms_json, params_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        loc_rows,
    )

    cur.executemany(
        "INSERT OR REPLACE INTO varbits (id, varp_id, lsb, msb, bit_width) VALUES (?, ?, ?, ?, ?)",
        [(v.varbit_id, v.varp_id, v.lsb, v.msb, v.bit_width) for v in varbits.values()],
    )
    cur.executemany(
        "INSERT OR REPLACE INTO varps (id, client_type) VALUES (?, ?)",
        [(v.varp_id, v.client_type) for v in varps.values()],
    )
    enum_rows = []
    for e in enums.values():
        enum_rows.append(
            (
                e.enum_id,
                e.key_type,
                e.val_type,
                e.default_int,
                e.default_str,
                len(e.entries),
                json.dumps({str(k): v for k, v in list(e.entries.items())[:256]}, separators=(",", ":")),
            )
        )
        str_vals = [str(v) for v in e.entries.values() if isinstance(v, str) and v.strip()][:8]
        if str_vals:
            fts_rows.append(
                ("enum", e.enum_id, f"Enum #{e.enum_id} ({len(e.entries)} entries)", f"types {e.key_type}->{e.val_type}", " | ".join(str_vals)[:300])
            )
    cur.executemany(
        "INSERT OR REPLACE INTO enums (id, key_type, val_type, default_int, default_str, entry_count, entries_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        enum_rows,
    )
    cur.executemany(
        "INSERT OR REPLACE INTO structs (id, param_count, params_json) VALUES (?, ?, ?)",
        [
            (s.struct_id, len(s.params), json.dumps({str(k): v for k, v in s.params.items()}, separators=(",", ":")))
            for s in structs.values()
        ],
    )
    cur.executemany(
        "INSERT OR REPLACE INTO params (id, type_char, script_var_type, default_int, default_str) VALUES (?, ?, ?, ?, ?)",
        [(p.param_id, p.type_char, p.script_var_type, p.default_int, p.default_str) for p in params.values()],
    )

    # DBTables, DBRows & Quests (DBTable 0)
    quest_table = dbtables.get(config_decoder.QUEST_DBTABLE_ID)
    quest_rows = []
    dbrow_rows = []
    table_counts: Dict[int, int] = {}
    table_samples: Dict[int, str] = {}

    for row in dbrows.values():
        table_counts[row.table_id] = table_counts.get(row.table_id, 0) + 1
        primary, summary = _summarize_dbrow(row)
        if row.table_id not in table_samples and primary and not primary.startswith("DBRow #"):
            table_samples[row.table_id] = primary
        dbrow_rows.append((row.row_id, row.table_id, primary, summary, _serialize_dbrow_cols(row)))

        q = config_decoder.extract_quest_config(row, quest_table)
        if q is not None and q.name:
            sp, sx, sy = q.start_coord if q.start_coord else (None, None, None)
            reqs = [
                {"stat_id": sid, "skill": STAT_ID_TO_NAME.get(sid, f"Stat_{sid}"), "level": lvl}
                for sid, lvl in q.skill_requirements
            ]
            xps = [
                {"stat_id": sid, "skill": STAT_ID_TO_NAME.get(sid, f"Stat_{sid}"), "xp": xp}
                for sid, xp in q.xp_rewards
            ]
            rdate = f"{q.release_date[2]:04d}-{q.release_date[1]:02d}-{q.release_date[0]:02d}" if q.release_date else ""
            quest_rows.append(
                (
                    q.row_id,
                    q.quest_id,
                    q.name,
                    q.sort_name,
                    int(q.members),
                    q.difficulty,
                    q.length,
                    q.quest_points,
                    sp,
                    sx,
                    sy,
                    json.dumps(q.start_npcs),
                    json.dumps(reqs),
                    json.dumps(q.prerequisite_rows),
                    json.dumps(xps),
                    q.description,
                    rdate,
                )
            )
            sub = f"Quest | {'P2P' if q.members else 'F2P'} | {q.quest_points} QP"
            fts_rows.append(("quest", q.row_id, q.name, sub, q.description))
        elif primary and not primary.startswith("DBRow #"):
            fts_rows.append(("dbrow", row.row_id, primary, f"DBTable #{row.table_id} Row #{row.row_id}", summary))

    cur.executemany(
        """INSERT OR REPLACE INTO quests
           (row_id, quest_id, name, sort_name, members, difficulty, length, quest_points,
            start_plane, start_x, start_y, start_npcs_json, skill_reqs_json, prereq_rows_json,
            xp_rewards_json, description, release_date)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        quest_rows,
    )
    cur.executemany(
        "INSERT OR REPLACE INTO dbrows (row_id, table_id, primary_label, summary_text, columns_json) VALUES (?, ?, ?, ?, ?)",
        dbrow_rows,
    )
    cur.executemany(
        "INSERT OR REPLACE INTO dbtables (table_id, column_count, row_count, schema_json, sample_text) VALUES (?, ?, ?, ?, ?)",
        [
            (
                t.table_id,
                t.column_count,
                table_counts.get(t.table_id, 0),
                json.dumps({str(cid): list(col.type_names) for cid, col in sorted(t.columns.items())}),
                table_samples.get(t.table_id, ""),
            )
            for t in dbtables.values()
        ],
    )

    cur.executemany(
        "INSERT INTO search_fts (kind, entity_id, title, subtitle, body) VALUES (?, ?, ?, ?, ?)",
        fts_rows,
    )
    conn.commit()
    return {
        "underlays": len(underlays),
        "overlays": len(overlays),
        "areas": len(areas),
        "items": len(items),
        "npcs": len(npcs),
        "locs": len(locs),
        "varbits": len(varbits),
        "varps": len(varps),
        "enums": len(enums),
        "structs": len(structs),
        "params": len(params),
        "quests": len(quest_rows),
        "dbtables": len(dbtables),
        "dbrows": len(dbrows),
        "fts_entries": len(fts_rows),
    }


def _import_cs2_index(conn: sqlite3.Connection, cs2_db_path: Path) -> Dict[str, int]:
    """Import Archive 12 CS2 scripts and cross-reference tables from cs2_index.sqlite."""
    if not cs2_db_path.is_file():
        return {"cs2_scripts": 0, "cs2_varbit_refs": 0, "cs2_varp_refs": 0, "cs2_widget_refs": 0}
    src = sqlite3.connect(str(cs2_db_path))
    cur = conn.cursor()

    scripts = src.execute(
        "SELECT script_id, name, instruction_count, branch_count, switch_count, decode_status FROM scripts"
    ).fetchall()
    cur.executemany(
        "INSERT OR REPLACE INTO cs2_scripts (script_id, name, instruction_count, branch_count, switch_count, decode_status) VALUES (?, ?, ?, ?, ?, ?)",
        scripts,
    )
    vb_refs = src.execute("SELECT script_id, varbit_id, access_kind, count FROM varbit_refs").fetchall()
    cur.executemany(
        "INSERT OR REPLACE INTO cs2_varbit_refs (script_id, varbit_id, access_kind, count) VALUES (?, ?, ?, ?)",
        vb_refs,
    )
    vp_refs = src.execute("SELECT script_id, varp_id, access_kind, count FROM varp_refs").fetchall()
    cur.executemany(
        "INSERT OR REPLACE INTO cs2_varp_refs (script_id, varp_id, access_kind, count) VALUES (?, ?, ?, ?)",
        vp_refs,
    )
    w_refs = src.execute(
        "SELECT script_id, packed_component, interface_id, child_id, source_kind, count FROM widget_refs"
    ).fetchall()
    cur.executemany(
        "INSERT OR REPLACE INTO cs2_widget_refs (script_id, packed_component, interface_id, child_id, source_kind, count) VALUES (?, ?, ?, ?, ?, ?)",
        w_refs,
    )

    fts_cs2 = [
        ("cs2", row[0], row[1] or f"cs2_{row[0]}", f"CS2 Script #{row[0]} | {row[2]} ops", f"branches={row[3]} switches={row[4]}")
        for row in scripts
        if row[1]
    ]
    cur.executemany(
        "INSERT INTO search_fts (kind, entity_id, title, subtitle, body) VALUES (?, ?, ?, ?, ?)",
        fts_cs2,
    )
    src.close()
    conn.commit()
    return {
        "cs2_scripts": len(scripts),
        "cs2_varbit_refs": len(vb_refs),
        "cs2_varp_refs": len(vp_refs),
        "cs2_widget_refs": len(w_refs),
    }


def _index_region_planes(
    conn: sqlite3.Connection,
    analyzer: _CRegionAnalyzer,
    *,
    region_id: int,
    rx: int,
    rz: int,
    terrain: map_decoder.TerrainSquare,
    map_locs: Sequence[map_decoder.MapLoc],
    loc_defs: Mapping[int, map_decoder.LocCollisionDef],
    locs_by_id: Mapping[int, config_decoder.LocConfig],
    poi_cat_by_loc_id: Mapping[int, str],
    underlays: Mapping[int, config_decoder.UnderlayConfig],
    overlays: Mapping[int, config_decoder.OverlayConfig],
    areas: Mapping[int, config_decoder.AreaConfig],
    planes: Sequence[int],
) -> Tuple[int, int]:
    """Index selected planes for one decoded region. Returns (planes_stored, pois_stored)."""
    min_x = rx * 64
    min_z = rz * 64
    planes_stored = 0
    pois_stored = 0

    # Pre-group map_locs by effective plane for fast skip of empty upper planes
    locs_by_plane: Dict[int, List[map_decoder.MapLoc]] = {p: [] for p in range(4)}
    rf_p1 = terrain.render_flags[1]
    for ml in map_locs:
        if 0 <= ml.plane < 4 and 0 <= ml.x < 64 and 0 <= ml.y < 64:
            is_bridge = bool(rf_p1[ml.x][ml.y] & map_decoder.RENDER_FLAG_BRIDGE)
            eff = ml.plane - 1 if is_bridge else ml.plane
            if 0 <= eff < 4:
                locs_by_plane[eff].append(ml)

    region_rows = []
    poi_rows = []
    for plane in planes:
        plocs = locs_by_plane.get(plane, [])
        if plane > 0 and not plocs:
            # Check if plane has any non-zero overlay/underlay/flags
            has_tile = False
            ov_p = terrain.overlay_ids[plane]
            un_p = terrain.underlay_ids[plane]
            rf_p = terrain.render_flags[plane]
            for x in range(64):
                if any(ov_p[x]) or any(un_p[x]) or any(rf_p[x]):
                    has_tile = True
                    break
            if not has_tile:
                continue

        col_res = map_decoder.build_collision_result(
            terrain=terrain,
            locs=map_locs,
            loc_defs=loc_defs,
            plane=plane,
        )
        rgb_bytes, walkable, water, walls, solids, avg_r, avg_g, avg_b = build_region_terrain_rgb(
            terrain, plane, underlays, overlays, col_res.osrs_flags
        )
        safe_bytes, safe_1x1, safe_2x2, comp_count = analyzer.analyze_64x64(col_res.osrs_flags)
        flags_bytes = _pack_u32_grid(col_res.osrs_flags)

        # Infer primary area label from placed locs referencing Archive 2 Group 35 Areas
        area_counts: Dict[str, int] = {}
        for ml in plocs:
            lcfg = locs_by_id.get(ml.loc_id)
            if lcfg is not None and lcfg.map_area_id >= 0:
                acfg = areas.get(lcfg.map_area_id)
                if acfg is not None and acfg.clean_name:
                    area_counts[acfg.clean_name] = area_counts.get(acfg.clean_name, 0) + 1
            cat = poi_cat_by_loc_id.get(ml.loc_id)
            if cat is not None and lcfg is not None:
                acts = [a for a in lcfg.actions if a]
                poi_rows.append(
                    (
                        region_id,
                        plane,
                        min_x + ml.x,
                        min_z + ml.y,
                        ml.loc_id,
                        lcfg.name,
                        cat,
                        ml.loc_type,
                        ml.rotation,
                        json.dumps(acts),
                    )
                )
                pois_stored += 1

        area_label = max(area_counts.items(), key=lambda kv: kv[1])[0] if area_counts else ""
        region_rows.append(
            (
                region_id,
                plane,
                rx,
                rz,
                min_x,
                min_z,
                area_label,
                walkable,
                water,
                walls,
                solids,
                col_res.summary.gates_registered,
                safe_1x1,
                safe_2x2,
                comp_count,
                len(plocs),
                avg_r,
                avg_g,
                avg_b,
                zlib.compress(rgb_bytes, level=3),
                zlib.compress(flags_bytes, level=3),
                zlib.compress(safe_bytes, level=3),
            )
        )
        planes_stored += 1

    if region_rows:
        conn.executemany(
            """INSERT OR REPLACE INTO regions
               (region_id, plane, region_x, region_z, min_x, min_z, area_label,
                walkable_tiles, water_tiles, wall_tiles, solid_tiles, door_count,
                safespot_1x1_tiles, safespot_2x2_tiles, component_count, locs_total,
                avg_r, avg_g, avg_b, terrain_rgb_zlib, col_flags_zlib, safespot_zlib)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            region_rows,
        )
    if poi_rows:
        conn.executemany(
            """INSERT INTO world_pois
               (region_id, plane, world_x, world_y, loc_id, name, category, loc_type, rotation, actions_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            poi_rows,
        )
    return planes_stored, pois_stored


# =============================================================================
# Public Builders: Full Disk Store & Clean-Room Offline Mock
# =============================================================================


def build_atlas_from_disk_store(
    disk_dir: Union[str, Path],
    output_db: Union[str, Path],
    *,
    planes: Sequence[int] = (0, 1, 2, 3),
    region_filter: Optional[Set[Tuple[int, int]]] = None,
    max_regions: Optional[int] = None,
    cs2_index_path: Optional[Union[str, Path]] = None,
    safespot_range: int = 7,
    cache_id: int = openrs2_io.DEFAULT_CACHE_ID,
    progress_every: int = 250,
    verbose: bool = True,
) -> Dict[str, Any]:
    """Decode an entire OpenRS2 disk store into a searchable SQLite + FTS5 Atlas."""
    t0 = time.perf_counter()
    disk_path = Path(disk_dir)
    out_path = Path(output_db)
    conn = init_atlas_db(out_path, overwrite=True)

    with openrs2_io.DiskStoreReader(disk_path) as ds, _CRegionAnalyzer(max_range=safespot_range) as analyzer:
        # 1. Decode all 13 Archive 2 config groups
        rt2 = openrs2_io.decode_full_reference_table(
            openrs2_io.decode_js5_container(ds.read_group(255, config_decoder.ARCHIVE_CONFIGS)).payload
        )
        decoded_a2: Dict[int, Dict[int, Any]] = {}
        a2_errors = 0
        for gid in (
            config_decoder.GROUP_UNDERLAY,
            config_decoder.GROUP_OVERLAY,
            config_decoder.GROUP_LOC,
            config_decoder.GROUP_ENUM,
            config_decoder.GROUP_NPC,
            config_decoder.GROUP_ITEM,
            config_decoder.GROUP_PARAM,
            config_decoder.GROUP_VARBIT,
            config_decoder.GROUP_VARP,
            config_decoder.GROUP_STRUCT,
            config_decoder.GROUP_AREA,
            config_decoder.GROUP_DBROW,
            config_decoder.GROUP_DBTABLE,
        ):
            raw = ds.read_group(config_decoder.ARCHIVE_CONFIGS, gid)
            if raw is None or gid not in rt2.groups:
                decoded_a2[gid] = {}
                continue
            ctr = openrs2_io.decode_js5_container(raw)
            dec, errs = config_decoder.decode_config_group(gid, ctr.payload, rt2.groups[gid].file_ids)
            decoded_a2[gid] = dec
            a2_errors += len(errs)

        t_cfg = time.perf_counter()
        underlays = decoded_a2[config_decoder.GROUP_UNDERLAY]
        overlays = decoded_a2[config_decoder.GROUP_OVERLAY]
        locs_by_id = decoded_a2[config_decoder.GROUP_LOC]
        areas = decoded_a2[config_decoder.GROUP_AREA]

        cfg_counts = _populate_configs_and_fts(
            conn,
            underlays=underlays,
            overlays=overlays,
            areas=areas,
            items=decoded_a2[config_decoder.GROUP_ITEM],
            npcs=decoded_a2[config_decoder.GROUP_NPC],
            locs=locs_by_id,
            varbits=decoded_a2[config_decoder.GROUP_VARBIT],
            varps=decoded_a2[config_decoder.GROUP_VARP],
            enums=decoded_a2[config_decoder.GROUP_ENUM],
            structs=decoded_a2[config_decoder.GROUP_STRUCT],
            params=decoded_a2[config_decoder.GROUP_PARAM],
            dbtables=decoded_a2[config_decoder.GROUP_DBTABLE],
            dbrows=decoded_a2[config_decoder.GROUP_DBROW],
        )

        # Build fast lookup maps for collision & POI classification
        loc_defs: Dict[int, map_decoder.LocCollisionDef] = {}
        poi_cat_by_loc_id: Dict[int, str] = {}
        for lid, lcfg in locs_by_id.items():
            loc_defs[lid] = map_decoder.LocCollisionDef(
                size_x=lcfg.size_x,
                size_y=lcfg.size_y,
                interact_type=lcfg.interact_type,
                blocks_projectile=lcfg.blocks_projectile,
                is_gate=lcfg.is_door_or_gate,
            )
            cat = classify_loc_poi(lcfg)
            if cat is not None:
                poi_cat_by_loc_id[lid] = cat

        if verbose:
            print(
                f"[atlas] Archive 2 decoded in {t_cfg - t0:.2f}s "
                f"(items={cfg_counts['items']}, npcs={cfg_counts['npcs']}, locs={cfg_counts['locs']}, "
                f"quests={cfg_counts['quests']}, errors={a2_errors}, c11={analyzer.uses_c11})",
                flush=True,
            )

        # 2. Import CS2 script cross-references if present
        cs2_counts = _import_cs2_index(conn, Path(cs2_index_path)) if cs2_index_path else {
            "cs2_scripts": 0,
            "cs2_varbit_refs": 0,
            "cs2_varp_refs": 0,
            "cs2_widget_refs": 0,
        }

        # 3. Decode ALL Archive 5 map regions
        rt5 = openrs2_io.decode_full_reference_table(
            openrs2_io.decode_js5_container(ds.read_group(255, map_decoder.ARCHIVE_MAPS)).payload
        )
        regions_decoded = 0
        regions_skipped = 0
        planes_total = 0
        pois_total = 0
        t_map0 = time.perf_counter()

        gids = sorted(rt5.groups.keys())
        for gid in gids:
            rx = gid >> 8
            rz = gid & 0xFF
            if region_filter is not None and (rx, rz) not in region_filter:
                continue
            if max_regions is not None and regions_decoded >= max_regions:
                break

            entry = rt5.groups[gid]
            raw_r = ds.read_group(map_decoder.ARCHIVE_MAPS, gid)
            if not raw_r:
                regions_skipped += 1
                continue
            try:
                ctr = openrs2_io.decode_js5_container(raw_r)
                files = openrs2_io.split_js5_group_files(ctr.payload, entry.file_ids)
                terrain_bytes = files.get(0, b"")
                # Skip non-region metadata groups (e.g., 3-byte stub files)
                if len(terrain_bytes) < 16384:
                    regions_skipped += 1
                    continue
                terrain = map_decoder.decode_terrain(terrain_bytes, region_x=rx, region_z=rz)
                locs_bytes = files.get(1, b"")
                map_locs = map_decoder.decode_map_locs(locs_bytes) if locs_bytes else []
            except Exception:
                regions_skipped += 1
                continue

            p_cnt, poi_cnt = _index_region_planes(
                conn,
                analyzer,
                region_id=gid,
                rx=rx,
                rz=rz,
                terrain=terrain,
                map_locs=map_locs,
                loc_defs=loc_defs,
                locs_by_id=locs_by_id,
                poi_cat_by_loc_id=poi_cat_by_loc_id,
                underlays=underlays,
                overlays=overlays,
                areas=areas,
                planes=planes,
            )
            regions_decoded += 1
            planes_total += p_cnt
            pois_total += poi_cnt

            if regions_decoded % 100 == 0:
                conn.commit()
            if verbose and progress_every > 0 and regions_decoded % progress_every == 0:
                elapsed = time.perf_counter() - t_map0
                rate = regions_decoded / max(elapsed, 1e-6)
                print(
                    f"[atlas] Archive 5 progress: {regions_decoded}/{len(gids)} regions "
                    f"({planes_total} planes, {pois_total:,} POIs, {rate:.1f} reg/s)",
                    flush=True,
                )

        conn.commit()

        # Index region area labels into search_fts
        reg_fts = [
            (
                "region",
                r[0],
                f"{r[3]} ({r[1]}_{r[2]})" if r[3] else f"Region {r[1]}_{r[2]}",
                f"Region #{r[0]} | world ({r[1]*64},{r[2]*64}) | safespots 1x1={r[4]} 2x2={r[5]}",
                f"region_{r[1]}_{r[2]} {r[3]}",
            )
            for r in conn.execute(
                "SELECT region_id, region_x, region_z, area_label, safespot_1x1_tiles, safespot_2x2_tiles FROM regions WHERE plane = 0"
            ).fetchall()
        ]
        conn.executemany(
            "INSERT INTO search_fts (kind, entity_id, title, subtitle, body) VALUES (?, ?, ?, ?, ?)",
            reg_fts,
        )

        # Write summary metadata
        elapsed_total = round(time.perf_counter() - t0, 3)
        summary: Dict[str, Any] = {
            "schema_version": ATLAS_SCHEMA_VERSION,
            "mode": "disk_store",
            "cache_id": int(cache_id),
            "archive2_revision": int(rt2.revision),
            "archive5_revision": int(rt5.revision),
            "built_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "c11_safespot_kernel": analyzer.uses_c11,
            "safespot_range": int(safespot_range),
            "planes_indexed": list(planes),
            "archive2_errors": int(a2_errors),
            "regions_decoded": regions_decoded,
            "regions_skipped": regions_skipped,
            "region_planes_stored": planes_total,
            "world_pois_stored": pois_total,
            "build_seconds": elapsed_total,
            **cfg_counts,
            **cs2_counts,
        }
        conn.executemany(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            [(k, json.dumps(v) if not isinstance(v, str) else v) for k, v in summary.items()],
        )
        conn.commit()
    conn.close()
    return summary


def build_mock_atlas(
    output_db: Union[str, Path],
    *,
    safespot_range: int = 7,
) -> Dict[str, Any]:
    """Build a deterministic clean-room offline mock Atlas DB (zero network/cache files)."""
    t0 = time.perf_counter()
    out_path = Path(output_db)
    conn = init_atlas_db(out_path, overwrite=True)

    fx = config_decoder.build_synthetic_fixtures()
    terrain, map_locs, base_loc_defs = map_decoder.build_synthetic_lumbridge_fixture()

    underlays = {
        48: config_decoder.UnderlayConfig(underlay_id=48, rgb=0x4F7B38),
        47: config_decoder.UnderlayConfig(underlay_id=47, rgb=0x4F7B38),
    }
    overlays = {
        24: config_decoder.OverlayConfig(overlay_id=24, rgb=0x235B8C, texture_id=1),
        23: config_decoder.OverlayConfig(overlay_id=23, rgb=0x235B8C, texture_id=1),
        35: config_decoder.OverlayConfig(overlay_id=35, rgb=0x8A633C),
        34: config_decoder.OverlayConfig(overlay_id=34, rgb=0x8A633C),
    }
    areas = {
        87: fx["area"],
        88: config_decoder.AreaConfig(area_id=88, name="Varrock", text_color=0xFFE066),
    }
    items = {
        4151: fx["item"],
        1333: config_decoder.ItemConfig(
            item_id=1333, name="Rune scimitar", examine="A vicious curved sword.",
            cost=25600, members=False, ge_tradeable=True, actions=[None, "Wield", None, None, "Drop"],
        ),
        526: config_decoder.ItemConfig(
            item_id=526, name="Bones", examine="My, what a big pile of bones.",
            cost=1, members=False, ge_tradeable=True, actions=["Bury", None, None, None, "Drop"],
        ),
    }
    npcs = {
        3078: fx["npc"],
        2692: config_decoder.NpcConfig(
            npc_id=2692, name="Chicken", combat_level=1, size=1,
            actions=[None, "Attack", None, None, None],
        ),
        4626: config_decoder.NpcConfig(
            npc_id=4626, name="Cook", combat_level=-1, size=1,
            actions=["Talk-to", None, None, None, None],
        ),
    }
    locs = {
        1535: fx["loc"],
        100: config_decoder.LocConfig(loc_id=100, name="Fence", interact_type=1, blocks_projectile=False),
        101: config_decoder.LocConfig(loc_id=101, name="Gate", interact_type=1, blocks_projectile=False, actions=["Open", None, None, None, None]),
        200: config_decoder.LocConfig(loc_id=200, name="Castle wall", interact_type=1, blocks_projectile=True, map_area_id=87),
        201: config_decoder.LocConfig(loc_id=201, name="Castle door", interact_type=1, blocks_projectile=True, actions=["Open", None, None, None, None]),
        202: config_decoder.LocConfig(loc_id=202, name="Castle pillar", interact_type=1, blocks_projectile=True),
        300: config_decoder.LocConfig(loc_id=300, name="Farmhouse", size_x=2, size_y=3, interact_type=2, blocks_projectile=True),
        400: config_decoder.LocConfig(loc_id=400, name="Bridge railing", interact_type=1, blocks_projectile=False),
        500: config_decoder.LocConfig(loc_id=500, name="Bush", interact_type=1, blocks_projectile=False),
        501: config_decoder.LocConfig(loc_id=501, name="Flowers", interact_type=0, blocks_projectile=False),
        600: config_decoder.LocConfig(loc_id=600, name="Bank booth", interact_type=2, blocks_projectile=True, actions=["Bank", "Collect", None, None, None], map_area_id=87),
        601: config_decoder.LocConfig(loc_id=601, name="Altar", interact_type=2, blocks_projectile=False, actions=["Pray-at", None, None, None, None], map_area_id=87),
        602: config_decoder.LocConfig(loc_id=602, name="Anvil", interact_type=2, blocks_projectile=False, actions=["Smith", None, None, None, None], map_area_id=87),
        603: config_decoder.LocConfig(loc_id=603, name="Cooking range", interact_type=2, blocks_projectile=False, actions=["Cook", None, None, None, None], map_area_id=87),
    }
    full_locs = list(map_locs) + [
        map_decoder.MapLoc(loc_id=600, plane=0, x=22, y=22, loc_type=10, rotation=0),
        map_decoder.MapLoc(loc_id=601, plane=0, x=45, y=15, loc_type=10, rotation=0),
        map_decoder.MapLoc(loc_id=602, plane=0, x=38, y=38, loc_type=10, rotation=0),
        map_decoder.MapLoc(loc_id=603, plane=0, x=21, y=18, loc_type=10, rotation=0),
    ]
    loc_defs = dict(base_loc_defs)
    poi_cat: Dict[int, str] = {}
    for lid, lcfg in locs.items():
        loc_defs.setdefault(
            lid,
            map_decoder.LocCollisionDef(
                size_x=lcfg.size_x,
                size_y=lcfg.size_y,
                interact_type=lcfg.interact_type,
                blocks_projectile=lcfg.blocks_projectile,
                is_gate=lcfg.is_door_or_gate,
            ),
        )
        cat = classify_loc_poi(lcfg)
        if cat is not None:
            poi_cat[lid] = cat

    cfg_counts = _populate_configs_and_fts(
        conn,
        underlays=underlays,
        overlays=overlays,
        areas=areas,
        items=items,
        npcs=npcs,
        locs=locs,
        varbits={502: fx["varbit"]},
        varps={101: fx["varp"]},
        enums={812: fx["enum"]},
        structs={2001: fx["struct"]},
        params={451: fx["param"]},
        dbtables={0: fx["dbtable"]},
        dbrows={17: fx["dbrow"]},
    )

    with _CRegionAnalyzer(max_range=safespot_range) as analyzer:
        planes_total, pois_total = _index_region_planes(
            conn,
            analyzer,
            region_id=map_decoder.region_group_id(50, 50),
            rx=50,
            rz=50,
            terrain=terrain,
            map_locs=full_locs,
            loc_defs=loc_defs,
            locs_by_id=locs,
            poi_cat_by_loc_id=poi_cat,
            underlays=underlays,
            overlays=overlays,
            areas=areas,
            planes=(0,),
        )
        uses_c11 = analyzer.uses_c11

    conn.execute(
        "INSERT INTO search_fts (kind, entity_id, title, subtitle, body) VALUES (?, ?, ?, ?, ?)",
        ("region", 12850, "Lumbridge (50_50)", "Region #12850 | world (3200,3200)", "lumbridge region_50_50"),
    )
    elapsed = round(time.perf_counter() - t0, 4)
    summary: Dict[str, Any] = {
        "schema_version": ATLAS_SCHEMA_VERSION,
        "mode": "mock",
        "cache_id": 0,
        "archive2_revision": 0,
        "archive5_revision": 0,
        "built_at_utc": "2026-01-01T00:00:00Z",
        "c11_safespot_kernel": uses_c11,
        "safespot_range": int(safespot_range),
        "planes_indexed": [0],
        "archive2_errors": 0,
        "regions_decoded": 1,
        "regions_skipped": 0,
        "region_planes_stored": planes_total,
        "world_pois_stored": pois_total,
        "build_seconds": elapsed,
        "cs2_scripts": 0,
        "cs2_varbit_refs": 0,
        "cs2_varp_refs": 0,
        "cs2_widget_refs": 0,
        **cfg_counts,
    }
    conn.executemany(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
        [(k, json.dumps(v) if not isinstance(v, str) else v) for k, v in summary.items()],
    )
    conn.commit()
    conn.close()
    return summary
