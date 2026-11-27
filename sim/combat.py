"""Clean-room OSRS combat triangle formulas, prayers, food, XP drops, drop tables, and GE tax."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum, IntFlag
import math
import random
from typing import Dict, List, Tuple

GE_TAX_EXEMPT_THRESHOLD = 50
GE_TAX_CAP_GP = 5_000_000


class AttackType(IntEnum):
    """Canonical PvM combat triangle attack types matching ``frs_attack_type_t``."""

    MELEE = 0
    RANGED = 1
    MAGIC = 2


class PrayerFlag(IntFlag):
    """Canonical active prayer bitflags matching ``frs_prayer_flags_t``."""

    NONE = 0x00000000
    PROTECT_MELEE = 1 << 0     # drain 12
    PROTECT_MISSILES = 1 << 1  # drain 12
    PROTECT_MAGIC = 1 << 2     # drain 12
    PIETY = 1 << 3             # drain 24
    RIGOUR = 1 << 4            # drain 24
    AUGURY = 1 << 5            # drain 24
    EAGLE_EYE = 1 << 6         # drain 12
    MYSTIC_MIGHT = 1 << 7      # drain 12


@dataclass(frozen=True)
class FoodSpec:
    """Consumable healing item matching ``frs_food_spec_t``."""

    name: str
    heal_hp: int
    eat_delay_ticks: int = 3
    is_karambwan: bool = False
    allow_overheal: bool = False


@dataclass(frozen=True)
class SpellSpec:
    """Combat spell or powered-staff cast matching ``frs_spell_spec_t``."""

    name: str
    base_max_hit: int
    attack_speed_ticks: int = 5
    range_tiles: int = 10
    magic_dmg_mult: float = 1.0


SHARK_FOOD = FoodSpec(
    name="Shark",
    heal_hp=20,
    eat_delay_ticks=3,
    is_karambwan=False,
    allow_overheal=False,
)

KARAMBWAN_FOOD = FoodSpec(
    name="Cooked karambwan",
    heal_hp=18,
    eat_delay_ticks=2,
    is_karambwan=True,
    allow_overheal=False,
)

ANGLERFISH_FOOD = FoodSpec(
    name="Anglerfish",
    heal_hp=22,
    eat_delay_ticks=3,
    is_karambwan=False,
    allow_overheal=True,
)

FIRE_STRIKE_SPELL = SpellSpec(
    name="Fire Strike",
    base_max_hit=8,
    attack_speed_ticks=5,
    range_tiles=10,
    magic_dmg_mult=1.0,
)

TRIDENT_SPELL = SpellSpec(
    name="Trident of the seas",
    base_max_hit=28,
    attack_speed_ticks=4,
    range_tiles=7,
    magic_dmg_mult=1.0,
)


class CombatStyle(str, Enum):
    ACCURATE = "ACCURATE"
    AGGRESSIVE = "AGGRESSIVE"
    DEFENSIVE = "DEFENSIVE"
    CONTROLLED = "CONTROLLED"

    def bonuses(self) -> Tuple[int, int, int]:
        """Return (attack_bonus, strength_bonus, defence_bonus)."""
        if self is CombatStyle.ACCURATE:
            return (3, 0, 0)
        if self is CombatStyle.AGGRESSIVE:
            return (0, 3, 0)
        if self is CombatStyle.DEFENSIVE:
            return (0, 0, 3)
        return (1, 1, 1)


@dataclass(frozen=True)
class WeaponSpec:
    name: str
    attack_bonus: int
    strength_bonus: int
    attack_speed_ticks: int = 4
    hitsplat_delay_ticks: int = 1


@dataclass(frozen=True)
class DropEntry:
    item: str
    weight: float
    min_qty: int = 1
    max_qty: int = 1
    always: bool = False
    qty_choices: Tuple[int, ...] = ()


@dataclass(frozen=True)
class NpcSpec:
    name: str
    combat_level: int
    max_hp: int
    def_level: int
    def_bonus: int
    respawn_ticks: int = 25
    death_ticks: int = 3
    drops: Tuple[DropEntry, ...] = ()


# Lumbridge Chicken (canonical stats: Combat 1, HP 3, Def lvl 1, Def bonus -42)
CHICKEN_SPEC = NpcSpec(
    name="Chicken",
    combat_level=1,
    max_hp=3,
    def_level=1,
    def_bonus=-42,
    respawn_ticks=25,
    death_ticks=3,
    drops=(
        DropEntry(item="bones", weight=1.0, min_qty=1, max_qty=1, always=True),
        DropEntry(item="raw_chicken", weight=1.0, min_qty=1, max_qty=1, always=True),
        # Feathers drop in stacks of 5 (50%) or 15 (50%) on Lumbridge chickens.
        DropEntry(item="feathers", weight=1.0, qty_choices=(5, 15), always=False),
    ),
)


def compute_ge_tax_gp(unit_price_gp: int) -> int:
    """OSRS Grand Exchange 2% tax: floor(price * 0.02), exempt < 50 gp, cap 5,000,000 gp."""
    if unit_price_gp < GE_TAX_EXEMPT_THRESHOLD:
        return 0
    return min(unit_price_gp // 50, GE_TAX_CAP_GP)


def compute_effective_level(
    base_level: int,
    style_bonus: int,
    prayer_mult: float = 1.0,
) -> int:
    """OSRS effective melee level: floor(base * prayer_mult) + style_bonus + 8."""
    return math.floor(base_level * prayer_mult) + style_bonus + 8


def compute_max_hit(
    effective_strength: int,
    equip_strength_bonus: int,
    gear_mult: float = 1.0,
) -> int:
    """OSRS melee max hit: floor((effective_str * (bonus + 64) + 320) / 640)."""
    base = (effective_strength * (equip_strength_bonus + 64) + 320) // 640
    return math.floor(base * gear_mult)


def compute_attack_roll(
    effective_attack: int,
    equip_attack_bonus: int,
    gear_mult: float = 1.0,
) -> int:
    """OSRS melee max attack roll: floor(effective_atk * (bonus + 64) * gear_mult)."""
    return math.floor(effective_attack * (equip_attack_bonus + 64) * gear_mult)


def compute_npc_defence_roll(npc_def_level: int, npc_def_bonus: int) -> int:
    """OSRS monster max defence roll: (def_level + 9) * (def_bonus + 64)."""
    return (npc_def_level + 9) * (npc_def_bonus + 64)


def compute_hit_chance(attack_roll: int, defence_roll: int) -> float:
    """Exact closed-form OSRS hit probability for uniform integer rolls [0..A] vs [0..D]."""
    atk = max(0, attack_roll)
    dfn = max(0, defence_roll)
    if atk > dfn:
        return 1.0 - (dfn + 2) / (2.0 * (atk + 1))
    return atk / (2.0 * (dfn + 1))


def roll_melee_hit(
    rng: random.Random,
    attack_roll: int,
    defence_roll: int,
    max_hit: int,
) -> Tuple[bool, int]:
    """Perform one deterministic OSRS melee swing roll returning (landed, damage)."""
    atk_val = rng.randint(0, max(0, attack_roll))
    def_val = rng.randint(0, max(0, defence_roll))
    if atk_val > def_val:
        dmg = rng.randint(0, max(0, max_hit))
        return True, dmg
    return False, 0


def compute_combat_xp(style: CombatStyle, damage: int) -> Dict[str, float]:
    """Compute OSRS combat + hitpoints XP awarded immediately on the hit-roll tick.

    - Standard styles: 4.0 * damage to Attack/Strength/Defence + 1.33 * damage Hitpoints.
    - Controlled: 1.33 * damage to each of Attack, Strength, Defence + Hitpoints.
    """
    if damage <= 0:
        return {}
    hp_xp = round(damage * 1.33, 2)
    if style is CombatStyle.ACCURATE:
        return {"attack": float(4 * damage), "hitpoints": hp_xp}
    if style is CombatStyle.AGGRESSIVE:
        return {"strength": float(4 * damage), "hitpoints": hp_xp}
    if style is CombatStyle.DEFENSIVE:
        return {"defence": float(4 * damage), "hitpoints": hp_xp}
    split = round(damage * 1.33, 2)
    return {
        "attack": split,
        "strength": split,
        "defence": split,
        "hitpoints": hp_xp,
    }


def roll_drops(rng: random.Random, drops: Tuple[DropEntry, ...]) -> List[Tuple[str, int]]:
    """Roll guaranteed ('always') drops plus one weighted roll across non-always entries."""
    out: List[Tuple[str, int]] = []
    weighted: List[DropEntry] = []

    for entry in drops:
        if entry.always:
            qty = (
                rng.choice(entry.qty_choices)
                if entry.qty_choices
                else rng.randint(entry.min_qty, entry.max_qty)
            )
            out.append((entry.item, qty))
        else:
            weighted.append(entry)

    if weighted:
        total_w = sum(max(0.0, e.weight) for e in weighted)
        if total_w > 0.0:
            r = rng.random() * total_w
            acc = 0.0
            chosen = weighted[-1]
            for entry in weighted:
                acc += max(0.0, entry.weight)
                if r <= acc:
                    chosen = entry
                    break
            qty = (
                rng.choice(chosen.qty_choices)
                if chosen.qty_choices
                else rng.randint(chosen.min_qty, chosen.max_qty)
            )
            out.append((chosen.item, qty))

    return out


# =========================================================================
# v0.3 PvM Combat Triangle: Ranged, Magic, Protection Prayers & Eating
# =========================================================================


def compute_ranged_max_hit(
    effective_ranged: int,
    ranged_strength_bonus: int,
    gear_mult: float = 1.0,
) -> int:
    """OSRS ranged max hit: floor(floor((eff_ranged * (str_bonus + 64) + 320) / 640) * gear_mult)."""
    if math.isnan(gear_mult):
        return 0
    base = (effective_ranged * (ranged_strength_bonus + 64) + 320) // 640
    val = math.floor(base * gear_mult)
    return max(0, val)


def compute_ranged_attack_roll(
    effective_ranged: int,
    ranged_attack_bonus: int,
    gear_mult: float = 1.0,
) -> int:
    """OSRS ranged max attack roll: floor(eff_ranged * (atk_bonus + 64) * gear_mult)."""
    if math.isnan(gear_mult):
        return 0
    val = math.floor(effective_ranged * (ranged_attack_bonus + 64) * gear_mult)
    return max(0, val)


def compute_magic_max_hit(base_max_hit: int, magic_dmg_mult: float = 1.0) -> int:
    """OSRS magic max hit: floor(base_max_hit * magic_dmg_mult), clamped >= 0."""
    if base_max_hit <= 0 or math.isnan(magic_dmg_mult) or magic_dmg_mult <= 0.0:
        return 0
    return max(0, math.floor(base_max_hit * magic_dmg_mult))


def compute_magic_attack_roll(
    effective_magic: int,
    magic_attack_bonus: int,
    gear_mult: float = 1.0,
) -> int:
    """OSRS magic max attack roll: floor(eff_magic * (atk_bonus + 64) * gear_mult)."""
    if math.isnan(gear_mult):
        return 0
    val = math.floor(effective_magic * (magic_attack_bonus + 64) * gear_mult)
    return max(0, val)


def compute_npc_magic_defence_roll(npc_magic_lvl: int, npc_magic_def_bonus: int) -> int:
    """OSRS NPC magic defence roll: (npc_magic_lvl + 9) * (npc_magic_def_bonus + 64), clamped >= 0."""
    return max(0, (npc_magic_lvl + 9) * (npc_magic_def_bonus + 64))


def compute_projectile_delay_ticks(atk_type: AttackType | int, chebyshev_dist: int) -> int:
    """OSRS hitsplat/projectile travel delay in 600 ms ticks."""
    dist = max(0, int(chebyshev_dist))
    atype = int(atk_type)
    if atype == int(AttackType.RANGED):
        return 1 + (3 + dist) // 6
    if atype == int(AttackType.MAGIC):
        return 1 + (1 + dist) // 3
    return 1


def apply_prayer_damage(
    raw_damage: int,
    incoming_type: AttackType | int,
    active_prayers: PrayerFlag | int,
    is_pvp: bool = False,
) -> int:
    """Apply protection prayer mitigation (100% PvM block, 40% PvP reduction)."""
    if raw_damage <= 0:
        return 0
    flags = int(active_prayers)
    atype = int(incoming_type)
    protected = False
    if atype == int(AttackType.MELEE):
        protected = (flags & int(PrayerFlag.PROTECT_MELEE)) != 0
    elif atype == int(AttackType.RANGED):
        protected = (flags & int(PrayerFlag.PROTECT_MISSILES)) != 0
    elif atype == int(AttackType.MAGIC):
        protected = (flags & int(PrayerFlag.PROTECT_MAGIC)) != 0
    if protected:
        return (raw_damage * 6) // 10 if is_pvp else 0
    return raw_damage


def compute_prayer_drain_per_tick(
    active_prayers: PrayerFlag | int,
    prayer_bonus: int = 0,
) -> float:
    """Exact OSRS prayer points drained per 600 ms tick."""
    flags = int(active_prayers)
    drain_effect = 0
    if flags & int(PrayerFlag.PROTECT_MELEE):
        drain_effect += 12
    if flags & int(PrayerFlag.PROTECT_MISSILES):
        drain_effect += 12
    if flags & int(PrayerFlag.PROTECT_MAGIC):
        drain_effect += 12
    if flags & int(PrayerFlag.EAGLE_EYE):
        drain_effect += 12
    if flags & int(PrayerFlag.MYSTIC_MIGHT):
        drain_effect += 12
    if flags & int(PrayerFlag.PIETY):
        drain_effect += 24
    if flags & int(PrayerFlag.RIGOUR):
        drain_effect += 24
    if flags & int(PrayerFlag.AUGURY):
        drain_effect += 24
    if drain_effect == 0:
        return 0.0
    resistance = 60.0 + 2.0 * float(max(0, int(prayer_bonus)))
    return float(drain_effect) / resistance


def apply_eat_food(
    current_hp: int,
    max_hp: int,
    food: FoodSpec,
) -> Tuple[int, int]:
    """Apply food healing and return ``(new_hp, attack_delay_delta)``."""
    if max_hp <= 0:
        raise ValueError("max_hp must be positive")
    cap = (max_hp + (max_hp // 10) + 3) if food.allow_overheal else max_hp
    heal = max(0, int(food.heal_hp))
    if current_hp > cap:
        new_hp = current_hp
    else:
        new_hp = min(cap, current_hp + heal)
    return new_hp, int(food.eat_delay_ticks)


def roll_combat_hit(
    rng: random.Random,
    attack_roll: int,
    defence_roll: int,
    max_hit: int,
) -> Tuple[bool, int]:
    """Perform one deterministic OSRS combat hit roll returning ``(landed, damage)``."""
    return roll_melee_hit(rng, attack_roll, defence_roll, max_hit)
