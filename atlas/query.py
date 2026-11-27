"""Read-only SQLite + FTS5 Query, Spatial POI, Live Companion & Routing Engine.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Strictly read-only. Never writes to game state, never stores credentials or raw
player names, and works 100% offline with optional opt-in public Wiki Prices.
"""

from __future__ import annotations

import base64
import json
import math
import re
import sqlite3
import struct
import time
import zlib
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from decoders import map_decoder
from sim import combat, world_router
from tools import osrs_copilot, twin_parity_bridge

from .schema import POI_CATEGORIES, STAT_ID_TO_NAME

# Canonical 32-bit OSRS collision flag names for human-readable tile inspection
COLLISION_FLAG_BITS: Tuple[Tuple[int, str], ...] = (
    (1 << 0, "W_NW"),
    (1 << 1, "W_N"),
    (1 << 2, "W_NE"),
    (1 << 3, "W_E"),
    (1 << 4, "W_SE"),
    (1 << 5, "W_S"),
    (1 << 6, "W_SW"),
    (1 << 7, "W_W"),
    (1 << 8, "LOC"),
    (1 << 9, "V_NW"),
    (1 << 10, "V_N"),
    (1 << 11, "V_NE"),
    (1 << 12, "V_E"),
    (1 << 13, "V_SE"),
    (1 << 14, "V_S"),
    (1 << 15, "V_SW"),
    (1 << 16, "V_W"),
    (1 << 17, "VIS_LOC"),
    (1 << 18, "WR_GROUND_DECOR"),
    (1 << 19, "BLOCK_NPC_AND_PLAYERS"),
    (1 << 20, "ROOF"),
    (1 << 21, "WR_GRND"),
    (1 << 24, "BLOCK_ALL"),
    (1 << 25, "NPCS_OR_PLAYERS"),
)

# Extended iconic Gielinor jump landmarks for instant map navigation
MAP_LANDMARKS: Dict[str, Tuple[int, int, int]] = {
    "lumbridge": (3222, 3218, 0),
    "varrock": (3213, 3424, 0),
    "grand_exchange": (3165, 3487, 0),
    "falador": (2965, 3378, 0),
    "draynor": (3093, 3244, 0),
    "al_kharid": (3293, 3174, 0),
    "edgeville": (3087, 3496, 0),
    "port_sarim": (3023, 3208, 0),
    "rimmington": (2957, 3214, 0),
    "barbarian_village": (3082, 3420, 0),
    "camelot": (2757, 3477, 0),
    "seers_village": (2725, 3485, 0),
    "catherby": (2809, 3439, 0),
    "ardougne": (2662, 3305, 0),
    "yanille": (2606, 3093, 0),
    "gnome_stronghold": (2461, 3444, 0),
    "prifddinas": (3264, 6065, 0),
    "burthorpe": (2899, 3544, 0),
    "canifis": (3495, 3488, 0),
    "kourend": (1638, 3673, 0),
    "varlamore": (1680, 3106, 0),
    "ferox_enclave": (3135, 3629, 0),
    "wilderness_volcano": (3185, 3945, 0),
    "karamja": (2918, 3176, 0),
    "rellekka": (2659, 3661, 0),
    "zanaris": (2412, 4434, 0),
}

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_']+")


def decode_collision_flag_names(flags: int) -> List[str]:
    return [name for bit, name in COLLISION_FLAG_BITS if (flags & bit) != 0]


def decode_safespot_byte(val: int) -> Dict[str, Any]:
    return {
        "raw": int(val),
        "safe_1x1": bool(val & 0x01),
        "safe_2x2": bool(val & 0x02),
        "barrier_edge": bool(val & 0x04),
        "target_score": (int(val) >> 3) & 0x1F,
    }


def _combat_level(skills: Mapping[str, int]) -> int:
    atk = int(skills.get("Attack", 1))
    st = int(skills.get("Strength", 1))
    df = int(skills.get("Defence", 1))
    hp = int(skills.get("Hitpoints", 10))
    pr = int(skills.get("Prayer", 1))
    rg = int(skills.get("Ranged", 1))
    mg = int(skills.get("Magic", 1))
    base = 0.25 * (df + hp + (pr // 2))
    melee = 0.325 * (atk + st)
    ranged = 0.325 * ((rg // 2) + rg)
    magic = 0.325 * ((mg // 2) + mg)
    return int(math.floor(base + max(melee, ranged, magic)))


class _PriceCache:
    """Short-lived in-memory TTL cache for optional public OSRS Wiki Real-Time Prices."""

    def __init__(self, ttl_sec: float = 90.0) -> None:
        self.ttl_sec = ttl_sec
        self._latest: Dict[str, Any] = {}
        self._latest_ts: float = 0.0
        self._flips_cache: Dict[Tuple[int, int, int, bool], Tuple[float, Dict[str, Any]]] = {}

    def get_item_price(self, item_id: int, *, mock_mode: bool = False) -> Optional[Dict[str, Any]]:
        if mock_mode:
            rec = osrs_copilot.MOCK_LATEST["data"].get(str(item_id))
            if rec is None:
                return None
            return self._format_price(item_id, rec, source="mock_fixture")
        now = time.monotonic()
        if not self._latest or (now - self._latest_ts) > self.ttl_sec:
            try:
                resp = osrs_copilot._http_get_json(f"{osrs_copilot.WIKI_PRICES_BASE}/latest", timeout=8.0)
                self._latest = resp.get("data", {}) if isinstance(resp, dict) else {}
                self._latest_ts = now
            except Exception:
                return None
        rec = self._latest.get(str(item_id))
        if not isinstance(rec, dict):
            return None
        return self._format_price(item_id, rec, source=osrs_copilot.WIKI_PRICES_BASE)

    @staticmethod
    def _format_price(item_id: int, rec: Mapping[str, Any], *, source: str) -> Dict[str, Any]:
        high = rec.get("high")
        low = rec.get("low")
        tax = osrs_copilot.compute_ge_tax(int(high), item_id=item_id) if isinstance(high, int) else 0
        margin = (int(high) - int(low) - tax) if (isinstance(high, int) and isinstance(low, int)) else None
        return {
            "source": source,
            "high": high,
            "low": low,
            "ge_tax": tax,
            "net_margin_gp": margin,
            "high_time": rec.get("highTime"),
            "low_time": rec.get("lowTime"),
        }

    def get_flips(
        self, budget_gp: int, min_volume_1h: int, max_results: int, *, mock_mode: bool = False
    ) -> Dict[str, Any]:
        key = (int(budget_gp), int(min_volume_1h), int(max_results), bool(mock_mode))
        now = time.monotonic()
        cached = self._flips_cache.get(key)
        if cached is not None and (now - cached[0]) <= self.ttl_sec:
            return cached[1]
        res = osrs_copilot.best_flips(
            budget_gp=budget_gp,
            min_volume_1h=min_volume_1h,
            max_results=max_results,
            mock_mode=mock_mode,
        )
        self._flips_cache[key] = (now, res)
        return res


class AtlasDB:
    """Thread-safe read-only query interface over an `atlas.sqlite` database."""

    def __init__(self, db_path: Union[str, Path]) -> None:
        self.db_path = Path(db_path)
        if not self.db_path.is_file():
            raise FileNotFoundError(f"Atlas SQLite DB not found: {self.db_path}")
        self._price_cache = _PriceCache()
        self._world_graph = world_router.build_default_world_graph()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------
    # Metadata & Overview
    # ------------------------------------------------------------------

    def get_stats(self) -> Dict[str, Any]:
        with self._connect() as conn:
            meta: Dict[str, Any] = {}
            for row in conn.execute("SELECT key, value FROM meta").fetchall():
                try:
                    meta[row["key"]] = json.loads(row["value"])
                except (ValueError, TypeError):
                    meta[row["key"]] = row["value"]
            poi_cats = {
                r["category"]: int(r["cnt"])
                for r in conn.execute(
                    "SELECT category, COUNT(*) AS cnt FROM world_pois GROUP BY category ORDER BY cnt DESC"
                ).fetchall()
            }
            meta["poi_counts_by_category"] = poi_cats
            meta["db_size_bytes"] = self.db_path.stat().st_size
            return meta

    def get_world_overview(self, plane: int = 0) -> Dict[str, Any]:
        """Return compact region grid & summary metadata for pan/zoom world rendering."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT region_id, region_x, region_z, min_x, min_z, area_label,
                          walkable_tiles, water_tiles, safespot_1x1_tiles, safespot_2x2_tiles,
                          door_count, avg_r, avg_g, avg_b
                   FROM regions WHERE plane = ? ORDER BY region_x, region_z""",
                (int(plane),),
            ).fetchall()
            quests = conn.execute(
                """SELECT row_id, name, members, quest_points, start_plane, start_x, start_y
                   FROM quests WHERE start_plane = ? AND start_x IS NOT NULL AND start_y IS NOT NULL""",
                (int(plane),),
            ).fetchall()
        regions = [
            {
                "id": r["region_id"],
                "rx": r["region_x"],
                "rz": r["region_z"],
                "min_x": r["min_x"],
                "min_z": r["min_z"],
                "label": r["area_label"],
                "walk": r["walkable_tiles"],
                "water": r["water_tiles"],
                "s1": r["safespot_1x1_tiles"],
                "s2": r["safespot_2x2_tiles"],
                "doors": r["door_count"],
                "rgb": [r["avg_r"], r["avg_g"], r["avg_b"]],
            }
            for r in rows
        ]
        quest_pins = [
            {
                "row_id": q["row_id"],
                "name": q["name"],
                "members": bool(q["members"]),
                "qp": q["quest_points"],
                "x": q["start_x"],
                "y": q["start_y"],
                "plane": q["start_plane"],
            }
            for q in quests
        ]
        return {
            "plane": int(plane),
            "region_count": len(regions),
            "regions": regions,
            "quest_pins": quest_pins,
            "landmarks": {k: list(v) for k, v in MAP_LANDMARKS.items()},
            "poi_categories": list(POI_CATEGORIES),
        }

    # ------------------------------------------------------------------
    # Global FTS5 Omnisearch (<10 ms across all entities)
    # ------------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        kind: Optional[str] = None,
        limit: int = 30,
    ) -> List[Dict[str, Any]]:
        cleaned = query.strip()
        if not cleaned:
            return []
        lim = max(1, min(int(limit), 200))
        results: List[Dict[str, Any]] = []
        seen: set[Tuple[str, int]] = set()

        with self._connect() as conn:
            # 1. Exact numeric ID lookup across core tables
            if cleaned.isdigit():
                eid = int(cleaned)
                id_tables = (
                    ("item", "SELECT id, name, members FROM items WHERE id = ?"),
                    ("npc", "SELECT id, name, combat_level FROM npcs WHERE id = ?"),
                    ("loc", "SELECT id, name, size_x FROM locs WHERE id = ?"),
                    ("varbit", "SELECT id, varp_id, bit_width FROM varbits WHERE id = ?"),
                    ("varp", "SELECT id, client_type, 0 FROM varps WHERE id = ?"),
                    ("quest", "SELECT row_id, name, quest_points FROM quests WHERE row_id = ? OR quest_id = ?"),
                    ("region", "SELECT region_id, area_label, region_x FROM regions WHERE region_id = ? AND plane = 0"),
                    ("cs2", "SELECT script_id, name, instruction_count FROM cs2_scripts WHERE script_id = ?"),
                )
                for tbl_kind, sql in id_tables:
                    if kind and kind != tbl_kind:
                        continue
                    params = (eid, eid) if sql.count("?") == 2 else (eid,)
                    r = conn.execute(sql, params).fetchone()
                    if r is not None:
                        rid = int(r[0])
                        title = str(r[1]) if r[1] else f"{tbl_kind.upper()} #{rid}"
                        sub = f"Exact ID match ({tbl_kind} #{rid})"
                        results.append(
                            {"kind": tbl_kind, "id": rid, "title": title, "subtitle": sub, "snippet": ""}
                        )
                        seen.add((tbl_kind, rid))

            # 2. FTS5 prefix & phrase search
            tokens = _FTS_TOKEN_RE.findall(cleaned)
            if tokens:
                fts_expr = " ".join(f'"{t}"*' for t in tokens[:8])
                sql = """
                    SELECT kind, entity_id, title, subtitle,
                           snippet(search_fts, 4, '[', ']', '...', 12) AS snip
                    FROM search_fts
                    WHERE search_fts MATCH ?
                """
                params_list: List[Any] = [fts_expr]
                if kind:
                    sql += " AND kind = ?"
                    params_list.append(kind)
                sql += " ORDER BY bm25(search_fts, 10.0, 4.0, 1.0) LIMIT ?"
                params_list.append(lim)
                try:
                    for row in conn.execute(sql, params_list).fetchall():
                        key = (str(row["kind"]), int(row["entity_id"]))
                        if key in seen:
                            continue
                        seen.add(key)
                        results.append(
                            {
                                "kind": row["kind"],
                                "id": int(row["entity_id"]),
                                "title": row["title"],
                                "subtitle": row["subtitle"],
                                "snippet": row["snip"] or "",
                            }
                        )
                except sqlite3.OperationalError:
                    pass

        return results[:lim]

    # ------------------------------------------------------------------
    # Deep Entity Inspector with Full Cross-References
    # ------------------------------------------------------------------

    def get_entity(
        self,
        kind: str,
        entity_id: int,
        *,
        include_live_price: bool = False,
        mock_mode: bool = False,
    ) -> Optional[Dict[str, Any]]:
        k = kind.lower().strip()
        eid = int(entity_id)
        with self._connect() as conn:
            if k == "item":
                r = conn.execute("SELECT * FROM items WHERE id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                out: Dict[str, Any] = {
                    "kind": "item",
                    "id": r["id"],
                    "name": r["name"],
                    "examine": r["examine"],
                    "cost": r["cost"],
                    "high_alch": r["high_alch"],
                    "low_alch": r["low_alch"],
                    "ge_tradeable": bool(r["ge_tradeable"]),
                    "members": bool(r["members"]),
                    "stackable": bool(r["stackable"]),
                    "weight_g": r["weight"],
                    "wear_pos1": r["wear_pos1"],
                    "category": r["category"],
                    "note_id": r["note_id"],
                    "placeholder_id": r["placeholder_id"],
                    "actions": json.loads(r["actions_json"]),
                    "ground_actions": json.loads(r["ground_actions_json"]),
                    "params": json.loads(r["params_json"]),
                }
                if include_live_price and out["ge_tradeable"]:
                    price = self._price_cache.get_item_price(eid, mock_mode=mock_mode)
                    if price is not None:
                        out["live_price"] = price
                        if isinstance(price.get("high"), int):
                            out["high_alch_net_gp"] = out["high_alch"] - int(price["high"])
                return out

            if k == "npc":
                r = conn.execute("SELECT * FROM npcs WHERE id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                tids = [int(t) for t in json.loads(r["transforms_json"]) if int(t) >= 0]
                resolved_transforms = []
                if tids:
                    qmarks = ",".join("?" for _ in tids[:32])
                    tmap = {
                        int(tr["id"]): tr["name"]
                        for tr in conn.execute(f"SELECT id, name FROM npcs WHERE id IN ({qmarks})", tids[:32]).fetchall()
                    }
                    resolved_transforms = [{"id": tid, "name": tmap.get(tid, f"NPC #{tid}")} for tid in tids[:32]]
                quests_started = [
                    {"row_id": qr["row_id"], "name": qr["name"]}
                    for qr in conn.execute(
                        "SELECT row_id, name, start_npcs_json FROM quests WHERE start_npcs_json LIKE ?",
                        (f"%{eid}%",),
                    ).fetchall()
                    if eid in json.loads(qr["start_npcs_json"])
                ]
                return {
                    "kind": "npc",
                    "id": r["id"],
                    "name": r["name"],
                    "combat_level": r["combat_level"],
                    "size": r["size"],
                    "stats": json.loads(r["stats_json"]),
                    "actions": json.loads(r["actions_json"]),
                    "category": r["category"],
                    "varbit_id": r["varbit_id"],
                    "varp_id": r["varp_id"],
                    "transforms": resolved_transforms,
                    "clickable": bool(r["clickable"]),
                    "follower": bool(r["follower"]),
                    "params": json.loads(r["params_json"]),
                    "quests_started": quests_started,
                }

            if k == "loc":
                r = conn.execute("SELECT * FROM locs WHERE id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                placements = [
                    {
                        "region_id": p["region_id"],
                        "plane": p["plane"],
                        "x": p["world_x"],
                        "y": p["world_y"],
                        "category": p["category"],
                        "loc_type": p["loc_type"],
                        "rotation": p["rotation"],
                    }
                    for p in conn.execute(
                        "SELECT region_id, plane, world_x, world_y, category, loc_type, rotation FROM world_pois WHERE loc_id = ? LIMIT 60",
                        (eid,),
                    ).fetchall()
                ]
                total_placements = int(
                    conn.execute("SELECT COUNT(*) FROM world_pois WHERE loc_id = ?", (eid,)).fetchone()[0]
                )
                return {
                    "kind": "loc",
                    "id": r["id"],
                    "name": r["name"],
                    "size_x": r["size_x"],
                    "size_y": r["size_y"],
                    "interact_type": r["interact_type"],
                    "blocks_projectile": bool(r["blocks_projectile"]),
                    "wall_or_door": r["wall_or_door"],
                    "is_door_or_gate": bool(r["is_door_or_gate"]),
                    "actions": json.loads(r["actions_json"]),
                    "category": r["category"],
                    "map_area_id": r["map_area_id"],
                    "varbit_id": r["varbit_id"],
                    "varp_id": r["varp_id"],
                    "transforms": json.loads(r["transforms_json"]),
                    "params": json.loads(r["params_json"]),
                    "world_placements_total": total_placements,
                    "world_placements": placements,
                }

            if k == "quest":
                r = conn.execute("SELECT * FROM quests WHERE row_id = ? OR quest_id = ?", (eid, eid)).fetchone()
                if r is None:
                    return None
                start_npcs = json.loads(r["start_npcs_json"])
                npc_details = []
                if start_npcs:
                    qmarks = ",".join("?" for _ in start_npcs)
                    nmap = {
                        int(nr["id"]): nr["name"]
                        for nr in conn.execute(f"SELECT id, name FROM npcs WHERE id IN ({qmarks})", start_npcs).fetchall()
                    }
                    npc_details = [{"id": nid, "name": nmap.get(nid, f"NPC #{nid}")} for nid in start_npcs]
                prereq_ids = json.loads(r["prereq_rows_json"])
                prereq_details = []
                if prereq_ids:
                    qmarks = ",".join("?" for _ in prereq_ids)
                    pmap = {
                        int(pr["row_id"]): pr["name"]
                        for pr in conn.execute(f"SELECT row_id, name FROM quests WHERE row_id IN ({qmarks})", prereq_ids).fetchall()
                    }
                    prereq_details = [{"row_id": pid, "name": pmap.get(pid, f"QuestRow #{pid}")} for pid in prereq_ids]
                return {
                    "kind": "quest",
                    "id": r["row_id"],
                    "quest_id": r["quest_id"],
                    "name": r["name"],
                    "members": bool(r["members"]),
                    "difficulty": r["difficulty"],
                    "length": r["length"],
                    "quest_points": r["quest_points"],
                    "start_coord": (
                        {"plane": r["start_plane"], "x": r["start_x"], "y": r["start_y"]}
                        if r["start_x"] is not None
                        else None
                    ),
                    "start_npcs": npc_details,
                    "skill_requirements": json.loads(r["skill_reqs_json"]),
                    "prerequisites": prereq_details,
                    "xp_rewards": json.loads(r["xp_rewards_json"]),
                    "description": r["description"],
                    "release_date": r["release_date"],
                }

            if k == "varbit":
                r = conn.execute("SELECT * FROM varbits WHERE id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                npcs_ref = [
                    {"id": nr["id"], "name": nr["name"]}
                    for nr in conn.execute("SELECT id, name FROM npcs WHERE varbit_id = ? LIMIT 30", (eid,)).fetchall()
                ]
                locs_ref = [
                    {"id": lr["id"], "name": lr["name"]}
                    for lr in conn.execute("SELECT id, name FROM locs WHERE varbit_id = ? LIMIT 30", (eid,)).fetchall()
                ]
                cs2_ref = [
                    {"script_id": cr["script_id"], "name": cr["name"], "access": cr["access_kind"], "count": cr["count"]}
                    for cr in conn.execute(
                        """SELECT r.script_id, s.name, r.access_kind, r.count
                           FROM cs2_varbit_refs r LEFT JOIN cs2_scripts s ON s.script_id = r.script_id
                           WHERE r.varbit_id = ? ORDER BY r.count DESC LIMIT 40""",
                        (eid,),
                    ).fetchall()
                ]
                return {
                    "kind": "varbit",
                    "id": r["id"],
                    "varp_id": r["varp_id"],
                    "lsb": r["lsb"],
                    "msb": r["msb"],
                    "bit_width": r["bit_width"],
                    "max_value": (1 << int(r["bit_width"])) - 1,
                    "npcs_using": npcs_ref,
                    "locs_using": locs_ref,
                    "cs2_scripts": cs2_ref,
                }

            if k == "varp":
                r = conn.execute("SELECT * FROM varps WHERE id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                vbs = [
                    {"id": v["id"], "lsb": v["lsb"], "msb": v["msb"]}
                    for v in conn.execute("SELECT id, lsb, msb FROM varbits WHERE varp_id = ? ORDER BY lsb", (eid,)).fetchall()
                ]
                cs2_ref = [
                    {"script_id": cr["script_id"], "name": cr["name"], "access": cr["access_kind"], "count": cr["count"]}
                    for cr in conn.execute(
                        """SELECT r.script_id, s.name, r.access_kind, r.count
                           FROM cs2_varp_refs r LEFT JOIN cs2_scripts s ON s.script_id = r.script_id
                           WHERE r.varp_id = ? ORDER BY r.count DESC LIMIT 40""",
                        (eid,),
                    ).fetchall()
                ]
                return {
                    "kind": "varp",
                    "id": r["id"],
                    "client_type": r["client_type"],
                    "varbits": vbs,
                    "cs2_scripts": cs2_ref,
                }

            if k == "enum":
                r = conn.execute("SELECT * FROM enums WHERE id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                return {
                    "kind": "enum",
                    "id": r["id"],
                    "key_type": r["key_type"],
                    "val_type": r["val_type"],
                    "default_int": r["default_int"],
                    "default_str": r["default_str"],
                    "entry_count": r["entry_count"],
                    "entries": json.loads(r["entries_json"]),
                }

            if k == "area":
                r = conn.execute("SELECT * FROM areas WHERE id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                regs = [
                    {"region_id": rr["region_id"], "rx": rr["region_x"], "rz": rr["region_z"], "min_x": rr["min_x"], "min_z": rr["min_z"]}
                    for rr in conn.execute(
                        "SELECT region_id, region_x, region_z, min_x, min_z FROM regions WHERE plane = 0 AND area_label = ? LIMIT 30",
                        (r["clean_name"],),
                    ).fetchall()
                ]
                return {
                    "kind": "area",
                    "id": r["id"],
                    "name": r["clean_name"],
                    "sprite_id": r["sprite_id"],
                    "color_hex": r["color_hex"],
                    "text_size": r["text_size"],
                    "category": r["category"],
                    "actions": json.loads(r["actions_json"]),
                    "regions": regs,
                }

            if k == "dbrow":
                r = conn.execute("SELECT * FROM dbrows WHERE row_id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                tbl = conn.execute("SELECT schema_json FROM dbtables WHERE table_id = ?", (r["table_id"],)).fetchone()
                return {
                    "kind": "dbrow",
                    "id": r["row_id"],
                    "table_id": r["table_id"],
                    "primary_label": r["primary_label"],
                    "summary": r["summary_text"],
                    "columns": json.loads(r["columns_json"]),
                    "table_schema": json.loads(tbl["schema_json"]) if tbl else {},
                }

            if k == "cs2":
                r = conn.execute("SELECT * FROM cs2_scripts WHERE script_id = ?", (eid,)).fetchone()
                if r is None:
                    return None
                vbs = [
                    {"varbit_id": x["varbit_id"], "access": x["access_kind"], "count": x["count"]}
                    for x in conn.execute("SELECT varbit_id, access_kind, count FROM cs2_varbit_refs WHERE script_id = ?", (eid,)).fetchall()
                ]
                vps = [
                    {"varp_id": x["varp_id"], "access": x["access_kind"], "count": x["count"]}
                    for x in conn.execute("SELECT varp_id, access_kind, count FROM cs2_varp_refs WHERE script_id = ?", (eid,)).fetchall()
                ]
                wids = [
                    {"interface_id": x["interface_id"], "child_id": x["child_id"], "kind": x["source_kind"], "count": x["count"]}
                    for x in conn.execute("SELECT interface_id, child_id, source_kind, count FROM cs2_widget_refs WHERE script_id = ?", (eid,)).fetchall()
                ]
                return {
                    "kind": "cs2",
                    "id": r["script_id"],
                    "name": r["name"],
                    "instruction_count": r["instruction_count"],
                    "branch_count": r["branch_count"],
                    "switch_count": r["switch_count"],
                    "varbit_refs": vbs,
                    "varp_refs": vps,
                    "widget_refs": wids,
                }

            if k == "region":
                r = conn.execute(
                    """SELECT region_id, plane, region_x, region_z, min_x, min_z, area_label,
                              walkable_tiles, water_tiles, wall_tiles, solid_tiles, door_count,
                              safespot_1x1_tiles, safespot_2x2_tiles, component_count, locs_total
                       FROM regions WHERE region_id = ? AND plane = 0""",
                    (eid,),
                ).fetchone()
                if r is None:
                    return None
                pois = [
                    {"x": p["world_x"], "y": p["world_y"], "loc_id": p["loc_id"], "name": p["name"], "category": p["category"]}
                    for p in conn.execute(
                        "SELECT world_x, world_y, loc_id, name, category FROM world_pois WHERE region_id = ? AND plane = 0 LIMIT 80",
                        (eid,),
                    ).fetchall()
                ]
                return {
                    "kind": "region",
                    "id": r["region_id"],
                    "region_key": f"{r['region_x']}_{r['region_z']}",
                    "area_label": r["area_label"],
                    "bounds": {"min_x": r["min_x"], "max_x": r["min_x"] + 63, "min_z": r["min_z"], "max_z": r["min_z"] + 63},
                    "center": {"x": r["min_x"] + 32, "y": r["min_z"] + 32, "plane": 0},
                    "walkable_tiles": r["walkable_tiles"],
                    "water_tiles": r["water_tiles"],
                    "wall_tiles": r["wall_tiles"],
                    "solid_tiles": r["solid_tiles"],
                    "door_count": r["door_count"],
                    "safespot_1x1_tiles": r["safespot_1x1_tiles"],
                    "safespot_2x2_tiles": r["safespot_2x2_tiles"],
                    "component_count": r["component_count"],
                    "locs_total": r["locs_total"],
                    "pois": pois,
                }
        return None

    # ------------------------------------------------------------------
    # Region Map Data, Tile Inspector & Global Spatial POI Finder
    # ------------------------------------------------------------------

    def get_region_detail(self, rx: int, rz: int, plane: int = 0) -> Optional[Dict[str, Any]]:
        """Return base64-encoded 64x64 terrain RGB, collision flags, safespot mask, and POIs."""
        rid = map_decoder.region_group_id(int(rx), int(rz))
        with self._connect() as conn:
            r = conn.execute(
                """SELECT region_id, plane, region_x, region_z, min_x, min_z, area_label,
                          walkable_tiles, water_tiles, wall_tiles, solid_tiles, door_count,
                          safespot_1x1_tiles, safespot_2x2_tiles, component_count, locs_total,
                          terrain_rgb_zlib, col_flags_zlib, safespot_zlib
                   FROM regions WHERE region_id = ? AND plane = ?""",
                (rid, int(plane)),
            ).fetchone()
            if r is None:
                return None
            pois = [
                {
                    "x": p["world_x"],
                    "y": p["world_y"],
                    "loc_id": p["loc_id"],
                    "name": p["name"],
                    "category": p["category"],
                    "actions": json.loads(p["actions_json"]),
                }
                for p in conn.execute(
                    """SELECT world_x, world_y, loc_id, name, category, actions_json
                       FROM world_pois WHERE region_id = ? AND plane = ?""",
                    (rid, int(plane)),
                ).fetchall()
            ]
        rgb_raw = zlib.decompress(r["terrain_rgb_zlib"])
        flags_raw = zlib.decompress(r["col_flags_zlib"])
        safe_raw = zlib.decompress(r["safespot_zlib"])
        return {
            "region_id": r["region_id"],
            "plane": r["plane"],
            "rx": r["region_x"],
            "rz": r["region_z"],
            "min_x": r["min_x"],
            "min_z": r["min_z"],
            "area_label": r["area_label"],
            "stats": {
                "walkable": r["walkable_tiles"],
                "water": r["water_tiles"],
                "walls": r["wall_tiles"],
                "solids": r["solid_tiles"],
                "doors": r["door_count"],
                "safespot_1x1": r["safespot_1x1_tiles"],
                "safespot_2x2": r["safespot_2x2_tiles"],
                "components": r["component_count"],
                "locs_total": r["locs_total"],
            },
            "terrain_rgb_b64": base64.b64encode(rgb_raw).decode("ascii"),
            "col_flags_b64": base64.b64encode(flags_raw).decode("ascii"),
            "safespot_b64": base64.b64encode(safe_raw).decode("ascii"),
            "pois": pois,
        }

    def inspect_tile(self, world_x: int, world_y: int, plane: int = 0) -> Dict[str, Any]:
        """Inspect exact 32-bit collision flags, safespot status, placed objects, and nearby POIs."""
        wx, wy, pl = int(world_x), int(world_y), int(plane)
        rx, rz = wx >> 6, wy >> 6
        lx, ly = wx & 63, wy & 63
        rid = map_decoder.region_group_id(rx, rz)
        idx = lx * 64 + ly

        with self._connect() as conn:
            r = conn.execute(
                "SELECT area_label, col_flags_zlib, safespot_zlib FROM regions WHERE region_id = ? AND plane = ?",
                (rid, pl),
            ).fetchone()
            if r is None:
                return {
                    "found": False,
                    "coord": {"x": wx, "y": wy, "plane": pl},
                    "region_id": rid,
                    "region_key": f"{rx}_{rz}",
                }
            flags_raw = zlib.decompress(r["col_flags_zlib"])
            safe_raw = zlib.decompress(r["safespot_zlib"])
            col_flags = struct.unpack_from("<I", flags_raw, idx * 4)[0]
            safe_byte = safe_raw[idx]

            local_pois = [
                {
                    "loc_id": p["loc_id"],
                    "name": p["name"],
                    "category": p["category"],
                    "x": p["world_x"],
                    "y": p["world_y"],
                    "dist": max(abs(p["world_x"] - wx), abs(p["world_y"] - wy)),
                    "actions": json.loads(p["actions_json"]),
                }
                for p in conn.execute(
                    """SELECT loc_id, name, category, world_x, world_y, actions_json
                       FROM world_pois
                       WHERE plane = ? AND world_x BETWEEN ? AND ? AND world_y BETWEEN ? AND ?
                       ORDER BY ((world_x - ?) * (world_x - ?) + (world_y - ?) * (world_y - ?))
                       LIMIT 20""",
                    (pl, wx - 4, wx + 4, wy - 4, wy + 4, wx, wx, wy, wy),
                ).fetchall()
            ]

        nearest_bank = self.nearest_pois(wx, wy, plane=pl, category="bank", limit=1)
        nearest_altar = self.nearest_pois(wx, wy, plane=pl, category="altar", limit=1)
        return {
            "found": True,
            "coord": {"x": wx, "y": wy, "plane": pl},
            "local": {"x": lx, "y": ly},
            "region_id": rid,
            "region_key": f"{rx}_{rz}",
            "area_label": r["area_label"],
            "collision_flags_hex": f"0x{col_flags:08X}",
            "collision_flags_int": col_flags,
            "collision_flag_names": decode_collision_flag_names(col_flags),
            "player_walkable": (col_flags & int(map_decoder.COL_SQ_BLOCKED)) == 0,
            "npc_walkable": (col_flags & int(map_decoder.COL_NPC_SQ_BLOCKED)) == 0,
            "blocks_projectile": (col_flags & int(map_decoder.OSRSCollisionFlag.VIS_LOC)) != 0,
            "safespot": decode_safespot_byte(safe_byte),
            "nearby_objects": local_pois,
            "nearest_bank": nearest_bank[0] if nearest_bank else None,
            "nearest_altar": nearest_altar[0] if nearest_altar else None,
        }

    def nearest_pois(
        self,
        world_x: int,
        world_y: int,
        *,
        plane: Optional[int] = 0,
        category: Optional[str] = None,
        name_query: Optional[str] = None,
        limit: int = 15,
    ) -> List[Dict[str, Any]]:
        """Find nearest functional world POIs across the entire OSRS map (<5 ms)."""
        wx, wy = int(world_x), int(world_y)
        lim = max(1, min(int(limit), 100))

        # Deduplicate adjacent multi-tile banks/altars by clustering within 4 tiles
        clauses: List[str] = []
        params: List[Any] = []
        if plane is not None:
            clauses.append("p.plane = ?")
            params.append(int(plane))
        if category:
            clauses.append("p.category = ?")
            params.append(category.lower().strip())
        if name_query:
            clauses.append("p.name LIKE ?")
            params.append(f"%{name_query.strip()}%")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        sql = f"""
            SELECT p.region_id, p.plane, p.world_x, p.world_y, p.loc_id, p.name, p.category,
                   p.actions_json, r.area_label,
                   ((p.world_x - ?) * (p.world_x - ?) + (p.world_y - ?) * (p.world_y - ?)) AS d2
            FROM world_pois p
            LEFT JOIN regions r ON r.region_id = p.region_id AND r.plane = p.plane
            {where}
            ORDER BY d2 ASC
            LIMIT ?
        """
        full_params = [wx, wx, wy, wy, *params, lim * 5]
        out: List[Dict[str, Any]] = []
        seen_clusters: List[Tuple[int, int, str]] = []

        with self._connect() as conn:
            for row in conn.execute(sql, full_params).fetchall():
                px, py, nm = int(row["world_x"]), int(row["world_y"]), str(row["name"])
                # Deduplicate identical adjacent tiles (e.g. 6 bank booths in a row)
                if any(abs(px - sx) <= 4 and abs(py - sy) <= 4 and nm == sn for sx, sy, sn in seen_clusters):
                    continue
                seen_clusters.append((px, py, nm))
                cheb = max(abs(px - wx), abs(py - wy))
                out.append(
                    {
                        "name": nm,
                        "category": row["category"],
                        "loc_id": int(row["loc_id"]),
                        "x": px,
                        "y": py,
                        "plane": int(row["plane"]),
                        "region_id": int(row["region_id"]),
                        "region_key": f"{px >> 6}_{py >> 6}",
                        "area_label": row["area_label"] or "",
                        "chebyshev_tiles": cheb,
                        "euclidean_tiles": round(math.sqrt(float(row["d2"])), 1),
                        "est_run_sec": round(((cheb + 1) // 2) * 0.6, 1),
                        "actions": json.loads(row["actions_json"]),
                    }
                )
                if len(out) >= lim:
                    break
        return out

    # ------------------------------------------------------------------
    # Multi-Region C11 World Routing & Combat DPS
    # ------------------------------------------------------------------

    def route(
        self,
        start: Union[str, Tuple[int, int, int], Tuple[int, int]],
        goal: Union[str, Tuple[int, int, int], Tuple[int, int]],
        *,
        agility_lvl: int = 1,
        magic_lvl: int = 1,
        running: bool = True,
        varbits: Optional[Mapping[int, int]] = None,
    ) -> Dict[str, Any]:
        """Compute fastest OSRS world route using C11 `frs_wgraph_find_route`."""
        def resolve_pt(pt: Any) -> Tuple[int, int, int]:
            if isinstance(pt, str):
                key = pt.strip().lower().replace(" ", "_")
                if key in self._world_graph.landmarks:
                    return self._world_graph.landmarks[key]
                if key in MAP_LANDMARKS:
                    return MAP_LANDMARKS[key]
                parts = [p.strip() for p in pt.split(",")]
                if len(parts) in (2, 3) and all(p.lstrip("-").isdigit() for p in parts):
                    return (int(parts[0]), int(parts[1]), int(parts[2]) if len(parts) == 3 else 0)
                raise KeyError(f"Unknown landmark or coordinate: {pt!r}")
            if len(pt) == 2:
                return (int(pt[0]), int(pt[1]), 0)
            return (int(pt[0]), int(pt[1]), int(pt[2]))

        s_coord = resolve_pt(start)
        g_coord = resolve_pt(goal)
        res = world_router.route_world(
            s_coord,
            g_coord,
            agility_lvl=int(agility_lvl),
            magic_lvl=int(magic_lvl),
            running=bool(running),
            varbits=varbits,
            graph=self._world_graph,
        )
        return {
            "found": bool(res["reachable"]),
            "backend": res["backend"],
            "start": list(s_coord),
            "goal": list(g_coord),
            "total_ticks": res["total_ticks"],
            "total_seconds": res["sim_time_s"],
            "portals_used": res["portals_used"],
            "waypoints": [list(wp) for wp in res["waypoints"]],
        }

    def calc_dps(
        self,
        *,
        style: str = "melee",
        attack_lvl: int = 70,
        strength_lvl: int = 70,
        ranged_lvl: int = 70,
        magic_lvl: int = 70,
        equip_atk: int = 65,
        equip_str: int = 65,
        attack_speed_ticks: int = 4,
        spell_base_max_hit: int = 20,
        magic_dmg_mult: float = 1.0,
        npc_def_lvl: int = 50,
        npc_def_bonus: int = 20,
        npc_magic_lvl: int = 1,
        npc_hp: int = 100,
        stance: str = "aggressive",
        prayer_mult: float = 1.0,
        gear_mult: float = 1.0,
    ) -> Dict[str, Any]:
        """Compute exact Melee, Ranged, or Magic DPS & TTK."""
        st = style.lower().strip()
        if st == "melee":
            return osrs_copilot.sim_dps(
                attack_lvl=attack_lvl,
                strength_lvl=strength_lvl,
                equip_atk=equip_atk,
                equip_str=equip_str,
                attack_speed_ticks=attack_speed_ticks,
                npc_def_lvl=npc_def_lvl,
                npc_def_bonus=npc_def_bonus,
                npc_hp=npc_hp,
                stance=stance,
            )
        if st == "ranged":
            eff = combat.compute_effective_level(ranged_lvl, 3 if stance == "accurate" else 0, prayer_mult)
            atk_roll = combat.compute_ranged_attack_roll(eff, equip_atk, gear_mult)
            def_roll = combat.compute_npc_defence_roll(npc_def_lvl, npc_def_bonus)
            max_hit = combat.compute_ranged_max_hit(eff, equip_str, gear_mult)
        elif st == "magic":
            eff = combat.compute_effective_level(magic_lvl, 0, prayer_mult)
            atk_roll = combat.compute_magic_attack_roll(eff, equip_atk, gear_mult)
            def_roll = combat.compute_npc_magic_defence_roll(npc_magic_lvl, npc_def_bonus)
            max_hit = combat.compute_magic_max_hit(spell_base_max_hit, magic_dmg_mult)
        else:
            raise ValueError(f"Unsupported style: {style!r}")

        hit_chance = combat.compute_hit_chance(atk_roll, def_roll)
        avg_hit = hit_chance * (max_hit / 2.0)
        interval = attack_speed_ticks * 0.6
        dps = avg_hit / interval
        ttk_sec = (npc_hp / avg_hit) * interval if avg_hit > 0 else None
        return {
            "style": st,
            "max_hit": max_hit,
            "attack_roll": atk_roll,
            "defence_roll": def_roll,
            "hit_chance": round(hit_chance, 6),
            "avg_hit": round(avg_hit, 6),
            "attack_speed_ticks": attack_speed_ticks,
            "dps": round(dps, 6),
            "npc_hp": npc_hp,
            "mean_ttk_sec": round(ttk_sec, 2) if ttk_sec is not None else None,
        }

    def get_flips(
        self,
        budget_gp: int = 1_000_000,
        min_volume_1h: int = 200,
        max_results: int = 15,
        *,
        mock_mode: bool = False,
    ) -> Dict[str, Any]:
        return self._price_cache.get_flips(
            budget_gp=budget_gp,
            min_volume_1h=min_volume_1h,
            max_results=max_results,
            mock_mode=mock_mode,
        )

    # ------------------------------------------------------------------
    # Live Read-Only RuneLite Companion State (Dink + WikiSync + Quests)
    # ------------------------------------------------------------------

    def get_live_companion_state(
        self,
        runs_dir: Optional[Union[str, Path]] = None,
        *,
        mock_mode: bool = False,
    ) -> Dict[str, Any]:
        """Merge sanitized live RuneLite Dink/WikiSync telemetry with Atlas Quest & Region DB."""
        dink_events: List[Dict[str, Any]] = []
        wikisync: Dict[str, Any] = {"levels": {}, "xp": {}, "quests": {}, "varbits": {}, "varps": {}}
        sources: List[str] = []

        if mock_mode:
            raw_dink, raw_ws, _ = twin_parity_bridge.build_mock_parity_inputs()
            dink_events = [twin_parity_bridge._normalize_dink_record(e, redact_player=True) for e in raw_dink]
            wikisync = twin_parity_bridge._normalize_wikisync_snapshot(raw_ws)
            sources.append("mock_telemetry")
        elif runs_dir is not None:
            rdir = Path(runs_dir)
            dink_path = rdir / "dink-traces.jsonl"
            if dink_path.is_file():
                try:
                    dink_events = twin_parity_bridge.load_dink_jsonl(dink_path)
                    sources.append("dink-traces.jsonl")
                except Exception:
                    pass
            # Pick freshest available WikiSync snapshot
            for cand in (
                rdir / "lane5-initial-wikisync.json",
                rdir / "wikisync-latest.json",
                rdir / "lane5" / "wikisync-latest.json",
            ):
                if cand.is_file():
                    try:
                        wikisync = twin_parity_bridge.load_wikisync_snapshot(cand)
                        sources.append(cand.name)
                        break
                    except Exception:
                        pass

        # Merge skill levels (WikiSync base + latest Dink LEVEL events)
        skills: Dict[str, int] = {}
        for k, v in (wikisync.get("levels") or {}).items():
            if isinstance(v, (int, float)):
                skills[str(k)] = int(v)

        latest_region_id: Optional[int] = None
        completed_from_dink: Set[str] = set()
        recent_events: List[Dict[str, Any]] = []

        for ev in dink_events:
            extra = ev.get("extra") if isinstance(ev.get("extra"), dict) else {}
            rid = ev.get("regionId") or extra.get("regionId")
            if isinstance(rid, int) and 0 < rid <= 0xFFFF:
                latest_region_id = rid
            etype = str(ev.get("type", "")).upper()
            if etype == "LEVEL":
                all_sk = extra.get("allSkills")
                if isinstance(all_sk, dict):
                    for sk, lv in all_sk.items():
                        if isinstance(lv, (int, float)):
                            skills[twin_parity_bridge._canonical_skill_name(sk)] = max(
                                skills.get(twin_parity_bridge._canonical_skill_name(sk), 0), int(lv)
                            )
                lvl_sk = extra.get("levelledSkills")
                if isinstance(lvl_sk, dict):
                    for sk, lv in lvl_sk.items():
                        if isinstance(lv, (int, float)):
                            skills[twin_parity_bridge._canonical_skill_name(sk)] = max(
                                skills.get(twin_parity_bridge._canonical_skill_name(sk), 0), int(lv)
                            )
            elif etype == "QUEST":
                qn = extra.get("questName")
                if isinstance(qn, str) and qn.strip():
                    completed_from_dink.add(qn.strip().lower())

        for ev in reversed(dink_events[-25:]):
            extra = ev.get("extra") if isinstance(ev.get("extra"), dict) else {}
            etype = str(ev.get("type", "UNKNOWN")).upper()
            summary = ""
            if etype == "LOOT":
                items = extra.get("items") or []
                names = [f"{i.get('quantity', 1)}x {i.get('name', '?')}" for i in items[:4] if isinstance(i, dict)]
                summary = f"{extra.get('source', 'Loot')}: {', '.join(names)}"
            elif etype == "LEVEL":
                ls = extra.get("levelledSkills") or {}
                summary = ", ".join(f"{k} -> {v}" for k, v in ls.items())
            elif etype == "QUEST":
                summary = f"Completed {extra.get('questName', '?')} (+{extra.get('questPoints', '?')} QP)"
            elif etype == "KILL":
                summary = f"Killed {extra.get('npcName', '?')} (KC {extra.get('killCount', '?')})"
            elif etype == "DEATH":
                summary = f"Died (lost {extra.get('valueLost', 0):,} gp)"
            elif etype == "GRAND_EXCHANGE":
                it = extra.get("item") if isinstance(extra.get("item"), dict) else {}
                summary = f"{extra.get('status', 'GE')} {it.get('quantity', 1)}x {it.get('name', '?')}"
            recent_events.append(
                {
                    "type": etype,
                    "ts": ev.get("received_at"),
                    "region_id": ev.get("regionId"),
                    "summary": summary,
                }
            )

        # Evaluate readiness across ALL Atlas Quests using live skills + WikiSync quest states
        ws_quests: Dict[str, int] = {}
        for qn, st in (wikisync.get("quests") or {}).items():
            norm_st = twin_parity_bridge._normalize_quest_state(st)
            if norm_st is not None:
                ws_quests[str(qn).strip().lower()] = norm_st

        quests_ready: List[Dict[str, Any]] = []
        quests_active: List[Dict[str, Any]] = []
        quests_done: List[Dict[str, Any]] = []
        quests_locked: List[Dict[str, Any]] = []
        total_qp = 0

        with self._connect() as conn:
            all_q = conn.execute(
                """SELECT row_id, name, members, quest_points, difficulty, start_plane, start_x, start_y,
                          skill_reqs_json, prereq_rows_json, description
                   FROM quests ORDER BY members ASC, quest_points DESC, name ASC"""
            ).fetchall()

        done_row_ids: Set[int] = set()
        for qr in all_q:
            qlow = qr["name"].strip().lower()
            st = 2 if qlow in completed_from_dink else ws_quests.get(qlow, 0)
            if st == 2:
                done_row_ids.add(int(qr["row_id"]))
                total_qp += int(qr["quest_points"])

        for qr in all_q:
            qlow = qr["name"].strip().lower()
            st = 2 if qlow in completed_from_dink else ws_quests.get(qlow, 0)
            reqs = json.loads(qr["skill_reqs_json"])
            missing_skills = []
            for rq in reqs:
                sk_name = rq.get("skill", "")
                need = int(rq.get("level", 1))
                have = int(skills.get(sk_name, 1))
                if have < need:
                    missing_skills.append({"skill": sk_name, "have": have, "need": need})
            prereqs = [int(p) for p in json.loads(qr["prereq_rows_json"])]
            missing_prereqs = [p for p in prereqs if p not in done_row_ids]

            entry = {
                "row_id": int(qr["row_id"]),
                "name": qr["name"],
                "members": bool(qr["members"]),
                "qp": int(qr["quest_points"]),
                "difficulty": int(qr["difficulty"]),
                "start_coord": (
                    {"plane": qr["start_plane"], "x": qr["start_x"], "y": qr["start_y"]}
                    if qr["start_x"] is not None
                    else None
                ),
                "missing_skills": missing_skills,
                "missing_prereq_count": len(missing_prereqs),
                "description": qr["description"],
            }
            if st == 2:
                quests_done.append(entry)
            elif st == 1:
                quests_active.append(entry)
            elif not missing_skills and not missing_prereqs:
                quests_ready.append(entry)
            else:
                quests_locked.append(entry)

        # Resolve current region info + nearest POIs if we saw a regionId
        current_region: Optional[Dict[str, Any]] = None
        if latest_region_id is not None:
            current_region = self.get_entity("region", latest_region_id)

        total_level = sum(skills.values()) if skills else 0
        return {
            "active": bool(sources),
            "sources": sources,
            "player_pseudonym": wikisync.get("player") or (dink_events[-1].get("playerName") if dink_events else None),
            "combat_level": _combat_level(skills) if skills else 3,
            "total_level": total_level,
            "quest_points": total_qp,
            "skills": dict(sorted(skills.items())),
            "current_region_id": latest_region_id,
            "current_region": current_region,
            "dink_event_count": len(dink_events),
            "recent_events": recent_events,
            "quests_summary": {
                "completed": len(quests_done),
                "in_progress": len(quests_active),
                "ready_to_start": len(quests_ready),
                "locked": len(quests_locked),
                "ready_f2p": [q for q in quests_ready if not q["members"]][:25],
                "ready_p2p": [q for q in quests_ready if q["members"]][:25],
                "active": quests_active[:20],
                "done": quests_done[:30],
            },
        }
