"""Clean-room OSRS melee combat formulas, XP drops, weighted drop tables, and GE tax."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import random
from typing import Dict, List, Tuple

GE_TAX_EXEMPT_THRESHOLD = 50
GE_TAX_CAP_GP = 5_000_000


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
