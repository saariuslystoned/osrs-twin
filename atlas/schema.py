"""SQLite + FTS5 schema for the FreeRuneScape Complete World & Cache Atlas."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Union

ATLAS_SCHEMA_VERSION = "freerunescape.atlas.v1"

# Canonical OSRS skill IDs matching Archive 2 DBTable 0 (Quests) & CS2 stat indices
STAT_ID_TO_NAME: dict[int, str] = {
    0: "Attack",
    1: "Defence",
    2: "Strength",
    3: "Hitpoints",
    4: "Ranged",
    5: "Prayer",
    6: "Magic",
    7: "Cooking",
    8: "Woodcutting",
    9: "Fletching",
    10: "Fishing",
    11: "Firemaking",
    12: "Crafting",
    13: "Smithing",
    14: "Mining",
    15: "Herblore",
    16: "Agility",
    17: "Thieving",
    18: "Slayer",
    19: "Farming",
    20: "Runecraft",
    21: "Hunter",
    22: "Construction",
    23: "Sailing",
}

POI_CATEGORIES: tuple[str, ...] = (
    "bank",
    "altar",
    "anvil",
    "furnace",
    "range",
    "spinning_wheel",
    "fairy_ring",
    "spirit_tree",
    "teleport",
    "dungeon",
    "stairs_ladder",
    "shortcut",
    "door_gate",
    "tree",
    "rock",
    "shop_stall",
    "farming",
    "crafting",
    "other",
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    examine TEXT NOT NULL DEFAULT '',
    cost INTEGER NOT NULL DEFAULT 1,
    high_alch INTEGER NOT NULL DEFAULT 0,
    low_alch INTEGER NOT NULL DEFAULT 0,
    ge_tradeable INTEGER NOT NULL DEFAULT 0,
    members INTEGER NOT NULL DEFAULT 0,
    stackable INTEGER NOT NULL DEFAULT 0,
    weight INTEGER NOT NULL DEFAULT 0,
    wear_pos1 INTEGER NOT NULL DEFAULT -1,
    category INTEGER NOT NULL DEFAULT -1,
    note_id INTEGER NOT NULL DEFAULT -1,
    note_template INTEGER NOT NULL DEFAULT -1,
    placeholder_id INTEGER NOT NULL DEFAULT -1,
    actions_json TEXT NOT NULL DEFAULT '[]',
    ground_actions_json TEXT NOT NULL DEFAULT '[]',
    params_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_items_name ON items(name);
CREATE INDEX IF NOT EXISTS idx_items_ge ON items(ge_tradeable, members);

CREATE TABLE IF NOT EXISTS npcs (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    combat_level INTEGER NOT NULL DEFAULT -1,
    size INTEGER NOT NULL DEFAULT 1,
    stats_json TEXT NOT NULL DEFAULT '[]',
    actions_json TEXT NOT NULL DEFAULT '[]',
    category INTEGER NOT NULL DEFAULT -1,
    varbit_id INTEGER NOT NULL DEFAULT -1,
    varp_id INTEGER NOT NULL DEFAULT -1,
    transforms_json TEXT NOT NULL DEFAULT '[]',
    clickable INTEGER NOT NULL DEFAULT 1,
    follower INTEGER NOT NULL DEFAULT 0,
    params_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_npcs_name ON npcs(name);
CREATE INDEX IF NOT EXISTS idx_npcs_varbit ON npcs(varbit_id) WHERE varbit_id >= 0;
CREATE INDEX IF NOT EXISTS idx_npcs_varp ON npcs(varp_id) WHERE varp_id >= 0;

CREATE TABLE IF NOT EXISTS locs (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    size_x INTEGER NOT NULL DEFAULT 1,
    size_y INTEGER NOT NULL DEFAULT 1,
    interact_type INTEGER NOT NULL DEFAULT 2,
    blocks_projectile INTEGER NOT NULL DEFAULT 1,
    wall_or_door INTEGER NOT NULL DEFAULT -1,
    is_door_or_gate INTEGER NOT NULL DEFAULT 0,
    actions_json TEXT NOT NULL DEFAULT '[]',
    category INTEGER NOT NULL DEFAULT -1,
    map_area_id INTEGER NOT NULL DEFAULT -1,
    varbit_id INTEGER NOT NULL DEFAULT -1,
    varp_id INTEGER NOT NULL DEFAULT -1,
    transforms_json TEXT NOT NULL DEFAULT '[]',
    params_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_locs_name ON locs(name);
CREATE INDEX IF NOT EXISTS idx_locs_varbit ON locs(varbit_id) WHERE varbit_id >= 0;
CREATE INDEX IF NOT EXISTS idx_locs_varp ON locs(varp_id) WHERE varp_id >= 0;
CREATE INDEX IF NOT EXISTS idx_locs_area ON locs(map_area_id) WHERE map_area_id >= 0;

CREATE TABLE IF NOT EXISTS varbits (
    id INTEGER PRIMARY KEY,
    varp_id INTEGER NOT NULL,
    lsb INTEGER NOT NULL,
    msb INTEGER NOT NULL,
    bit_width INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_varbits_varp ON varbits(varp_id);

CREATE TABLE IF NOT EXISTS varps (
    id INTEGER PRIMARY KEY,
    client_type INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS enums (
    id INTEGER PRIMARY KEY,
    key_type TEXT NOT NULL DEFAULT '',
    val_type TEXT NOT NULL DEFAULT '',
    default_int INTEGER NOT NULL DEFAULT 0,
    default_str TEXT NOT NULL DEFAULT 'null',
    entry_count INTEGER NOT NULL DEFAULT 0,
    entries_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS structs (
    id INTEGER PRIMARY KEY,
    param_count INTEGER NOT NULL DEFAULT 0,
    params_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS params (
    id INTEGER PRIMARY KEY,
    type_char TEXT NOT NULL DEFAULT '',
    script_var_type INTEGER,
    default_int INTEGER NOT NULL DEFAULT 0,
    default_str TEXT
);

CREATE TABLE IF NOT EXISTS underlays (
    id INTEGER PRIMARY KEY,
    rgb INTEGER NOT NULL,
    rgb_hex TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS overlays (
    id INTEGER PRIMARY KEY,
    rgb INTEGER NOT NULL,
    rgb_hex TEXT NOT NULL,
    secondary_rgb INTEGER NOT NULL DEFAULT -1,
    texture_id INTEGER NOT NULL DEFAULT -1,
    hide_underlay INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS areas (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    clean_name TEXT NOT NULL,
    sprite_id INTEGER NOT NULL DEFAULT -1,
    color_hex TEXT NOT NULL DEFAULT '#ffffff',
    text_size INTEGER NOT NULL DEFAULT 0,
    category INTEGER NOT NULL DEFAULT -1,
    actions_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_areas_name ON areas(clean_name);

CREATE TABLE IF NOT EXISTS quests (
    row_id INTEGER PRIMARY KEY,
    quest_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    sort_name TEXT NOT NULL,
    members INTEGER NOT NULL DEFAULT 0,
    difficulty INTEGER NOT NULL DEFAULT 0,
    length INTEGER NOT NULL DEFAULT 0,
    quest_points INTEGER NOT NULL DEFAULT 0,
    start_plane INTEGER,
    start_x INTEGER,
    start_y INTEGER,
    start_npcs_json TEXT NOT NULL DEFAULT '[]',
    skill_reqs_json TEXT NOT NULL DEFAULT '[]',
    prereq_rows_json TEXT NOT NULL DEFAULT '[]',
    xp_rewards_json TEXT NOT NULL DEFAULT '[]',
    description TEXT NOT NULL DEFAULT '',
    release_date TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_quests_name ON quests(name);

CREATE TABLE IF NOT EXISTS dbtables (
    table_id INTEGER PRIMARY KEY,
    column_count INTEGER NOT NULL DEFAULT 0,
    row_count INTEGER NOT NULL DEFAULT 0,
    schema_json TEXT NOT NULL DEFAULT '{}',
    sample_text TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS dbrows (
    row_id INTEGER PRIMARY KEY,
    table_id INTEGER NOT NULL,
    primary_label TEXT NOT NULL DEFAULT '',
    summary_text TEXT NOT NULL DEFAULT '',
    columns_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_dbrows_table ON dbrows(table_id);

CREATE TABLE IF NOT EXISTS regions (
    region_id INTEGER NOT NULL,
    plane INTEGER NOT NULL,
    region_x INTEGER NOT NULL,
    region_z INTEGER NOT NULL,
    min_x INTEGER NOT NULL,
    min_z INTEGER NOT NULL,
    area_label TEXT NOT NULL DEFAULT '',
    walkable_tiles INTEGER NOT NULL DEFAULT 0,
    water_tiles INTEGER NOT NULL DEFAULT 0,
    wall_tiles INTEGER NOT NULL DEFAULT 0,
    solid_tiles INTEGER NOT NULL DEFAULT 0,
    door_count INTEGER NOT NULL DEFAULT 0,
    safespot_1x1_tiles INTEGER NOT NULL DEFAULT 0,
    safespot_2x2_tiles INTEGER NOT NULL DEFAULT 0,
    component_count INTEGER NOT NULL DEFAULT 0,
    locs_total INTEGER NOT NULL DEFAULT 0,
    avg_r INTEGER NOT NULL DEFAULT 20,
    avg_g INTEGER NOT NULL DEFAULT 26,
    avg_b INTEGER NOT NULL DEFAULT 34,
    terrain_rgb_zlib BLOB NOT NULL,
    col_flags_zlib BLOB NOT NULL,
    safespot_zlib BLOB NOT NULL,
    PRIMARY KEY (region_id, plane)
);
CREATE INDEX IF NOT EXISTS idx_regions_plane_xy ON regions(plane, region_x, region_z);

CREATE TABLE IF NOT EXISTS world_pois (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    region_id INTEGER NOT NULL,
    plane INTEGER NOT NULL,
    world_x INTEGER NOT NULL,
    world_y INTEGER NOT NULL,
    loc_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    loc_type INTEGER NOT NULL,
    rotation INTEGER NOT NULL,
    actions_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_pois_region_plane ON world_pois(region_id, plane);
CREATE INDEX IF NOT EXISTS idx_pois_cat_plane_xy ON world_pois(category, plane, world_x, world_y);
CREATE INDEX IF NOT EXISTS idx_pois_loc ON world_pois(loc_id);
CREATE INDEX IF NOT EXISTS idx_pois_plane_xy ON world_pois(plane, world_x, world_y);

CREATE TABLE IF NOT EXISTS cs2_scripts (
    script_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    instruction_count INTEGER NOT NULL DEFAULT 0,
    branch_count INTEGER NOT NULL DEFAULT 0,
    switch_count INTEGER NOT NULL DEFAULT 0,
    decode_status TEXT NOT NULL DEFAULT 'ok'
);

CREATE TABLE IF NOT EXISTS cs2_varbit_refs (
    script_id INTEGER NOT NULL,
    varbit_id INTEGER NOT NULL,
    access_kind TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (script_id, varbit_id, access_kind)
);
CREATE INDEX IF NOT EXISTS idx_cs2_vb ON cs2_varbit_refs(varbit_id);

CREATE TABLE IF NOT EXISTS cs2_varp_refs (
    script_id INTEGER NOT NULL,
    varp_id INTEGER NOT NULL,
    access_kind TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (script_id, varp_id, access_kind)
);
CREATE INDEX IF NOT EXISTS idx_cs2_vp ON cs2_varp_refs(varp_id);

CREATE TABLE IF NOT EXISTS cs2_widget_refs (
    script_id INTEGER NOT NULL,
    packed_component INTEGER NOT NULL,
    interface_id INTEGER NOT NULL,
    child_id INTEGER NOT NULL,
    source_kind TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (script_id, packed_component, source_kind)
);
CREATE INDEX IF NOT EXISTS idx_cs2_widget_iface ON cs2_widget_refs(interface_id);

CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    kind UNINDEXED,
    entity_id UNINDEXED,
    title,
    subtitle,
    body,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


def init_atlas_db(db_path: Union[str, Path], *, overwrite: bool = False) -> sqlite3.Connection:
    """Create or open an Atlas SQLite database with the canonical schema."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if overwrite and path.exists():
        path.unlink()
        for suffix in ("-wal", "-shm"):
            side = Path(str(path) + suffix)
            if side.exists():
                side.unlink()
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn
