"""Clean-room Coupled 3-Cape (Quest + Diary + Max) Discrete-Event CRN World Model.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Locked physics evaluator for offline strategy, milestone-ordering, GP-cashflow,
UI-automation-budget, and Reflex-policy optimization. Strictly offline, Python
3.12+ stdlib only, zero external dependencies, deterministic Common Random
Numbers (CRN) across disjoint ``dev`` and ``stress_gate`` splits.

Invariants enforced on every candidate policy:
  1. Exact OSRS XP curve (``level_to_xp(99) == 13,034,431``) across all 23 skills.
  2. Every milestone's skill, quest, diary, and unlock prerequisites MUST hold
     at the exact step it executes.
  3. Cash GP is tracked sequentially (including 2% GE tax, 14-day bond renewals,
     buyable sinks, passive Farming/Birdhouse/Battlestaff/Flip cashflows).
  4. Automation engineering budget is strictly capped (``<= 100.0`` points) so
     policies must allocate finite engineering/Reflex effort realistically.
  5. Organic play / human-likeness bounds are scored so policies cannot game
     unrealistic 24/7 zero-variance bot timing.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .max_cape_sim import CLASSIC_23_SKILLS, level_to_xp

THREE_CAPE_WORLD_SCHEMA = "freerunescape.three_cape_world.v1"
XP_TABLE: Tuple[int, ...] = tuple(level_to_xp(l) for l in range(100))
XP_99 = XP_TABLE[99]  # 13,034,431

# =============================================================================
# Anchored Starting Account Snapshot (Early P2P, 28 Quests Done, 12.05M GP)
# =============================================================================

STARTING_LEVELS: Dict[str, int] = {
    "Attack": 45,
    "Strength": 30,
    "Defence": 14,
    "Hitpoints": 28,
    "Prayer": 43,
    "Magic": 21,
    "Ranged": 2,
    "Agility": 32,
    "Smithing": 29,
    "Mining": 20,
    "Thieving": 19,
    "Crafting": 17,
    "Cooking": 10,
    "Fletching": 10,
    "Runecraft": 5,
    "Herblore": 3,
    "Woodcutting": 2,
    "Fishing": 1,
    "Firemaking": 1,
    "Slayer": 1,
    "Farming": 1,
    "Hunter": 1,
    "Construction": 1,
}

STARTING_GP_M = 12.05
STARTING_P2P_DAYS = 9.0
BOND_PERIOD_DAYS = 14.0
BOND_COST_M = 14.5
STARTING_QUESTS_DONE = frozenset({"early_28_quests", "ardougne_easy"})

# Live-calibrated autonomous agent baselines (anchored to measured sessions)
BASE_CLOUD_SEC_PER_ACTION = 6.53
BASE_CLOUD_USD_PER_ACTION = 0.01377
LOCAL_REFLEX_USD_PER_ACTION = 0.00005  # electricity / amortization only
AUTOMATION_BUDGET_CAP = 100.0

# 8 bounded automation investment tracks (max 25 pts each, total <= 100 pts)
AUTOMATION_TRACKS: Tuple[str, ...] = (
    "banking_presets",        # Bank withdraw/deposit/regear batches
    "poh_teleport_hub",       # W330 / Own PoH Pool + Nexus + Jewellery Box
    "skilling_make_x",        # Make-X / Furnace / Anvil / Altar batching
    "world_object_gathering", # Trees, rocks, obstacles, traps, patches
    "combat_slayer_guard",    # Auto-prayer, aggro reset, cannon/barrage loop
    "quest_dialogue_nav",     # Quest dialogue chaining + traversal hops
    "ge_flip_batching",       # Fast GE buy/sell/collect/reprice cycles
    "reflex_ui_promotion",    # Promoting deterministic_ui turns into Reflex Tier-0
)

# =============================================================================
# Training Methods per Skill Bracket (Real OSRS Rates, GP/XP, Action Density)
# =============================================================================

@dataclass(frozen=True)
class MethodSpec:
    method_id: str
    skill: str
    min_level: int
    xp_per_hr: float            # Pure game-tick XP/hr
    gp_per_xp: float            # Net GP per XP (+ profit, - cost)
    actions_per_hr: float       # Raw agent actions per tick-hour
    dec_overhead: float         # Extra LLM decision overhead ratio at cloud baseline
    automation_track: str       # Primary automation track that accelerates this method
    secondary_xp: Tuple[Tuple[str, float], ...] = ()  # (skill, ratio of primary XP)
    req_quests: Tuple[str, ...] = ()
    req_diaries: Tuple[str, ...] = ()
    req_skills: Tuple[Tuple[str, int], ...] = ()
    wipe_risk_per_hr: float = 0.0  # Base death/wipe probability per hour


# All valid clean-room OSRS methods selectable by strategy_policy.py
METHODS: Dict[str, MethodSpec] = {
    # Firemaking
    "fm_campfire": MethodSpec("fm_campfire", "Firemaking", 1, 145_000, -0.35, 170, 0.22, "skilling_make_x"),
    "fm_wintertodt": MethodSpec(
        "fm_wintertodt", "Firemaking", 50, 265_000, +1.15, 210, 0.24, "world_object_gathering",
        secondary_xp=(("Construction", 0.065), ("Woodcutting", 0.045), ("Fletching", 0.055)),
        wipe_risk_per_hr=0.0008,
    ),
    "fm_redwoods": MethodSpec("fm_redwoods", "Firemaking", 90, 440_000, -1.30, 260, 0.28, "skilling_make_x"),

    # Woodcutting
    "wc_willows": MethodSpec("wc_willows", "Woodcutting", 1, 45_000, +0.10, 95, 0.12, "world_object_gathering"),
    "wc_teaks": MethodSpec("wc_teaks", "Woodcutting", 35, 92_000, 0.0, 140, 0.14, "world_object_gathering"),
    "wc_sulliusceps": MethodSpec(
        "wc_sulliusceps", "Woodcutting", 65, 102_000, +0.40, 155, 0.18, "world_object_gathering",
        req_quests=("bone_voyage",), wipe_risk_per_hr=0.0012,
    ),
    "wc_redwoods": MethodSpec("wc_redwoods", "Woodcutting", 90, 72_000, +0.90, 65, 0.08, "world_object_gathering"),

    # Fishing
    "fish_fly": MethodSpec("fish_fly", "Fishing", 1, 52_000, -0.05, 130, 0.14, "world_object_gathering"),
    "fish_barbarian": MethodSpec(
        "fish_barbarian", "Fishing", 48, 68_000, 0.0, 145, 0.15, "world_object_gathering",
        secondary_xp=(("Agility", 0.095), ("Strength", 0.095)),
        req_skills=(("Agility", 15), ("Strength", 15)),
    ),
    "fish_tempoross": MethodSpec(
        "fish_tempoross", "Fishing", 35, 82_000, +1.20, 220, 0.26, "world_object_gathering",
    ),
    "fish_karambwans": MethodSpec(
        "fish_karambwans", "Fishing", 65, 44_000, +2.60, 90, 0.12, "banking_presets",
        req_quests=("fairy_rings",),
    ),

    # Mining
    "mine_iron": MethodSpec("mine_iron", "Mining", 1, 58_000, 0.0, 210, 0.18, "world_object_gathering"),
    "mine_mlm": MethodSpec("mine_mlm", "Mining", 30, 48_000, +2.40, 135, 0.14, "world_object_gathering"),
    "mine_volcanic": MethodSpec("mine_volcanic", "Mining", 50, 86_000, +1.10, 185, 0.24, "world_object_gathering", req_quests=("bone_voyage",)),
    "mine_granite_3t": MethodSpec("mine_granite_3t", "Mining", 45, 108_000, -0.10, 460, 0.42, "world_object_gathering"),
    "mine_amethyst": MethodSpec("mine_amethyst", "Mining", 92, 24_000, +10.5, 65, 0.08, "world_object_gathering"),

    # Smithing
    "smith_bf_steel": MethodSpec("smith_bf_steel", "Smithing", 30, 105_000, +4.20, 320, 0.36, "banking_presets"),
    "smith_bf_gold": MethodSpec(
        "smith_bf_gold", "Smithing", 40, 345_000, -3.10, 360, 0.38, "banking_presets",
        req_quests=("family_crest",),
    ),
    "smith_addy_plates": MethodSpec("smith_addy_plates", "Smithing", 88, 225_000, -1.60, 280, 0.30, "skilling_make_x"),

    # Cooking
    "cook_fish": MethodSpec("cook_fish", "Cooking", 1, 140_000, +0.90, 220, 0.25, "skilling_make_x"),
    "cook_wines": MethodSpec("cook_wines", "Cooking", 35, 465_000, -0.95, 290, 0.28, "banking_presets"),
    "cook_karambwans_1t": MethodSpec("cook_karambwans_1t", "Cooking", 30, 740_000, +0.40, 520, 0.46, "skilling_make_x", req_quests=("family_crest",)),

    # Crafting
    "craft_gems": MethodSpec("craft_gems", "Crafting", 1, 210_000, -3.60, 280, 0.30, "banking_presets"),
    "craft_glassmake": MethodSpec(
        "craft_glassmake", "Crafting", 61, 145_000, +0.30, 260, 0.28, "skilling_make_x",
        secondary_xp=(("Magic", 0.22),),
        req_quests=("lunar_diplomacy",), req_skills=(("Magic", 77),),
    ),
    "craft_battlestaves": MethodSpec("craft_battlestaves", "Crafting", 66, 330_000, -2.90, 290, 0.30, "banking_presets"),
    "craft_dhide": MethodSpec("craft_dhide", "Crafting", 84, 395_000, -3.40, 310, 0.32, "banking_presets"),

    # Herblore
    "herb_potions": MethodSpec("herb_potions", "Herblore", 1, 220_000, -7.80, 310, 0.32, "banking_presets"),
    "herb_staminas": MethodSpec("herb_staminas", "Herblore", 77, 360_000, -6.20, 300, 0.30, "banking_presets"),
    "herb_super_combats": MethodSpec("herb_super_combats", "Herblore", 90, 490_000, -7.20, 290, 0.28, "banking_presets"),

    # Construction
    "con_mahogany_homes": MethodSpec("con_mahogany_homes", "Construction", 1, 195_000, -4.10, 340, 0.38, "quest_dialogue_nav"),
    "con_mythical_capes": MethodSpec(
        "con_mythical_capes", "Construction", 47, 410_000, -6.40, 420, 0.44, "skilling_make_x",
        req_quests=("ds2",),
    ),
    "con_mahogany_tables": MethodSpec("con_mahogany_tables", "Construction", 52, 760_000, -11.50, 520, 0.48, "skilling_make_x"),

    # Prayer
    "pray_gilded_altar": MethodSpec("pray_gilded_altar", "Prayer", 1, 460_000, -11.80, 340, 0.34, "poh_teleport_hub"),
    "pray_chaos_altar": MethodSpec(
        "pray_chaos_altar", "Prayer", 1, 410_000, -6.20, 350, 0.38, "poh_teleport_hub",
        wipe_risk_per_hr=0.012,
    ),
    "pray_ensouled_heads": MethodSpec(
        "pray_ensouled_heads", "Prayer", 1, 310_000, -5.80, 260, 0.26, "combat_slayer_guard",
        secondary_xp=(("Magic", 0.14), ("Strength", 0.12)),
        req_skills=(("Magic", 60),),
    ),

    # Magic
    "magic_splash_alch": MethodSpec("magic_splash_alch", "Magic", 1, 78_000, -1.80, 220, 0.24, "skilling_make_x"),
    "magic_burst_mm1": MethodSpec(
        "magic_burst_mm1", "Magic", 70, 235_000, -4.20, 210, 0.22, "combat_slayer_guard",
        secondary_xp=(("Hitpoints", 0.33),), req_quests=("mm1", "dt1"),
    ),
    "magic_barrage_mm2": MethodSpec(
        "magic_barrage_mm2", "Magic", 70, 355_000, -4.60, 195, 0.20, "combat_slayer_guard",
        secondary_xp=(("Defence", 0.48), ("Hitpoints", 0.33)), req_quests=("mm2", "dt1"),
    ),

    # Ranged
    "rng_darts_crabs": MethodSpec("rng_darts_crabs", "Ranged", 1, 68_000, -1.80, 140, 0.16, "combat_slayer_guard", secondary_xp=(("Hitpoints", 0.33),)),
    "rng_cannon_tasks": MethodSpec("rng_cannon_tasks", "Ranged", 30, 115_000, -3.50, 210, 0.22, "combat_slayer_guard"),
    "rng_mm2_chin_longrange": MethodSpec(
        "rng_mm2_chin_longrange", "Ranged", 65, 510_000, -4.40, 185, 0.18, "combat_slayer_guard",
        secondary_xp=(("Defence", 0.50), ("Hitpoints", 0.33)),
        req_quests=("mm2",), wipe_risk_per_hr=0.0015,
    ),
    "rng_mm2_chin_rapid": MethodSpec(
        "rng_mm2_chin_rapid", "Ranged", 65, 675_000, -3.90, 185, 0.18, "combat_slayer_guard",
        secondary_xp=(("Hitpoints", 0.33),),
        req_quests=("mm2",), wipe_risk_per_hr=0.0015,
    ),

    # Melee (Attack / Strength / Defence dedicated fallback only)
    "melee_nmz_crabs": MethodSpec(
        "melee_nmz_crabs", "Attack", 1, 92_000, -0.30, 110, 0.12, "combat_slayer_guard",
        secondary_xp=(("Hitpoints", 0.33),),
    ),
    "str_nmz_crabs": MethodSpec(
        "str_nmz_crabs", "Strength", 1, 96_000, -0.30, 110, 0.12, "combat_slayer_guard",
        secondary_xp=(("Hitpoints", 0.33),),
    ),
    "def_nmz_crabs": MethodSpec(
        "def_nmz_crabs", "Defence", 1, 88_000, -0.30, 110, 0.12, "combat_slayer_guard",
        secondary_xp=(("Hitpoints", 0.33),),
    ),
    "hp_nmz_crabs": MethodSpec(
        "hp_nmz_crabs", "Hitpoints", 1, 32_000, -0.30, 110, 0.12, "combat_slayer_guard",
    ),

    # Agility
    "agil_rooftops": MethodSpec("agil_rooftops", "Agility", 1, 56_000, +1.80, 340, 0.38, "world_object_gathering"),
    "agil_seers_kandarin": MethodSpec(
        "agil_seers_kandarin", "Agility", 60, 62_000, +2.10, 330, 0.36, "world_object_gathering",
        req_diaries=("kandarin_hard",),
    ),
    "agil_sepulchre": MethodSpec(
        "agil_sepulchre", "Agility", 72, 86_000, +14.5, 420, 0.44, "world_object_gathering",
        req_quests=("sins_of_the_father",), wipe_risk_per_hr=0.001,
    ),

    # Thieving
    "thiev_knights": MethodSpec("thiev_knights", "Thieving", 1, 185_000, +3.20, 210, 0.18, "world_object_gathering"),
    "thiev_plunder": MethodSpec("thiev_plunder", "Thieving", 71, 245_000, +4.80, 290, 0.28, "world_object_gathering"),

    # Runecraft
    "rc_gotr": MethodSpec("rc_gotr", "Runecraft", 1, 58_000, +6.50, 290, 0.32, "world_object_gathering"),
    "rc_bloods": MethodSpec(
        "rc_bloods", "Runecraft", 77, 46_000, +12.50, 155, 0.18, "world_object_gathering",
        req_skills=(("Mining", 38), ("Crafting", 38)),
    ),
    "rc_lavas": MethodSpec(
        "rc_lavas", "Runecraft", 23, 86_000, -1.60, 440, 0.44, "banking_presets",
        req_quests=("lunar_diplomacy",), req_skills=(("Magic", 82),),
    ),
    "rc_zmi": MethodSpec(
        "rc_zmi", "Runecraft", 50, 74_000, +4.20, 260, 0.28, "banking_presets",
        req_quests=("lunar_diplomacy",), req_skills=(("Magic", 71),),
    ),

    # Hunter
    "hunt_chins_herbi": MethodSpec("hunt_chins_herbi", "Hunter", 1, 145_000, +4.80, 310, 0.34, "world_object_gathering"),
    "hunt_herbiboar": MethodSpec(
        "hunt_herbiboar", "Hunter", 80, 165_000, +6.80, 290, 0.30, "world_object_gathering",
        secondary_xp=(("Herblore", 0.04),), req_quests=("bone_voyage",),
    ),

    # Farming (active fallback when passive tree runs haven't reached target)
    "farm_tithe": MethodSpec("farm_tithe", "Farming", 34, 115_000, +0.20, 410, 0.46, "world_object_gathering"),
    "farm_trees_burst": MethodSpec("farm_trees_burst", "Farming", 15, 220_000, -4.50, 310, 0.36, "poh_teleport_hub"),

    # Fletching
    "fletch_zero_time_darts": MethodSpec("fletch_zero_time_darts", "Fletching", 1, 2_200_000, -2.60, 120, 0.14, "skilling_make_x"),
    "fletch_bows": MethodSpec("fletch_bows", "Fletching", 1, 195_000, +1.40, 260, 0.28, "banking_presets"),

    # Slayer (primary combat + GP engine; scales massively with combat/gear/diaries!)
    "slayer_standard": MethodSpec(
        "slayer_standard", "Slayer", 1, 48_000, +13.5, 265, 0.28, "combat_slayer_guard",
        secondary_xp=(("Attack", 0.65), ("Strength", 0.85), ("Defence", 0.55), ("Hitpoints", 0.95), ("Magic", 0.72), ("Ranged", 0.52), ("Prayer", 0.06)),
        wipe_risk_per_hr=0.0012,
    ),
    "slayer_efficient_barrage_cannon": MethodSpec(
        "slayer_efficient_barrage_cannon", "Slayer", 1, 68_000, +9.8, 285, 0.30, "combat_slayer_guard",
        secondary_xp=(("Attack", 0.52), ("Strength", 0.72), ("Defence", 0.78), ("Hitpoints", 1.05), ("Magic", 1.08), ("Ranged", 0.58), ("Prayer", 0.08)),
        req_quests=("dt1",), req_skills=(("Magic", 70), ("Ranged", 70)),
        wipe_risk_per_hr=0.0014,
    ),
}

# =============================================================================
# Quests, Diaries & Unlocks Catalog (Exact Prerequisite DAG + Free XP + Perks)
# =============================================================================

@dataclass(frozen=True)
class MilestoneSpec:
    milestone_id: str
    kind: str  # "quest" | "diary" | "unlock"
    tick_hours: float
    actions_per_hr: float
    dec_overhead: float
    automation_track: str
    gp_delta_m: float = 0.0
    req_skills: Tuple[Tuple[str, int], ...] = ()
    req_milestones: Tuple[str, ...] = ()
    xp_rewards: Tuple[Tuple[str, int], ...] = ()
    lamp_xp: int = 0
    wipe_risk: float = 0.0  # Base wipe prob for boss fights in this milestone
    boss_difficulty: int = 0  # 0..100 (mitigated by combat stats + Piety/Rigour/Fire Cape)


MILESTONES: Dict[str, MilestoneSpec] = {
    # Phase-1 / Early Unlocks & Core Quests
    "farm_quests_34": MilestoneSpec(
        "farm_quests_34", "quest", 2.6, 420, 1.05, "quest_dialogue_nav", gp_delta_m=-0.05,
        xp_rewards=(("Farming", 21_500), ("Woodcutting", 18_000), ("Crafting", 6_500)),
    ),
    "bone_voyage": MilestoneSpec(
        "bone_voyage", "quest", 3.2, 430, 1.05, "quest_dialogue_nav", gp_delta_m=-0.1,
        xp_rewards=(("Hunter", 10_000), ("Mining", 12_000)),
    ),
    "early_skill_quests": MilestoneSpec(
        "early_skill_quests", "quest", 9.5, 440, 1.10, "quest_dialogue_nav", gp_delta_m=-0.15,
        xp_rewards=(
            ("Attack", 35_000), ("Strength", 28_000), ("Defence", 36_000), ("Hitpoints", 24_000),
            ("Prayer", 22_000), ("Magic", 24_000), ("Ranged", 18_500), ("Agility", 28_000),
            ("Thieving", 18_000), ("Mining", 22_000), ("Smithing", 22_000), ("Fishing", 14_000),
            ("Cooking", 18_000), ("Firemaking", 8_000), ("Woodcutting", 12_000),
            ("Crafting", 18_000), ("Fletching", 10_000), ("Herblore", 16_000),
            ("Runecraft", 18_000), ("Slayer", 12_000), ("Construction", 8_000),
        ),
    ),
    "fairy_rings": MilestoneSpec(
        "fairy_rings", "quest", 2.8, 430, 1.05, "quest_dialogue_nav",
        req_milestones=("farm_quests_34",), xp_rewards=(("Farming", 3_500), ("Herblore", 2_500)),
    ),
    "family_crest": MilestoneSpec(
        "family_crest", "quest", 2.2, 420, 1.00, "quest_dialogue_nav",
        req_skills=(("Mining", 40), ("Smithing", 40), ("Magic", 59), ("Crafting", 40)),
        wipe_risk=0.015, boss_difficulty=25,
    ),
    "graceful_unlock": MilestoneSpec(
        "graceful_unlock", "unlock", 9.5, 340, 0.38, "world_object_gathering",
        req_skills=(("Agility", 40),), xp_rewards=(("Agility", 310_000),),
    ),
    "mm1": MilestoneSpec(
        "mm1", "quest", 4.5, 440, 1.10, "quest_dialogue_nav",
        req_skills=(("Prayer", 43), ("Magic", 45)),
        xp_rewards=(("Attack", 35_000), ("Defence", 35_000), ("Strength", 20_000), ("Hitpoints", 20_000)),
        wipe_risk=0.04, boss_difficulty=35,
    ),
    "dt1": MilestoneSpec(
        "dt1", "quest", 5.8, 440, 1.12, "quest_dialogue_nav",
        req_skills=(("Thieving", 53), ("Firemaking", 50), ("Slayer", 10), ("Magic", 50), ("Prayer", 43)),
        xp_rewards=(("Magic", 20_000),), wipe_risk=0.06, boss_difficulty=48,
    ),
    "lunar_diplomacy": MilestoneSpec(
        "lunar_diplomacy", "quest", 4.4, 430, 1.05, "quest_dialogue_nav",
        req_skills=(("Crafting", 61), ("Defence", 40), ("Firemaking", 49), ("Magic", 65), ("Mining", 60), ("Woodcutting", 55)),
        xp_rewards=(("Magic", 5_000), ("Runecraft", 5_000)), wipe_risk=0.03, boss_difficulty=40,
    ),
    "rfd_barrows_gloves": MilestoneSpec(
        "rfd_barrows_gloves", "quest", 16.0, 440, 1.15, "quest_dialogue_nav", gp_delta_m=-0.35,
        req_skills=(("Cooking", 70), ("Agility", 48), ("Mining", 50), ("Fishing", 53), ("Thieving", 53), ("Herblore", 25), ("Magic", 59), ("Smithing", 40), ("Firemaking", 50), ("Ranged", 40)),
        req_milestones=("dt1", "mm1", "early_skill_quests"),
        xp_rewards=(("Cooking", 25_000), ("Agility", 15_000), ("Magic", 15_000)),
        lamp_xp=20_000, wipe_risk=0.05, boss_difficulty=50,
    ),
    "kings_ransom_piety": MilestoneSpec(
        "kings_ransom_piety", "quest", 2.4, 420, 1.00, "quest_dialogue_nav",
        req_skills=(("Defence", 65), ("Magic", 45), ("Prayer", 70)),
        xp_rewards=(("Defence", 33_000), ("Magic", 5_000)), wipe_risk=0.02, boss_difficulty=35,
    ),
    "fire_cape": MilestoneSpec(
        "fire_cape", "unlock", 1.8, 320, 0.55, "combat_slayer_guard", gp_delta_m=-0.4,
        req_skills=(("Ranged", 70), ("Prayer", 43), ("Defence", 60), ("Hitpoints", 65)),
        wipe_risk=0.22, boss_difficulty=68,
    ),
    "rigour_unlock": MilestoneSpec(
        "rigour_unlock", "unlock", 0.2, 180, 0.20, "ge_flip_batching", gp_delta_m=-18.5,
        req_skills=(("Prayer", 74), ("Defence", 70)),
    ),
    "sins_of_the_father": MilestoneSpec(
        "sins_of_the_father", "quest", 7.5, 430, 1.10, "quest_dialogue_nav",
        req_skills=(("Woodcutting", 62), ("Fletching", 60), ("Crafting", 56), ("Agility", 52), ("Attack", 50), ("Slayer", 50), ("Magic", 49)),
        req_milestones=("early_skill_quests",),
        lamp_xp=45_000, wipe_risk=0.09, boss_difficulty=65,
    ),
    "mm2": MilestoneSpec(
        "mm2", "quest", 8.5, 440, 1.18, "quest_dialogue_nav",
        req_skills=(("Slayer", 69), ("Crafting", 70), ("Hunter", 60), ("Agility", 55), ("Thieving", 55), ("Firemaking", 60)),
        req_milestones=("mm1", "rfd_barrows_gloves"),
        xp_rewards=(("Slayer", 25_000), ("Agility", 20_000), ("Thieving", 15_000), ("Hunter", 15_000)),
        lamp_xp=100_000, wipe_risk=0.14, boss_difficulty=76,
    ),
    "ds2": MilestoneSpec(
        "ds2", "quest", 9.5, 440, 1.18, "quest_dialogue_nav",
        req_skills=(("Magic", 75), ("Smithing", 70), ("Mining", 68), ("Crafting", 62), ("Agility", 60), ("Thieving", 60), ("Construction", 50), ("Hitpoints", 50)),
        req_milestones=("rfd_barrows_gloves", "lunar_diplomacy"),
        xp_rewards=(("Smithing", 80_000), ("Mining", 60_000), ("Agility", 50_000), ("Thieving", 50_000)),
        lamp_xp=100_000, wipe_risk=0.18, boss_difficulty=82,
    ),
    "sote": MilestoneSpec(
        "sote", "quest", 10.5, 440, 1.20, "quest_dialogue_nav",
        req_skills=(("Agility", 70), ("Construction", 70), ("Farming", 70), ("Herblore", 70), ("Hunter", 70), ("Mining", 70), ("Smithing", 70), ("Woodcutting", 70)),
        req_milestones=("rfd_barrows_gloves",),
        xp_rewards=(
            ("Agility", 40_000), ("Construction", 40_000), ("Farming", 40_000), ("Herblore", 40_000),
            ("Hunter", 40_000), ("Mining", 40_000), ("Smithing", 40_000), ("Woodcutting", 40_000),
        ),
        wipe_risk=0.16, boss_difficulty=84,
    ),
    "dt2": MilestoneSpec(
        "dt2", "quest", 13.5, 430, 1.22, "quest_dialogue_nav",
        req_skills=(("Firemaking", 75), ("Magic", 75), ("Thieving", 62), ("Herblore", 62), ("Runecraft", 60), ("Construction", 60), ("Ranged", 75), ("Attack", 75), ("Strength", 75), ("Defence", 75)),
        req_milestones=("dt1", "ds2", "sote"),
        lamp_xp=300_000, wipe_risk=0.26, boss_difficulty=92,
    ),
    "quest_cape_cleanup": MilestoneSpec(
        "quest_cape_cleanup", "quest", 34.0, 440, 1.14, "quest_dialogue_nav",
        req_skills=(("Attack", 75), ("Strength", 75), ("Defence", 70), ("Magic", 75), ("Ranged", 75), ("Slayer", 69), ("Agility", 70), ("Mining", 72), ("Fishing", 62), ("Woodcutting", 71), ("Farming", 70), ("Hunter", 70), ("Herblore", 70), ("Construction", 70), ("Smithing", 70), ("Crafting", 70), ("Cooking", 70), ("Firemaking", 75), ("Thieving", 62), ("Fletching", 60), ("Runecraft", 60), ("Prayer", 70)),
        req_milestones=("mm2", "ds2", "sote", "dt2", "sins_of_the_father", "kings_ransom_piety", "family_crest", "fairy_rings", "bone_voyage"),
        xp_rewards=(("Slayer", 40_000), ("Runecraft", 35_000), ("Agility", 45_000), ("Herblore", 35_000)),
        lamp_xp=120_000, wipe_risk=0.05, boss_difficulty=60,
    ),

    # Achievement Diaries (Grouped by Real Unlock Tiers)
    "varrock_lumby_ardy_med": MilestoneSpec(
        "varrock_lumby_ardy_med", "diary", 6.5, 380, 0.92, "quest_dialogue_nav",
        req_skills=(("Crafting", 38), ("Thieving", 38), ("Agility", 39), ("Smithing", 36), ("Farming", 31), ("Magic", 49)),
        req_milestones=("fairy_rings", "early_skill_quests"),
        lamp_xp=30_000,
    ),
    "kandarin_hard": MilestoneSpec(
        "kandarin_hard", "diary", 5.5, 370, 0.90, "quest_dialogue_nav",
        req_skills=(("Agility", 60), ("Construction", 50), ("Defence", 70), ("Firemaking", 65), ("Fishing", 70), ("Fletching", 70), ("Prayer", 70), ("Smithing", 75), ("Strength", 50), ("Thieving", 53), ("Woodcutting", 60)),
        req_milestones=("kings_ransom_piety",),
        lamp_xp=30_000,
    ),
    "mory_frem_kourend_hard": MilestoneSpec(
        "mory_frem_kourend_hard", "diary", 10.5, 370, 0.92, "quest_dialogue_nav",
        req_skills=(("Agility", 71), ("Defence", 70), ("Farming", 74), ("Firemaking", 50), ("Magic", 66), ("Mining", 70), ("Prayer", 70), ("Slayer", 62), ("Smithing", 70), ("Thieving", 75), ("Woodcutting", 60)),
        req_milestones=("rfd_barrows_gloves", "lunar_diplomacy"),
        lamp_xp=75_000, wipe_risk=0.04, boss_difficulty=55,
    ),
    "western_hard_void": MilestoneSpec(
        "western_hard_void", "diary", 8.5, 350, 0.85, "combat_slayer_guard",
        req_skills=(("Agility", 56), ("Construction", 65), ("Cooking", 70), ("Farming", 68), ("Firemaking", 50), ("Fishing", 62), ("Fletching", 5), ("Hunter", 69), ("Magic", 64), ("Mining", 70), ("Ranged", 70), ("Thieving", 75), ("Woodcutting", 50)),
        req_milestones=("rfd_barrows_gloves",),
        lamp_xp=30_000, wipe_risk=0.12, boss_difficulty=72,  # Zulrah 1 kc
    ),
    "lumby_elite": MilestoneSpec(
        "lumby_elite", "diary", 3.5, 360, 0.85, "quest_dialogue_nav",
        req_skills=(("Runecraft", 76), ("Smithing", 88), ("Thieving", 78), ("Woodcutting", 75), ("Strength", 70)),
        req_milestones=("quest_cape_cleanup",),
        lamp_xp=50_000,
    ),
    "remaining_elite_diaries": MilestoneSpec(
        "remaining_elite_diaries", "diary", 33.5, 360, 0.88, "quest_dialogue_nav",
        req_skills=(
            ("Agility", 90), ("Cooking", 95), ("Crafting", 85), ("Farming", 91), ("Firemaking", 85),
            ("Fishing", 96), ("Fletching", 95), ("Herblore", 90), ("Magic", 96), ("Mining", 85),
            ("Prayer", 85), ("Runecraft", 91), ("Slayer", 95), ("Smithing", 91), ("Thieving", 91),
            ("Woodcutting", 90), ("Construction", 78), ("Hunter", 70), ("Ranged", 75), ("Attack", 75),
            ("Strength", 76), ("Defence", 75),
        ),
        req_milestones=("lumby_elite", "kandarin_hard", "mory_frem_kourend_hard", "western_hard_void", "fire_cape"),
        lamp_xp=550_000, wipe_risk=0.14, boss_difficulty=78,  # BA Lv5, KQ, GWD, Wildy bosses
    ),

    # Optional High-ROI Utility Unlocks
    "coal_bag_prospector": MilestoneSpec(
        "coal_bag_prospector", "unlock", 14.0, 140, 0.14, "world_object_gathering",
        req_skills=(("Mining", 30),), xp_rewards=(("Mining", 620_000),), gp_delta_m=+1.5,
    ),
    "own_poh_84": MilestoneSpec(
        "own_poh_84", "unlock", 1.5, 340, 0.30, "poh_teleport_hub", gp_delta_m=-24.0,
        req_skills=(("Construction", 84),),
    ),
    "raiments_of_eye": MilestoneSpec(
        "raiments_of_eye", "unlock", 18.0, 290, 0.32, "world_object_gathering",
        req_skills=(("Runecraft", 27),), xp_rewards=(("Runecraft", 950_000),), gp_delta_m=+5.5,
    ),
}

# Required milestones to achieve each cape
QUEST_CAPE_REQ = "quest_cape_cleanup"
DIARY_CAPE_REQ = "remaining_elite_diaries"

# =============================================================================
# Policy Data Structures (Provided by strategy_policy.py)
# =============================================================================

@dataclass(frozen=True)
class PlanStep:
    """One executable step in the 3-Cape plan.

    kind:
      - ``"milestone"``: complete ``target`` from ``MILESTONES``
      - ``"train"``: train ``skill`` up to ``target_level`` using ``method``
    """
    kind: str
    target: str
    target_level: int = 0
    method: str = ""


@dataclass(frozen=True)
class ThreeCapePolicy:
    name: str
    steps: Tuple[PlanStep, ...]
    # Where all diary / quest / fossil XP lamps go (ordered skill preference)
    lamp_priority: Tuple[str, ...]
    # Passive clocks & cashflow knobs
    enable_tree_runs: bool = True
    enable_herb_runs: bool = True
    enable_birdhouses: bool = True
    enable_daily_staves: bool = True
    flip_reserve_m: float = 12.0         # GP kept liquid for GE flipping (earns daily passive GP)
    # Automation engineering budget allocation (sum <= 100.0, each 0..25)
    automation_budget: Mapping[str, float] = field(default_factory=dict)
    # Reflex Tier-0 & controller operating knobs
    reflex_prompt_tokens: int = 108      # 48..192 (lower = faster SME2, <56 risks error/abstain)
    tau_readonly: float = 0.975          # 0.90..1.01
    tau_ui: float = 0.99                 # 0.92..1.01
    tau_mutating: float = 1.01           # 0.96..1.01
    max_chain: int = 5                   # 1..8
    organic_hours_per_day: float = 18.0  # 12.0..18.5 (human-likeness guardrails apply)
    apm_jitter_pct: float = 18.0         # 5..35% human cadence variance


# =============================================================================
# Coupled Simulation Engine (Deterministic CRN across dev / stress_gate)
# =============================================================================

def xp_to_level(xp: float) -> int:
    if xp >= XP_99:
        return 99
    return max(1, bisect.bisect_right(XP_TABLE, int(xp)) - 1)


def _sme2_latency_ms(prompt_tokens: int) -> float:
    """Calibrated Apple M5 Max native SME2 latency curve (PR #26 T=4/6 data)."""
    L = max(32, min(384, int(prompt_tokens)))
    if L <= 64:
        return 12.5 + (L - 16) * (25.4 - 12.5) / 48.0
    if L <= 108:
        return 25.4 + (L - 64) * (84.0 - 25.4) / 44.0
    return 84.0 + (L - 108) * (111.5 - 84.0) / 276.0


def _reflex_and_controller_profile(
    policy: ThreeCapePolicy,
    track: str,
    stress: bool,
) -> Tuple[float, float, float, float]:
    """Return ``(s_per_action, usd_per_action, local_share, sme2_ms)`` for one track."""
    sme2_ms = _sme2_latency_ms(policy.reflex_prompt_tokens)
    alloc = max(0.0, min(25.0, float(policy.automation_budget.get(track, 0.0))))
    ui_promo = max(0.0, min(25.0, float(policy.automation_budget.get("reflex_ui_promotion", 0.0))))

    # Prompt truncation fidelity penalty below 60 tokens (real anchor truncation physics)
    L = int(policy.reflex_prompt_tokens)
    if L >= 64:
        prompt_fidelity = 1.0
    elif L >= 52:
        prompt_fidelity = 0.96 - (64 - L) * 0.012
    else:
        prompt_fidelity = max(0.55, 0.816 - (52 - L) * 0.03)

    # Read-only local share (anchored to live 21.7% @ tau_ro=0.975, max_chain=5)
    ro_share = 0.0
    if policy.tau_readonly <= 1.0:
        ro_base = 0.165 + (1.0 - policy.tau_readonly) * 1.9
        ro_share = min(0.32, ro_base * min(1.16, 0.72 + 0.062 * policy.max_chain))

    # Deterministic UI local share (unlocked by reflex_ui_promotion + tau_ui <= 1.0)
    ui_share = 0.0
    if policy.tau_ui <= 1.0:
        ui_share = min(0.28, (0.04 + 0.0085 * ui_promo) * (1.0 + (1.0 - policy.tau_ui) * 5.5))

    # World-mutating deterministic fast-step share from track engineering allocation
    track_share = min(0.42, 0.05 + 0.014 * alloc)
    if policy.tau_mutating <= 1.0:
        track_share += min(0.10, (1.0 - policy.tau_mutating) * 1.8)

    local_share = min(0.84, (ro_share + ui_share + track_share) * prompt_fidelity)
    if stress:
        local_share *= 0.92  # Live lag/UI hiccups force more cloud fallbacks

    # Error/retry tax if thresholds are set too aggressively (conformal UB95 breach)
    retry_tax = 0.0
    if policy.tau_readonly < 0.95:
        retry_tax += (0.95 - policy.tau_readonly) * 2.4
    if policy.tau_ui < 0.965:
        retry_tax += (0.965 - policy.tau_ui) * 4.5
    if policy.tau_mutating < 0.985:
        retry_tax += (0.985 - policy.tau_mutating) * 9.0
    if L < 60:
        retry_tax += (60 - L) * 0.015

    local_sec = 0.60 + (sme2_ms / 1000.0)
    cloud_sec = BASE_CLOUD_SEC_PER_ACTION * (1.18 if stress else 1.0)
    # Shorter prompts also modestly reduce cloud input token cost
    token_scale = 0.78 + 0.22 * (min(192, max(56, L)) / 108.0)
    cloud_usd = BASE_CLOUD_USD_PER_ACTION * token_scale * (1.10 if stress else 1.0)

    s_per_act = ((1.0 - local_share) * cloud_sec + local_share * local_sec) * (1.0 + retry_tax)
    usd_per_act = ((1.0 - local_share) * cloud_usd + local_share * LOCAL_REFLEX_USD_PER_ACTION) * (1.0 + retry_tax)
    return s_per_act, usd_per_act, local_share, sme2_ms


def validate_policy_static(policy: ThreeCapePolicy) -> List[str]:
    """Static structural and budget checks (fail-closed)."""
    errs: List[str] = []
    if not policy.steps:
        errs.append("policy has zero steps")
    tot_budget = 0.0
    for k, v in policy.automation_budget.items():
        if k not in AUTOMATION_TRACKS:
            errs.append(f"unknown automation track: {k}")
        if v < 0.0 or v > 25.0:
            errs.append(f"automation track {k}={v} out of [0, 25]")
        tot_budget += float(v)
    if tot_budget > AUTOMATION_BUDGET_CAP + 1e-6:
        errs.append(f"automation_budget sum {tot_budget:.2f} > {AUTOMATION_BUDGET_CAP}")
    if not (48 <= int(policy.reflex_prompt_tokens) <= 192):
        errs.append(f"reflex_prompt_tokens {policy.reflex_prompt_tokens} out of [48, 192]")
    if not (1 <= int(policy.max_chain) <= 8):
        errs.append(f"max_chain {policy.max_chain} out of [1, 8]")
    if not (12.0 <= float(policy.organic_hours_per_day) <= 19.0):
        errs.append(f"organic_hours_per_day {policy.organic_hours_per_day} out of [12, 19]")
    if not (0.0 <= float(policy.flip_reserve_m) <= 60.0):
        errs.append(f"flip_reserve_m {policy.flip_reserve_m} out of [0, 60]")
    return errs


def compute_human_likeness_score(policy: ThreeCapePolicy) -> float:
    """Anti-ban organic envelope score (0..100; checks.sh requires >= 80.0)."""
    score = 100.0
    # >18.0 h/day degrades organic sleep/break profile sharply
    if policy.organic_hours_per_day > 18.0:
        score -= (policy.organic_hours_per_day - 18.0) * 35.0
    # Low APM jitter looks robotic
    if policy.apm_jitter_pct < 12.0:
        score -= (12.0 - policy.apm_jitter_pct) * 4.5
    # Excessive chaining without natural pauses
    if policy.max_chain > 6:
        score -= (policy.max_chain - 6) * 8.0
    # Overly aggressive uncalibrated thresholds
    if policy.tau_mutating < 0.985:
        score -= (0.985 - policy.tau_mutating) * 600.0
    if policy.tau_ui < 0.96:
        score -= (0.96 - policy.tau_ui) * 350.0
    return max(0.0, min(100.0, score))


def _simulate_single_trial(
    policy: ThreeCapePolicy,
    rng: random.Random,
    *,
    stress: bool,
) -> Dict[str, Any]:
    xp: Dict[str, float] = {sk: float(level_to_xp(STARTING_LEVELS[sk])) for sk in CLASSIC_23_SKILLS}
    done: set[str] = set(STARTING_QUESTS_DONE)
    gp_m = STARTING_GP_M
    min_gp_m = gp_m
    cash_detour_h = 0.0
    game_h = 0.0
    cal_days = 0.0
    p2p_days_left = STARTING_P2P_DAYS
    api_usd = 0.0
    tot_actions = 0.0
    local_actions = 0.0
    total_wipes = 0.0
    qc_days: Optional[float] = None
    dc_days: Optional[float] = None
    skill_hours: Dict[str, float] = {sk: 0.0 for sk in CLASSIC_23_SKILLS}
    skill_hours["Quests_Diaries"] = 0.0

    # CRN trial noise draws (identical sequence per seed across policies!)
    skill_noise = rng.lognormvariate(0.0, 0.055 if not stress else 0.085)
    quest_noise = rng.lognormvariate(0.0, 0.095 if not stress else 0.140)
    gp_cost_mult = rng.lognormvariate(0.0, 0.06) * (1.25 if stress else 1.0)
    flip_yield_mult = rng.lognormvariate(0.0, 0.10) * (0.75 if stress else 1.0)
    wipe_mult = 1.50 if stress else 1.0

    def lvl(sk: str) -> int:
        return xp_to_level(xp[sk])

    def apply_lamp(amount: int) -> None:
        if amount <= 0:
            return
        for sk in policy.lamp_priority:
            if sk in xp and xp[sk] < XP_99:
                xp[sk] += amount
                return
        # Fallback: lowest-XP non-99 skill
        rem = [sk for sk in CLASSIC_23_SKILLS if xp[sk] < XP_99]
        if rem:
            target = min(rem, key=lambda s: xp[s])
            xp[target] += amount

    def advance_time(dt_h: float, *, allow_detour: bool = True) -> None:
        nonlocal game_h, cal_days, p2p_days_left, gp_m, min_gp_m, cash_detour_h, api_usd, tot_actions, local_actions
        if dt_h <= 0.0:
            return
        game_h += dt_h
        d_days = dt_h / policy.organic_hours_per_day
        cal_days += d_days
        p2p_days_left -= d_days

        # Bond renewals every 14 calendar days
        while p2p_days_left <= 0.0:
            gp_m -= BOND_COST_M * (1.10 if stress else 1.0)
            p2p_days_left += BOND_PERIOD_DAYS

        # Passive GE flipping income on liquid capital (realistic capped ROI with 2% tax)
        active_flip_m = max(0.0, min(gp_m, policy.flip_reserve_m))
        if active_flip_m >= 2.0:
            # Diminishing marginal return above 15M (~2.8%/day up to 12M, ~1.2%/day beyond)
            daily_flip_m = (min(active_flip_m, 12.0) * 0.028 + max(0.0, active_flip_m - 12.0) * 0.012) * flip_yield_mult
            gp_m += daily_flip_m * d_days
            s_a, u_a, loc, _ = _reflex_and_controller_profile(policy, "ge_flip_batching", stress)
            flip_acts = 32.0 * d_days
            api_usd += flip_acts * u_a
            tot_actions += flip_acts
            local_actions += flip_acts * loc

        # Daily Varrock Battlestaves profit once unlocked
        if policy.enable_daily_staves and "varrock_lumby_ardy_med" in done:
            stave_daily_m = 0.14 if "remaining_elite_diaries" in done else 0.075
            gp_m += stave_daily_m * d_days

        # Passive Farming Tree/Fruit Tree/Hardwood runs (huge hidden efficiency!)
        if policy.enable_tree_runs and "farm_quests_34" in done and xp["Farming"] < XP_99:
            fl = lvl("Farming")
            daily_farm_xp = 55_000.0 if fl < 45 else (125_000.0 if fl < 68 else (195_000.0 if fl < 80 else 255_000.0))
            gain = min(XP_99 - xp["Farming"], daily_farm_xp * d_days)
            xp["Farming"] += gain
            gp_m -= (gain / 1_000_000.0) * 1.45 * gp_cost_mult
            s_a, u_a, loc, _ = _reflex_and_controller_profile(policy, "poh_teleport_hub", stress)
            farm_acts = 75.0 * d_days
            api_usd += farm_acts * u_a
            tot_actions += farm_acts
            local_actions += farm_acts * loc

        # Passive Herb runs (net GP generator + minor Farming XP)
        if policy.enable_herb_runs and "farm_quests_34" in done and lvl("Farming") >= 32:
            herb_daily_m = 0.58 if "mory_frem_kourend_hard" in done else 0.36
            gp_m += herb_daily_m * d_days * flip_yield_mult
            if xp["Farming"] < XP_99:
                xp["Farming"] = min(XP_99, xp["Farming"] + 18_000.0 * d_days)
            s_a, u_a, loc, _ = _reflex_and_controller_profile(policy, "poh_teleport_hub", stress)
            herb_acts = 95.0 * d_days
            api_usd += herb_acts * u_a
            tot_actions += herb_acts
            local_actions += herb_acts * loc

        # Passive Birdhouse runs (after Bone Voyage — massive Hunter XP + Bird Nest GP!)
        if policy.enable_birdhouses and "bone_voyage" in done and xp["Hunter"] < XP_99:
            hl = lvl("Hunter")
            daily_bh_xp = 24_000.0 if hl < 49 else (44_000.0 if hl < 74 else 58_000.0)
            gain = min(XP_99 - xp["Hunter"], daily_bh_xp * d_days)
            xp["Hunter"] += gain
            gp_m += (gain / 1_000_000.0) * 4.8 * flip_yield_mult
            s_a, u_a, loc, _ = _reflex_and_controller_profile(policy, "poh_teleport_hub", stress)
            bh_acts = 64.0 * d_days
            api_usd += bh_acts * u_a
            tot_actions += bh_acts
            local_actions += bh_acts * loc

        if gp_m < min_gp_m:
            min_gp_m = gp_m

        # Real cashflow physics: you cannot spend GP you do not have!
        # Any negative GP forces an emergency PvM/money-making detour (2.4M/h w/ DS2 else 1.4M/h).
        if allow_detour and gp_m < 0.0:
            deficit_m = -gp_m + 2.0  # Refill back to +2M buffer
            rate_m_hr = (2.4 if "ds2" in done else 1.4) * flip_yield_mult
            det_t_h = deficit_m / max(0.5, rate_m_hr)
            s_a, u_a, loc, _ = _reflex_and_controller_profile(policy, "combat_slayer_guard", stress)
            det_h = det_t_h * (1.0 + 0.30 * (s_a / BASE_CLOUD_SEC_PER_ACTION))
            det_acts = det_t_h * 260.0
            api_usd += det_acts * u_a
            tot_actions += det_acts
            local_actions += det_acts * loc
            cash_detour_h += det_h
            skill_hours["Cash_Detour"] = skill_hours.get("Cash_Detour", 0.0) + det_h
            gp_m += deficit_m
            advance_time(det_h, allow_detour=False)

    # Global transit speed multiplier from unlocked teleports/stamina/POH
    def travel_mult() -> float:
        m = 1.0
        if "graceful_unlock" in done:
            m *= 0.94
        if "fairy_rings" in done:
            m *= 0.92
        if "lumby_elite" in done:
            m *= 0.97
        if "own_poh_84" in done:
            m *= 0.91
        if lvl("Magic") >= 55:
            m *= 0.93
        return m

    # Combat DPS & survivability multiplier from current stats + unlocks
    def combat_power() -> Tuple[float, float]:
        atk, st, df, hp, pr, mg, rg = (
            lvl("Attack"), lvl("Strength"), lvl("Defence"), lvl("Hitpoints"),
            lvl("Prayer"), lvl("Magic"), lvl("Ranged"),
        )
        dps = 0.55 + 0.0045 * (atk + st + rg + mg) / 2.0
        if "fire_cape" in done:
            dps *= 1.09
        if "rfd_barrows_gloves" in done:
            dps *= 1.08
        if "kings_ransom_piety" in done and pr >= 70:
            dps *= 1.18
        if "rigour_unlock" in done and pr >= 74:
            dps *= 1.14
        if "western_hard_void" in done:
            dps *= 1.04
        surv = 0.45 + 0.006 * (df + hp) + (0.20 if pr >= 43 else 0.0) + (0.12 if "kings_ransom_piety" in done else 0.0)
        return dps, surv

    # Execute every step sequentially
    for step_idx, step in enumerate(policy.steps):
        if step.kind == "milestone":
            if step.target not in MILESTONES:
                raise ValueError(f"step {step_idx}: unknown milestone {step.target!r}")
            if step.target in done:
                continue
            ms = MILESTONES[step.target]
            for rq in ms.req_milestones:
                if rq not in done:
                    raise ValueError(f"step {step_idx}: {step.target} requires milestone {rq} first")
            for rsk, rlvl in ms.req_skills:
                if lvl(rsk) < rlvl:
                    raise ValueError(f"step {step_idx}: {step.target} requires {rsk} {rlvl} (have {lvl(rsk)})")

            s_a, u_a, loc, _ = _reflex_and_controller_profile(policy, ms.automation_track, stress)
            scale = s_a / BASE_CLOUD_SEC_PER_ACTION
            dps, surv = combat_power()

            # Boss difficulty speeds up / reduces wipes with better stats & gear
            boss_time_factor = 1.0
            wipe_p = ms.wipe_risk * wipe_mult
            if ms.boss_difficulty > 0:
                readiness = (dps * 0.6 + surv * 0.4) / (0.65 + ms.boss_difficulty / 130.0)
                boss_time_factor = max(0.72, min(1.55, 1.0 / max(0.55, readiness)))
                wipe_p = min(0.65, wipe_p / max(0.45, readiness ** 1.6))

            t_h = ms.tick_hours * travel_mult() * boss_time_factor * quest_noise
            # Expected wipe recovery time + supply loss
            t_h += wipe_p * 0.45
            dec_h = t_h * ms.dec_overhead * scale
            step_h = t_h + dec_h
            acts = t_h * ms.actions_per_hr * (1.0 + wipe_p * 0.25)

            gp_delta = ms.gp_delta_m * (gp_cost_mult if ms.gp_delta_m < 0 else 1.0) - wipe_p * 0.35
            gp_m += gp_delta
            api_usd += acts * u_a
            tot_actions += acts
            local_actions += acts * loc
            total_wipes += wipe_p
            skill_hours["Quests_Diaries"] += step_h

            advance_time(step_h)

            for rsk, rxp in ms.xp_rewards:
                xp[rsk] += rxp
            if ms.lamp_xp > 0:
                apply_lamp(ms.lamp_xp)
            done.add(step.target)

            if step.target == QUEST_CAPE_REQ and qc_days is None:
                qc_days = cal_days
            if step.target == DIARY_CAPE_REQ and dc_days is None:
                dc_days = cal_days

        elif step.kind == "train":
            sk = step.target
            if sk not in xp:
                raise ValueError(f"step {step_idx}: unknown skill {sk!r}")
            if step.method not in METHODS:
                raise ValueError(f"step {step_idx}: unknown method {step.method!r}")
            m = METHODS[step.method]
            if m.skill != sk:
                raise ValueError(f"step {step_idx}: method {m.method_id} is for {m.skill}, not {sk}")
            target_lvl = min(99, int(step.target_level))
            target_xp = float(level_to_xp(target_lvl))
            if xp[sk] >= target_xp:
                continue
            if lvl(sk) < m.min_level:
                raise ValueError(f"step {step_idx}: {m.method_id} requires {sk} {m.min_level} (have {lvl(sk)})")
            for rq in m.req_quests:
                if rq not in done:
                    raise ValueError(f"step {step_idx}: {m.method_id} requires quest {rq}")
            for rd in m.req_diaries:
                if rd not in done:
                    raise ValueError(f"step {step_idx}: {m.method_id} requires diary {rd}")
            for rsk, rlvl in m.req_skills:
                if lvl(rsk) < rlvl:
                    raise ValueError(f"step {step_idx}: {m.method_id} requires {rsk} {rlvl} (have {lvl(rsk)})")

            need_xp = target_xp - xp[sk]
            eff_xp_hr = m.xp_per_hr
            gp_per_xp = m.gp_per_xp
            wipe_hr = m.wipe_risk_per_hr * wipe_mult

            # Real coupled OSRS unlock & state multipliers
            dps, surv = combat_power()
            if sk == "Slayer":
                # Slayer scales dramatically with combat stats, Piety, Rigour, Fire Cape, Mory/Lumby diaries!
                slay_mult = max(0.45, min(1.38, dps * 0.88))
                if "lumby_elite" in done:
                    slay_mult *= 1.07  # Extra block slot!
                if "mory_frem_kourend_hard" in done:
                    slay_mult *= 1.05
                eff_xp_hr *= slay_mult
            elif sk in ("Attack", "Strength", "Defence", "Ranged", "Magic"):
                eff_xp_hr *= max(0.75, min(1.22, 0.72 + 0.30 * dps))
                if m.method_id.startswith("rng_mm2_chin") and "rigour_unlock" in done:
                    eff_xp_hr *= 1.15
            elif m.method_id == "fm_wintertodt":
                # Post-Oct 2024 OSRS Warmth rework: cold damage ignores HP!
                # Crate GP scales strongly with average non-combat skilling levels (late WT pays ~2.4x GP!).
                avg_crate_lvl = (
                    lvl("Mining") + lvl("Fishing") + lvl("Woodcutting") + lvl("Farming") + lvl("Herblore")
                ) / 5.0
                crate_mult = 0.65 + 0.021 * max(1.0, avg_crate_lvl)  # ~0.8x early -> ~2.4x at 80+ skills
                gp_per_xp *= crate_mult
            elif m.method_id == "smith_bf_gold" and "coal_bag_prospector" in done:
                eff_xp_hr *= 1.06
            elif sk == "Thieving" and "varrock_lumby_ardy_med" in done:
                eff_xp_hr *= 1.12
            elif sk == "Runecraft" and "raiments_of_eye" in done:
                gp_per_xp += 3.2
            elif sk == "Agility" and "graceful_unlock" in done:
                eff_xp_hr *= 1.04

            # High-Alch zero-time Magic bonus during Agility/Questing if >=55 Magic
            s_a, u_a, loc, _ = _reflex_and_controller_profile(policy, m.automation_track, stress)
            scale = s_a / BASE_CLOUD_SEC_PER_ACTION

            t_h = (need_xp / eff_xp_hr) * skill_noise
            # Zero-time dart fletching overlaps existing movement/agility hours
            if m.method_id == "fletch_zero_time_darts":
                t_h *= 0.15
            dec_h = t_h * m.dec_overhead * scale
            step_h = t_h + dec_h
            acts = t_h * m.actions_per_hr
            step_wipes = t_h * wipe_hr

            gp_delta_m = (need_xp * gp_per_xp) / 1_000_000.0
            if gp_delta_m < 0:
                gp_delta_m *= gp_cost_mult
            else:
                gp_delta_m *= flip_yield_mult
            gp_m += gp_delta_m - step_wipes * 0.25

            api_usd += acts * u_a
            tot_actions += acts
            local_actions += acts * loc
            total_wipes += step_wipes
            skill_hours[sk] += step_h

            advance_time(step_h)

            xp[sk] += need_xp
            for sec_sk, ratio in m.secondary_xp:
                xp[sec_sk] += need_xp * ratio
            # Sulliuscep fossil lamps -> RC / Prayer
            if m.method_id == "wc_sulliusceps":
                apply_lamp(int(need_xp * 0.025))
            # Zero-time alch Magic spillover during Agility rooftops/Sepulchre
            if sk == "Agility" and lvl("Magic") >= 55 and xp["Magic"] < XP_99:
                xp["Magic"] = min(XP_99, xp["Magic"] + need_xp * 0.42)
        else:
            raise ValueError(f"step {step_idx}: unknown kind {step.kind!r}")

    # Verify all 3 capes achieved!
    missing_skills = [sk for sk in CLASSIC_23_SKILLS if xp[sk] < XP_99]
    if missing_skills:
        raise ValueError(f"incomplete Max Cape; skills below 99: {missing_skills[:5]}")
    if QUEST_CAPE_REQ not in done:
        raise ValueError("incomplete Quest Cape (missing quest_cape_cleanup)")
    if DIARY_CAPE_REQ not in done:
        raise ValueError("incomplete Achievement Diary Cape (missing remaining_elite_diaries)")

    bottleneck_skill = max(skill_hours.items(), key=lambda kv: kv[1])[0]
    return {
        "hours_to_3capes": game_h,
        "calendar_days": cal_days,
        "quest_cape_days": qc_days or cal_days,
        "diary_cape_days": dc_days or cal_days,
        "api_usd": api_usd,
        "api_usd_per_hr": api_usd / max(1.0, game_h),
        "min_gp_m": min_gp_m,
        "cash_detour_h": cash_detour_h,
        "end_gp_m": gp_m,
        "wipe_prob_pct": 100.0 * (total_wipes / max(1.0, game_h / 100.0)),
        "reflex_local_pct": 100.0 * (local_actions / max(1.0, tot_actions)),
        # Wall-clock-anchored objective: 18.0 * calendar_days prevents gaming passive clocks
        # via artificially low organic_hours_per_day (12h/d stretches real calendar days!).
        "blended_3cape_cost": (18.0 * cal_days) + 0.25 * api_usd,
        "bottleneck_skill": bottleneck_skill,
        "skill_hours": skill_hours,
    }


def _pct(vals: Sequence[float], q: float) -> float:
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(q * (len(s) - 1))))
    return float(s[idx])


def evaluate_policy(
    policy: ThreeCapePolicy,
    *,
    split: str = "dev",
    n_trials: int = 300,
) -> Dict[str, Any]:
    """Evaluate a ``ThreeCapePolicy`` on deterministic CRN ``dev`` or ``stress_gate``."""
    errs = validate_policy_static(policy)
    if errs:
        raise ValueError("Policy validation failed: " + "; ".join(errs))

    stress = split == "stress_gate"
    base_seed = 20261202 if not stress else 90261202

    trials: List[Dict[str, Any]] = []
    for i in range(n_trials):
        rng = random.Random(base_seed + i * 7919)
        trials.append(_simulate_single_trial(policy, rng, stress=stress))

    blended = [t["blended_3cape_cost"] for t in trials]
    hours = [t["hours_to_3capes"] for t in trials]
    days = [t["calendar_days"] for t in trials]
    qc = [t["quest_cape_days"] for t in trials]
    dc = [t["diary_cape_days"] for t in trials]
    usd = [t["api_usd"] for t in trials]
    min_gp = [t["min_gp_m"] for t in trials]
    detour_h = [t["cash_detour_h"] for t in trials]
    end_gp = [t["end_gp_m"] for t in trials]
    wipes = [t["wipe_prob_pct"] for t in trials]
    loc = [t["reflex_local_pct"] for t in trials]
    human_score = compute_human_likeness_score(policy)
    sme2_ms = _sme2_latency_ms(policy.reflex_prompt_tokens)

    # Top-3 time bottlenecks from trial 0
    sh0 = sorted(trials[0]["skill_hours"].items(), key=lambda kv: kv[1], reverse=True)[:5]

    return {
        "schema": THREE_CAPE_WORLD_SCHEMA,
        "policy": policy.name,
        "split": split,
        "n_trials": n_trials,
        "blended_3cape_cost": round(_pct(blended, 0.50), 2),
        "hours_to_3capes": round(_pct(hours, 0.50), 2),
        "p99_hours": round(_pct(hours, 0.99), 2),
        "calendar_days": round(_pct(days, 0.50), 2),
        "quest_cape_days": round(_pct(qc, 0.50), 2),
        "diary_cape_days": round(_pct(dc, 0.50), 2),
        "api_usd": round(_pct(usd, 0.50), 2),
        "api_usd_per_hr": round(_pct(usd, 0.50) / max(1.0, _pct(hours, 0.50)), 3),
        "min_gp_m": round(_pct(min_gp, 0.10), 2),  # Conservative p10 trough!
        "cash_detour_h": round(_pct(detour_h, 0.50), 2),
        "end_gp_m": round(_pct(end_gp, 0.50), 2),
        "wipe_prob_pct": round(_pct(wipes, 0.50), 3),
        "reflex_local_pct": round(_pct(loc, 0.50), 2),
        "reflex_sme2_ms": round(sme2_ms, 2),
        "human_likeness_score": round(human_score, 2),
        "automation_budget_used": round(sum(policy.automation_budget.values()), 2),
        "top_bottlenecks": [(k, round(v, 1)) for k, v in sh0],
    }


def world_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate 3-Cape policy in locked CRN world model")
    ap.add_argument("--split", choices=("dev", "stress_gate"), default="dev")
    ap.add_argument("--trials", type=int, default=300)
    ap.add_argument("--emit-metrics", action="store_true", help="Emit pi-autoresearch v2.0 METRIC lines")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    from .three_cape_policy import build_policy

    res = evaluate_policy(build_policy(), split=args.split, n_trials=args.trials)
    if args.emit_metrics:
        for k in (
            "blended_3cape_cost",
            "hours_to_3capes",
            "calendar_days",
            "quest_cape_days",
            "diary_cape_days",
            "api_usd",
            "api_usd_per_hr",
            "min_gp_m",
            "cash_detour_h",
            "end_gp_m",
            "p99_hours",
            "wipe_prob_pct",
            "reflex_local_pct",
            "reflex_sme2_ms",
            "human_likeness_score",
        ):
            print(f"METRIC {k}={res[k]}")
    elif args.json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"[{res['split']}] {res['policy']} | blended={res['blended_3cape_cost']} | "
            f"hours={res['hours_to_3capes']}h (p99={res['p99_hours']}h, {res['calendar_days']}d) | "
            f"api=${res['api_usd']} (${res['api_usd_per_hr']}/h) | QC={res['quest_cape_days']}d DC={res['diary_cape_days']}d | "
            f"min_gp={res['min_gp_m']}M end_gp={res['end_gp_m']}M | wipes={res['wipe_prob_pct']}%/100h | "
            f"local={res['reflex_local_pct']}% sme2={res['reflex_sme2_ms']}ms human={res['human_likeness_score']}"
        )
        print("  top_bottlenecks:", ", ".join(f"{k}:{v}h" for k, v in res["top_bottlenecks"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
