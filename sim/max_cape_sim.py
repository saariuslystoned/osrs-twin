"""Clean-room OSRS Quest Cape & Max Cape (1->99, 24 skills) Monte Carlo primitive simulator.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Simulates full OSRS Quest Cape and Max Cape progression (both 23 classic skills
and 24 skills including Sailing, exact ``level_to_xp(99) == 13,034,431``) across
multiple playstyles and seeded Monte Carlo runs to rank the 12 atomic UI/engine
interaction primitives by action volume, game hours, LLM dead-time saved, token
savings, and Pareto cumulative coverage.

Strictly offline (``--mock`` default, zero external dependencies, Python 3.12+
stdlib) with optional read-only OpenRS2 Atlas SQLite quest ingestion (``--db``).
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

VERDICT_SCHEMA_VERSION = "freerunescape.twin.v1"
MAX_CAPE_SIM_SCHEMA = "freerunescape.max_cape_sim.v1"

# Exact OSRS timing & LLM ROI assumptions
LLM_UNTOOLED_TURN_SEC = 4.0
DETERMINISTIC_STEPPER_SEC = 0.6
LLM_SAVED_SEC_PER_ACTION = LLM_UNTOOLED_TURN_SEC - DETERMINISTIC_STEPPER_SEC  # 3.4s
LLM_TOKENS_SAVED_PER_ACTION = 1150  # ~1200 tok/turn raw LLM - ~50 tok/action amortized macro

# Canonical 23 classic skills + Sailing (24 total)
CLASSIC_23_SKILLS: Tuple[str, ...] = (
    "Attack",
    "Strength",
    "Defence",
    "Hitpoints",
    "Ranged",
    "Prayer",
    "Magic",
    "Cooking",
    "Woodcutting",
    "Fletching",
    "Fishing",
    "Firemaking",
    "Crafting",
    "Smithing",
    "Mining",
    "Herblore",
    "Agility",
    "Thieving",
    "Slayer",
    "Farming",
    "Runecraft",
    "Hunter",
    "Construction",
)
ALL_24_SKILLS: Tuple[str, ...] = CLASSIC_23_SKILLS + ("Sailing",)

SCENARIOS: Tuple[str, ...] = (
    "quest_cape_only",
    "max_cape_efficient",
    "max_cape_relaxed",
)

# Canonical 12 atomic UI/engine primitives and current osrs-terminal build status
PRIMITIVES: Tuple[str, ...] = (
    "banking_cycle",
    "make_x_skilling",
    "world_object_interact",
    "inventory_item_op",
    "combat_loop",
    "walking_minimap_hop",
    "npc_dialogue_advance",
    "loot_ground_items",
    "teleport_travel",
    "grand_exchange_trade",
    "spellbook_and_prayer_ui",
    "camera_and_targeting",
)

PRIMITIVE_STATUS: Dict[str, str] = {
    "walking_minimap_hop": "built_v02",
    "npc_dialogue_advance": "built_v02",
    "camera_and_targeting": "built_v02",
    "world_object_interact": "partial",
    "combat_loop": "partial",
    "grand_exchange_trade": "partial",
    "banking_cycle": "missing",
    "make_x_skilling": "missing",
    "inventory_item_op": "missing",
    "teleport_travel": "missing",
    "loot_ground_items": "missing",
    "spellbook_and_prayer_ui": "missing",
}

PRIMITIVE_DESCRIPTIONS: Dict[str, str] = {
    "banking_cycle": "Open bank, preset/search withdraw, deposit-all",
    "make_x_skilling": "Item-on-item/object -> Make-X -> Space -> wait inv complete",
    "world_object_interact": "Trees, rocks, agility obstacles, doors, stairs, altars, traps, patches",
    "inventory_item_op": "Shift-drop, eat, drink potion, equip, coin/essence pouches, bone-on-altar",
    "combat_loop": "Target/re-aggro NPC, kill cycle, prayer/eat/spec, safespot",
    "walking_minimap_hop": "Minimap/tile continuous movement hops",
    "npc_dialogue_advance": "Talk + Spacebar continues + numbered choices (quests, butler, masters, shops)",
    "loot_ground_items": "Loot drops, marks of grace, bones/herbs, salvage",
    "teleport_travel": "Spellbook/jewellery/PoH/fairy ring/spirit tree teleports",
    "grand_exchange_trade": "Search item, set qty/price, confirm, collect, reprice",
    "spellbook_and_prayer_ui": "Alch/burst/plank-make/enchant casts, prayer toggles",
    "camera_and_targeting": "Moving-NPC aim, right-click named menu, camera occlusion recovery",
}

# Relative game-time dwell weights (seconds of game time associated per atomic action)
# used to partition each skill/quest's exact game hours across its primitives.
GAME_TIME_WEIGHT_SEC: Dict[str, float] = {
    "banking_cycle": 5.5,
    "make_x_skilling": 22.0,
    "world_object_interact": 8.5,
    "inventory_item_op": 1.2,
    "combat_loop": 14.0,
    "walking_minimap_hop": 3.6,
    "npc_dialogue_advance": 2.4,
    "loot_ground_items": 2.0,
    "teleport_travel": 3.0,
    "grand_exchange_trade": 10.0,
    "spellbook_and_prayer_ui": 2.2,
    "camera_and_targeting": 1.5,
}

# =============================================================================
# Exact OSRS XP Curve
# =============================================================================


def level_to_xp(level: int) -> int:
    """Exact OSRS experience table formula (``level_to_xp(99) == 13,034,431``)."""
    lvl_i = int(level)
    if lvl_i <= 1:
        return 0
    acc = 0
    for lvl in range(1, lvl_i):
        acc += int(math.floor(lvl + 300.0 * (2.0 ** (lvl / 7.0))))
    return acc // 4


XP_TABLE: Tuple[int, ...] = tuple(level_to_xp(lvl) for lvl in range(0, 100))
LEVEL_99_XP: int = XP_TABLE[99]  # 13,034,431
STARTING_HITPOINTS_XP: int = XP_TABLE[10]  # 1,154


def xp_to_level(xp: float) -> int:
    """Convert cumulative XP into OSRS skill level (1..99)."""
    val = float(xp)
    for lvl in range(99, 0, -1):
        if val >= XP_TABLE[lvl]:
            return lvl
    return 1


# =============================================================================
# Quest Data Loading (Read-Only Atlas SQLite `quests`/`dbtable 0` or Built-In Mock)
# =============================================================================

DIFFICULTY_ID_TO_NAME: Dict[int, str] = {
    0: "Novice",
    1: "Intermediate",
    2: "Experienced",
    3: "Master",
    4: "Grandmaster",
    5: "Special",
}

# Built-in deterministic Quest Cape distribution matching OSRS cache (204 QP quests + 20 miniquests)
MOCK_QUEST_TIER_COUNTS: Dict[str, int] = {
    "Novice": 49,
    "Intermediate": 83,
    "Experienced": 38,
    "Master": 18,
    "Grandmaster": 6,
    "Special": 10,
}

MOCK_QUEST_CAPE_SKILL_REQS: Dict[str, int] = {
    "Agility": 70,
    "Attack": 50,
    "Construction": 70,
    "Cooking": 72,
    "Crafting": 70,
    "Defence": 65,
    "Farming": 70,
    "Firemaking": 75,
    "Fishing": 62,
    "Fletching": 70,
    "Herblore": 70,
    "Hitpoints": 50,
    "Hunter": 70,
    "Magic": 75,
    "Mining": 72,
    "Prayer": 50,
    "Ranged": 62,
    "Runecraft": 60,
    "Sailing": 65,
    "Slayer": 74,
    "Smithing": 72,
    "Strength": 60,
    "Thieving": 72,
    "Woodcutting": 74,
}

# Realistic Quest Cape cumulative XP rewards (converted from cache tenths-of-XP)
MOCK_QUEST_XP_REWARDS: Dict[str, float] = {
    "Agility": 573_963.0,
    "Attack": 78_087.0,
    "Construction": 76_650.0,
    "Cooking": 55_420.0,
    "Crafting": 155_144.0,
    "Defence": 96_937.0,
    "Farming": 175_500.0,
    "Firemaking": 57_275.0,
    "Fishing": 94_149.0,
    "Fletching": 54_324.0,
    "Herblore": 176_851.0,
    "Hitpoints": 69_312.0,
    "Hunter": 214_500.0,
    "Magic": 108_269.0,
    "Mining": 251_300.0,
    "Prayer": 59_432.0,
    "Ranged": 23_473.0,
    "Runecraft": 113_500.0,
    "Sailing": 85_000.0,
    "Slayer": 229_000.0,
    "Smithing": 204_500.0,
    "Strength": 118_175.0,
    "Thieving": 495_012.0,
    "Woodcutting": 132_887.0,
}


@dataclass(frozen=True)
class QuestCatalog:
    """Quest count breakdown, exact Quest Cape skill requirements, and XP rewards."""

    source: str
    total_quests: int
    total_quest_points: int
    miniquests_count: int
    tier_counts: Dict[str, int]
    skill_reqs: Dict[str, int]
    quest_xp_rewards: Dict[str, float]


def load_quest_catalog(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
) -> QuestCatalog:
    """Load quest difficulty tiers and skill requirements from Atlas SQLite or mock fixture."""
    use_mock = bool(mock or db_path is None)
    if use_mock:
        return QuestCatalog(
            source="mock_atlas_quests",
            total_quests=sum(MOCK_QUEST_TIER_COUNTS.values()),
            total_quest_points=361,
            miniquests_count=20,
            tier_counts=dict(MOCK_QUEST_TIER_COUNTS),
            skill_reqs=dict(MOCK_QUEST_CAPE_SKILL_REQS),
            quest_xp_rewards=dict(MOCK_QUEST_XP_REWARDS),
        )

    p = Path(db_path)  # type: ignore[arg-type]
    if not p.is_file():
        raise FileNotFoundError(f"Atlas SQLite database not found: {p}")

    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT difficulty, quest_points, skill_reqs_json, xp_rewards_json
            FROM quests
            """
        ).fetchall()
        # Verify dbtable 0 presence for OpenRS2 provenance
        dbtable0_cnt = int(
            conn.execute("SELECT COUNT(*) FROM dbrows WHERE table_id = 0").fetchone()[0]
        )
    finally:
        conn.close()

    tier_counts: Dict[str, int] = {name: 0 for name in DIFFICULTY_ID_TO_NAME.values()}
    skill_reqs: Dict[str, int] = {sk: 1 for sk in ALL_24_SKILLS}
    skill_reqs["Hitpoints"] = 10
    xp_rewards: Dict[str, float] = {sk: 0.0 for sk in ALL_24_SKILLS}

    total_quests = 0
    total_qp = 0
    miniquests = 0

    for row in rows:
        qp = int(row["quest_points"] or 0)
        if qp <= 0:
            miniquests += 1
            continue
        total_quests += 1
        total_qp += qp
        diff_name = DIFFICULTY_ID_TO_NAME.get(int(row["difficulty"] or 0), "Intermediate")
        tier_counts[diff_name] = tier_counts.get(diff_name, 0) + 1

        for req in json.loads(row["skill_reqs_json"] or "[]"):
            sk = str(req.get("skill", ""))
            lvl = int(req.get("level", 1))
            if sk in skill_reqs and lvl > skill_reqs[sk]:
                skill_reqs[sk] = lvl

        for xr in json.loads(row["xp_rewards_json"] or "[]"):
            sk = str(xr.get("skill", ""))
            # OSRS dbtable 0 encodes XP rewards in tenths of XP (10x)
            xp_val = float(xr.get("xp", 0)) / 10.0
            if sk in xp_rewards and xp_val > 0.0:
                xp_rewards[sk] += xp_val

    return QuestCatalog(
        source=f"openrs2_atlas_dbtable0 ({dbtable0_cnt} rows)",
        total_quests=total_quests,
        total_quest_points=total_qp,
        miniquests_count=miniquests,
        tier_counts=tier_counts,
        skill_reqs=skill_reqs,
        quest_xp_rewards=xp_rewards,
    )


# =============================================================================
# Per-Quest Difficulty Tier Atomic Profiles
# =============================================================================

@dataclass(frozen=True)
class QuestTierProfile:
    """Mean game duration and atomic primitive counts for one quest of a given tier."""

    hours: float
    actions: Mapping[str, float]
    boss_retry_prob: float = 0.0


QUEST_TIER_PROFILES: Dict[str, QuestTierProfile] = {
    "Novice": QuestTierProfile(
        hours=0.25,
        actions={
            "npc_dialogue_advance": 28.0,
            "walking_minimap_hop": 36.0,
            "world_object_interact": 18.0,
            "inventory_item_op": 12.0,
            "banking_cycle": 4.0,
            "teleport_travel": 2.0,
            "combat_loop": 4.0,
            "camera_and_targeting": 7.0,
            "loot_ground_items": 3.0,
            "grand_exchange_trade": 2.0,
            "make_x_skilling": 2.0,
            "spellbook_and_prayer_ui": 1.0,
        },
        boss_retry_prob=0.02,
    ),
    "Intermediate": QuestTierProfile(
        hours=0.55,
        actions={
            "npc_dialogue_advance": 52.0,
            "walking_minimap_hop": 78.0,
            "world_object_interact": 42.0,
            "inventory_item_op": 26.0,
            "banking_cycle": 8.0,
            "teleport_travel": 5.0,
            "combat_loop": 18.0,
            "camera_and_targeting": 15.0,
            "loot_ground_items": 8.0,
            "grand_exchange_trade": 4.0,
            "make_x_skilling": 5.0,
            "spellbook_and_prayer_ui": 5.0,
        },
        boss_retry_prob=0.04,
    ),
    "Experienced": QuestTierProfile(
        hours=1.05,
        actions={
            "npc_dialogue_advance": 86.0,
            "walking_minimap_hop": 135.0,
            "world_object_interact": 74.0,
            "inventory_item_op": 55.0,
            "banking_cycle": 14.0,
            "teleport_travel": 9.0,
            "combat_loop": 46.0,
            "camera_and_targeting": 28.0,
            "loot_ground_items": 16.0,
            "grand_exchange_trade": 6.0,
            "make_x_skilling": 8.0,
            "spellbook_and_prayer_ui": 18.0,
        },
        boss_retry_prob=0.08,
    ),
    "Master": QuestTierProfile(
        hours=1.85,
        actions={
            "npc_dialogue_advance": 138.0,
            "walking_minimap_hop": 215.0,
            "world_object_interact": 118.0,
            "inventory_item_op": 115.0,
            "banking_cycle": 22.0,
            "teleport_travel": 16.0,
            "combat_loop": 98.0,
            "camera_and_targeting": 52.0,
            "loot_ground_items": 26.0,
            "grand_exchange_trade": 9.0,
            "make_x_skilling": 10.0,
            "spellbook_and_prayer_ui": 48.0,
        },
        boss_retry_prob=0.14,
    ),
    "Grandmaster": QuestTierProfile(
        hours=3.40,
        actions={
            "npc_dialogue_advance": 210.0,
            "walking_minimap_hop": 325.0,
            "world_object_interact": 190.0,
            "inventory_item_op": 245.0,
            "banking_cycle": 36.0,
            "teleport_travel": 28.0,
            "combat_loop": 225.0,
            "camera_and_targeting": 96.0,
            "loot_ground_items": 40.0,
            "grand_exchange_trade": 14.0,
            "make_x_skilling": 12.0,
            "spellbook_and_prayer_ui": 140.0,
        },
        boss_retry_prob=0.25,
    ),
    "Special": QuestTierProfile(
        hours=0.45,
        actions={
            "npc_dialogue_advance": 46.0,
            "walking_minimap_hop": 58.0,
            "world_object_interact": 32.0,
            "inventory_item_op": 24.0,
            "banking_cycle": 8.0,
            "teleport_travel": 5.0,
            "combat_loop": 16.0,
            "camera_and_targeting": 12.0,
            "loot_ground_items": 6.0,
            "grand_exchange_trade": 4.0,
            "make_x_skilling": 8.0,
            "spellbook_and_prayer_ui": 4.0,
        },
        boss_retry_prob=0.05,
    ),
}


# =============================================================================
# 24-Skill Level-Bracket Training Models (Efficient vs Relaxed Main Account)
# =============================================================================

@dataclass(frozen=True)
class SkillBracket:
    """Single level-bracket training method with XP/hr and primitive actions/hr."""

    start_lvl: int
    end_lvl: int
    method: str
    xp_per_hour: float
    actions_per_hour: Mapping[str, float]
    variance_kind: str = "skilling"  # "combat" | "gathering" | "skilling" | "agility" | "thieving"


# Passive combat XP generated per 1.0 Slayer XP during Slayer training:
# (Real OSRS Slayer yields ~4.0 melee/ranged/magic XP + 1.33 HP XP per 1.0 Slayer XP.)
SLAYER_PASSIVE_XP_RATIO: Dict[str, Dict[str, float]] = {
    "efficient": {
        "Hitpoints": 1.25,
        "Attack": 0.90,
        "Strength": 1.15,
        "Defence": 0.70,
        "Ranged": 0.80,  # cannon + venator
        "Magic": 0.75,   # ice burst/barrage tasks
    },
    "relaxed": {
        "Hitpoints": 1.30,
        "Attack": 1.10,
        "Strength": 1.30,
        "Defence": 0.95,
        "Ranged": 0.65,
        "Magic": 0.25,
    },
}

# Passive Hitpoints XP per 1.0 primary combat XP trained outside Slayer
COMBAT_TO_HP_RATIO: Dict[str, float] = {
    "Attack": 0.333,
    "Strength": 0.333,
    "Defence": 0.333,
    "Ranged": 0.30,
    "Magic": 0.18,  # lower due to non-combat alch/plank-make spells
}


def _build_skill_brackets() -> Dict[str, Dict[str, Tuple[SkillBracket, ...]]]:
    """Return realistic level-bracket training tables for all 24 OSRS skills."""
    eff: Dict[str, Tuple[SkillBracket, ...]] = {
        "Slayer": (
            SkillBracket(
                1, 55, "Turael/Mazchna/Konar tasks", 20_000,
                {
                    "combat_loop": 150, "loot_ground_items": 95, "inventory_item_op": 85,
                    "walking_minimap_hop": 90, "banking_cycle": 10, "teleport_travel": 14,
                    "npc_dialogue_advance": 12, "camera_and_targeting": 75,
                    "spellbook_and_prayer_ui": 45, "world_object_interact": 20, "grand_exchange_trade": 3,
                }, "combat",
            ),
            SkillBracket(
                55, 75, "Nieve cannon + melee/burst tasks", 36_000,
                {
                    "combat_loop": 195, "loot_ground_items": 135, "inventory_item_op": 140,
                    "walking_minimap_hop": 95, "banking_cycle": 12, "teleport_travel": 16,
                    "npc_dialogue_advance": 10, "camera_and_targeting": 90,
                    "spellbook_and_prayer_ui": 115, "world_object_interact": 25, "grand_exchange_trade": 4,
                }, "combat",
            ),
            SkillBracket(
                75, 99, "Duradel burst/barrage + cannon tasks", 58_000,
                {
                    "combat_loop": 230, "loot_ground_items": 180, "inventory_item_op": 190,
                    "walking_minimap_hop": 110, "banking_cycle": 14, "teleport_travel": 18,
                    "npc_dialogue_advance": 9, "camera_and_targeting": 110,
                    "spellbook_and_prayer_ui": 185, "world_object_interact": 28, "grand_exchange_trade": 5,
                }, "combat",
            ),
        ),
        "Attack": (
            SkillBracket(
                1, 60, "Ammonite Crabs / Waterfall questing", 55_000,
                {
                    "combat_loop": 60, "walking_minimap_hop": 24, "inventory_item_op": 18,
                    "banking_cycle": 3, "teleport_travel": 2, "camera_and_targeting": 20,
                    "grand_exchange_trade": 2,
                }, "combat",
            ),
            SkillBracket(
                60, 99, "Sulphur Nagua / NMZ Dharok melee", 112_000,
                {
                    "combat_loop": 110, "inventory_item_op": 75, "spellbook_and_prayer_ui": 65,
                    "walking_minimap_hop": 20, "banking_cycle": 4, "teleport_travel": 3,
                    "camera_and_targeting": 35, "world_object_interact": 8, "grand_exchange_trade": 2,
                }, "combat",
            ),
        ),
        "Strength": (
            SkillBracket(
                1, 60, "Ammonite Crabs", 58_000,
                {
                    "combat_loop": 60, "walking_minimap_hop": 24, "inventory_item_op": 18,
                    "banking_cycle": 3, "teleport_travel": 2, "camera_and_targeting": 20,
                    "grand_exchange_trade": 2,
                }, "combat",
            ),
            SkillBracket(
                60, 99, "Sulphur Nagua / NMZ Dharok melee", 118_000,
                {
                    "combat_loop": 110, "inventory_item_op": 75, "spellbook_and_prayer_ui": 65,
                    "walking_minimap_hop": 20, "banking_cycle": 4, "teleport_travel": 3,
                    "camera_and_targeting": 35, "world_object_interact": 8, "grand_exchange_trade": 2,
                }, "combat",
            ),
        ),
        "Defence": (
            SkillBracket(
                1, 65, "Ammonite Crabs / Defensive melee", 55_000,
                {
                    "combat_loop": 60, "walking_minimap_hop": 24, "inventory_item_op": 18,
                    "banking_cycle": 3, "teleport_travel": 2, "camera_and_targeting": 20,
                    "grand_exchange_trade": 2,
                }, "combat",
            ),
            SkillBracket(
                65, 99, "Defensive Bursting / NMZ", 125_000,
                {
                    "combat_loop": 115, "inventory_item_op": 80, "spellbook_and_prayer_ui": 85,
                    "walking_minimap_hop": 32, "banking_cycle": 5, "teleport_travel": 4,
                    "camera_and_targeting": 40, "grand_exchange_trade": 2,
                }, "combat",
            ),
        ),
        "Hitpoints": (
            SkillBracket(
                10, 99, "Combat overflow (mostly passive from Slayer/Melee/Ranged)", 40_000,
                {
                    "combat_loop": 95, "inventory_item_op": 55, "spellbook_and_prayer_ui": 45,
                    "walking_minimap_hop": 20, "banking_cycle": 4, "camera_and_targeting": 30,
                }, "combat",
            ),
        ),
        "Ranged": (
            SkillBracket(
                1, 65, "Darts/Knives at Ammonite Crabs", 62_000,
                {
                    "combat_loop": 65, "walking_minimap_hop": 24, "inventory_item_op": 22,
                    "banking_cycle": 3, "teleport_travel": 2, "camera_and_targeting": 22,
                    "grand_exchange_trade": 2,
                }, "combat",
            ),
            SkillBracket(
                65, 99, "Maniacal Monkey Chinning", 520_000,
                {
                    "combat_loop": 140, "walking_minimap_hop": 180, "inventory_item_op": 110,
                    "spellbook_and_prayer_ui": 55, "banking_cycle": 6, "teleport_travel": 6,
                    "camera_and_targeting": 65, "loot_ground_items": 40, "grand_exchange_trade": 4,
                }, "combat",
            ),
        ),
        "Prayer": (
            SkillBracket(
                1, 99, "Chaos / PoH Gilded Altar Superior & Dragon Bones", 460_000,
                {
                    "inventory_item_op": 1350, "world_object_interact": 340, "npc_dialogue_advance": 95,
                    "walking_minimap_hop": 140, "banking_cycle": 42, "teleport_travel": 35,
                    "grand_exchange_trade": 6, "camera_and_targeting": 30,
                }, "skilling",
            ),
        ),
        "Magic": (
            SkillBracket(
                1, 70, "High Alchemy / Enchanting / Teleport-Alch", 120_000,
                {
                    "spellbook_and_prayer_ui": 1100, "inventory_item_op": 950, "banking_cycle": 15,
                    "grand_exchange_trade": 5, "teleport_travel": 12,
                }, "skilling",
            ),
            SkillBracket(
                70, 99, "Maniacal Monkey Ice Bursting / Barraging", 310_000,
                {
                    "combat_loop": 130, "walking_minimap_hop": 170, "spellbook_and_prayer_ui": 125,
                    "inventory_item_op": 115, "banking_cycle": 6, "teleport_travel": 6,
                    "camera_and_targeting": 60, "loot_ground_items": 35, "grand_exchange_trade": 4,
                }, "combat",
            ),
        ),
        "Cooking": (
            SkillBracket(
                1, 35, "Hosidius Range low-level fish", 75_000,
                {
                    "banking_cycle": 48, "world_object_interact": 48, "make_x_skilling": 48,
                    "walking_minimap_hop": 16, "grand_exchange_trade": 3,
                }, "skilling",
            ),
            SkillBracket(
                35, 99, "Jug of Wine fermentation", 420_000,
                {
                    "banking_cycle": 150, "make_x_skilling": 150, "inventory_item_op": 150,
                    "grand_exchange_trade": 8,
                }, "skilling",
            ),
        ),
        "Woodcutting": (
            SkillBracket(
                1, 35, "Normal / Oak trees", 28_000,
                {
                    "world_object_interact": 140, "inventory_item_op": 180, "walking_minimap_hop": 45,
                    "camera_and_targeting": 25,
                }, "gathering",
            ),
            SkillBracket(
                35, 90, "Teak powerchopping / Sulliusceps", 78_000,
                {
                    "world_object_interact": 210, "inventory_item_op": 420, "walking_minimap_hop": 60,
                    "camera_and_targeting": 40, "loot_ground_items": 15,
                }, "gathering",
            ),
            SkillBracket(
                90, 99, "Redwood trees", 70_000,
                {
                    "world_object_interact": 55, "inventory_item_op": 140, "banking_cycle": 8,
                    "walking_minimap_hop": 18, "camera_and_targeting": 12,
                }, "gathering",
            ),
        ),
        "Fletching": (
            SkillBracket(
                1, 52, "Bows / headless arrows", 140_000,
                {
                    "banking_cycle": 65, "make_x_skilling": 65, "inventory_item_op": 180,
                    "grand_exchange_trade": 4,
                }, "skilling",
            ),
            SkillBracket(
                52, 99, "Adamant / Rune Darts & Broad Arrows", 680_000,
                {
                    "inventory_item_op": 1950, "grand_exchange_trade": 10, "banking_cycle": 8,
                }, "skilling",
            ),
        ),
        "Fishing": (
            SkillBracket(
                1, 48, "Fly fishing trout & salmon", 34_000,
                {
                    "world_object_interact": 120, "inventory_item_op": 360, "walking_minimap_hop": 35,
                    "camera_and_targeting": 30,
                }, "gathering",
            ),
            SkillBracket(
                48, 99, "Barbarian fishing / Tempoross", 68_000,
                {
                    "world_object_interact": 165, "inventory_item_op": 640, "walking_minimap_hop": 50,
                    "camera_and_targeting": 42, "banking_cycle": 6,
                }, "gathering",
            ),
        ),
        "Firemaking": (
            SkillBracket(
                1, 50, "Oak / Willow / Maple line firemaking", 120_000,
                {
                    "inventory_item_op": 620, "banking_cycle": 44, "walking_minimap_hop": 88,
                    "grand_exchange_trade": 3,
                }, "skilling",
            ),
            SkillBracket(
                50, 99, "Wintertodt / Redwood line firemaking", 315_000,
                {
                    "world_object_interact": 180, "inventory_item_op": 520, "banking_cycle": 24,
                    "walking_minimap_hop": 95, "camera_and_targeting": 35, "grand_exchange_trade": 3,
                }, "skilling",
            ),
        ),
        "Crafting": (
            SkillBracket(
                1, 63, "Cut gems / Molten glassblowing", 125_000,
                {
                    "banking_cycle": 95, "make_x_skilling": 95, "inventory_item_op": 95,
                    "grand_exchange_trade": 5,
                }, "skilling",
            ),
            SkillBracket(
                63, 99, "Green/Black d'hide bodies & Air battlestaves", 320_000,
                {
                    "banking_cycle": 215, "make_x_skilling": 215, "inventory_item_op": 215,
                    "grand_exchange_trade": 10,
                }, "skilling",
            ),
        ),
        "Smithing": (
            SkillBracket(
                1, 40, "Knight's Sword + Iron/Steel bars", 55_000,
                {
                    "banking_cycle": 55, "world_object_interact": 55, "make_x_skilling": 55,
                    "walking_minimap_hop": 45, "grand_exchange_trade": 3,
                }, "skilling",
            ),
            SkillBracket(
                40, 99, "Blast Furnace Gold Bars", 330_000,
                {
                    "banking_cycle": 210, "walking_minimap_hop": 420, "world_object_interact": 420,
                    "inventory_item_op": 440, "grand_exchange_trade": 6, "camera_and_targeting": 40,
                }, "skilling",
            ),
        ),
        "Mining": (
            SkillBracket(
                1, 45, "Iron ore powermining", 42_000,
                {
                    "world_object_interact": 720, "inventory_item_op": 720, "walking_minimap_hop": 20,
                    "camera_and_targeting": 35,
                }, "gathering",
            ),
            SkillBracket(
                45, 99, "Granite / Blast Mine / Volcanic Mine", 75_000,
                {
                    "world_object_interact": 640, "inventory_item_op": 680, "walking_minimap_hop": 115,
                    "camera_and_targeting": 55, "banking_cycle": 12,
                }, "gathering",
            ),
        ),
        "Herblore": (
            SkillBracket(
                1, 52, "Attack / Energy / Prayer potions", 170_000,
                {
                    "banking_cycle": 150, "make_x_skilling": 150, "inventory_item_op": 150,
                    "grand_exchange_trade": 8,
                }, "skilling",
            ),
            SkillBracket(
                52, 99, "Super energy / Stamina / Super combat / Brews", 370_000,
                {
                    "banking_cycle": 185, "make_x_skilling": 185, "inventory_item_op": 185,
                    "grand_exchange_trade": 10,
                }, "skilling",
            ),
        ),
        "Agility": (
            SkillBracket(
                1, 60, "Draynor / Varrock / Canifis / Falador rooftops", 36_000,
                {
                    "world_object_interact": 460, "walking_minimap_hop": 150, "loot_ground_items": 16,
                    "camera_and_targeting": 85, "inventory_item_op": 12,
                }, "agility",
            ),
            SkillBracket(
                60, 92, "Seers / Pollnivneach / Hallowed Sepulchre", 62_000,
                {
                    "world_object_interact": 490, "walking_minimap_hop": 240, "loot_ground_items": 24,
                    "camera_and_targeting": 125, "teleport_travel": 35, "inventory_item_op": 25,
                }, "agility",
            ),
            SkillBracket(
                92, 99, "Hallowed Sepulchre Floors 1-5", 86_000,
                {
                    "world_object_interact": 420, "walking_minimap_hop": 460, "loot_ground_items": 45,
                    "camera_and_targeting": 160, "inventory_item_op": 45, "banking_cycle": 8,
                    "teleport_travel": 12,
                }, "agility",
            ),
        ),
        "Thieving": (
            SkillBracket(
                1, 55, "Cakes / Fruit stalls / Master Farmers", 58_000,
                {
                    "world_object_interact": 480, "inventory_item_op": 520, "camera_and_targeting": 160,
                    "banking_cycle": 10,
                }, "thieving",
            ),
            SkillBracket(
                55, 99, "Ardougne Knights / Pyramid Plunder", 220_000,
                {
                    "camera_and_targeting": 1150, "inventory_item_op": 360, "world_object_interact": 140,
                    "banking_cycle": 12, "walking_minimap_hop": 45, "spellbook_and_prayer_ui": 30,
                }, "thieving",
            ),
        ),
        "Farming": (
            SkillBracket(
                1, 45, "Allotments / Oak & Willow tree runs", 130_000,
                {
                    "teleport_travel": 42, "walking_minimap_hop": 180, "world_object_interact": 140,
                    "inventory_item_op": 160, "npc_dialogue_advance": 48, "banking_cycle": 18,
                    "grand_exchange_trade": 8, "camera_and_targeting": 35,
                }, "skilling",
            ),
            SkillBracket(
                45, 99, "Magic / Dragonfruit / Mahogany / Calquat tree runs (active hr)", 390_000,
                {
                    "teleport_travel": 68, "walking_minimap_hop": 240, "world_object_interact": 165,
                    "inventory_item_op": 210, "npc_dialogue_advance": 72, "banking_cycle": 22,
                    "grand_exchange_trade": 10, "camera_and_targeting": 42,
                }, "skilling",
            ),
        ),
        "Runecraft": (
            SkillBracket(
                1, 27, "Earth / Fire runes & GotR intro", 28_000,
                {
                    "banking_cycle": 45, "walking_minimap_hop": 210, "world_object_interact": 140,
                    "inventory_item_op": 90, "teleport_travel": 35,
                }, "skilling",
            ),
            SkillBracket(
                27, 99, "Lava Runes / ZMI / Guardians of the Rift", 74_000,
                {
                    "banking_cycle": 105, "inventory_item_op": 440, "teleport_travel": 105,
                    "world_object_interact": 210, "spellbook_and_prayer_ui": 110,
                    "walking_minimap_hop": 210, "camera_and_targeting": 55, "grand_exchange_trade": 4,
                }, "skilling",
            ),
        ),
        "Hunter": (
            SkillBracket(
                1, 63, "Birdhouse runs / Salamanders", 60_000,
                {
                    "world_object_interact": 290, "walking_minimap_hop": 150, "inventory_item_op": 140,
                    "teleport_travel": 24, "banking_cycle": 12, "camera_and_targeting": 65,
                }, "gathering",
            ),
            SkillBracket(
                63, 99, "Red/Black Chinchompas & Herbiboar", 142_000,
                {
                    "world_object_interact": 460, "walking_minimap_hop": 230, "inventory_item_op": 160,
                    "loot_ground_items": 85, "camera_and_targeting": 120, "banking_cycle": 8,
                    "teleport_travel": 8,
                }, "gathering",
            ),
        ),
        "Construction": (
            SkillBracket(
                1, 52, "Crude chairs -> Oak larders", 210_000,
                {
                    "world_object_interact": 460, "make_x_skilling": 230, "npc_dialogue_advance": 260,
                    "grand_exchange_trade": 5, "banking_cycle": 6,
                }, "skilling",
            ),
            SkillBracket(
                52, 99, "Mahogany Tables / Gnome Benches w/ Demon Butler", 660_000,
                {
                    "world_object_interact": 1120, "make_x_skilling": 560, "npc_dialogue_advance": 720,
                    "grand_exchange_trade": 10, "camera_and_targeting": 40,
                }, "skilling",
            ),
        ),
        "Sailing": (
            SkillBracket(
                1, 40, "Port Sarim / Pandemonium Courier Contracts & Charting", 36_000,
                {
                    "world_object_interact": 220, "walking_minimap_hop": 210, "npc_dialogue_advance": 55,
                    "banking_cycle": 14, "camera_and_targeting": 75, "inventory_item_op": 45,
                    "loot_ground_items": 20, "teleport_travel": 8,
                }, "gathering",
            ),
            SkillBracket(
                40, 75, "Barracuda Trials & Shipwreck Salvaging", 78_000,
                {
                    "world_object_interact": 340, "walking_minimap_hop": 280, "npc_dialogue_advance": 38,
                    "loot_ground_items": 75, "inventory_item_op": 120, "camera_and_targeting": 110,
                    "banking_cycle": 16, "teleport_travel": 10, "grand_exchange_trade": 3,
                }, "gathering",
            ),
            SkillBracket(
                75, 99, "High-tier Barracuda Trials & Deep-Sea Salvaging", 118_000,
                {
                    "world_object_interact": 380, "walking_minimap_hop": 320, "loot_ground_items": 95,
                    "inventory_item_op": 165, "camera_and_targeting": 135, "npc_dialogue_advance": 28,
                    "banking_cycle": 18, "teleport_travel": 12, "grand_exchange_trade": 4,
                }, "gathering",
            ),
        ),
    }

    # Relaxed / AFK main account brackets (lower intensity, lower clicks/hr, lower XP/hr)
    rel: Dict[str, Tuple[SkillBracket, ...]] = {
        "Slayer": (
            SkillBracket(
                1, 55, "Relaxed melee/ranged Slayer tasks", 14_000,
                {
                    "combat_loop": 115, "loot_ground_items": 75, "inventory_item_op": 60,
                    "walking_minimap_hop": 75, "banking_cycle": 8, "teleport_travel": 10,
                    "npc_dialogue_advance": 10, "camera_and_targeting": 55,
                    "spellbook_and_prayer_ui": 25, "world_object_interact": 16, "grand_exchange_trade": 2,
                }, "combat",
            ),
            SkillBracket(
                55, 75, "AFK melee/cannon Slayer", 24_000,
                {
                    "combat_loop": 145, "loot_ground_items": 105, "inventory_item_op": 95,
                    "walking_minimap_hop": 80, "banking_cycle": 10, "teleport_travel": 12,
                    "npc_dialogue_advance": 8, "camera_and_targeting": 65,
                    "spellbook_and_prayer_ui": 55, "world_object_interact": 20, "grand_exchange_trade": 3,
                }, "combat",
            ),
            SkillBracket(
                75, 99, "AFK Duradel melee/venator Slayer", 36_000,
                {
                    "combat_loop": 165, "loot_ground_items": 130, "inventory_item_op": 120,
                    "walking_minimap_hop": 85, "banking_cycle": 11, "teleport_travel": 14,
                    "npc_dialogue_advance": 7, "camera_and_targeting": 75,
                    "spellbook_and_prayer_ui": 85, "world_object_interact": 22, "grand_exchange_trade": 4,
                }, "combat",
            ),
        ),
        "Attack": (
            SkillBracket(
                1, 60, "AFK Sand/Ammonite Crabs", 42_000,
                {
                    "combat_loop": 42, "walking_minimap_hop": 18, "inventory_item_op": 12,
                    "banking_cycle": 2, "teleport_travel": 2, "camera_and_targeting": 14,
                }, "combat",
            ),
            SkillBracket(
                60, 99, "AFK NMZ Normal Rumble", 78_000,
                {
                    "combat_loop": 55, "inventory_item_op": 38, "spellbook_and_prayer_ui": 15,
                    "walking_minimap_hop": 10, "banking_cycle": 2, "camera_and_targeting": 16,
                    "world_object_interact": 4,
                }, "combat",
            ),
        ),
        "Strength": (
            SkillBracket(
                1, 60, "AFK Sand/Ammonite Crabs", 45_000,
                {
                    "combat_loop": 42, "walking_minimap_hop": 18, "inventory_item_op": 12,
                    "banking_cycle": 2, "teleport_travel": 2, "camera_and_targeting": 14,
                }, "combat",
            ),
            SkillBracket(
                60, 99, "AFK NMZ Normal Rumble", 82_000,
                {
                    "combat_loop": 55, "inventory_item_op": 38, "spellbook_and_prayer_ui": 15,
                    "walking_minimap_hop": 10, "banking_cycle": 2, "camera_and_targeting": 16,
                    "world_object_interact": 4,
                }, "combat",
            ),
        ),
        "Defence": (
            SkillBracket(
                1, 65, "AFK Ammonite Crabs", 42_000,
                {
                    "combat_loop": 42, "walking_minimap_hop": 18, "inventory_item_op": 12,
                    "banking_cycle": 2, "teleport_travel": 2, "camera_and_targeting": 14,
                }, "combat",
            ),
            SkillBracket(
                65, 99, "AFK NMZ Defensive", 76_000,
                {
                    "combat_loop": 55, "inventory_item_op": 38, "spellbook_and_prayer_ui": 15,
                    "walking_minimap_hop": 10, "banking_cycle": 2, "camera_and_targeting": 16,
                    "world_object_interact": 4,
                }, "combat",
            ),
        ),
        "Hitpoints": (
            SkillBracket(
                10, 99, "Passive combat overflow", 28_000,
                {
                    "combat_loop": 55, "inventory_item_op": 30, "walking_minimap_hop": 12,
                    "banking_cycle": 2, "camera_and_targeting": 16,
                }, "combat",
            ),
        ),
        "Ranged": (
            SkillBracket(
                1, 65, "AFK Ammonite Crabs", 48_000,
                {
                    "combat_loop": 45, "walking_minimap_hop": 18, "inventory_item_op": 14,
                    "banking_cycle": 2, "camera_and_targeting": 15,
                }, "combat",
            ),
            SkillBracket(
                65, 99, "AFK NMZ Venator/Blowpipe", 95_000,
                {
                    "combat_loop": 65, "inventory_item_op": 45, "walking_minimap_hop": 14,
                    "banking_cycle": 3, "camera_and_targeting": 20, "grand_exchange_trade": 2,
                }, "combat",
            ),
        ),
        "Prayer": (
            SkillBracket(
                1, 99, "PoH Gilded Altar / Blessed Bone Shards (AFK)", 230_000,
                {
                    "inventory_item_op": 340, "world_object_interact": 120, "npc_dialogue_advance": 55,
                    "walking_minimap_hop": 85, "banking_cycle": 28, "teleport_travel": 22,
                    "grand_exchange_trade": 4,
                }, "skilling",
            ),
        ),
        "Magic": (
            SkillBracket(
                1, 70, "High Alchemy / Splash-alch", 75_000,
                {
                    "spellbook_and_prayer_ui": 720, "inventory_item_op": 700, "banking_cycle": 8,
                    "grand_exchange_trade": 3,
                }, "skilling",
            ),
            SkillBracket(
                70, 99, "Plank Make / String Jewellery AFK", 125_000,
                {
                    "banking_cycle": 75, "spellbook_and_prayer_ui": 110, "make_x_skilling": 60,
                    "inventory_item_op": 75, "grand_exchange_trade": 5,
                }, "skilling",
            ),
        ),
        "Cooking": (
            SkillBracket(
                1, 99, "Hosidius Range Sharks / Anglerfish / Karambwans", 215_000,
                {
                    "banking_cycle": 55, "world_object_interact": 55, "make_x_skilling": 55,
                    "walking_minimap_hop": 16, "grand_exchange_trade": 4,
                }, "skilling",
            ),
        ),
        "Woodcutting": (
            SkillBracket(
                1, 60, "Oak / Willow / Maple trees", 34_000,
                {
                    "world_object_interact": 75, "banking_cycle": 16, "walking_minimap_hop": 35,
                    "camera_and_targeting": 18,
                }, "gathering",
            ),
            SkillBracket(
                60, 90, "Yew / Blisterwood / Magic trees", 46_000,
                {
                    "world_object_interact": 48, "banking_cycle": 14, "walking_minimap_hop": 24,
                    "inventory_item_op": 45, "camera_and_targeting": 12,
                }, "gathering",
            ),
            SkillBracket(
                90, 99, "AFK Redwood trees", 64_000,
                {
                    "world_object_interact": 38, "banking_cycle": 8, "inventory_item_op": 60,
                    "walking_minimap_hop": 14, "camera_and_targeting": 10,
                }, "gathering",
            ),
        ),
        "Fletching": (
            SkillBracket(
                1, 55, "Oak / Willow / Maple longbows", 82_000,
                {
                    "banking_cycle": 60, "make_x_skilling": 60, "inventory_item_op": 60,
                    "grand_exchange_trade": 4,
                }, "skilling",
            ),
            SkillBracket(
                55, 99, "Yew / Magic longbows (AFK bankstanding)", 165_000,
                {
                    "banking_cycle": 70, "make_x_skilling": 70, "inventory_item_op": 70,
                    "grand_exchange_trade": 5,
                }, "skilling",
            ),
        ),
        "Fishing": (
            SkillBracket(
                1, 65, "Fly fishing / Lobsters / Monkfish", 32_000,
                {
                    "world_object_interact": 70, "banking_cycle": 18, "walking_minimap_hop": 38,
                    "inventory_item_op": 70, "camera_and_targeting": 18,
                }, "gathering",
            ),
            SkillBracket(
                65, 99, "AFK Karambwans w/ Fish Barrel", 42_000,
                {
                    "world_object_interact": 28, "banking_cycle": 16, "teleport_travel": 32,
                    "walking_minimap_hop": 32, "inventory_item_op": 16, "camera_and_targeting": 10,
                }, "gathering",
            ),
        ),
        "Firemaking": (
            SkillBracket(
                1, 50, "Forester's Campfire / Bonfires", 82_000,
                {
                    "banking_cycle": 48, "world_object_interact": 48, "make_x_skilling": 48,
                    "grand_exchange_trade": 3,
                }, "skilling",
            ),
            SkillBracket(
                50, 99, "Wintertodt / Redwood Bonfires", 215_000,
                {
                    "world_object_interact": 95, "make_x_skilling": 45, "banking_cycle": 38,
                    "inventory_item_op": 110, "walking_minimap_hop": 40, "grand_exchange_trade": 3,
                }, "skilling",
            ),
        ),
        "Crafting": (
            SkillBracket(
                1, 99, "Molten Glass Blowing (AFK bankstanding)", 115_000,
                {
                    "banking_cycle": 68, "make_x_skilling": 68, "inventory_item_op": 68,
                    "grand_exchange_trade": 4,
                }, "skilling",
            ),
        ),
        "Smithing": (
            SkillBracket(
                1, 40, "Anvil bars", 36_000,
                {
                    "banking_cycle": 45, "world_object_interact": 45, "make_x_skilling": 45,
                    "walking_minimap_hop": 40, "grand_exchange_trade": 2,
                }, "skilling",
            ),
            SkillBracket(
                40, 99, "Dart tips / Giants' Foundry / Addy platebodies", 135_000,
                {
                    "banking_cycle": 55, "world_object_interact": 65, "make_x_skilling": 55,
                    "walking_minimap_hop": 45, "grand_exchange_trade": 4,
                }, "skilling",
            ),
        ),
        "Mining": (
            SkillBracket(
                1, 30, "Copper/Tin/Iron", 24_000,
                {
                    "world_object_interact": 340, "inventory_item_op": 320, "walking_minimap_hop": 20,
                    "camera_and_targeting": 20,
                }, "gathering",
            ),
            SkillBracket(
                30, 92, "Motherlode Mine / Shooting Stars", 40_000,
                {
                    "world_object_interact": 120, "walking_minimap_hop": 95, "banking_cycle": 18,
                    "camera_and_targeting": 28, "inventory_item_op": 20,
                }, "gathering",
            ),
            SkillBracket(
                92, 99, "AFK Amethyst Mining", 26_000,
                {
                    "world_object_interact": 75, "banking_cycle": 8, "walking_minimap_hop": 18,
                    "inventory_item_op": 16, "camera_and_targeting": 14,
                }, "gathering",
            ),
        ),
        "Herblore": (
            SkillBracket(
                1, 99, "Prayer / Super Restore / Extended Antifire potions", 205_000,
                {
                    "banking_cycle": 115, "make_x_skilling": 115, "inventory_item_op": 115,
                    "grand_exchange_trade": 6,
                }, "skilling",
            ),
        ),
        "Agility": (
            SkillBracket(
                1, 60, "Rooftops (Draynor/Varrock/Canifis)", 30_000,
                {
                    "world_object_interact": 380, "walking_minimap_hop": 125, "loot_ground_items": 14,
                    "camera_and_targeting": 65,
                }, "agility",
            ),
            SkillBracket(
                60, 99, "Seers -> Rellekka -> Ardougne Rooftops", 55_000,
                {
                    "world_object_interact": 410, "walking_minimap_hop": 145, "loot_ground_items": 20,
                    "camera_and_targeting": 70, "teleport_travel": 20,
                }, "agility",
            ),
        ),
        "Thieving": (
            SkillBracket(
                1, 55, "Fruit stalls / Varlamore wealthy citizens", 45_000,
                {
                    "world_object_interact": 280, "inventory_item_op": 240, "camera_and_targeting": 95,
                    "banking_cycle": 6,
                }, "thieving",
            ),
            SkillBracket(
                55, 99, "Ardougne Knights w/ Dodgy Necklaces", 155_000,
                {
                    "camera_and_targeting": 850, "inventory_item_op": 260, "banking_cycle": 10,
                    "spellbook_and_prayer_ui": 22, "walking_minimap_hop": 18,
                }, "thieving",
            ),
        ),
        "Farming": (
            SkillBracket(
                1, 99, "Relaxed Tree & Fruit Tree runs (active hr)", 250_000,
                {
                    "teleport_travel": 50, "walking_minimap_hop": 185, "world_object_interact": 125,
                    "inventory_item_op": 150, "npc_dialogue_advance": 54, "banking_cycle": 16,
                    "grand_exchange_trade": 7, "camera_and_targeting": 28,
                }, "skilling",
            ),
        ),
        "Runecraft": (
            SkillBracket(
                1, 77, "Guardians of the Rift", 44_000,
                {
                    "world_object_interact": 210, "walking_minimap_hop": 180, "inventory_item_op": 140,
                    "camera_and_targeting": 45, "banking_cycle": 12,
                }, "skilling",
            ),
            SkillBracket(
                77, 99, "AFK Zeah Blood & Soul Runes", 40_000,
                {
                    "world_object_interact": 85, "walking_minimap_hop": 145, "inventory_item_op": 165,
                    "camera_and_targeting": 25, "banking_cycle": 4,
                }, "skilling",
            ),
        ),
        "Hunter": (
            SkillBracket(
                1, 60, "Birdhouse runs & Hunter Rumours", 45_000,
                {
                    "world_object_interact": 210, "walking_minimap_hop": 115, "inventory_item_op": 105,
                    "teleport_travel": 22, "banking_cycle": 10, "npc_dialogue_advance": 18,
                    "camera_and_targeting": 48,
                }, "gathering",
            ),
            SkillBracket(
                60, 99, "Maniacal Monkeys & Birdhouses (AFK)", 92_000,
                {
                    "world_object_interact": 185, "walking_minimap_hop": 95, "inventory_item_op": 95,
                    "teleport_travel": 18, "banking_cycle": 12, "camera_and_targeting": 45,
                }, "gathering",
            ),
        ),
        "Construction": (
            SkillBracket(
                1, 99, "Mahogany Homes contracts", 195_000,
                {
                    "world_object_interact": 240, "make_x_skilling": 180, "npc_dialogue_advance": 135,
                    "teleport_travel": 60, "walking_minimap_hop": 195, "banking_cycle": 24,
                    "camera_and_targeting": 45, "grand_exchange_trade": 5,
                }, "skilling",
            ),
        ),
        "Sailing": (
            SkillBracket(
                1, 40, "Relaxed Port Courier Contracts", 26_000,
                {
                    "world_object_interact": 150, "walking_minimap_hop": 165, "npc_dialogue_advance": 42,
                    "banking_cycle": 10, "camera_and_targeting": 50, "inventory_item_op": 30,
                    "teleport_travel": 6,
                }, "gathering",
            ),
            SkillBracket(
                40, 99, "AFK Deep-Sea Salvaging & Leisure Charting", 66_000,
                {
                    "world_object_interact": 175, "walking_minimap_hop": 140, "loot_ground_items": 55,
                    "inventory_item_op": 95, "camera_and_targeting": 55, "banking_cycle": 12,
                    "npc_dialogue_advance": 18, "teleport_travel": 8, "grand_exchange_trade": 3,
                }, "gathering",
            ),
        ),
    }

    return {"efficient": eff, "relaxed": rel}


SKILL_BRACKETS = _build_skill_brackets()


# =============================================================================
# Monte Carlo Simulation Engine
# =============================================================================


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (max(0.0, min(100.0, pct)) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(ordered[lo])
    frac = pos - lo
    return float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac)


def _sample_multiplier(rng: random.Random, sigma: float, lo: float = 0.72, hi: float = 1.45) -> float:
    """Clamped Gaussian-like stochastic multiplier centered at 1.0."""
    val = rng.gauss(1.0, sigma)
    return max(lo, min(hi, val))


def _attribute_hours(hours: float, actions_map: Mapping[str, float]) -> Dict[str, float]:
    """Partition ``hours`` across primitives proportional to ``actions * GAME_TIME_WEIGHT_SEC``."""
    if hours <= 0.0:
        return {}
    weighted: Dict[str, float] = {}
    total_w = 0.0
    for prim, cnt in actions_map.items():
        if cnt > 0.0:
            w = cnt * GAME_TIME_WEIGHT_SEC[prim]
            weighted[prim] = w
            total_w += w
    if total_w <= 0.0:
        return {}
    inv = hours / total_w
    return {prim: w * inv for prim, w in weighted.items()}


def _simulate_single_run(
    *,
    scenario: str,
    catalog: QuestCatalog,
    skills: Sequence[str],
    rng: random.Random,
) -> Tuple[Dict[str, float], Dict[str, float], float, float, float]:
    """Run one stochastic Monte Carlo realization of a full Quest/Max Cape progression.

    Returns ``(prim_actions, prim_hours, total_hours, quest_hours, skilling_hours)``.
    """
    playstyle = "relaxed" if scenario == "max_cape_relaxed" else "efficient"
    brackets_by_skill = SKILL_BRACKETS[playstyle]

    prim_actions: Dict[str, float] = {p: 0.0 for p in PRIMITIVES}
    prim_hours: Dict[str, float] = {p: 0.0 for p in PRIMITIVES}

    # Global per-run stochastic multipliers modeling real variance
    combat_mult = _sample_multiplier(rng, 0.11, 0.78, 1.38)
    gather_mult = _sample_multiplier(rng, 0.09, 0.80, 1.32)
    skill_mult = _sample_multiplier(rng, 0.07, 0.84, 1.25)
    ge_reprice_mult = _sample_multiplier(rng, 0.18, 0.90, 1.65)
    retry_mult = _sample_multiplier(rng, 0.08, 0.88, 1.30)

    # 1. Quest Cape execution (all tiers from Atlas or mock catalog)
    quest_hours = 0.0
    for tier_name, count in catalog.tier_counts.items():
        if count <= 0:
            continue
        prof = QUEST_TIER_PROFILES.get(tier_name, QUEST_TIER_PROFILES["Intermediate"])
        tier_time_mult = _sample_multiplier(rng, 0.10, 0.80, 1.35)
        # Model boss/puzzle failure retries
        retries = sum(1 for _ in range(count) if rng.random() < prof.boss_retry_prob)
        effective_quests = float(count) + 0.35 * float(retries)
        tier_hrs = prof.hours * effective_quests * tier_time_mult
        quest_hours += tier_hrs

        tier_acts: Dict[str, float] = {}
        for prim, base_cnt in prof.actions.items():
            mult = ge_reprice_mult if prim == "grand_exchange_trade" else (
                combat_mult if prim in ("combat_loop", "spellbook_and_prayer_ui") else retry_mult
            )
            act = base_cnt * effective_quests * mult
            tier_acts[prim] = act
            prim_actions[prim] += act

        for prim, h_share in _attribute_hours(tier_hrs, tier_acts).items():
            prim_hours[prim] += h_share

    # 2. Target XP per skill
    target_lvl_by_skill: Dict[str, int] = {}
    for sk in skills:
        if scenario == "quest_cape_only":
            target_lvl_by_skill[sk] = int(catalog.skill_reqs.get(sk, 1))
        else:
            target_lvl_by_skill[sk] = 99

    # Starting XP + quest reward XP credit (capped at 85% of quest_cape target so
    # realistic quest-order prerequisites still require early training)
    starting_xp: Dict[str, float] = {}
    for sk in skills:
        base_xp = float(STARTING_HITPOINTS_XP) if sk == "Hitpoints" else 0.0
        q_xp = float(catalog.quest_xp_rewards.get(sk, 0.0))
        target_xp = float(level_to_xp(target_lvl_by_skill[sk]))
        credited_q_xp = min(q_xp, max(0.0, target_xp - base_xp) * 0.75)
        starting_xp[sk] = base_xp + credited_q_xp

    # Order skills so Slayer trains first and credits passive combat XP,
    # then primary combat skills credit Hitpoints, then Hitpoints trains any remainder.
    ordered_skills = [sk for sk in skills if sk == "Slayer"] + [
        sk for sk in skills if sk not in ("Slayer", "Hitpoints")
    ] + [sk for sk in skills if sk == "Hitpoints"]

    passive_xp_credit: Dict[str, float] = {sk: 0.0 for sk in skills}
    skilling_hours = 0.0

    for sk in ordered_skills:
        target_xp = float(level_to_xp(target_lvl_by_skill[sk]))
        cur_xp = starting_xp[sk] + passive_xp_credit[sk]
        xp_needed = max(0.0, target_xp - cur_xp)
        if xp_needed <= 0.0:
            continue

        brackets = brackets_by_skill[sk]
        sk_xp_trained = 0.0

        for br in brackets:
            br_lo_xp = float(level_to_xp(br.start_lvl))
            br_hi_xp = float(level_to_xp(br.end_lvl))
            seg_lo = max(cur_xp, br_lo_xp)
            seg_hi = min(target_xp, br_hi_xp)
            if seg_hi <= seg_lo:
                continue
            seg_xp = seg_hi - seg_lo
            sk_xp_trained += seg_xp

            # Pick variance multiplier for this bracket kind
            if br.variance_kind == "combat":
                v_mult = combat_mult * _sample_multiplier(rng, 0.05, 0.85, 1.20)
            elif br.variance_kind == "gathering":
                v_mult = gather_mult * _sample_multiplier(rng, 0.05, 0.85, 1.20)
            elif br.variance_kind in ("agility", "thieving"):
                v_mult = retry_mult * _sample_multiplier(rng, 0.05, 0.85, 1.20)
            else:
                v_mult = skill_mult * _sample_multiplier(rng, 0.04, 0.88, 1.18)

            # Variance increases time required when efficiency drops (or speeds up when lucky)
            eff_xp_hr = br.xp_per_hour / v_mult
            seg_hours = seg_xp / eff_xp_hr
            skilling_hours += seg_hours

            seg_acts: Dict[str, float] = {}
            for prim, rate_hr in br.actions_per_hour.items():
                p_mult = ge_reprice_mult if prim == "grand_exchange_trade" else 1.0
                act = rate_hr * seg_hours * p_mult
                seg_acts[prim] = act
                prim_actions[prim] += act

            for prim, h_share in _attribute_hours(seg_hours, seg_acts).items():
                prim_hours[prim] += h_share

        # Credit passive XP downstream
        if sk == "Slayer" and sk_xp_trained > 0.0:
            for dst_sk, ratio in SLAYER_PASSIVE_XP_RATIO[playstyle].items():
                if dst_sk in passive_xp_credit:
                    passive_xp_credit[dst_sk] += sk_xp_trained * ratio
        elif sk in COMBAT_TO_HP_RATIO and "Hitpoints" in passive_xp_credit and sk_xp_trained > 0.0:
            passive_xp_credit["Hitpoints"] += sk_xp_trained * COMBAT_TO_HP_RATIO[sk]

    total_hours = quest_hours + skilling_hours
    return prim_actions, prim_hours, total_hours, quest_hours, skilling_hours


def _run_scenario_mc(
    *,
    scenario: str,
    catalog: QuestCatalog,
    skills: Sequence[str],
    runs: int,
    seed: int,
) -> Dict[str, Any]:
    """Run ``runs`` Monte Carlo realizations for one scenario & skill list."""
    rng = random.Random(seed)
    n_runs = max(1, int(runs))

    act_samples: Dict[str, List[float]] = {p: [] for p in PRIMITIVES}
    hr_samples: Dict[str, List[float]] = {p: [] for p in PRIMITIVES}
    total_hours_list: List[float] = []
    quest_hours_list: List[float] = []
    skilling_hours_list: List[float] = []
    total_actions_list: List[float] = []

    for _ in range(n_runs):
        pa, ph, tot_h, q_h, sk_h = _simulate_single_run(
            scenario=scenario,
            catalog=catalog,
            skills=skills,
            rng=rng,
        )
        tot_a = sum(pa.values())
        total_actions_list.append(tot_a)
        total_hours_list.append(tot_h)
        quest_hours_list.append(q_h)
        skilling_hours_list.append(sk_h)
        for p in PRIMITIVES:
            act_samples[p].append(pa[p])
            hr_samples[p].append(ph[p])

    mean_total_actions = sum(total_actions_list) / float(n_runs)
    mean_total_hours = sum(total_hours_list) / float(n_runs)
    p95_total_hours = _percentile(total_hours_list, 95.0)
    mean_quest_hours = sum(quest_hours_list) / float(n_runs)
    mean_skilling_hours = sum(skilling_hours_list) / float(n_runs)

    # Exact target XP total for this scenario and skill set
    if scenario == "quest_cape_only":
        target_total_xp = sum(
            max(0, level_to_xp(int(catalog.skill_reqs.get(sk, 1))) - (STARTING_HITPOINTS_XP if sk == "Hitpoints" else 0))
            for sk in skills
        )
    else:
        target_total_xp = sum(
            LEVEL_99_XP - (STARTING_HITPOINTS_XP if sk == "Hitpoints" else 0)
            for sk in skills
        )

    rows: List[Dict[str, Any]] = []
    for p in PRIMITIVES:
        a_mean = sum(act_samples[p]) / float(n_runs)
        a_p95 = _percentile(act_samples[p], 95.0)
        h_mean = sum(hr_samples[p]) / float(n_runs)
        share_a = (100.0 * a_mean / mean_total_actions) if mean_total_actions > 0.0 else 0.0
        share_h = (100.0 * h_mean / mean_total_hours) if mean_total_hours > 0.0 else 0.0
        llm_hrs_saved = a_mean * LLM_SAVED_SEC_PER_ACTION / 3600.0
        tok_saved = int(round(a_mean * LLM_TOKENS_SAVED_PER_ACTION))

        rows.append(
            {
                "primitive": p,
                "description": PRIMITIVE_DESCRIPTIONS[p],
                "osrs_terminal_status": PRIMITIVE_STATUS[p],
                "actions_mean": round(a_mean, 1),
                "actions_p95": round(a_p95, 1),
                "share_of_actions_pct": round(share_a, 2),
                "game_hours_mean": round(h_mean, 2),
                "share_of_hours_pct": round(share_h, 2),
                "llm_hours_saved": round(llm_hrs_saved, 2),
                "tokens_saved_estimate": tok_saved,
            }
        )

    # Sort descending by actions_mean for Pareto table
    rows.sort(key=lambda r: float(r["actions_mean"]), reverse=True)
    cum_a = 0.0
    cum_h = 0.0
    for rank, r in enumerate(rows, start=1):
        cum_a += float(r["share_of_actions_pct"])
        cum_h += float(r["share_of_hours_pct"])
        r["rank"] = rank
        r["cumulative_actions_pct"] = round(min(100.0, cum_a), 2)
        r["cumulative_hours_pct"] = round(min(100.0, cum_h), 2)

    status_breakdown: Dict[str, Dict[str, Any]] = {}
    for st in ("built_v02", "partial", "missing"):
        subset = [r for r in rows if r["osrs_terminal_status"] == st]
        status_breakdown[st] = {
            "primitives_count": len(subset),
            "primitives": [r["primitive"] for r in subset],
            "actions_mean": round(sum(float(r["actions_mean"]) for r in subset), 1),
            "share_of_actions_pct": round(sum(float(r["share_of_actions_pct"]) for r in subset), 2),
            "game_hours_mean": round(sum(float(r["game_hours_mean"]) for r in subset), 2),
            "share_of_hours_pct": round(sum(float(r["share_of_hours_pct"]) for r in subset), 2),
            "llm_hours_saved": round(sum(float(r["llm_hours_saved"]) for r in subset), 2),
            "tokens_saved_estimate": sum(int(r["tokens_saved_estimate"]) for r in subset),
        }

    missing_priority = [
        {
            "rank": idx,
            "primitive": r["primitive"],
            "osrs_terminal_status": r["osrs_terminal_status"],
            "actions_mean": r["actions_mean"],
            "share_of_actions_pct": r["share_of_actions_pct"],
            "game_hours_mean": r["game_hours_mean"],
            "llm_hours_saved": r["llm_hours_saved"],
            "tokens_saved_estimate": r["tokens_saved_estimate"],
        }
        for idx, r in enumerate(
            [x for x in rows if x["osrs_terminal_status"] in ("missing", "partial")],
            start=1,
        )
    ]

    total_llm_hours_saved = round(sum(float(r["llm_hours_saved"]) for r in rows), 2)
    total_tokens_saved = sum(int(r["tokens_saved_estimate"]) for r in rows)

    return {
        "scenario": scenario,
        "skills_count": len(skills),
        "runs": n_runs,
        "target_total_xp": int(target_total_xp),
        "total_actions_mean": round(mean_total_actions, 1),
        "total_actions_p95": round(_percentile(total_actions_list, 95.0), 1),
        "total_game_hours_mean": round(mean_total_hours, 2),
        "total_game_hours_p95": round(p95_total_hours, 2),
        "quest_hours_mean": round(mean_quest_hours, 2),
        "skilling_hours_mean": round(mean_skilling_hours, 2),
        "total_llm_hours_saved": total_llm_hours_saved,
        "total_tokens_saved_estimate": total_tokens_saved,
        "pareto": {
            "top_3_actions_pct": rows[2]["cumulative_actions_pct"] if len(rows) >= 3 else 100.0,
            "top_5_actions_pct": rows[4]["cumulative_actions_pct"] if len(rows) >= 5 else 100.0,
            "top_6_actions_pct": rows[5]["cumulative_actions_pct"] if len(rows) >= 6 else 100.0,
            "top_5_hours_pct": rows[4]["cumulative_hours_pct"] if len(rows) >= 5 else 100.0,
        },
        "status_coverage": status_breakdown,
        "primitives_ranked": rows,
        "tooling_roi_backlog": missing_priority,
    }


def run_max_cape_simulation(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
    runs: int = 200,
    scenario: str = "all",
    seed: int = 42,
) -> Dict[str, Any]:
    """Run Quest Cape & Max Cape Monte Carlo simulations (reporting 23-classic & 24-skill totals)."""
    if scenario != "all" and scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario {scenario!r}; expected 'all' or one of {SCENARIOS}")

    use_mock = bool(mock or db_path is None)
    catalog = load_quest_catalog(db_path=None if use_mock else db_path, mock=use_mock)
    selected_scenarios = list(SCENARIOS) if scenario == "all" else [scenario]

    scenarios_24: Dict[str, Dict[str, Any]] = {}
    scenarios_23_classic: Dict[str, Dict[str, Any]] = {}

    for idx, sc in enumerate(selected_scenarios):
        sc_seed = int(seed) + idx * 1009
        scenarios_24[sc] = _run_scenario_mc(
            scenario=sc,
            catalog=catalog,
            skills=ALL_24_SKILLS,
            runs=runs,
            seed=sc_seed,
        )
        scenarios_23_classic[sc] = _run_scenario_mc(
            scenario=sc,
            catalog=catalog,
            skills=CLASSIC_23_SKILLS,
            runs=runs,
            seed=sc_seed,
        )

    return {
        "schema": MAX_CAPE_SIM_SCHEMA,
        "mode": "mock" if use_mock else "atlas",
        "level_99_xp": LEVEL_99_XP,
        "totals_23_classic_max_xp": 23 * LEVEL_99_XP,
        "totals_24_with_sailing_max_xp": 24 * LEVEL_99_XP,
        "assumptions": {
            "llm_untooled_turn_s": LLM_UNTOOLED_TURN_SEC,
            "deterministic_stepper_s": DETERMINISTIC_STEPPER_SEC,
            "llm_saved_s_per_action": LLM_SAVED_SEC_PER_ACTION,
            "llm_tokens_saved_per_action": LLM_TOKENS_SAVED_PER_ACTION,
            "runs": max(1, int(runs)),
            "seed": int(seed),
        },
        "quest_catalog": {
            "source": catalog.source,
            "total_quests": catalog.total_quests,
            "total_quest_points": catalog.total_quest_points,
            "miniquests_count": catalog.miniquests_count,
            "tier_counts": catalog.tier_counts,
            "skill_reqs": catalog.skill_reqs,
        },
        "scenarios": scenarios_24,
        "scenarios_23_classic": {
            sc: {
                "skills_count": d["skills_count"],
                "target_total_xp": d["target_total_xp"],
                "total_actions_mean": d["total_actions_mean"],
                "total_actions_p95": d["total_actions_p95"],
                "total_game_hours_mean": d["total_game_hours_mean"],
                "total_game_hours_p95": d["total_game_hours_p95"],
                "total_llm_hours_saved": d["total_llm_hours_saved"],
                "total_tokens_saved_estimate": d["total_tokens_saved_estimate"],
                "pareto": d["pareto"],
            }
            for sc, d in scenarios_23_classic.items()
        },
    }


def run_max_cape_sim_verdict(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
    runs: int = 200,
    scenario: str = "all",
    seed: int = 42,
) -> Dict[str, Any]:
    """Run ``max-cape-sim`` and wrap results in a ``freerunescape.twin.v1`` verdict."""
    t0 = time.perf_counter()
    use_mock = bool(mock or db_path is None)

    result = run_max_cape_simulation(
        db_path=None if use_mock else db_path,
        mock=use_mock,
        runs=int(runs),
        scenario=scenario,
        seed=int(seed),
    )

    sc_map = result["scenarios"]
    shares_ok = True
    hours_shares_ok = True
    for sc_data in sc_map.values():
        act_sum = sum(float(r["share_of_actions_pct"]) for r in sc_data["primitives_ranked"])
        hr_sum = sum(float(r["share_of_hours_pct"]) for r in sc_data["primitives_ranked"])
        if not (99.5 <= act_sum <= 100.5):
            shares_ok = False
        if not (99.5 <= hr_sum <= 100.5):
            hours_shares_ok = False

    monotonic_ok = True
    if "quest_cape_only" in sc_map and "max_cape_efficient" in sc_map:
        monotonic_ok = (
            float(sc_map["max_cape_efficient"]["total_actions_mean"])
            > float(sc_map["quest_cape_only"]["total_actions_mean"])
            and float(sc_map["max_cape_efficient"]["total_game_hours_mean"])
            > float(sc_map["quest_cape_only"]["total_game_hours_mean"])
        )
    if "max_cape_efficient" in sc_map and "max_cape_relaxed" in sc_map:
        monotonic_ok = monotonic_ok and (
            float(sc_map["max_cape_relaxed"]["total_game_hours_mean"])
            > float(sc_map["max_cape_efficient"]["total_game_hours_mean"])
        )

    checks: Dict[str, Any] = {
        "level_99_xp_exact_13034431": LEVEL_99_XP == 13_034_431,
        "all_24_skills_modeled": len(ALL_24_SKILLS) == 24 and len(CLASSIC_23_SKILLS) == 23,
        "all_12_primitives_modeled": len(PRIMITIVES) == 12,
        "quest_catalog_loaded": result["quest_catalog"]["total_quests"] >= 170,
        "action_shares_sum_100pct": shares_ok,
        "hour_shares_sum_100pct": hours_shares_ok,
        "monotonic_scenario_ordering": monotonic_ok,
    }
    passed = all(bool(v) for v in checks.values())
    diagnostics: List[Dict[str, Any]] = []
    if not passed:
        bad = [k for k, v in checks.items() if not v]
        diagnostics.append(
            {
                "code": "MAX_CAPE_SIM_CHECK_FAILED",
                "severity": "error",
                "field": ",".join(bad),
                "message": f"Failed max-cape-sim checks: {', '.join(bad)}",
            }
        )

    return {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "domain": "max-cape-sim",
        "target": "osrs-twin-v05",
        "workload": f"max-cape-sim-{'mock' if use_mock else 'openrs2'}-{scenario}-r{int(runs)}",
        "mock_mode": use_mock,
        "pass": passed,
        "reward": 1.0 if passed else -0.5,
        "fault_reason": None if passed else diagnostics[0]["message"],
        "eval_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        "checks": checks,
        "metrics": result,
        "diagnostics": diagnostics,
    }


__all__ = [
    "ALL_24_SKILLS",
    "CLASSIC_23_SKILLS",
    "LEVEL_99_XP",
    "MAX_CAPE_SIM_SCHEMA",
    "PRIMITIVES",
    "PRIMITIVE_STATUS",
    "SCENARIOS",
    "QuestCatalog",
    "level_to_xp",
    "load_quest_catalog",
    "run_max_cape_sim_verdict",
    "run_max_cape_simulation",
    "xp_to_level",
]
