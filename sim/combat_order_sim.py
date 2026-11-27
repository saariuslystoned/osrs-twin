"""Clean-room OSRS Optimal Combat Skill-Order Dynamic Programming Simulator.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Uses ``sim/combat.py`` exact OSRS combat DPS formulas (attack roll, defence roll,
hit chance, max hit for Melee/Ranged/Magic) and ``sim/max_cape_sim.py`` exact
OSRS XP table (``level_to_xp(99) == 13,034,431``) to run an exact Dijkstra
shortest-path Dynamic Programming solver over combat skill milestones, weapon/
gear/prayer/quest unlocks, and multi-skill training synergies (Defensive Ice
Burst/Barrage, Defensive Chinning, and zero-time High Alchemy).

Strictly offline (Python 3.12+ stdlib only, zero external dependencies).
"""

from __future__ import annotations

import heapq
import math
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .combat import (
    compute_attack_roll,
    compute_effective_level,
    compute_hit_chance,
    compute_magic_attack_roll,
    compute_magic_max_hit,
    compute_max_hit,
    compute_npc_defence_roll,
    compute_npc_magic_defence_roll,
    compute_ranged_attack_roll,
    compute_ranged_max_hit,
)
from .max_cape_sim import level_to_xp, xp_to_level

VERDICT_SCHEMA_VERSION = "freerunescape.twin.v1"
COMBAT_ORDER_SIM_SCHEMA = "freerunescape.combat_order_sim.v1"

TICK_SECONDS = 0.6
TICKS_PER_HOUR = 3600.0 / TICK_SECONDS  # 6000.0 ticks/hr
XP_PER_DAMAGE_PRIMARY = 4.0
XP_PER_DAMAGE_HP = 1.3333333333333333

# =============================================================================
# Training Targets (Funded P2P)
# =============================================================================


@dataclass(frozen=True)
class TrainingTarget:
    target_id: str
    name: str
    npc_def_level: int
    npc_def_bonus: int
    npc_magic_level: int
    npc_magic_def_bonus: int
    hp: int
    uptime: float
    xp_mult: float
    uses_overload: bool
    requires_pray_43: bool
    avg_targets: float = 1.0


TRAINING_TARGETS: Dict[str, TrainingTarget] = {
    "sand_ammonite_crabs": TrainingTarget(
        target_id="sand_ammonite_crabs",
        name="Sand / Ammonite Crabs",
        npc_def_level=1,
        npc_def_bonus=0,
        npc_magic_level=1,
        npc_magic_def_bonus=0,
        hp=100,
        uptime=0.92,
        xp_mult=1.00,
        uses_overload=False,
        requires_pray_43=False,
    ),
    "nmz_rumble": TrainingTarget(
        target_id="nmz_rumble",
        name="NMZ Custom Rumble (Overload + Absorption)",
        npc_def_level=30,
        npc_def_bonus=0,
        npc_magic_level=1,
        npc_magic_def_bonus=0,
        hp=120,
        uptime=0.97,
        xp_mult=1.05,
        uses_overload=True,
        requires_pray_43=True,
    ),
    "slayer_vyres": TrainingTarget(
        target_id="slayer_vyres",
        name="Slayer / Vyrewatch Sentinels (High-Def Benchmark)",
        npc_def_level=120,
        npc_def_bonus=40,
        npc_magic_level=90,
        npc_magic_def_bonus=20,
        hp=150,
        uptime=0.90,
        xp_mult=1.00,
        uses_overload=False,
        requires_pray_43=True,
    ),
    "mm1_mm2_chinning": TrainingTarget(
        target_id="mm1_mm2_chinning",
        name="MM1/MM2 Maniacal Monkeys (Multi-Target Chinning)",
        npc_def_level=50,
        npc_def_bonus=0,
        npc_magic_level=1,
        npc_magic_def_bonus=0,
        hp=160,
        uptime=0.84,
        xp_mult=1.00,
        uses_overload=False,
        requires_pray_43=True,
        avg_targets=8.5,
    ),
    "mm1_mm2_burst_barrage": TrainingTarget(
        target_id="mm1_mm2_burst_barrage",
        name="MM1/MM2 Maniacal Monkeys (Multi-Target Burst/Barrage)",
        npc_def_level=50,
        npc_def_bonus=0,
        npc_magic_level=1,
        npc_magic_def_bonus=0,
        hp=160,
        uptime=0.82,
        xp_mult=1.00,
        uses_overload=False,
        requires_pray_43=True,
        avg_targets=8.5,
    ),
}


# =============================================================================
# Quest XP Rockets (Exact OSRS Wiki Rewards)
# =============================================================================


@dataclass(frozen=True)
class QuestRocket:
    quest_id: str
    name: str
    hours: float
    atk_xp: int = 0
    str_xp: int = 0
    def_xp: int = 0
    pray_xp: int = 0
    mag_xp: int = 0
    rng_xp: int = 0
    requires_pray: int = 1
    unlocks_dscim: bool = False


QUEST_ROCKETS: Tuple[QuestRocket, ...] = (
    QuestRocket(
        quest_id="waterfall_quest",
        name="Waterfall Quest",
        hours=0.35,
        atk_xp=13_750,
        str_xp=13_750,
    ),
    QuestRocket(
        quest_id="tree_gnome_village",
        name="Tree Gnome Village",
        hours=0.30,
        atk_xp=11_450,
    ),
    QuestRocket(
        quest_id="fight_arena",
        name="Fight Arena",
        hours=0.25,
        atk_xp=12_175,
    ),
    QuestRocket(
        quest_id="grand_tree",
        name="The Grand Tree",
        hours=0.45,
        atk_xp=18_400,
    ),
    QuestRocket(
        quest_id="monkey_madness_1",
        name="Monkey Madness I",
        hours=1.20,
        atk_xp=35_000,
        str_xp=35_000,
        def_xp=35_000,
        requires_pray=43,
        unlocks_dscim=True,
    ),
    QuestRocket(
        quest_id="holy_grail",
        name="Holy Grail",
        hours=0.40,
        def_xp=15_300,
        pray_xp=11_000,
        requires_pray=43,
    ),
    QuestRocket(
        quest_id="witchs_potion_imp_catcher",
        name="Witch's Potion + Imp Catcher",
        hours=0.20,
        mag_xp=1_200,
    ),
)

# Bundled early melee quest package (bit 0 in DP): Waterfall + TGV + Fight Arena + Grand Tree
EARLY_MELEE_QUEST_HOURS = 1.35
EARLY_MELEE_QUEST_ATK_XP = 13_750 + 11_450 + 12_175 + 18_400  # 55,775 XP (Lv 1 -> Lv 44)
EARLY_MELEE_QUEST_STR_XP = 13_750  # Lv 1 -> Lv 30

# Bundled MM1 + Holy Grail package (bit 1 in DP, requires Pray >= 43)
MM1_GRAIL_QUEST_HOURS = 1.60
MM1_GRAIL_ATK_XP = 35_000
MM1_GRAIL_STR_XP = 35_000
MM1_GRAIL_DEF_XP = 35_000 + 15_300  # 50,300 XP
MM1_GRAIL_PRAY_XP = 11_000

# Prayer training (Gilded Altar Superior/Dragon Bones) + Piety unlock (King's Ransom + Knight Waves)
GILDED_ALTAR_XP_PER_HR = 480_000.0
KINGS_RANSOM_PIETY_HOURS = 0.65


# =============================================================================
# Melee Gear, Weapon, Defender & Prayer Resolution (Funded P2P)
# =============================================================================


@dataclass(frozen=True)
class MeleeLoadout:
    weapon_name: str
    offhand_name: str
    armour_tier: str
    prayer_name: str
    attack_speed_ticks: int
    equip_attack_bonus: int
    equip_strength_bonus: int
    atk_prayer_mult: float
    str_prayer_mult: float
    gear_atk_mult: float
    gear_dmg_mult: float
    gear_eff_str_mult: float = 1.0  # e.g., Full Obsidian +10% to effective strength
    double_accuracy_roll: bool = False  # Osmumten's Fang passive


def resolve_melee_prayer(pray: int, def_lvl: int) -> Tuple[str, float, float]:
    """Return (prayer_name, atk_mult, str_mult) for current Prayer and Defence."""
    if pray >= 70 and def_lvl >= 70:
        return ("Piety (+20% Atk / +23% Str)", 1.20, 1.23)
    if pray >= 34:
        return ("Incredible Reflexes + Ultimate Strength (+15%/+15%)", 1.15, 1.15)
    if pray >= 31:
        return ("Ultimate Strength (+15% Str)", 1.00, 1.15)
    return ("None", 1.00, 1.00)


def resolve_ranged_prayer(pray: int, def_lvl: int) -> Tuple[str, float, float]:
    """Return (prayer_name, rng_atk_mult, rng_str_mult)."""
    if pray >= 74 and def_lvl >= 70:
        return ("Rigour (+20% Atk / +23% Str)", 1.20, 1.23)
    if pray >= 44:
        return ("Eagle Eye (+15% Atk / +15% Str)", 1.15, 1.15)
    return ("None", 1.00, 1.00)


def resolve_melee_loadout(
    atk: int,
    str_lvl: int,
    def_lvl: int,
    pray: int,
    style: str,
    mm1_done: bool,
    target_id: str,
) -> MeleeLoadout:
    """Resolve optimal funded-P2P melee weapon, offhand, armour & prayer for exact stats.

    Models authentic OSRS constraints:
    - Attack tiers: 1 Iron, 20 Mithril, 30 Addy, 40 Rune, 50 Granite hammer,
      60 Dragon scimitar (+MM1), 65/Atk+Str>=130 Dragon defender, 70 Whip /
      Obsidian+Berserker necklace / Saradomin sword / Bludgeon, 75 Osmumten's fang,
      80 Ghrazi rapier.
    - Abyssal Whip cannot train Strength (no Aggressive style); Strength at 70-79
      uses Obsidian + Berserker necklace (Def>=60, low-def) or Abyssal Bludgeon.
    """
    prayer_name, atk_pmult, str_pmult = resolve_melee_prayer(pray, def_lvl)

    # Jewellery / boots / gloves / cape / helm / body / legs (non-Obsidian standard set)
    # Funded P2P starts with Fury (+10 atk, +8 str), Berserker Ring (i) (+8 str), Regen Bracelet (+7/+7)
    base_atk = 10 + 7
    base_str = 8 + 8 + 7
    armour_tier = "Funded P2P Base (Fury + B-Ring(i) + Regen)"

    if pray >= 43:
        # Fire cape / Ardougne cloak accessible once overheads + mid stats
        base_str += 4
        base_atk += 1
    if def_lvl >= 40:
        # Fighter Torso (+4 str) + Barrows Gloves (+5 net atk/+5 net str over Regen)
        base_str += 4 + 5
        base_atk += 5
        armour_tier = "Fighter Torso + Barrows Gloves"
    if def_lvl >= 55:
        # Helm of Neitiznot (+3 str)
        base_str += 3
    if def_lvl >= 60:
        # Dragon Boots (+4 str) + Obsidian Platelegs (+1 str)
        base_str += 5
    if def_lvl >= 65:
        # Bandos Tassets (+1 net str over Obby legs) + Bandos Chestplate (same +4 str, higher def)
        base_str += 1
        armour_tier = "Bandos + Neitiznot + Barrows Gloves"
    if def_lvl >= 75:
        # Primordial Boots (+1 net str, +2 atk) + Amulet of Torture (+5 atk, +2 str)
        base_str += 3
        base_atk += 7
        armour_tier = "Bandos + Torture + Primordials"
    if def_lvl >= 80:
        # Ferocious Gloves (+4 atk, +2 str over Barrows) + Neitiznot Faceguard (+3 net str)
        base_str += 5
        base_atk += 4
        armour_tier = "Bandos + Faceguard + Ferocious + Primordials"

    # Offhand (Defender gated by Warriors' Guild Atk + Str >= 130!)
    warriors_guild = (atk + str_lvl) >= 130
    if warriors_guild and def_lvl >= 60:
        off_name = "Dragon Defender"
        off_atk, off_str = 24, 6
    elif warriors_guild and def_lvl >= 40:
        off_name = "Rune Defender"
        off_atk, off_str = 19, 5
    elif def_lvl >= 60:
        off_name = "Obsidian Shield"
        off_atk, off_str = 0, 5
    else:
        off_name = "Unholy Book"
        off_atk, off_str = 8, 2

    candidates: List[MeleeLoadout] = []

    def add_1h(wname: str, speed: int, watk: int, wstr: int, d_acc: bool = False) -> None:
        candidates.append(
            MeleeLoadout(
                weapon_name=wname,
                offhand_name=off_name,
                armour_tier=armour_tier,
                prayer_name=prayer_name,
                attack_speed_ticks=speed,
                equip_attack_bonus=base_atk + off_atk + watk,
                equip_strength_bonus=base_str + off_str + wstr,
                atk_prayer_mult=atk_pmult,
                str_prayer_mult=str_pmult,
                gear_atk_mult=1.0,
                gear_dmg_mult=1.0,
                double_accuracy_roll=d_acc,
            )
        )

    def add_2h(wname: str, speed: int, watk: int, wstr: int) -> None:
        candidates.append(
            MeleeLoadout(
                weapon_name=wname,
                offhand_name="2H",
                armour_tier=armour_tier,
                prayer_name=prayer_name,
                attack_speed_ticks=speed,
                equip_attack_bonus=base_atk + watk,
                equip_strength_bonus=base_str + wstr,
                atk_prayer_mult=atk_pmult,
                str_prayer_mult=str_pmult,
                gear_atk_mult=1.0,
                gear_dmg_mult=1.0,
                double_accuracy_roll=False,
            )
        )

    # Standard 1H Attack tiers
    if atk >= 80:
        add_1h("Ghrazi Rapier", 4, 94, 89)
    if atk >= 75:
        # Osmumten's Fang (5-tick, double accuracy roll — best on high-def Slayer/Vyres)
        add_1h("Osmumten's Fang", 5, 105, 103, d_acc=True)
    if atk >= 70:
        if style in ("attack", "defence"):
            add_1h("Abyssal Whip", 4, 82, 82)
        else:
            # Strength training at 70 Atk: Abyssal Bludgeon (2H, 4-tick) or Saradomin Sword
            add_2h("Abyssal Bludgeon", 4, 102, 85)
    if atk >= 60 and mm1_done:
        add_1h("Dragon Scimitar", 4, 67, 66)
    elif atk >= 60:
        # Dragon Sword (no MM1 required, slightly weaker than DScim)
        add_1h("Dragon Sword", 4, 65, 63)
    if atk >= 50:
        add_1h("Granite Hammer", 4, 57, 56)
    if atk >= 40:
        add_1h("Rune Scimitar", 4, 45, 44)
    if atk >= 30:
        add_1h("Adamant Scimitar", 4, 29, 28)
    if atk >= 20:
        add_1h("Mithril Scimitar", 4, 21, 20)
    add_1h("Iron Scimitar", 4, 7, 9)

    # Full Obsidian + Berserker Necklace + Toktz-xil-ak (Atk >= 60, Def >= 60)
    # Exact OSRS Wiki order: Obsidian set gives +10% to effective attack & effective strength;
    # Berserker Necklace gives +20% to final max hit and -10 attack bonus.
    if atk >= 60 and def_lvl >= 60:
        obby_atk = (
            (16 if def_lvl >= 80 else 12)  # Ferocious / Barrows gloves
            + (2 if def_lvl >= 75 else 0)  # Primordials
            + (1 if pray >= 43 else 0)  # Fire cape
            + off_atk
            + 47  # Toktz-xil-ak
            - 10  # Berserker necklace penalty
        )
        obby_str = (
            8  # B-ring(i)
            + (4 if pray >= 43 else 0)  # Fire cape
            + (14 if def_lvl >= 80 else 12)  # Gloves
            + (5 if def_lvl >= 75 else 4)  # Boots
            + 7  # Berserker neck
            + 3 + 3 + 1  # Obby helm + body + legs
            + off_str
            + 49  # Toktz-xil-ak
        )
        candidates.append(
            MeleeLoadout(
                weapon_name="Obsidian Sword + Berserker Neck",
                offhand_name=off_name,
                armour_tier="Full Obsidian (+10% eff) + Berserker Neck (+20% dmg)",
                prayer_name=prayer_name,
                attack_speed_ticks=4,
                equip_attack_bonus=max(0, obby_atk),
                equip_strength_bonus=obby_str,
                atk_prayer_mult=atk_pmult,
                str_prayer_mult=str_pmult,
                gear_atk_mult=1.10,
                gear_dmg_mult=1.20,
                gear_eff_str_mult=1.10,
            )
        )

    # Pick exact highest-DPS candidate on this target using sim/combat.py!
    tgt = TRAINING_TARGETS[target_id]
    best = candidates[0]
    best_dps = -1.0
    for cand in candidates:
        dps, _ = _compute_loadout_melee_dps(atk, str_lvl, style, cand, tgt)
        if dps > best_dps:
            best_dps = dps
            best = cand
    return best


def _potion_boost_melee(level: int, uses_overload: bool) -> int:
    """Super Combat / Overload boost (exact OSRS formula floor(0.15*lvl)+5)."""
    full = int(level * 0.15) + 5
    # Crabs Super Combat decays by ~2 levels on average between repots; NMZ Overload stays full
    return level + (full if uses_overload else max(1, full - 2))


def _compute_loadout_melee_dps(
    atk: int,
    str_lvl: int,
    style: str,
    loadout: MeleeLoadout,
    tgt: TrainingTarget,
) -> Tuple[float, Dict[str, Any]]:
    """Compute exact melee DPS & diagnostics using ``sim/combat.py``."""
    boosted_atk = _potion_boost_melee(atk, tgt.uses_overload)
    boosted_str = _potion_boost_melee(str_lvl, tgt.uses_overload)

    atk_style_bonus = 3 if style == "attack" else 0
    str_style_bonus = 3 if style == "strength" else 0

    eff_atk = compute_effective_level(boosted_atk, atk_style_bonus, loadout.atk_prayer_mult)
    eff_str = compute_effective_level(boosted_str, str_style_bonus, loadout.str_prayer_mult)
    if loadout.gear_eff_str_mult != 1.0:
        eff_str = int(eff_str * loadout.gear_eff_str_mult)

    atk_roll = compute_attack_roll(eff_atk, loadout.equip_attack_bonus, loadout.gear_atk_mult)
    def_roll = compute_npc_defence_roll(tgt.npc_def_level, tgt.npc_def_bonus)
    hit_chance = compute_hit_chance(atk_roll, def_roll)

    if loadout.double_accuracy_roll:
        # Osmumten's Fang rerolls failed accuracy roll once: P(hit) = 1 - (1 - p)^2
        hit_chance = 1.0 - (1.0 - hit_chance) ** 2

    max_hit = compute_max_hit(eff_str, loadout.equip_strength_bonus, loadout.gear_dmg_mult)

    if loadout.double_accuracy_roll and max_hit >= 7:
        # Fang damage roll is constrained to [floor(0.15*max), max - floor(0.15*max)]
        # Mean remains max_hit / 2.0 (tighter variance, same mean damage per hit)
        avg_hit = max_hit / 2.0
    else:
        avg_hit = max_hit / 2.0

    sec_per_swing = loadout.attack_speed_ticks * TICK_SECONDS
    dps = (hit_chance * avg_hit) / sec_per_swing
    return dps, {
        "effective_atk": eff_atk,
        "effective_str": eff_str,
        "atk_roll": atk_roll,
        "def_roll": def_roll,
        "hit_chance": round(hit_chance, 4),
        "max_hit": max_hit,
        "dps": round(dps, 4),
    }


def select_best_melee_training(
    atk: int,
    str_lvl: int,
    def_lvl: int,
    pray: int,
    mm1_done: bool,
    style: str,
    target_override: Optional[str] = None,
) -> Tuple[float, str, MeleeLoadout, Dict[str, Any]]:
    """Return ``(xp_per_hr, target_id, loadout, diag)`` maximizing melee XP/hr."""
    if target_override is not None:
        candidate_targets = (target_override,)
    elif pray >= 43 and (atk >= 50 or str_lvl >= 50):
        candidate_targets = ("sand_ammonite_crabs", "nmz_rumble")
    else:
        candidate_targets = ("sand_ammonite_crabs",)

    best_xphr = -1.0
    best_tid = candidate_targets[0]
    best_loadout: Optional[MeleeLoadout] = None
    best_diag: Dict[str, Any] = {}

    for tid in candidate_targets:
        tgt = TRAINING_TARGETS[tid]
        loadout = resolve_melee_loadout(atk, str_lvl, def_lvl, pray, style, mm1_done, tid)
        dps, diag = _compute_loadout_melee_dps(atk, str_lvl, style, loadout, tgt)
        # Account for overkill waste on finite-HP NPCs: approx factor hp / (hp + avg_hit*0.5)
        avg_dmg_per_hit = max(0.5, diag["max_hit"] / 2.0)
        overkill_eff = tgt.hp / (tgt.hp + 0.45 * avg_dmg_per_hit)
        xp_per_hr = dps * 3600.0 * XP_PER_DAMAGE_PRIMARY * tgt.uptime * tgt.xp_mult * overkill_eff
        if xp_per_hr > best_xphr:
            best_xphr = xp_per_hr
            best_tid = tid
            best_loadout = loadout
            best_diag = dict(diag)
            best_diag["xp_per_hr"] = round(xp_per_hr, 1)
    assert best_loadout is not None
    return best_xphr, best_tid, best_loadout, best_diag


# =============================================================================
# Ranged & Magic (Including Defensive Burst/Barrage & Defensive Chinning)
# =============================================================================


def compute_ranged_xp_per_hr(
    rng: int,
    pray: int,
    def_lvl: int,
    defensive_chinning: bool = False,
) -> Tuple[float, float, str, Dict[str, Any]]:
    """Return ``(rng_xp_per_hr, def_xp_per_hr, method_name, diag)`` using ``sim/combat.py``.

    Models:
    - 1-29: Iron darts on Sand Crabs (2-tick rapid)
    - 30-44: Mithril darts on Sand Crabs (2-tick rapid)
    - 45-64: Grey/Red Chinchompas at MM1 monkeys (if Pray>=43), else MSB(i) on Crabs
    - 65-99: Black/Red Chinchompas at MM2 Maniacal Monkeys (multi-target 8.5 stacked)
      - Rapid (3-tick): 4.0 Rng XP/dmg, 0 Def XP
      - Longrange Defensive (4-tick): 2.0 Rng XP/dmg + 2.0 Def XP/dmg
    """
    _, rng_atk_pmult, rng_str_pmult = resolve_ranged_prayer(pray, def_lvl)
    boosted_rng = rng + int(rng * 0.10) + 3  # Ranging potion avg boost

    # Base funded P2P ranged gear (Anguish/Fury, Ava's, Archer Ring(i), Barrows/Vambraces, God D'hide)
    gear_atk = 35 + (30 if def_lvl >= 40 else 0) + (25 if rng >= 70 else 0)
    gear_str = 5 + (5 if rng >= 75 else 0)  # Anguish (+5 str at 75 HP) + Ava's Assembler

    use_chins = pray >= 43 and rng >= 45
    if use_chins:
        tgt = TRAINING_TARGETS["mm1_mm2_chinning"]
        if rng >= 65:
            wname = "Black Chinchompas (MM2)"
            w_atk, w_str = 75, 29
        elif rng >= 55:
            wname = "Red Chinchompas (MM1/MM2)"
            w_atk, w_str = 70, 22
        else:
            wname = "Grey Chinchompas (MM1)"
            w_atk, w_str = 45, 15

        if defensive_chinning:
            speed_ticks = 4  # Longrange is 4-tick
            style_bonus = 0
            rng_xp_mult, def_xp_mult = 2.0, 2.0
            mode_tag = " [Longrange Defensive]"
        else:
            speed_ticks = 3  # Rapid is 3-tick
            style_bonus = 0
            rng_xp_mult, def_xp_mult = 4.0, 0.0
            mode_tag = " [Rapid]"

        eff_rng = compute_effective_level(boosted_rng, style_bonus, rng_atk_pmult)
        eff_str = compute_effective_level(boosted_rng, style_bonus, rng_str_pmult)
        atk_roll = compute_ranged_attack_roll(eff_rng, gear_atk + w_atk)
        def_roll = compute_npc_defence_roll(tgt.npc_def_level, tgt.npc_def_bonus)
        hit_chance = compute_hit_chance(atk_roll, def_roll)
        max_hit = compute_ranged_max_hit(eff_str, gear_str + w_str)
        avg_dmg_throw = hit_chance * (max_hit / 2.0) * tgt.avg_targets
        throws_per_hr = (3600.0 / (speed_ticks * TICK_SECONDS)) * tgt.uptime
        rng_xphr = avg_dmg_throw * rng_xp_mult * throws_per_hr
        def_xphr = avg_dmg_throw * def_xp_mult * throws_per_hr
        return rng_xphr, def_xphr, wname + mode_tag, {
            "max_hit": max_hit,
            "hit_chance": round(hit_chance, 4),
            "avg_targets": tgt.avg_targets,
            "rng_xp_per_hr": round(rng_xphr, 1),
            "def_xp_per_hr": round(def_xphr, 1),
        }

    # Single-target Crabs (Darts / MSB(i) / RCB / Blowpipe)
    tgt = TRAINING_TARGETS["sand_ammonite_crabs"]
    if rng >= 75:
        wname, speed_ticks, w_atk, w_str = "Toxic Blowpipe (Amethyst)", 2, 60, 48
    elif rng >= 50:
        wname, speed_ticks, w_atk, w_str = "Magic Shortbow (i) + Amethyst", 3, 75, 55
    elif rng >= 30:
        wname, speed_ticks, w_atk, w_str = "Mithril Darts (Rapid)", 2, 18, 17
    else:
        wname, speed_ticks, w_atk, w_str = "Iron Darts (Rapid)", 2, 8, 10

    eff_rng = compute_effective_level(boosted_rng, 0, rng_atk_pmult)
    eff_str = compute_effective_level(boosted_rng, 0, rng_str_pmult)
    atk_roll = compute_ranged_attack_roll(eff_rng, gear_atk + w_atk)
    def_roll = compute_npc_defence_roll(tgt.npc_def_level, tgt.npc_def_bonus)
    hit_chance = compute_hit_chance(atk_roll, def_roll)
    max_hit = compute_ranged_max_hit(eff_str, gear_str + w_str)
    dps = (hit_chance * (max_hit / 2.0)) / (speed_ticks * TICK_SECONDS)
    rng_xphr = dps * 3600.0 * 4.0 * tgt.uptime
    return rng_xphr, 0.0, wname, {
        "max_hit": max_hit,
        "hit_chance": round(hit_chance, 4),
        "rng_xp_per_hr": round(rng_xphr, 1),
        "def_xp_per_hr": 0.0,
    }


def compute_magic_xp_per_hr(
    mag: int,
    pray: int,
    defensive_cast: bool = False,
    zero_time_alch_cap: int = 0,
) -> Tuple[float, float, str, Dict[str, Any]]:
    """Return ``(mag_xp_per_hr, def_xp_per_hr, method_name, diag)`` using ``sim/combat.py``.

    Models:
    - 1-34: Fire/Wind Strike + early quests (5-tick single target)
    - 35-54: Chaos Bolt (Fire Bolt + Chaos Gauntlets, 5-tick)
    - 55..zero_time_alch_cap: Zero-Time High Alchemy (done passively during Agility/quests -> 0 combat hrs!)
    - 55-69 (active): Active High Alchemy (65 XP/cast, 5-tick = 78k/hr)
    - 70-93: Ice Burst on MM1/MM2 Maniacal Monkeys (multi-target 8.5 stacked, 5-tick)
    - 94-99: Ice Barrage on MM2 Maniacal Monkeys (multi-target 8.5 stacked, 5-tick)
      - Standard cast: base_xp + 2.0 * dmg Magic XP
      - Defensive cast: base_xp + 1.3333 * dmg Magic XP + 1.0 * dmg Defence XP
    """
    if 55 <= mag < zero_time_alch_cap:
        return float("inf"), 0.0, "Zero-Time High Alchemy (Passive during Agility/Quests)", {
            "zero_time": True,
            "mag_xp_per_hr": 78_000.0,
            "def_xp_per_hr": 0.0,
        }

    mag_pmult = 1.15 if pray >= 45 else 1.00
    gear_mag_atk = 65 if mag >= 70 else 25
    # Funded P2P magic dmg %: Occult (+5%), Tormented (+5%), MA2 Cape (+2%), Virtus/Ancestral (+6-8%)
    dmg_mult = 1.18 if mag >= 75 else (1.12 if mag >= 70 else 1.00)

    if pray >= 43 and mag >= 70:
        tgt = TRAINING_TARGETS["mm1_mm2_burst_barrage"]
        if mag >= 94:
            spell_name = "Ice Barrage (MM2)"
            base_max, base_xp = 30, 52.0
        else:
            spell_name = "Ice Burst (MM1/MM2)"
            base_max, base_xp = 22, 40.0

        eff_mag = compute_effective_level(mag, 0, mag_pmult)
        atk_roll = compute_magic_attack_roll(eff_mag, gear_mag_atk)
        def_roll = compute_npc_magic_defence_roll(tgt.npc_magic_level, tgt.npc_magic_def_bonus)
        hit_chance = compute_hit_chance(atk_roll, def_roll)
        max_hit = compute_magic_max_hit(base_max, dmg_mult)
        avg_dmg_cast = hit_chance * (max_hit / 2.0) * tgt.avg_targets
        casts_per_hr = (3600.0 / (5 * TICK_SECONDS)) * tgt.uptime

        if defensive_cast:
            mag_xp_cast = base_xp + (4.0 / 3.0) * avg_dmg_cast
            def_xp_cast = 1.0 * avg_dmg_cast
            mode_tag = " [Defensive Cast]"
        else:
            mag_xp_cast = base_xp + 2.0 * avg_dmg_cast
            def_xp_cast = 0.0
            mode_tag = " [Standard Cast]"

        mag_xphr = mag_xp_cast * casts_per_hr
        def_xphr = def_xp_cast * casts_per_hr
        return mag_xphr, def_xphr, spell_name + mode_tag, {
            "max_hit": max_hit,
            "hit_chance": round(hit_chance, 4),
            "avg_targets": tgt.avg_targets,
            "mag_xp_per_hr": round(mag_xphr, 1),
            "def_xp_per_hr": round(def_xphr, 1),
        }

    if mag >= 55:
        # Active High Alchemy (1200 casts/hr * 65 XP = 78,000 XP/hr)
        return 78_000.0, 0.0, "High Alchemy (Active)", {
            "max_hit": 0,
            "hit_chance": 1.0,
            "mag_xp_per_hr": 78_000.0,
            "def_xp_per_hr": 0.0,
        }

    # Early Magic: Fire Strike (1-34) / Fire Bolt + Chaos Gauntlets (35-54)
    tgt = TRAINING_TARGETS["sand_ammonite_crabs"]
    if mag >= 35:
        spell_name, base_max, base_xp = "Fire Bolt + Chaos Gauntlets", 15, 22.5
    else:
        spell_name, base_max, base_xp = "Fire Strike", 8, 11.5

    eff_mag = compute_effective_level(mag, 0, mag_pmult)
    atk_roll = compute_magic_attack_roll(eff_mag, gear_mag_atk)
    def_roll = compute_npc_magic_defence_roll(tgt.npc_magic_level, tgt.npc_magic_def_bonus)
    hit_chance = compute_hit_chance(atk_roll, def_roll)
    max_hit = compute_magic_max_hit(base_max, 1.0)
    casts_per_hr = (3600.0 / (5 * TICK_SECONDS)) * tgt.uptime
    mag_xphr = (base_xp + 2.0 * hit_chance * (max_hit / 2.0)) * casts_per_hr
    return mag_xphr, 0.0, spell_name, {
        "max_hit": max_hit,
        "hit_chance": round(hit_chance, 4),
        "mag_xp_per_hr": round(mag_xphr, 1),
        "def_xp_per_hr": 0.0,
    }


# =============================================================================
# Exact Shortest-Path DP Solver (Dijkstra) for Melee + Prayer Interleaving
# =============================================================================

DEFAULT_ATK_GRID: Tuple[int, ...] = (1, 20, 30, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95, 99)
DEFAULT_STR_GRID: Tuple[int, ...] = (1, 20, 30, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95, 99)
DEFAULT_DEF_GRID: Tuple[int, ...] = (1, 40, 45, 60, 70, 75, 80, 90, 99)
DEFAULT_PRAY_GRID: Tuple[int, ...] = (1, 31, 34, 43, 70)

# Process-wide pure-function cache for melee XP/hr evaluations across DP + baseline runs
_GLOBAL_MELEE_RATE_CACHE: Dict[
    Tuple[int, int, int, int, bool, str, Optional[str]], Tuple[float, str, str, str]
] = {}


def _build_axis(start: int, target: int, base_grid: Tuple[int, ...]) -> Tuple[int, ...]:
    """Build sorted milestone axis including exact start and target levels."""
    s = max(1, min(99, int(start)))
    t = max(s, min(99, int(target)))
    pts = {s, t}
    for lv in base_grid:
        if s < lv < t:
            pts.add(lv)
    return tuple(sorted(pts))


class MeleeDPContext:
    """Memoized melee XP/hr evaluator using exact ``sim/combat.py`` DPS formulas."""

    def __init__(self, target_override: Optional[str] = None) -> None:
        self.target_override = target_override

    def rate(
        self,
        atk: int,
        str_lvl: int,
        def_lvl: int,
        pray: int,
        mm1_done: bool,
        style: str,
    ) -> Tuple[float, str, str, str]:
        """Return cached ``(xp_per_hr, target_id, weapon_name, offhand_name)``."""
        key = (atk, str_lvl, def_lvl, pray, mm1_done, style, self.target_override)
        cached = _GLOBAL_MELEE_RATE_CACHE.get(key)
        if cached is not None:
            return cached
        xphr, tid, loadout, _ = select_best_melee_training(
            atk, str_lvl, def_lvl, pray, mm1_done, style, self.target_override
        )
        val = (xphr, tid, loadout.weapon_name, loadout.offhand_name)
        _GLOBAL_MELEE_RATE_CACHE[key] = val
        return val

    def segment_hours(
        self,
        skill: str,
        lv_from: int,
        lv_to: int,
        atk: int,
        str_lvl: int,
        def_lvl: int,
        pray: int,
        mm1_done: bool,
        xp_credit: int = 0,
    ) -> Tuple[float, float, str, str]:
        """Exact Simpson-integrated training hours for raising ``skill`` from ``lv_from`` to ``lv_to``."""
        xp_need = max(0, level_to_xp(lv_to) - (level_to_xp(lv_from) + xp_credit))
        if xp_need <= 0:
            r, tid, w, off = self.rate(atk, str_lvl, def_lvl, pray, mm1_done, skill)
            return 0.0, r, tid, f"{w} + {off}"

        mid = (lv_from + lv_to) // 2

        def _rate_at(val: int) -> Tuple[float, str, str, str]:
            if skill == "attack":
                return self.rate(val, str_lvl, def_lvl, pray, mm1_done, "attack")
            if skill == "strength":
                return self.rate(atk, val, def_lvl, pray, mm1_done, "strength")
            return self.rate(atk, str_lvl, val, pray, mm1_done, "defence")

        r1, _, _, _ = _rate_at(lv_from)
        rm, tid, w, off = _rate_at(mid)
        r2, _, _, _ = _rate_at(lv_to)
        # Simpson's rule over rate (harmonic-like smooth average)
        avg_rate = max(1000.0, (r1 + 4.0 * rm + r2) / 6.0)
        return xp_need / avg_rate, avg_rate, tid, f"{w} + {off}"


def _snap_grid_index(axis: Tuple[int, ...], xp_total: int) -> Tuple[int, int]:
    """Return ``(grid_idx, remainder_xp)`` for snapping a quest XP jump onto ``axis``."""
    lv = xp_to_level(xp_total)
    # Pick smallest grid level >= lv (or max grid level)
    for idx, glv in enumerate(axis):
        if glv >= lv:
            rem = max(0, level_to_xp(glv) - xp_total)
            return idx, rem
    return len(axis) - 1, 0


def solve_melee_dp(
    start_atk: int = 1,
    start_str: int = 1,
    start_def: int = 1,
    start_pray: int = 1,
    target_atk: int = 99,
    target_str: int = 99,
    target_def: int = 99,
    target_pray: int = 70,
    allow_quests: bool = True,
    target_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Run exact Dijkstra shortest-path DP over ``(Atk, Str, Def, Pray, QuestMask)``."""
    t0 = time.perf_counter()
    atk_axis = _build_axis(start_atk, target_atk, DEFAULT_ATK_GRID)
    str_axis = _build_axis(start_str, target_str, DEFAULT_STR_GRID)
    def_axis = _build_axis(start_def, target_def, DEFAULT_DEF_GRID)
    pray_axis = _build_axis(start_pray, max(start_pray, target_pray), DEFAULT_PRAY_GRID)

    ctx = MeleeDPContext(target_override=target_override)

    n_a, n_s, n_d, n_p = len(atk_axis), len(str_axis), len(def_axis), len(pray_axis)
    goal_a, goal_s, goal_d = n_a - 1, n_s - 1, n_d - 1
    goal_p_min = 0
    for idx, pv in enumerate(pray_axis):
        if pv >= target_pray:
            goal_p_min = idx
            break

    # State: (ia, is_, id_, ip, qmask) where qmask bit0=early_quests, bit1=mm1+grail
    start_state = (0, 0, 0, 0, 0)
    dist: Dict[Tuple[int, int, int, int, int], float] = {start_state: 0.0}
    parent: Dict[Tuple[int, int, int, int, int], Tuple[Tuple[int, int, int, int, int], Dict[str, Any]]] = {}

    pq: List[Tuple[float, Tuple[int, int, int, int, int]]] = [(0.0, start_state)]
    goal_state: Optional[Tuple[int, int, int, int, int]] = None
    expanded = 0

    while pq:
        cost, state = heapq.heappop(pq)
        if cost > dist.get(state, float("inf")) + 1e-12:
            continue
        ia, is_, id_, ip, qmask = state
        expanded += 1

        if ia == goal_a and is_ == goal_s and id_ == goal_d and ip >= goal_p_min:
            goal_state = state
            break

        atk = atk_axis[ia]
        str_lvl = str_axis[is_]
        def_lvl = def_axis[id_]
        pray = pray_axis[ip]
        mm1_done = bool(qmask & 2)

        # Edge 1: Train Attack to next grid milestone
        if ia + 1 < n_a:
            na = atk_axis[ia + 1]
            dt, avg_rate, tid, gear = ctx.segment_hours(
                "attack", atk, na, atk, str_lvl, def_lvl, pray, mm1_done
            )
            nxt = (ia + 1, is_, id_, ip, qmask)
            nc = cost + dt
            if nc < dist.get(nxt, float("inf")) - 1e-12:
                dist[nxt] = nc
                parent[nxt] = (
                    state,
                    {
                        "action": "train_attack",
                        "from_level": atk,
                        "to_level": na,
                        "hours": dt,
                        "xp_per_hr": avg_rate,
                        "target": tid,
                        "gear": gear,
                    },
                )
                heapq.heappush(pq, (nc, nxt))

        # Edge 2: Train Strength to next grid milestone
        if is_ + 1 < n_s:
            ns = str_axis[is_ + 1]
            dt, avg_rate, tid, gear = ctx.segment_hours(
                "strength", str_lvl, ns, atk, str_lvl, def_lvl, pray, mm1_done
            )
            nxt = (ia, is_ + 1, id_, ip, qmask)
            nc = cost + dt
            if nc < dist.get(nxt, float("inf")) - 1e-12:
                dist[nxt] = nc
                parent[nxt] = (
                    state,
                    {
                        "action": "train_strength",
                        "from_level": str_lvl,
                        "to_level": ns,
                        "hours": dt,
                        "xp_per_hr": avg_rate,
                        "target": tid,
                        "gear": gear,
                    },
                )
                heapq.heappush(pq, (nc, nxt))

        # Edge 3: Train Defence to next grid milestone
        if id_ + 1 < n_d:
            nd = def_axis[id_ + 1]
            dt, avg_rate, tid, gear = ctx.segment_hours(
                "defence", def_lvl, nd, atk, str_lvl, def_lvl, pray, mm1_done
            )
            nxt = (ia, is_, id_ + 1, ip, qmask)
            nc = cost + dt
            if nc < dist.get(nxt, float("inf")) - 1e-12:
                dist[nxt] = nc
                parent[nxt] = (
                    state,
                    {
                        "action": "train_defence",
                        "from_level": def_lvl,
                        "to_level": nd,
                        "hours": dt,
                        "xp_per_hr": avg_rate,
                        "target": tid,
                        "gear": gear,
                    },
                )
                heapq.heappush(pq, (nc, nxt))

        # Edge 4: Train Prayer to next grid milestone (Gilded Altar + King's Ransom at 70)
        if ip + 1 < n_p:
            np_lv = pray_axis[ip + 1]
            xp_need = max(0, level_to_xp(np_lv) - level_to_xp(pray))
            piety_quest = KINGS_RANSOM_PIETY_HOURS if (pray < 70 <= np_lv) else 0.0
            dt = (xp_need / GILDED_ALTAR_XP_PER_HR) + piety_quest
            nxt = (ia, is_, id_, ip + 1, qmask)
            nc = cost + dt
            if nc < dist.get(nxt, float("inf")) - 1e-12:
                dist[nxt] = nc
                note = "Gilded Altar + King's Ransom (Piety)" if piety_quest > 0 else "Gilded Altar"
                parent[nxt] = (
                    state,
                    {
                        "action": "train_prayer",
                        "from_level": pray,
                        "to_level": np_lv,
                        "hours": dt,
                        "xp_per_hr": GILDED_ALTAR_XP_PER_HR,
                        "target": "gilded_altar",
                        "gear": note,
                    },
                )
                heapq.heappush(pq, (nc, nxt))

        if allow_quests:
            # Edge 5: Early Melee Quest Rocket (Waterfall + TGV + Fight Arena + Grand Tree)
            if not (qmask & 1):
                new_atk_xp = level_to_xp(atk) + EARLY_MELEE_QUEST_ATK_XP
                new_str_xp = level_to_xp(str_lvl) + EARLY_MELEE_QUEST_STR_XP
                nia, rem_a = _snap_grid_index(atk_axis, new_atk_xp)
                nis, rem_s = _snap_grid_index(str_axis, new_str_xp)
                rem_hrs = 0.0
                if rem_a > 0:
                    ra, _, _, _ = ctx.rate(
                        atk_axis[nia], str_axis[nis], def_lvl, pray, mm1_done, "attack"
                    )
                    rem_hrs += rem_a / max(1000.0, ra)
                if rem_s > 0:
                    rs, _, _, _ = ctx.rate(
                        atk_axis[nia], str_axis[nis], def_lvl, pray, mm1_done, "strength"
                    )
                    rem_hrs += rem_s / max(1000.0, rs)
                dt = EARLY_MELEE_QUEST_HOURS + rem_hrs
                nxt = (nia, nis, id_, ip, qmask | 1)
                nc = cost + dt
                if nc < dist.get(nxt, float("inf")) - 1e-12:
                    dist[nxt] = nc
                    parent[nxt] = (
                        state,
                        {
                            "action": "quest_rocket_early",
                            "from_level": atk,
                            "to_level": atk_axis[nia],
                            "hours": dt,
                            "xp_per_hr": (EARLY_MELEE_QUEST_ATK_XP + EARLY_MELEE_QUEST_STR_XP) / max(0.01, dt),
                            "target": "quests",
                            "gear": (
                                f"Waterfall + TGV + Fight Arena + Grand Tree "
                                f"(Atk->{atk_axis[nia]}, Str->{str_axis[nis]})"
                            ),
                        },
                    )
                    heapq.heappush(pq, (nc, nxt))

            # Edge 6: Monkey Madness I + Holy Grail (requires Pray >= 43)
            if not (qmask & 2) and pray >= 43:
                new_atk_xp = level_to_xp(atk) + MM1_GRAIL_ATK_XP
                new_str_xp = level_to_xp(str_lvl) + MM1_GRAIL_STR_XP
                new_def_xp = level_to_xp(def_lvl) + MM1_GRAIL_DEF_XP
                new_pray_xp = level_to_xp(pray) + MM1_GRAIL_PRAY_XP
                nia, rem_a = _snap_grid_index(atk_axis, new_atk_xp)
                nis, rem_s = _snap_grid_index(str_axis, new_str_xp)
                nid, rem_d = _snap_grid_index(def_axis, new_def_xp)
                # Keep Prayer at current grid index unless quest XP cleanly passes next grid milestone
                nip = ip
                while nip + 1 < n_p and new_pray_xp >= level_to_xp(pray_axis[nip + 1]):
                    nip += 1
                rem_hrs = 0.0
                if rem_a > 0:
                    ra, _, _, _ = ctx.rate(
                        atk_axis[nia], str_axis[nis], def_axis[nid], pray_axis[nip], True, "attack"
                    )
                    rem_hrs += rem_a / max(1000.0, ra)
                if rem_s > 0:
                    rs, _, _, _ = ctx.rate(
                        atk_axis[nia], str_axis[nis], def_axis[nid], pray_axis[nip], True, "strength"
                    )
                    rem_hrs += rem_s / max(1000.0, rs)
                if rem_d > 0:
                    rd, _, _, _ = ctx.rate(
                        atk_axis[nia], str_axis[nis], def_axis[nid], pray_axis[nip], True, "defence"
                    )
                    rem_hrs += rem_d / max(1000.0, rd)
                dt = MM1_GRAIL_QUEST_HOURS + rem_hrs
                nxt = (nia, nis, nid, nip, qmask | 2)
                nc = cost + dt
                if nc < dist.get(nxt, float("inf")) - 1e-12:
                    dist[nxt] = nc
                    parent[nxt] = (
                        state,
                        {
                            "action": "quest_rocket_mm1_grail",
                            "from_level": atk,
                            "to_level": atk_axis[nia],
                            "hours": dt,
                            "xp_per_hr": (MM1_GRAIL_ATK_XP + MM1_GRAIL_STR_XP + MM1_GRAIL_DEF_XP) / max(0.01, dt),
                            "target": "quests",
                            "gear": (
                                f"Monkey Madness I + Holy Grail [DScim Unlock] "
                                f"(Atk->{atk_axis[nia]}, Str->{str_axis[nis]}, Def->{def_axis[nid]})"
                            ),
                        },
                    )
                    heapq.heappush(pq, (nc, nxt))

    assert goal_state is not None, "DP failed to reach goal state"
    total_hours = dist[goal_state]

    # Reconstruct raw path and coalesce consecutive steps of the same training action
    raw_steps: List[Tuple[Tuple[int, int, int, int, int], Dict[str, Any]]] = []
    cur = goal_state
    while cur in parent:
        prev, meta = parent[cur]
        raw_steps.append((cur, meta))
        cur = prev
    raw_steps.reverse()

    staircase: List[Dict[str, Any]] = []
    cum_hours = 0.0
    for nxt_state, meta in raw_steps:
        ia, is_, id_, ip, _ = nxt_state
        state_snap = {
            "atk": atk_axis[ia],
            "str": str_axis[is_],
            "def": def_axis[id_],
            "pray": pray_axis[ip],
        }
        if (
            staircase
            and staircase[-1]["action"] == meta["action"]
            and meta["action"].startswith("train_")
        ):
            prev_step = staircase[-1]
            prev_hrs = prev_step["hours"]
            new_hrs = prev_hrs + meta["hours"]
            # Weighted average XP/hr
            prev_step["xp_per_hr"] = round(
                (prev_step["xp_per_hr"] * prev_hrs + meta["xp_per_hr"] * meta["hours"])
                / max(1e-6, new_hrs),
                1,
            )
            prev_step["to_level"] = meta["to_level"]
            prev_step["hours"] = round(new_hrs, 2)
            prev_step["gear"] = meta["gear"]
            prev_step["target"] = meta["target"]
            prev_step["end_stats"] = state_snap
            cum_hours += meta["hours"]
            prev_step["cumulative_hours"] = round(cum_hours, 2)
        else:
            cum_hours += meta["hours"]
            staircase.append(
                {
                    "step": len(staircase) + 1,
                    "action": meta["action"],
                    "from_level": meta["from_level"],
                    "to_level": meta["to_level"],
                    "hours": round(meta["hours"], 2),
                    "cumulative_hours": round(cum_hours, 2),
                    "xp_per_hr": round(meta["xp_per_hr"], 1),
                    "target": meta["target"],
                    "gear": meta["gear"],
                    "end_stats": state_snap,
                }
            )

    solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "total_hours": round(total_hours, 2),
        "states_expanded": expanded,
        "solve_ms": solve_ms,
        "staircase": staircase,
    }


# =============================================================================
# Baseline Policies (Evaluated on Identical sim/combat.py Engine)
# =============================================================================


def simulate_fixed_melee_policy(
    policy_id: str,
    start_atk: int,
    start_str: int,
    start_def: int,
    start_pray: int,
    target_atk: int = 99,
    target_str: int = 99,
    target_def: int = 99,
    target_pray: int = 70,
) -> Dict[str, Any]:
    """Simulate a fixed melee skill-order baseline on the exact same DPS engine."""
    ctx = MeleeDPContext()
    atk, str_lvl, def_lvl, pray = start_atk, start_str, start_def, start_pray
    mm1_done = False
    total_hrs = 0.0
    phases: List[Dict[str, Any]] = []

    def train_skill(skill: str, to_lv: int) -> None:
        nonlocal atk, str_lvl, def_lvl, total_hrs
        cur = {"attack": atk, "strength": str_lvl, "defence": def_lvl}[skill]
        if to_lv <= cur:
            return
        # Integrate in 5-level chunks for identical accuracy to DP
        hrs = 0.0
        lv = cur
        while lv < to_lv:
            nxt = min(to_lv, lv + 5)
            dt, _, _, _ = ctx.segment_hours(skill, lv, nxt, atk, str_lvl, def_lvl, pray, mm1_done)
            hrs += dt
            lv = nxt
            if skill == "attack":
                atk = lv
            elif skill == "strength":
                str_lvl = lv
            else:
                def_lvl = lv
        total_hrs += hrs
        phases.append({"action": f"train_{skill}", "from": cur, "to": to_lv, "hours": round(hrs, 2)})

    def train_prayer(to_lv: int) -> None:
        nonlocal pray, total_hrs
        if to_lv <= pray:
            return
        xp_need = max(0, level_to_xp(to_lv) - level_to_xp(pray))
        piety_q = KINGS_RANSOM_PIETY_HOURS if (pray < 70 <= to_lv) else 0.0
        hrs = (xp_need / GILDED_ALTAR_XP_PER_HR) + piety_q
        phases.append({"action": "train_prayer", "from": pray, "to": to_lv, "hours": round(hrs, 2)})
        pray = to_lv
        total_hrs += hrs

    def do_early_quests() -> None:
        nonlocal atk, str_lvl, total_hrs
        atk = max(atk, min(target_atk, xp_to_level(level_to_xp(atk) + EARLY_MELEE_QUEST_ATK_XP)))
        str_lvl = max(str_lvl, min(target_str, xp_to_level(level_to_xp(str_lvl) + EARLY_MELEE_QUEST_STR_XP)))
        total_hrs += EARLY_MELEE_QUEST_HOURS
        phases.append({"action": "quest_rocket_early", "hours": EARLY_MELEE_QUEST_HOURS})

    def do_mm1_grail() -> None:
        nonlocal atk, str_lvl, def_lvl, pray, mm1_done, total_hrs
        mm1_done = True
        atk = max(atk, min(target_atk, xp_to_level(level_to_xp(atk) + MM1_GRAIL_ATK_XP)))
        str_lvl = max(str_lvl, min(target_str, xp_to_level(level_to_xp(str_lvl) + MM1_GRAIL_STR_XP)))
        def_lvl = max(def_lvl, min(target_def, xp_to_level(level_to_xp(def_lvl) + MM1_GRAIL_DEF_XP)))
        pray = max(pray, xp_to_level(level_to_xp(pray) + MM1_GRAIL_PRAY_XP))
        total_hrs += MM1_GRAIL_QUEST_HOURS
        phases.append({"action": "quest_rocket_mm1_grail", "hours": MM1_GRAIL_QUEST_HOURS})

    if policy_id == "naive_str_first":
        # Pure Str 99 -> Atk 99 -> Def 99 -> Pray 70 (no interleaving, no early quest/Piety)
        train_skill("strength", target_str)
        train_skill("attack", target_atk)
        train_skill("defence", target_def)
        train_prayer(target_pray)
    elif policy_id == "naive_atk_first":
        # Pure Atk 99 -> Str 99 -> Def 99 -> Pray 70
        train_skill("attack", target_atk)
        train_skill("strength", target_str)
        train_skill("defence", target_def)
        train_prayer(target_pray)
    elif policy_id == "balanced_10":
        # Classic +10 alternating: Atk/Str/Def in lockstep 10, 20, 30... + Pray 43 at 50 + Pray 70 at 70
        for milestone in (10, 20, 30, 40, 50, 60, 70, 80, 90, 99):
            if milestone == 50 and target_pray >= 43:
                train_prayer(min(43, target_pray))
            if milestone == 60 and pray >= 43 and not mm1_done:
                do_mm1_grail()
            train_skill("attack", min(target_atk, milestone))
            train_skill("strength", min(target_str, milestone))
            train_skill("defence", min(target_def, milestone))
            if milestone == 70 and target_pray >= 70:
                train_prayer(target_pray)
    elif policy_id == "heuristic_dscim_str99":
        # Common veteran heuristic: Early quests -> Pray 43 -> Atk 60 + MM1 -> Str 99 -> Atk 99 -> Def 99 -> Pray 70
        do_early_quests()
        train_prayer(min(43, target_pray))
        train_skill("attack", min(target_atk, 60))
        do_mm1_grail()
        train_skill("strength", target_str)
        train_skill("attack", target_atk)
        train_skill("defence", target_def)
        train_prayer(target_pray)
    else:
        raise ValueError(f"Unknown policy_id: {policy_id}")

    return {
        "policy_id": policy_id,
        "total_hours": round(total_hrs, 2),
        "phases": phases,
    }


# =============================================================================
# Attack-vs-Strength Breakpoint & Marginal DPS Analysis
# =============================================================================


def compute_attack_vs_strength_breakpoints() -> List[Dict[str, Any]]:
    """Compute exact Attack weapon unlock jumps vs Strength +5 level DPS gains."""
    checkpoints = [
        (1, 20, 1, 1, False, "Mithril Scimitar (Atk 20)"),
        (20, 30, 30, 1, False, "Adamant Scimitar (Atk 30)"),
        (30, 40, 30, 40, False, "Rune Scimitar (Atk 40)"),
        (40, 50, 45, 40, False, "Granite Hammer (Atk 50)"),
        (50, 60, 55, 60, True, "Dragon Scimitar + MM1 / Obsidian Set (Atk 60)"),
        (60, 65, 65, 60, True, "Dragon Defender (Atk+Str >= 130 @ 65/65)"),
        (65, 70, 70, 70, True, "Abyssal Whip / Bludgeon + Piety (Atk 70)"),
        (70, 75, 80, 70, True, "Osmumten's Fang (Atk 75, High-Def Slayer/Vyres)"),
        (75, 80, 85, 80, True, "Ghrazi Rapier (Atk 80, 4-tick BiS 1H + Faceguard/Ferocious)"),
        (80, 99, 99, 80, True, "Post-Rapier Attack (Atk 80->99, accuracy only)"),
    ]
    rows: List[Dict[str, Any]] = []
    for a_from, a_to, s_ref, d_ref, mm1, label in checkpoints:
        pray = 70 if d_ref >= 70 else (43 if a_to >= 60 else 1)
        # Low-def (NMZ/Crabs)
        tid_low = "nmz_rumble" if pray >= 43 and a_from >= 50 else "sand_ammonite_crabs"
        r_a0, _, l_a0, d_a0 = select_best_melee_training(a_from, s_ref, d_ref, pray, mm1, "strength", tid_low)
        r_a1, _, l_a1, d_a1 = select_best_melee_training(a_to, s_ref, d_ref, pray, mm1, "strength", tid_low)
        atk_gain_pct_low = ((r_a1 - r_a0) / max(1.0, r_a0)) * 100.0

        # Comparable Strength step (+min(10, a_to-a_from))
        s_to = min(99, s_ref + min(10, max(5, a_to - a_from)))
        r_s1, _, _, d_s1 = select_best_melee_training(a_from, s_to, d_ref, pray, mm1, "strength", tid_low)
        str_gain_pct_low = ((r_s1 - r_a0) / max(1.0, r_a0)) * 100.0

        # High-def (Slayer / Vyres)
        r_hi0, _, _, _ = select_best_melee_training(a_from, s_ref, d_ref, max(43, pray), mm1, "attack", "slayer_vyres")
        r_hi1, _, l_hi1, _ = select_best_melee_training(a_to, s_ref, d_ref, max(43, pray), mm1, "attack", "slayer_vyres")
        atk_gain_pct_high = ((r_hi1 - r_hi0) / max(1.0, r_hi0)) * 100.0

        xp_cost_atk = level_to_xp(a_to) - level_to_xp(a_from)
        recommendation = (
            "PUSH_ATTACK_TO_UNLOCK"
            if (atk_gain_pct_low >= str_gain_pct_low * 0.85 and a_to <= 80)
            else ("HIGH_DEF_ONLY_FANG" if a_to == 75 else "PUSH_STRENGTH_FIRST")
        )
        rows.append(
            {
                "breakpoint": label,
                "atk_from": a_from,
                "atk_to": a_to,
                "ref_str": s_ref,
                "xp_cost_atk": xp_cost_atk,
                "low_def_weapon_after": f"{l_a1.weapon_name} + {l_a1.offhand_name}",
                "low_def_atk_dps_gain_pct": round(atk_gain_pct_low, 1),
                "low_def_str_dps_gain_pct": round(str_gain_pct_low, 1),
                "high_def_atk_dps_gain_pct": round(atk_gain_pct_high, 1),
                "high_def_weapon_after": f"{l_hi1.weapon_name} + {l_hi1.offhand_name}",
                "max_hit_before": d_a0["max_hit"],
                "max_hit_after": d_a1["max_hit"],
                "hit_chance_low_def_after": d_a1["hit_chance"],
                "recommendation": recommendation,
            }
        )
    return rows


# =============================================================================
# Target B: Full 6-Skill Combat Suite (Quest Cape ~75s & Max Combat All 99s)
# =============================================================================


def _integrate_ranged(
    start_rng: int,
    target_rng: int,
    pray: int,
    def_lvl: int,
    defensive_chinning_from: Optional[int] = None,
) -> Tuple[float, int, List[Dict[str, Any]]]:
    """Integrate Ranged training hours and passive Defence XP from Longrange Chinning."""
    if start_rng >= target_rng:
        return 0.0, 0, []
    hrs = 0.0
    def_xp = 0.0
    segments: List[Dict[str, Any]] = []
    cur = start_rng
    while cur < target_rng:
        nxt = min(target_rng, cur + 5)
        use_def = defensive_chinning_from is not None and cur >= defensive_chinning_from and pray >= 43
        xp_need = level_to_xp(nxt) - level_to_xp(cur)
        r1, d1, m1, _ = compute_ranged_xp_per_hr(cur, pray, def_lvl, use_def)
        rm, dm, mm, _ = compute_ranged_xp_per_hr((cur + nxt) // 2, pray, def_lvl, use_def)
        r2, d2, _, _ = compute_ranged_xp_per_hr(nxt, pray, def_lvl, use_def)
        avg_r = max(1000.0, (r1 + 4.0 * rm + r2) / 6.0)
        avg_d = (d1 + 4.0 * dm + d2) / 6.0
        dt = xp_need / avg_r
        hrs += dt
        def_xp += avg_d * dt
        if segments and segments[-1]["method"] == mm:
            segments[-1]["to_level"] = nxt
            segments[-1]["hours"] = round(segments[-1]["hours"] + dt, 2)
        else:
            segments.append(
                {
                    "from_level": cur,
                    "to_level": nxt,
                    "method": mm,
                    "hours": round(dt, 2),
                    "rng_xp_per_hr": round(avg_r, 1),
                    "def_xp_per_hr": round(avg_d, 1),
                }
            )
        cur = nxt
    return hrs, int(round(def_xp)), segments


def _integrate_magic(
    start_mag: int,
    target_mag: int,
    pray: int,
    defensive_from: Optional[int] = None,
    zero_time_alch_cap: int = 0,
    use_early_quests: bool = True,
) -> Tuple[float, int, List[Dict[str, Any]]]:
    """Integrate Magic training hours and passive Defence XP from Defensive Burst/Barrage."""
    if start_mag >= target_mag:
        return 0.0, 0, []
    hrs = 0.0
    def_xp = 0.0
    segments: List[Dict[str, Any]] = []
    cur = start_mag

    if use_early_quests and cur < 15:
        q_xp = level_to_xp(cur) + 1_200
        q_lv = min(target_mag, xp_to_level(q_xp))
        hrs += 0.20
        segments.append(
            {
                "from_level": cur,
                "to_level": q_lv,
                "method": "Witch's Potion + Imp Catcher (Quest Rocket)",
                "hours": 0.20,
                "mag_xp_per_hr": 6_000.0,
                "def_xp_per_hr": 0.0,
            }
        )
        cur = q_lv

    while cur < target_mag:
        # Respect exact breakpoint transitions at 35, 55, 70, 94, and zero_time_alch_cap
        boundaries = [target_mag, cur + 5]
        for b in (35, 55, 70, 80, 94, zero_time_alch_cap):
            if cur < b < target_mag:
                boundaries.append(b)
        nxt = min(boundaries)
        xp_need = level_to_xp(nxt) - level_to_xp(cur)

        if 55 <= cur < zero_time_alch_cap:
            segments.append(
                {
                    "from_level": cur,
                    "to_level": nxt,
                    "method": "Zero-Time High Alchemy (Passive during Agility/Quests)",
                    "hours": 0.0,
                    "mag_xp_per_hr": 78_000.0,
                    "def_xp_per_hr": 0.0,
                }
            )
            cur = nxt
            continue

        use_def = defensive_from is not None and cur >= defensive_from and pray >= 43 and cur >= 70
        r1, d1, m1, _ = compute_magic_xp_per_hr(cur, pray, use_def, 0)
        rm, dm, mm, _ = compute_magic_xp_per_hr((cur + nxt) // 2, pray, use_def, 0)
        r2, d2, _, _ = compute_magic_xp_per_hr(nxt, pray, use_def, 0)
        avg_r = max(1000.0, (r1 + 4.0 * rm + r2) / 6.0)
        avg_d = (d1 + 4.0 * dm + d2) / 6.0
        dt = xp_need / avg_r
        hrs += dt
        def_xp += avg_d * dt
        if segments and segments[-1]["method"] == mm:
            segments[-1]["to_level"] = nxt
            segments[-1]["hours"] = round(segments[-1]["hours"] + dt, 2)
        else:
            segments.append(
                {
                    "from_level": cur,
                    "to_level": nxt,
                    "method": mm,
                    "hours": round(dt, 2),
                    "mag_xp_per_hr": round(avg_r, 1),
                    "def_xp_per_hr": round(avg_d, 1),
                }
            )
        cur = nxt

    return hrs, int(round(def_xp)), segments


def evaluate_full_combat_suite(
    start_atk: int,
    start_str: int,
    start_def: int,
    start_pray: int,
    start_rng: int,
    start_mag: int,
    suite_target: str,
) -> Dict[str, Any]:
    """Evaluate full 6-skill combat progression (Quest Cape ~75s OR Max Combat 99s).

    Explicitly quantifies:
    - Zero-time High Alchemy (Magic 55->70 / 55->80)
    - Defensive Ice Burst/Barrage (Magic 70->99 -> passive Defence XP)
    - Defensive Chinning (Longrange MM2 Chins -> finishes Def 99 with 0 pure melee Def hours)
    """
    if suite_target == "quest_cape":
        t_atk, t_str, t_def, t_pray, t_rng, t_mag = 75, 75, 70, 70, 75, 75
    elif suite_target == "max_combat":
        t_atk, t_str, t_def, t_pray, t_rng, t_mag = 99, 99, 99, 74, 99, 99
    else:
        raise ValueError(f"Unsupported suite_target: {suite_target}")

    # 1. Optimal Melee up to Def=70 (Piety floor), Atk=t_atk, Str=t_str, Pray=max(70, t_pray)
    # Note: Rigour (74 Pray) adds only ~0.73h over Piety (70 Pray) on Gilded Altar!
    rigour_extra_hrs = 0.0
    if t_pray > 70 and start_pray < t_pray:
        rigour_extra_hrs = (level_to_xp(t_pray) - level_to_xp(max(70, start_pray))) / GILDED_ALTAR_XP_PER_HR

    # A) Naive Full Suite: melee Def all the way to t_def, active Alch, standard Magic, no Defensive Chinning
    melee_full_dp = solve_melee_dp(
        start_atk, start_str, start_def, start_pray, t_atk, t_str, t_def, min(70, t_pray)
    )
    naive_melee = simulate_fixed_melee_policy(
        "naive_str_first", start_atk, start_str, start_def, start_pray, t_atk, t_str, t_def, min(70, t_pray)
    )
    rng_std_hrs, _, rng_std_segs = _integrate_ranged(start_rng, t_rng, max(43, t_pray), t_def, None)
    mag_std_hrs, _, mag_std_segs = _integrate_magic(start_mag, t_mag, max(45, t_pray), None, 0, True)

    # Naive sequential (no DP melee, active alch, melee Def, standard Magic/Ranged)
    naive_total_hrs = naive_melee["total_hours"] + rigour_extra_hrs + rng_std_hrs + mag_std_hrs

    # DP Melee + Standard Magic/Ranged (still trains Def 70->99 via melee)
    dp_melee_no_synergy_hrs = melee_full_dp["total_hours"] + rigour_extra_hrs + rng_std_hrs + mag_std_hrs

    if suite_target == "quest_cape":
        # Quest Cape Synergy: 0-time High Alch (55->75) + DP Melee (75/75/70) + Chinning (45->75)
        mag_alch_hrs, _, mag_alch_segs = _integrate_magic(
            start_mag, t_mag, max(45, t_pray), None, zero_time_alch_cap=75, use_early_quests=True
        )
        # Compare standard Ranged (Crabs/Blowpipe, no chins) vs MM1/MM2 Chinning
        synergy_total_hrs = melee_full_dp["total_hours"] + rigour_extra_hrs + rng_std_hrs + mag_alch_hrs
        alch_saved = mag_std_hrs - mag_alch_hrs
        return {
            "suite_target": suite_target,
            "target_levels": {
                "atk": t_atk,
                "str": t_str,
                "def": t_def,
                "pray": t_pray,
                "rng": t_rng,
                "mag": t_mag,
            },
            "strategies": {
                "naive_sequential_hours": round(naive_total_hrs, 2),
                "dp_melee_standard_rng_mag_hours": round(dp_melee_no_synergy_hrs, 2),
                "dp_plus_synergy_hours": round(synergy_total_hrs, 2),
            },
            "hours_saved_vs_naive": round(naive_total_hrs - synergy_total_hrs, 2),
            "hours_saved_from_zero_time_alch": round(alch_saved, 2),
            "breakdown": {
                "melee_dp_hours": melee_full_dp["total_hours"],
                "ranged_chinning_hours": round(rng_std_hrs, 2),
                "magic_with_zero_time_alch_hours": round(mag_alch_hrs, 2),
                "magic_without_zero_time_alch_hours": round(mag_std_hrs, 2),
            },
            "melee_staircase": melee_full_dp["staircase"],
            "ranged_segments": rng_std_segs,
            "magic_segments": mag_alch_segs,
        }

    # Max Combat (all 99s): Evaluate Defensive Burst/Barrage + Zero-Time High Alch + Defensive Chinning!
    melee_to_def70 = solve_melee_dp(
        start_atk, start_str, start_def, start_pray, 99, 99, max(start_def, 70), 70
    )
    ctx_def = MeleeDPContext()

    def _melee_def_hours_from_xp(start_def_xp: int) -> float:
        """Hours to finish remaining Defence XP to 99 with 99/99/Piety/Rapier."""
        target_xp = level_to_xp(99)
        if start_def_xp >= target_xp:
            return 0.0
        lv = xp_to_level(start_def_xp)
        rate, _, _, _ = ctx_def.rate(99, 99, max(70, lv), 70, True, "defence")
        return (target_xp - start_def_xp) / max(1000.0, rate)

    # Strategy 1: Defensive Burst/Barrage (70->99) + 0-time Alch (55->70) + Rapid Chinning + Melee remaining Def
    mag_def70_hrs, def_xp_from_mag70, mag_def70_segs = _integrate_magic(
        start_mag, 99, 74, defensive_from=70, zero_time_alch_cap=70, use_early_quests=True
    )
    def_xp_after_mag70 = level_to_xp(max(start_def, 70)) + def_xp_from_mag70
    rem_melee_def_after_mag70 = _melee_def_hours_from_xp(def_xp_after_mag70)
    strat_def_magic_70_hrs = (
        melee_to_def70["total_hours"]
        + rigour_extra_hrs
        + rng_std_hrs
        + mag_def70_hrs
        + rem_melee_def_after_mag70
    )

    # Strategy 2: 0-time Alch (55->80) + Defensive Burst/Barrage (80->99) + Rapid Chinning + Melee remaining Def
    mag_def80_hrs, def_xp_from_mag80, mag_def80_segs = _integrate_magic(
        start_mag, 99, 74, defensive_from=80, zero_time_alch_cap=80, use_early_quests=True
    )
    def_xp_after_mag80 = level_to_xp(max(start_def, 70)) + def_xp_from_mag80
    rem_melee_def_after_mag80 = _melee_def_hours_from_xp(def_xp_after_mag80)
    strat_def_magic_80_hrs = (
        melee_to_def70["total_hours"]
        + rigour_extra_hrs
        + rng_std_hrs
        + mag_def80_hrs
        + rem_melee_def_after_mag80
    )

    # Strategy 3: Full Synergy — 0-time Alch (55->70) + Defensive Burst/Barrage (70->99)
    #             + Longrange Defensive Chinning for exact remaining Defence XP (0 pure melee Def hours after 70!)
    # Calculate exact fraction of Ranged 65->99 needed on Longrange to cap Def 99
    def_xp_needed_after_mag70 = max(0, level_to_xp(99) - def_xp_after_mag70)
    # Try starting Longrange Defensive Chinning at optimal level threshold so passive Def XP hits 99
    best_full_synergy_hrs = float("inf")
    best_chin_switch_lv = 99
    best_rng_syn_hrs = rng_std_hrs
    best_rng_syn_segs = rng_std_segs
    best_def_xp_chins = 0
    best_rem_melee_def = rem_melee_def_after_mag70

    for switch_lv in (65, 70, 75, 80, 85, 90, 95, 99):
        r_hrs, d_xp_c, r_segs = _integrate_ranged(
            start_rng, 99, 74, 90, defensive_chinning_from=(None if switch_lv == 99 else switch_lv)
        )
        rem_def_hrs = _melee_def_hours_from_xp(def_xp_after_mag70 + d_xp_c)
        tot = melee_to_def70["total_hours"] + rigour_extra_hrs + mag_def70_hrs + r_hrs + rem_def_hrs
        if tot < best_full_synergy_hrs:
            best_full_synergy_hrs = tot
            best_chin_switch_lv = switch_lv
            best_rng_syn_hrs = r_hrs
            best_rng_syn_segs = r_segs
            best_def_xp_chins = d_xp_c
            best_rem_melee_def = rem_def_hrs

    # Also test combining 0-time Alch (55->80) + Defensive Burst/Barrage (80->99) + Defensive Chinning!
    best_alch80_full_hrs = float("inf")
    best_alch80_chin_lv = 99
    best_alch80_rng_hrs = rng_std_hrs
    best_alch80_def_chins = 0
    best_alch80_rem_def = rem_melee_def_after_mag80
    for switch_lv in (65, 70, 75, 80, 85, 90, 95, 99):
        r_hrs, d_xp_c, _ = _integrate_ranged(
            start_rng, 99, 74, 90, defensive_chinning_from=(None if switch_lv == 99 else switch_lv)
        )
        rem_def_hrs = _melee_def_hours_from_xp(def_xp_after_mag80 + d_xp_c)
        tot = melee_to_def70["total_hours"] + rigour_extra_hrs + mag_def80_hrs + r_hrs + rem_def_hrs
        if tot < best_alch80_full_hrs:
            best_alch80_full_hrs = tot
            best_alch80_chin_lv = switch_lv
            best_alch80_rng_hrs = r_hrs
            best_alch80_def_chins = d_xp_c
            best_alch80_rem_def = rem_def_hrs

    best_synergy_name = (
        "alch_80_plus_def_barrage_plus_def_chins"
        if best_alch80_full_hrs < best_full_synergy_hrs
        else "alch_70_plus_def_barrage_plus_def_chins"
    )
    best_synergy_hrs = min(best_alch80_full_hrs, best_full_synergy_hrs)

    # Pure melee Def 70->99 hours for comparison
    pure_melee_def_70_99_hrs = _melee_def_hours_from_xp(level_to_xp(max(start_def, 70)))

    return {
        "suite_target": suite_target,
        "target_levels": {
            "atk": 99,
            "str": 99,
            "def": 99,
            "pray": 74,
            "rng": 99,
            "mag": 99,
        },
        "strategies": {
            "naive_sequential_all_99_hours": round(naive_total_hrs, 2),
            "dp_melee_standard_magic_ranged_hours": round(dp_melee_no_synergy_hrs, 2),
            "def_burst_barrage_70_99_plus_alch70_hours": round(strat_def_magic_70_hrs, 2),
            "def_burst_barrage_80_99_plus_alch80_hours": round(strat_def_magic_80_hrs, 2),
            "full_synergy_alch70_def_magic_def_chins_hours": round(best_full_synergy_hrs, 2),
            "full_synergy_alch80_def_magic_def_chins_hours": round(best_alch80_full_hrs, 2),
            "winner": best_synergy_name,
            "winner_hours": round(best_synergy_hrs, 2),
        },
        "synergy_savings": {
            "total_hours_saved_vs_naive_sequential": round(naive_total_hrs - best_synergy_hrs, 2),
            "synergy_hours_saved_vs_melee_defence": round(dp_melee_no_synergy_hrs - best_synergy_hrs, 2),
            "def_burst_barrage_alone_hours_saved": round(dp_melee_no_synergy_hrs - strat_def_magic_70_hrs, 2),
            "pure_melee_def_70_99_hours": round(pure_melee_def_70_99_hrs, 2),
            "passive_def_xp_from_mag_70_99": def_xp_from_mag70,
            "def_level_reached_from_mag_70_99_alone": xp_to_level(def_xp_after_mag70),
            "passive_def_xp_from_mag_80_99": def_xp_from_mag80,
            "def_level_reached_from_mag_80_99_alone": xp_to_level(def_xp_after_mag80),
            "optimal_chin_longrange_switch_lv_alch70": best_chin_switch_lv,
            "passive_def_xp_from_chins_alch70": best_def_xp_chins,
            "remaining_melee_def_hours_alch70": round(best_rem_melee_def, 2),
            "optimal_chin_longrange_switch_lv_alch80": best_alch80_chin_lv,
            "passive_def_xp_from_chins_alch80": best_alch80_def_chins,
            "remaining_melee_def_hours_alch80": round(best_alch80_rem_def, 2),
        },
        "breakdown_winner": {
            "melee_99_99_def70_piety_hours": melee_to_def70["total_hours"],
            "rigour_70_74_hours": round(rigour_extra_hrs, 2),
            "magic_hours": round(
                mag_def80_hrs if best_synergy_name.startswith("alch_80") else mag_def70_hrs, 2
            ),
            "ranged_hours": round(
                best_alch80_rng_hrs if best_synergy_name.startswith("alch_80") else best_rng_syn_hrs, 2
            ),
            "remaining_melee_def_hours": round(
                best_alch80_rem_def if best_synergy_name.startswith("alch_80") else best_rem_melee_def, 2
            ),
        },
        "melee_to_def70_staircase": melee_to_def70["staircase"],
        "ranged_segments": best_rng_syn_segs,
        "magic_segments": mag_def80_segs if best_synergy_name.startswith("alch_80") else mag_def70_segs,
    }


# =============================================================================
# Top-Level Entrypoint & Verdict Wrapper
# =============================================================================


def run_combat_order_sim(
    *,
    atk: int = 1,
    str_lvl: int = 1,
    def_lvl: int = 1,
    pray: int = 1,
    rng: int = 1,
    mag: int = 1,
    target: str = "both",
    mock: bool = True,
) -> Dict[str, Any]:
    """Run complete DP melee skill-order solver + full combat suite synergy analysis."""
    t0 = time.perf_counter()
    if target not in ("quest_cape", "max_combat", "both"):
        raise ValueError(f"target must be quest_cape, max_combat, or both (got {target!r})")

    s_atk = max(1, min(99, int(atk)))
    s_str = max(1, min(99, int(str_lvl)))
    s_def = max(1, min(99, int(def_lvl)))
    s_pray = max(1, min(99, int(pray)))
    s_rng = max(1, min(99, int(rng)))
    s_mag = max(1, min(99, int(mag)))

    # Target A: Melee 1->99/99/99 (+ Prayer 70 Piety) DP vs Naive Baselines
    melee_dp = solve_melee_dp(s_atk, s_str, s_def, s_pray, 99, 99, 99, max(70, s_pray))
    baseline_str_first = simulate_fixed_melee_policy(
        "naive_str_first", s_atk, s_str, s_def, s_pray, 99, 99, 99, max(70, s_pray)
    )
    baseline_atk_first = simulate_fixed_melee_policy(
        "naive_atk_first", s_atk, s_str, s_def, s_pray, 99, 99, 99, max(70, s_pray)
    )
    baseline_balanced = simulate_fixed_melee_policy(
        "balanced_10", s_atk, s_str, s_def, s_pray, 99, 99, 99, max(70, s_pray)
    )
    baseline_dscim_str99 = simulate_fixed_melee_policy(
        "heuristic_dscim_str99", s_atk, s_str, s_def, s_pray, 99, 99, 99, max(70, s_pray)
    )

    dp_hrs = melee_dp["total_hours"]
    melee_comparison = {
        "dp_optimal_hours": dp_hrs,
        "naive_str_first_hours": baseline_str_first["total_hours"],
        "naive_atk_first_hours": baseline_atk_first["total_hours"],
        "balanced_10_hours": baseline_balanced["total_hours"],
        "heuristic_dscim_str99_hours": baseline_dscim_str99["total_hours"],
        "hours_saved_vs_naive_str_first": round(baseline_str_first["total_hours"] - dp_hrs, 2),
        "hours_saved_vs_naive_atk_first": round(baseline_atk_first["total_hours"] - dp_hrs, 2),
        "hours_saved_vs_balanced_10": round(baseline_balanced["total_hours"] - dp_hrs, 2),
        "hours_saved_vs_heuristic_dscim_str99": round(baseline_dscim_str99["total_hours"] - dp_hrs, 2),
        "pct_faster_vs_naive_str_first": round(
            ((baseline_str_first["total_hours"] - dp_hrs) / max(0.01, baseline_str_first["total_hours"])) * 100.0, 1
        ),
        "pct_faster_vs_naive_atk_first": round(
            ((baseline_atk_first["total_hours"] - dp_hrs) / max(0.01, baseline_atk_first["total_hours"])) * 100.0, 1
        ),
        "pct_faster_vs_balanced_10": round(
            ((baseline_balanced["total_hours"] - dp_hrs) / max(0.01, baseline_balanced["total_hours"])) * 100.0, 1
        ),
    }

    breakpoints = compute_attack_vs_strength_breakpoints()

    suites: Dict[str, Any] = {}
    if target in ("quest_cape", "both"):
        suites["quest_cape"] = evaluate_full_combat_suite(
            s_atk, s_str, s_def, s_pray, s_rng, s_mag, "quest_cape"
        )
    if target in ("max_combat", "both"):
        suites["max_combat"] = evaluate_full_combat_suite(
            s_atk, s_str, s_def, s_pray, s_rng, s_mag, "max_combat"
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "schema": COMBAT_ORDER_SIM_SCHEMA,
        "mock_mode": bool(mock),
        "xp_99_exact": level_to_xp(99),
        "start_stats": {
            "atk": s_atk,
            "str": s_str,
            "def": s_def,
            "pray": s_pray,
            "rng": s_rng,
            "mag": s_mag,
        },
        "target_mode": target,
        "eval_ms": elapsed_ms,
        "target_a_melee_dp": {
            "comparison": melee_comparison,
            "states_expanded": melee_dp["states_expanded"],
            "solve_ms": melee_dp["solve_ms"],
            "staircase": melee_dp["staircase"],
        },
        "attack_vs_strength_breakpoints": breakpoints,
        "target_b_full_suite": suites,
    }


def run_combat_order_sim_verdict(
    *,
    atk: int = 1,
    str_lvl: int = 1,
    def_lvl: int = 1,
    pray: int = 1,
    rng: int = 1,
    mag: int = 1,
    target: str = "both",
    mock: bool = True,
) -> Dict[str, Any]:
    """Wrap ``run_combat_order_sim`` in a ``freerunescape.twin.v1`` schema verdict."""
    result = run_combat_order_sim(
        atk=atk,
        str_lvl=str_lvl,
        def_lvl=def_lvl,
        pray=pray,
        rng=rng,
        mag=mag,
        target=target,
        mock=mock,
    )
    cmp_a = result["target_a_melee_dp"]["comparison"]
    dp_beats_str = cmp_a["dp_optimal_hours"] <= cmp_a["naive_str_first_hours"]
    dp_beats_atk = cmp_a["dp_optimal_hours"] <= cmp_a["naive_atk_first_hours"]
    dp_beats_bal = cmp_a["dp_optimal_hours"] <= cmp_a["balanced_10_hours"]
    xp_exact_ok = result["xp_99_exact"] == 13_034_431

    synergy_ok = True
    if "max_combat" in result["target_b_full_suite"]:
        syn = result["target_b_full_suite"]["max_combat"]["synergy_savings"]
        synergy_ok = syn["synergy_hours_saved_vs_melee_defence"] >= 0.0

    all_pass = bool(dp_beats_str and dp_beats_atk and dp_beats_bal and xp_exact_ok and synergy_ok)
    checks = {
        "xp_99_exact_13034431": {"pass": xp_exact_ok, "xp_99": result["xp_99_exact"]},
        "dp_beats_naive_str_first": {
            "pass": dp_beats_str,
            "dp_hours": cmp_a["dp_optimal_hours"],
            "naive_str_first_hours": cmp_a["naive_str_first_hours"],
            "hours_saved": cmp_a["hours_saved_vs_naive_str_first"],
        },
        "dp_beats_naive_atk_first": {
            "pass": dp_beats_atk,
            "dp_hours": cmp_a["dp_optimal_hours"],
            "naive_atk_first_hours": cmp_a["naive_atk_first_hours"],
            "hours_saved": cmp_a["hours_saved_vs_naive_atk_first"],
        },
        "dp_beats_balanced_10": {
            "pass": dp_beats_bal,
            "dp_hours": cmp_a["dp_optimal_hours"],
            "balanced_10_hours": cmp_a["balanced_10_hours"],
            "hours_saved": cmp_a["hours_saved_vs_balanced_10"],
        },
        "defensive_magic_chin_synergy_positive": {"pass": synergy_ok},
    }

    return {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "domain": "combat-order-sim",
        "target": "host-mock",
        "workload": f"combat-order-sim:{target}:{atk}-{str_lvl}-{def_lvl}-{pray}-{rng}-{mag}",
        "mock_mode": bool(mock),
        "pass": all_pass,
        "reward": 1.0 if all_pass else -0.5,
        "fault_reason": None if all_pass else "COMBAT_ORDER_DP_INVARIANT_FAILED",
        "eval_ms": result["eval_ms"],
        "checks": checks,
        "metrics": result,
    }
