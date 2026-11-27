"""Clean-room Dynamic P2P Account MPC Optimizer (Capital, 13-Day Bond Runway & 28-Slot Layouts).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Takes current OSRS account state (skills, cash GP, remaining P2P days, Bond
price, completed quests, goal — either via CLI flags or an ``osrs-term status
--json`` state file) and computes in sub-300ms:
  1. 20M GP Capital Allocator & 13-Day Bond Sustainability Forecast across 3
     strategies (200 seeded Monte Carlo runs with 2% GE tax, flip variance,
     Birdhouse runs, and Herb runs).
  2. Dynamic ROI-ranked P2P unlock table (``hours_saved_per_m_gp``) filtering
     out unlocks already satisfied by current skills/quests.
  3. Dynamic 28-slot inventory layout optimizer (sweeping ``k=0..8`` fixed
     utility slots across 5 gameplay phases) with pinned slot grids (0..27)
     and machine-readable phase-switch triggers.
  4. Top-5 immediate ``next_5_actions`` ordered by ROI.

Strictly offline (``--mock`` default, zero external dependencies, Python 3.12+
stdlib).
"""

from __future__ import annotations

import json
import math
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple, Union

from .max_cape_sim import ALL_24_SKILLS, level_to_xp

VERDICT_SCHEMA_VERSION = "freerunescape.twin.v1"
ACCOUNT_MPC_SCHEMA = "freerunescape.account_mpc.v1"

GE_TAX_RATE = 0.02
GE_TAX_EXEMPT_THRESHOLD = 50
GE_TAX_CAP_GP = 5_000_000

STRATEGIES: Tuple[str, ...] = (
    "funded_ehp_net_positive",
    "bond_sustained_balanced",
    "max_rush_spend",
    "flip_heavy_conservative",
)

PHASES: Tuple[str, ...] = (
    "quest_travel",
    "quest_boss",
    "power_skilling",
    "bankstanding",
    "herb_birdhouse_run",
)


def _normalize_quest_name(name: str) -> str:
    return (
        name.strip()
        .lower()
        .replace("'", "")
        .replace("-", "_")
        .replace(" ", "_")
    )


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


def compute_ge_tax(unit_price: int) -> int:
    """Exact OSRS Grand Exchange 2% tax (exempt < 50 GP, capped at 5M GP)."""
    if unit_price < GE_TAX_EXEMPT_THRESHOLD:
        return 0
    return min(GE_TAX_CAP_GP, (unit_price * 2) // 100)


# =============================================================================
# Account State Model & JSON Hydration (`osrs-term status --json` compatible)
# =============================================================================

@dataclass(frozen=True)
class AccountState:
    cash_gp: int
    p2p_days_left: int
    bond_gp: int
    skills: Dict[str, int]
    quests_done: FrozenSet[str]
    goal: str = "funded_ehp_net_positive"

    def skill(self, name: str) -> int:
        return int(self.skills.get(name, 10 if name == "Hitpoints" else 1))

    def has_quest(self, quest_id: str) -> bool:
        return _normalize_quest_name(quest_id) in self.quests_done


def build_account_state(
    *,
    cash_gp: Optional[int] = None,
    p2p_days_left: Optional[int] = None,
    bond_gp: int = 14_500_000,
    magic: Optional[int] = None,
    prayer: Optional[int] = None,
    attack: Optional[int] = None,
    mining: Optional[int] = None,
    quests_done: Optional[str] = None,
    state_json: Optional[Union[str, Path]] = None,
    goal: str = "funded_ehp_net_positive",
) -> AccountState:
    """Build normalized ``AccountState`` from CLI flags and optional ``osrs-term status --json``."""
    skills: Dict[str, int] = {sk: (10 if sk == "Hitpoints" else 1) for sk in ALL_24_SKILLS}
    q_set: set[str] = set()
    eff_cash = 20_000_000
    eff_days = 13

    if state_json is not None:
        raw = json.loads(Path(state_json).read_text(encoding="utf-8"))
        # Support both flat JSON and nested `osrs-term status --json` / WikiSync structures
        player_obj = raw.get("player", raw) if isinstance(raw, dict) else {}
        if isinstance(raw, dict):
            if "cash_gp" in raw and raw["cash_gp"] is not None:
                eff_cash = int(raw["cash_gp"])
            elif "coins" in raw and raw["coins"] is not None:
                eff_cash = int(raw["coins"])
            if "p2p_days_left" in raw and raw["p2p_days_left"] is not None:
                eff_days = int(raw["p2p_days_left"])

        if isinstance(player_obj, dict):
            sk_src = player_obj.get("skills") or player_obj.get("levels") or raw.get("skills") or raw.get("levels")
            if isinstance(sk_src, dict):
                for k, v in sk_src.items():
                    for canonical in ALL_24_SKILLS:
                        if canonical.lower() == str(k).strip().lower():
                            if isinstance(v, dict):
                                skills[canonical] = max(1, int(v.get("level", v.get("real", 1))))
                            else:
                                skills[canonical] = max(1, int(v))
                            break
            # Detect coins in inventory if present and cash_gp not explicitly in JSON
            if "cash_gp" not in raw:
                inv = player_obj.get("inventory") or raw.get("inventory")
                if isinstance(inv, list):
                    coins_found = 0
                    for it in inv:
                        if isinstance(it, dict) and str(it.get("name", "")).lower() == "coins":
                            coins_found += int(it.get("qty", it.get("quantity", 0)))
                    if coins_found > 0:
                        eff_cash = coins_found

            q_src = raw.get("quests_done") or raw.get("quests") or player_obj.get("quests")
            if isinstance(q_src, list):
                for q in q_src:
                    if isinstance(q, str) and q.strip():
                        q_set.add(_normalize_quest_name(q))
            elif isinstance(q_src, dict):
                for qk, qv in q_src.items():
                    if qv in (True, 2, "FINISHED", "COMPLETED", "done"):
                        q_set.add(_normalize_quest_name(str(qk)))

    # Explicit CLI flags override state_json values
    if cash_gp is not None:
        eff_cash = max(0, int(cash_gp))
    if p2p_days_left is not None:
        eff_days = max(1, int(p2p_days_left))
    if magic is not None:
        skills["Magic"] = max(1, min(99, int(magic)))
    if prayer is not None:
        skills["Prayer"] = max(1, min(99, int(prayer)))
    if attack is not None:
        skills["Attack"] = max(1, min(99, int(attack)))
    if mining is not None:
        skills["Mining"] = max(1, min(99, int(mining)))
    if quests_done:
        for tok in str(quests_done).split(","):
            if tok.strip():
                q_set.add(_normalize_quest_name(tok))

    return AccountState(
        cash_gp=eff_cash,
        p2p_days_left=eff_days,
        bond_gp=max(1, int(bond_gp)),
        skills=skills,
        quests_done=frozenset(q_set),
        goal=str(goal),
    )


# =============================================================================
# Dynamic P2P Unlock ROI Ranker (`hours_saved_per_m_gp`)
# =============================================================================


def evaluate_p2p_unlocks(state: AccountState) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Return pending P2P unlocks ranked by ``hours_saved_per_m_gp`` plus already-completed IDs."""
    pending: List[Dict[str, Any]] = []
    completed: List[str] = []

    def _add(
        *,
        unlock_id: str,
        name: str,
        category: str,
        gp_cost: int,
        setup_min: float,
        hours_saved: float,
        tier: str,  # "core" | "balanced" | "rush"
        passive_gp_per_day: int = 0,
        unlock_day: int = 1,
        rationale: str = "",
        already_done: bool = False,
    ) -> None:
        if already_done:
            completed.append(unlock_id)
            return
        gp_eff = max(10_000, int(gp_cost))
        hrs_per_m = round(hours_saved / (gp_eff / 1_000_000.0), 2)
        roi_score = round(hrs_per_m + (passive_gp_per_day / 50_000.0), 2)
        pending.append({
            "unlock_id": unlock_id,
            "name": name,
            "category": category,
            "tier": tier,
            "gp_cost": int(gp_cost),
            "setup_min": round(float(setup_min), 1),
            "hours_saved": round(float(hours_saved), 2),
            "hours_saved_per_m_gp": hrs_per_m,
            "passive_gp_per_day_unlocked": int(passive_gp_per_day),
            "unlock_day": int(unlock_day),
            "roi_score": roi_score,
            "rationale": rationale,
        })

    # 1. W330 PoH House Tabs (200) + Jewellery Kit + Stamina(4) (30)
    _add(
        unlock_id="w330_poh_jewellery_stamina",
        name="W330 PoH House Tabs (200) + Jewellery Kit (Glory/Dueling/Games/Wealth) + Stamina(4) (30)",
        category="travel_kit",
        gp_cost=350_000,
        setup_min=3.0,
        hours_saved=17.2,
        tier="core",
        unlock_day=1,
        rationale="0 skill reqs; 1-slot House Tab unlocks W330 Nexus + Ornate Pool + Jewellery Box (saves 17.2h across 400 legs)",
        already_done=state.has_quest("w330_kit_owned"),
    )

    # 2. P2P Combat Quest Rocket (Waterfall Quest + Fight Arena -> 1->34 Atk/Str)
    combat_rocket_done = (
        (state.has_quest("waterfall_quest") and state.has_quest("fight_arena"))
        or state.skill("Attack") >= 34
    )
    _add(
        unlock_id="p2p_combat_quest_rocket",
        name="P2P Combat Quest Rocket (Waterfall Quest + Fight Arena -> 30+ Atk/Str)",
        category="quest_rocket",
        gp_cost=35_000,
        setup_min=28.0,
        hours_saved=6.5,
        tier="core",
        unlock_day=1,
        rationale="Instant 1->34 Attack & 1->30 Strength in 28m with 0 combat reqs",
        already_done=combat_rocket_done,
    )

    # 3. P2P Travel Quest Rocket (Tree Gnome Village + Grand Tree + Fairytale I/II partial)
    travel_q_done = (
        state.has_quest("tree_gnome_village")
        and state.has_quest("the_grand_tree")
        and (state.has_quest("fairytale_ii") or state.has_quest("fairytale_ii_partial"))
    )
    _add(
        unlock_id="p2p_travel_quest_rocket",
        name="P2P Travel Quest Rocket (Tree Gnome Village + Grand Tree + Fairytale I/II partial)",
        category="quest_rocket",
        gp_cost=120_000,
        setup_min=85.0,
        hours_saved=14.8,
        tier="core",
        unlock_day=2,
        rationale="Unlocks Spirit Trees, Gnome Gliders, and all Fairy Rings (saves 41-60s/trip; pays back in 27-42 trips)",
        already_done=travel_q_done,
    )

    # 4. Bone Voyage -> Fossil Island Birdhouses (+380k GP/day passive Bond engine!)
    _add(
        unlock_id="bone_voyage_birdhouses",
        name="Bone Voyage -> Fossil Island Birdhouse Runs (+380k GP/day passive)",
        category="passive_income",
        gp_cost=95_000,
        setup_min=35.0,
        hours_saved=5.2,
        tier="core",
        passive_gp_per_day=380_000,
        unlock_day=2,
        rationale="Zero-risk 2-min passive GP & Hunter 9->70 engine funding ~26% of next 14-day Bond",
        already_done=state.has_quest("bone_voyage"),
    )

    # 5. Prayer 1->43 at W330 Gilded Altar (~190-200 Dragon bones, 10 min)
    cur_pray = state.skill("Prayer")
    if cur_pray >= 43:
        _add(
            unlock_id="prayer_1_to_43_gilded_altar",
            name="Prayer ->43 at W330 Gilded Altar (Protect Overheads)",
            category="combat_unlock",
            gp_cost=0,
            setup_min=0.0,
            hours_saved=0.0,
            tier="core",
            already_done=True,
        )
    else:
        xp_needed = max(0, level_to_xp(43) - level_to_xp(cur_pray))
        bones_needed = max(1, math.ceil(xp_needed / 252.0))  # 72 * 3.5x lit Gilded Altar
        pray_gp = bones_needed * 2_850
        _add(
            unlock_id="prayer_1_to_43_gilded_altar",
            name=f"Prayer {cur_pray}->43 at W330 Gilded Altar ({bones_needed} Dragon bones, 10m)",
            category="combat_unlock",
            gp_cost=pray_gp,
            setup_min=round(max(2.0, bones_needed * 0.05), 1),
            hours_saved=11.5,
            tier="core",
            unlock_day=1,
            rationale="Unlocks Protect from Magic/Missiles/Melee; eliminates boss deaths across Monkey Madness/Grand Tree/DT/Slayer",
        )

    # 6. Magic 1->37 (Witch's Potion + Imp Catcher + fast casts)
    cur_mag = state.skill("Magic")
    if cur_mag >= 37:
        completed.append("magic_to_37_teleports")
    else:
        q_bonus_xp = 0 if (state.has_quest("witchs_potion") and state.has_quest("imp_catcher")) else 1_200
        xp_rem = max(0, level_to_xp(37) - max(level_to_xp(cur_mag), q_bonus_xp))
        mag37_gp = int(round(6_000 + xp_rem * 3.8))
        mag37_min = round(6.5 + (xp_rem / 28_000.0) * 60.0, 1)
        _add(
            unlock_id="magic_to_37_teleports",
            name=f"Magic {cur_mag}->37 (Witch's Potion + Imp Catcher + Varrock/Lumby/Falador teles)",
            category="magic_unlock",
            gp_cost=mag37_gp,
            setup_min=mag37_min,
            hours_saved=5.5,
            tier="core",
            unlock_day=1,
            rationale="Unlocks core standard spellbook teleports + skips slow 1->10 Wind Strike",
        )

    # 7. Upfront GE Quest-Supply Bundle (next 10 quests in 1 GE trip)
    _add(
        unlock_id="ge_quest_supply_bundle",
        name="Upfront GE Quest-Supply Bundle (pre-buy next 10 quests' tradeables in 1 trip)",
        category="logistics",
        gp_cost=180_000,
        setup_min=6.0,
        hours_saved=4.5,
        tier="balanced",
        unlock_day=1,
        rationale="Eliminates 10+ scattered GE detours and mid-quest supply interruptions",
    )

    # 8. Early Gear Upgrades (Elemental staves, Rune/Dragon scimitar, Combat bracelet, Boots of lightness)
    _add(
        unlock_id="early_gear_upgrades",
        name="Early Gear Upgrades (Elemental staves, Rune/Dragon scim, Combat brace, Boots of lightness)",
        category="gear",
        gp_cost=260_000,
        setup_min=12.0,
        hours_saved=6.2,
        tier="balanced",
        unlock_day=2,
        rationale="+35% early melee DPS & -4.5kg weight reduction for questing/Slayer",
    )

    # 9. Magic 37->55 (Camelot/Ardougne teles + High Alchemy)
    if cur_mag >= 55:
        completed.append("magic_to_55_high_alch")
    else:
        start_xp = max(level_to_xp(cur_mag), level_to_xp(37))
        xp_rem55 = max(0, level_to_xp(55) - start_xp)
        mag55_gp = int(round(xp_rem55 * 4.2))
        mag55_min = round((xp_rem55 / 50_000.0) * 60.0, 1)
        _add(
            unlock_id="magic_to_55_high_alch",
            name=f"Magic {max(cur_mag, 37)}->55 (Camelot/Ardougne teles + High Alchemy)",
            category="magic_unlock",
            gp_cost=mag55_gp,
            setup_min=mag55_min,
            hours_saved=6.8,
            tier="balanced",
            unlock_day=3,
            rationale="Unlocks High Alch profit-training + Camelot/Ardougne teleports + Iban Blast readiness",
        )

    # 10. Ranarr / Toadflax Herb Run Starter (+420k GP/day passive Bond engine!)
    _add(
        unlock_id="herb_run_passive_engine",
        name="Ranarr/Toadflax Herb Run Starter (Fairytale I Secateurs + Ultracompost + 5-7 patches)",
        category="passive_income",
        gp_cost=220_000,
        setup_min=30.0,
        hours_saved=3.4,
        tier="balanced",
        passive_gp_per_day=420_000,
        unlock_day=3,
        rationale="3x 5-min runs/day generates ~420k GP/day net profit + passive Farming 32->70",
        already_done=state.has_quest("herb_runs_active"),
    )

    # 11. Rush-tier heavy spend bundle (only chosen in `max_rush_spend`)
    _add(
        unlock_id="rush_buyables_and_bis_midgame",
        name="Rush Buyables & Midgame Gear (Con/Herb/Pray 70 + Cannon + Fury/Whip/B-Ring)",
        category="rush_spend",
        gp_cost=9_500_000,
        setup_min=180.0,
        hours_saved=14.0,
        tier="rush",
        unlock_day=4,
        rationale="Accelerates midgame Slayer/questing but drains working GE flip capital significantly",
    )

    pending.sort(key=lambda u: float(u["hours_saved_per_m_gp"]), reverse=True)
    return pending, completed


# =============================================================================
# Concrete Day-1 GE Starter Shopping List (~3.9M GP -> ~15.7M GP passive flips)
# =============================================================================


def build_day1_ge_shopping_list(state: AccountState) -> Dict[str, Any]:
    """Build exact Day-1 GE Starter Shopping List filtered by current skills/quests."""
    items: List[Dict[str, Any]] = []

    def _item(
        category: str,
        name: str,
        qty: int,
        unit_gp: int,
        purpose: str,
        *,
        skip: bool = False,
    ) -> None:
        if skip or qty <= 0:
            return
        items.append({
            "category": category,
            "item": name,
            "qty": int(qty),
            "est_unit_gp": int(unit_gp),
            "est_total_gp": int(qty) * int(unit_gp),
            "purpose": purpose,
        })

    # 1. Travel & Run Energy (~470k GP)
    has_w330 = state.has_quest("w330_kit_owned")
    _item("travel_kit", "Teleport to house (tablet)", 300, 600, "1-slot W330 PoH Nexus + Ornate Pool + Jewellery Box", skip=has_w330)
    _item("travel_kit", "Amulet of glory(6)", 4, 13_000, "Edgeville / Draynor / Al Kharid / Karamja teleports", skip=has_w330)
    _item("travel_kit", "Ring of dueling(8)", 15, 1_000, "Ferox Enclave / Castle Wars / Emir's Arena", skip=has_w330)
    _item("travel_kit", "Games necklace(8)", 15, 1_200, "Burthorpe / Barbarian Outpost / Tears", skip=has_w330)
    _item("travel_kit", "Ring of wealth (5)", 3, 15_000, "Grand Exchange / Falador Park direct teleport", skip=has_w330)
    _item("travel_kit", "Stamina potion(4)", 20, 8_000, "Zero-walk continuous run on long quest legs", skip=has_w330)

    # 2. Prayer 1->43 Overheads (~570k GP)
    cur_pray = state.skill("Prayer")
    if cur_pray < 43:
        bones = max(1, math.ceil(max(0, level_to_xp(43) - level_to_xp(cur_pray)) / 252.0))
        _item("prayer_43", "Dragon bones", bones, 2_850, f"Prayer {cur_pray}->43 at W330 lit Gilded Altar (10m)")

    # 3. Magic 1->55 Power-Train & Teleports (~530k GP)
    cur_mag = state.skill("Magic")
    if cur_mag < 55:
        _item("magic_55", "Elemental staves (Air/Fire/Water/Earth)", 4, 1_500, "Zero-cost elemental casting")
        if cur_mag < 25 and not state.has_quest("imp_catcher"):
            _item("magic_55", "Imp Catcher beads (Red/Yellow/Black/White)", 4, 2_250, "Instant +875 Magic XP (4m)")
        if cur_mag < 37:
            _item("magic_55", "Mind + Chaos runes (early strike/bolt pack)", 2_500, 45, "Fast 10->25 Magic combat/curse")
        _item("magic_55", "Law rune", 1_500, 145, "Varrock/Lumby/Falador/Camelot/Ardy teleports & tele-training")
        _item("magic_55", "Dust + Fire runes (combo tele pack)", 8_000, 6, "Compact standard spellbook runes")
        _item("magic_55", "Nature rune", 500, 110, "High Alchemy (55 Magic) & Superheat")

    # 4. Combat, Quest Bosses & Gear Upgrades (~650k GP)
    _item("combat_gear", "Scimitar progression (Mithril/Addy/Rune) + Combat bracelet(6) + Str amulet", 1, 240_000, "Post-Waterfall 30->60 melee DPS kit")
    _item("combat_gear", "Monkfish", 300, 400, "Primary questing & Slayer food")
    _item("combat_gear", "Cooked karambwan", 200, 700, "1-tick combo-eat boss survival food")
    _item("combat_gear", "Prayer potion(4)", 15, 10_000, "Protect overheads for Grand Tree / MM1 / DT1")

    # 5. Upfront Quest-Bundle Tradeables (~220k GP)
    _item("quest_bundle", "Next-10 P2P Quest tradeables + tools (Spade, 5x Rope, Hammer, Chisel, Anti-dragon shield)", 1, 220_000, "Pre-buy next 10 quests in 1 GE visit (zero mid-quest detours)")

    # 6. Skilling Tools & EHP-Positive Dailies (Hunter Birdhouses + Farming Trees/Herbs, ~1.48M GP)
    _item("ehp_dailies", "Pickaxe & Woodcutting axe sets (Bronze->Rune)", 1, 110_000, "Mining/WC progression & quest reqs")
    if not state.has_quest("bone_voyage"):
        _item("ehp_dailies", "Birdhouse EHP starter (20x Clockwork, 200x Logs, 2,000x Hops seeds)", 1, 180_000, "Passive Hunter 9->99 EHP + ~380k GP/day profit")
    _item("ehp_dailies", "Ultracompost", 200, 1_100, "Disease-free high-yield Herb + Tree EHP runs")
    _item("ehp_dailies", "Ranarr & Toadflax herb seeds (40x starter float)", 40, 15_000, "EHP-positive Farming + ~420k GP/day profit")
    _item("ehp_dailies", "Tree & Fruit Tree saplings + payments (Oak->Maple/Papaya)", 1, 370_000, "Passive Farming 15->70+ Quest Cape EHP dailies")

    total_gp = sum(int(i["est_total_gp"]) for i in items)
    by_category: Dict[str, int] = {}
    for i in items:
        cat = str(i["category"])
        by_category[cat] = by_category.get(cat, 0) + int(i["est_total_gp"])

    liquid_reserve = min(350_000, int(state.cash_gp * 0.05))
    passive_flip_capital = max(0, state.cash_gp - total_gp - liquid_reserve)

    return {
        "items": items,
        "item_lines_count": len(items),
        "total_cost_gp": total_gp,
        "cost_by_category_gp": by_category,
        "liquid_quest_buffer_gp": liquid_reserve,
        "remaining_passive_ge_flip_capital_gp": passive_flip_capital,
    }


# =============================================================================
# 20M GP Capital Allocator & 13-Day Bond Sustainability Monte Carlo Model
# =============================================================================


def _simulate_strategy_mc(
    *,
    strategy: str,
    state: AccountState,
    unlocks: Sequence[Mapping[str, Any]],
    day1_list: Mapping[str, Any],
    runs: int,
    seed: int,
) -> Dict[str, Any]:
    """Simulate 13-day Bond sustainability over ``runs`` Monte Carlo realizations."""
    if strategy == "funded_ehp_net_positive":
        selected = [u for u in unlocks if u["tier"] in ("core", "balanced")]
        reserve_gp = int(day1_list["liquid_quest_buffer_gp"])
        # Spend full Day-1 GE Starter Shopping List (includes tree saplings + EHP dailies + all core/balanced unlocks)
        extra_ehp_spend = max(0, int(day1_list["total_cost_gp"]) - sum(int(u["gp_cost"]) for u in selected))
        daily_flip_rotations = 2.6  # 0-active-time 8-slot GE flips checked during normal bank trips
        birdhouse_active = True     # EHP-positive Hunter daily
        herb_active = True          # EHP-positive Farming daily
        active_moneymaking_hours = 0.0
    elif strategy == "bond_sustained_balanced":
        selected = [u for u in unlocks if u["tier"] in ("core", "balanced")]
        reserve_gp = min(350_000, int(state.cash_gp * 0.05))
        extra_ehp_spend = 0
        daily_flip_rotations = 2.5
        birdhouse_active = True
        herb_active = True
        active_moneymaking_hours = 0.0
    elif strategy == "max_rush_spend":
        selected = list(unlocks)  # includes rush_buyables_and_bis_midgame
        reserve_gp = min(200_000, int(state.cash_gp * 0.02))
        extra_ehp_spend = 0
        daily_flip_rotations = 1.6  # less attention/slots left for flipping
        birdhouse_active = True
        herb_active = False
        active_moneymaking_hours = 0.0
    else:  # flip_heavy_conservative
        # Only ultra-high-ROI core unlocks capped <= 1.5M GP so ~18.5M GP stays flipping
        selected = []
        spend_acc = 0
        for u in unlocks:
            if u["tier"] == "core" and spend_acc + int(u["gp_cost"]) <= 1_500_000:
                selected.append(u)
                spend_acc += int(u["gp_cost"])
        reserve_gp = min(200_000, int(state.cash_gp * 0.02))
        extra_ehp_spend = 0
        daily_flip_rotations = 3.0
        birdhouse_active = any(u["unlock_id"] == "bone_voyage_birdhouses" for u in selected) or state.has_quest("bone_voyage")
        herb_active = False
        active_moneymaking_hours = 0.0

    # Cap progression spend so we never go negative
    funded_unlocks: List[Dict[str, Any]] = []
    progression_spend = 0
    for u in selected:
        c = int(u["gp_cost"])
        if progression_spend + c + reserve_gp <= state.cash_gp:
            funded_unlocks.append(dict(u))
            progression_spend += c
    if extra_ehp_spend > 0 and progression_spend + extra_ehp_spend + reserve_gp <= state.cash_gp:
        progression_spend += extra_ehp_spend

    working_flip_capital = max(0, state.cash_gp - progression_spend - reserve_gp)
    days = max(1, int(state.p2p_days_left))
    n_runs = max(1, int(runs))
    rng = random.Random(seed)

    day_end_cash_samples: List[float] = []
    flip_income_samples: List[float] = []
    birdhouse_income_samples: List[float] = []
    herb_income_samples: List[float] = []
    bond_covered_count = 0

    # Check when passive runs activate (Day 1 if already unlocked, else unlock_day)
    bh_start_day = 1 if state.has_quest("bone_voyage") else 2
    herb_start_day = 1 if state.has_quest("herb_runs_active") else 3

    for _ in range(n_runs):
        flip_cap = float(working_flip_capital)
        cash_earned_flip = 0.0
        cash_earned_bh = 0.0
        cash_earned_herb = 0.0

        for day in range(1, days + 1):
            # 1. 8-slot P2P GE flipping with exact 2% GE tax & diminishing returns above 25M
            # Cap effective actively-turning flip stack by 4h GE buy limits across 8 slots (~24M max active)
            active_turn_cap = min(flip_cap, 24_000_000.0)
            # Gross spread ~3.55% +/- 0.70% minus exact 2.0% GE tax -> net ~1.55% per rotation
            gross_spread = max(0.012, rng.gauss(0.0355, 0.0070))
            net_margin = gross_spread - GE_TAX_RATE  # exact 2% GE tax drag
            # Occasional stale/undercut day reduces effective rotations
            eff_rots = max(0.8, rng.gauss(daily_flip_rotations, 0.40))
            day_flip = active_turn_cap * eff_rots * net_margin
            # Clamp single-day downside on bad market swing
            day_flip = max(-0.025 * active_turn_cap, day_flip)
            cash_earned_flip += day_flip
            flip_cap = max(0.0, flip_cap + day_flip)

            # 2. Birdhouse runs (~380k GP/day mean, sigma 65k from seed nest RNG)
            if birdhouse_active and day >= bh_start_day:
                day_bh = max(140_000.0, rng.gauss(380_000.0, 65_000.0))
                cash_earned_bh += day_bh
                flip_cap += day_bh * 0.5  # reinvest half into working capital

            # 3. Herb runs (~420k GP/day mean, sigma 85k from yield/disease RNG)
            if herb_active and day >= herb_start_day:
                day_herb = max(150_000.0, rng.gauss(420_000.0, 85_000.0))
                cash_earned_herb += day_herb
                flip_cap += day_herb * 0.5

        end_cash = (
            float(working_flip_capital)
            + float(reserve_gp)
            + cash_earned_flip
            + cash_earned_bh
            + cash_earned_herb
        )
        day_end_cash_samples.append(end_cash)
        flip_income_samples.append(cash_earned_flip)
        birdhouse_income_samples.append(cash_earned_bh)
        herb_income_samples.append(cash_earned_herb)
        if end_cash >= state.bond_gp:
            bond_covered_count += 1

    mean_end_cash = sum(day_end_cash_samples) / float(n_runs)
    p10_end_cash = _percentile(day_end_cash_samples, 10.0)
    p50_end_cash = _percentile(day_end_cash_samples, 50.0)
    p90_end_cash = _percentile(day_end_cash_samples, 90.0)
    mean_flip = sum(flip_income_samples) / float(n_runs)
    mean_bh = sum(birdhouse_income_samples) / float(n_runs)
    mean_herb = sum(herb_income_samples) / float(n_runs)
    total_income_mean = mean_flip + mean_bh + mean_herb
    daily_gp_mean = total_income_mean / float(days)
    surplus_mean = mean_end_cash - state.bond_gp
    surplus_p10 = p10_end_cash - state.bond_gp
    bond_prob = round(100.0 * bond_covered_count / float(n_runs), 2)
    hours_saved_total = round(sum(float(u["hours_saved"]) for u in funded_unlocks), 2)

    return {
        "strategy": strategy,
        "active_moneymaking_hours": active_moneymaking_hours,
        "starting_gp": state.cash_gp,
        "progression_spend_gp": progression_spend,
        "liquid_reserve_gp": reserve_gp,
        "working_flip_capital_gp": working_flip_capital,
        "unlocks_funded_count": len(funded_unlocks),
        "unlocks_funded_ids": [u["unlock_id"] for u in funded_unlocks],
        "progression_hours_saved": hours_saved_total,
        "p2p_days": days,
        "bond_cost_gp": state.bond_gp,
        "projected_daily_gp": {
            "flipping_post_2pct_tax": int(round(mean_flip / float(days))),
            "birdhouses": int(round(mean_bh / float(days))),
            "herb_runs": int(round(mean_herb / float(days))),
            "total_daily_gp": int(round(daily_gp_mean)),
        },
        "projected_period_income_gp": {
            "flipping": int(round(mean_flip)),
            "birdhouses": int(round(mean_bh)),
            "herb_runs": int(round(mean_herb)),
            "total": int(round(total_income_mean)),
        },
        "day_end_cash_gp_mean": int(round(mean_end_cash)),
        "day_end_cash_gp_p10": int(round(p10_end_cash)),
        "day_end_cash_gp_p50": int(round(p50_end_cash)),
        "day_end_cash_gp_p90": int(round(p90_end_cash)),
        "net_gp_positive_passively": bool(mean_end_cash >= state.cash_gp),
        "net_gp_delta_after_bond_vs_start": int(round(surplus_mean - state.cash_gp)),
        "bond_covered": bool(p10_end_cash >= state.bond_gp),
        "bond_coverage_prob_pct": bond_prob,
        "surplus_after_bond_gp_mean": int(round(surplus_mean)),
        "surplus_after_bond_gp_p10": int(round(surplus_p10)),
    }


# =============================================================================
# Dynamic 28-Slot Inventory Layout Optimizer + Phase-Switch Triggers
# =============================================================================

@dataclass(frozen=True)
class _PhaseSpec:
    phase_id: str
    label: str
    # Marginal minutes saved per hour from adding the 1st, 2nd, ..., 8th fixed utility slot
    utility_marginal_min_per_hr: Tuple[float, ...]
    # Items gathered/consumed per hour driving bank-trip overhead
    payload_items_per_hr: float
    # Seconds per extra bank/drop trip when free slots (28 - k) fill up
    bank_trip_sec: float
    pinned_top_slots: Dict[int, str]
    dynamic_zone_desc: str
    pinned_bottom_slots: Dict[int, str]
    when_to_switch: Dict[str, Any]


PHASE_SPECS: Tuple[_PhaseSpec, ...] = (
    _PhaseSpec(
        phase_id="quest_travel",
        label="Questing & Multi-Hub Travel",
        utility_marginal_min_per_hr=(14.5, 6.2, 3.8, 2.4, 1.6, 1.1, 0.5, 0.2),
        payload_items_per_hr=45.0,
        bank_trip_sec=22.0,
        pinned_top_slots={
            0: "Teleport to House tab (W330 PoH Nexus/Pool/JBox)",
            1: "Amulet of Glory / Ring of Dueling",
            2: "Dramen/Lunar Staff (Fairy Rings) or Rune Pouch",
            3: "Stamina Potion(4)",
        },
        dynamic_zone_desc="Slots 4..23 (20 slots): Active quest items, coins, spade/rope/light source",
        pinned_bottom_slots={
            24: "Emergency Food (Shark/Karambwan)",
            25: "Emergency Food (Shark/Karambwan)",
            26: "Prayer Potion(4) (if Protect overhead needed)",
            27: "1-Click Quick-Escape Tele (House/Ferox)",
        },
        when_to_switch={
            "enter_when": "task_kind == 'quest' and boss_combat_imminent == False",
            "exit_to_quest_boss": "next_quest_step.combat_level >= 35 or boss_room_ahead == True",
            "exit_to_herb_birdhouse": "birdhouse_timer_min >= 50 or herb_timer_min >= 80",
            "exit_to_bankstanding": "task_kind == 'skilling_bankstand'",
        },
    ),
    _PhaseSpec(
        phase_id="quest_boss",
        label="Quest Boss / Dangerous Combat",
        utility_marginal_min_per_hr=(12.0, 7.5, 5.0, 3.6, 2.5, 1.4, 0.6, 0.2),
        payload_items_per_hr=25.0,
        bank_trip_sec=35.0,
        pinned_top_slots={
            0: "1-Click Emergency Tele (House Tab / Ring of Dueling)",
            1: "Super Combat / Ranging / Magic Boost Potion",
            2: "Prayer Potion(4) #1",
            3: "Prayer Potion(4) #2",
        },
        dynamic_zone_desc="Slots 4..23 (20 slots): Primary food (Sharks/Karambwans combo-eats) + extra Prayer pots",
        pinned_bottom_slots={
            24: "Karambwan (1-tick combo eat)",
            25: "Karambwan (1-tick combo eat)",
            26: "Stamina / Antipoison / Spec Weapon",
            27: "1-Click Emergency Tele Backup",
        },
        when_to_switch={
            "enter_when": "boss_room_ahead == True or slayer_task_dangerous == True",
            "exit_to_quest_travel": "boss_defeated == True and hp_pct >= 70",
            "emergency_bank": "food_count <= 3 or prayer_doses <= 1",
        },
    ),
    _PhaseSpec(
        phase_id="power_skilling",
        label="Active Gathering & Power-Skilling (Mining/WC/Fish/Agility)",
        utility_marginal_min_per_hr=(4.2, 1.5, 0.4, 0.15, 0.05, 0.02, 0.0, 0.0),
        payload_items_per_hr=480.0,
        bank_trip_sec=18.0,
        pinned_top_slots={
            0: "House Tab / Escape Tele (1 slot)",
            1: "Skill Tool (if not equipped: Pickaxe/Axe/Rod/Feather)",
        },
        dynamic_zone_desc="Slots 2..26 (25-26 slots): Gather payload (shift-drop via `inv-next drop_all --keep`)",
        pinned_bottom_slots={
            27: "Stamina(4) or Gem Bag / Coal Bag / Fish Barrel",
        },
        when_to_switch={
            "enter_when": "task_kind in ('mining', 'woodcutting', 'fishing', 'agility', 'hunter')",
            "trigger_drop_cycle": "free_slots == 0 (call `inv-next drop_all --keep <tool> --keep tab`)",
            "exit_to_herb_birdhouse": "birdhouse_timer_min >= 50 or herb_timer_min >= 80",
        },
    ),
    _PhaseSpec(
        phase_id="bankstanding",
        label="Pure Bankstanding Production (Herblore/Crafting/Cooking/Fletching)",
        utility_marginal_min_per_hr=(0.8, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        payload_items_per_hr=2200.0,
        bank_trip_sec=7.5,
        pinned_top_slots={
            0: "Primary Tool (Chisel/Knife/Glassblowing pipe — 0 slots if 14+14)",
        },
        dynamic_zone_desc="Slots 1..27 (27-28 slots): Pure production materials (14+14 or 1+27 Make-X batches)",
        pinned_bottom_slots={},
        when_to_switch={
            "enter_when": "task_kind in ('herblore', 'crafting', 'cooking', 'fletching') and near_bank == True",
            "trigger_bank_cycle": "unprocessed_ingredients == 0 (v0.3.1 `bank-next` + `make-x-next`)",
            "exit_to_herb_birdhouse": "birdhouse_timer_min >= 50 or herb_timer_min >= 80",
        },
    ),
    _PhaseSpec(
        phase_id="herb_birdhouse_run",
        label="5-Min Passive Bond Circuit (Birdhouses + Herb Patches)",
        utility_marginal_min_per_hr=(9.5, 6.8, 4.5, 3.2, 2.6, 2.0, 1.3, 0.5),
        payload_items_per_hr=95.0,
        bank_trip_sec=16.0,
        pinned_top_slots={
            0: "House Tab (W330 PoH -> Digsite Pendant / Fairy Ring / Nexus)",
            1: "Chisel + Hammer (or 4 pre-built Birdhouses)",
            2: "4x Logs + Hops Seeds",
            3: "Spade + Seed Dibber + Rake/Magic Secateurs (worn)",
        },
        dynamic_zone_desc="Slots 4..23 (20 slots): Harvested Herbs, Bird Nests, Ultracompost (or Bottomless Bucket)",
        pinned_bottom_slots={
            24: "Ranarr / Toadflax Seeds (stackable)",
            25: "Ectophial / Explorer's Ring / Ardy Cloak",
            26: "Stamina(4) (1 dose/circuit)",
            27: "Grand Exchange / Bank Tele (Ring of Wealth / Dueling)",
        },
        when_to_switch={
            "enter_when": "birdhouse_timer_min >= 50 or herb_timer_min >= 80",
            "exit_after_circuit": "all_patches_planted == True and all_birdhouses_replaced == True -> bank & resume prior phase",
        },
    ),
)


def optimize_inventory_layouts() -> Dict[str, Any]:
    """Sweep ``k = 0..8`` fixed utility slots per phase and emit optimal 28-slot layouts."""
    layouts: Dict[str, Any] = {}

    for spec in PHASE_SPECS:
        sweep: List[Dict[str, Any]] = []
        base_trips_hr = spec.payload_items_per_hr / 28.0
        for k in range(0, 9):
            free_slots = 28 - k
            utility_gain_min_hr = sum(spec.utility_marginal_min_per_hr[:k])
            trips_hr = spec.payload_items_per_hr / float(free_slots)
            extra_bank_min_hr = max(0.0, (trips_hr - base_trips_hr) * spec.bank_trip_sec / 60.0)
            net_saved_min_hr = round(utility_gain_min_hr - extra_bank_min_hr, 2)
            sweep.append({
                "fixed_utility_slots_k": k,
                "free_payload_slots": free_slots,
                "utility_gain_min_hr": round(utility_gain_min_hr, 2),
                "extra_bank_cost_min_hr": round(extra_bank_min_hr, 2),
                "net_min_saved_per_hr": net_saved_min_hr,
            })

        best = max(sweep, key=lambda r: (float(r["net_min_saved_per_hr"]), -int(r["fixed_utility_slots_k"])))
        pinned_grid = {f"slot_{s}": desc for s, desc in sorted({**spec.pinned_top_slots, **spec.pinned_bottom_slots}.items())}

        layouts[spec.phase_id] = {
            "phase": spec.phase_id,
            "label": spec.label,
            "optimal_fixed_utility_slots": int(best["fixed_utility_slots_k"]),
            "optimal_free_payload_slots": int(best["free_payload_slots"]),
            "net_min_saved_per_hr": float(best["net_min_saved_per_hr"]),
            "k_sweep": sweep,
            "pinned_grid_28": {
                "pinned_slots": pinned_grid,
                "dynamic_zone": spec.dynamic_zone_desc,
                "total_slots": 28,
            },
            "when_to_switch": dict(spec.when_to_switch),
        }

    return layouts


# =============================================================================
# Full Dynamic Account MPC Plan & Verdict
# =============================================================================


def run_account_mpc(
    state: AccountState,
    *,
    runs: int = 200,
    seed: int = 42,
) -> Dict[str, Any]:
    """Compute dynamic capital allocation, 13-day Bond runway, Day-1 GE shopping list & 28-slot layouts."""
    t0 = time.perf_counter()
    unlocks_ranked, completed_ids = evaluate_p2p_unlocks(state)
    day1_list = build_day1_ge_shopping_list(state)

    strategies_out: Dict[str, Any] = {}
    for idx, strat in enumerate(STRATEGIES):
        strategies_out[strat] = _simulate_strategy_mc(
            strategy=strat,
            state=state,
            unlocks=unlocks_ranked,
            day1_list=day1_list,
            runs=runs,
            seed=int(seed) + idx * 997,
        )

    # Recommend `funded_ehp_net_positive` (0 active moneymaking, max EHP, net-GP-positive passively)
    if state.goal == "funded_ehp_net_positive" and strategies_out["funded_ehp_net_positive"]["bond_covered"]:
        rec_strategy = "funded_ehp_net_positive"
    elif strategies_out["bond_sustained_balanced"]["bond_covered"]:
        rec_strategy = "bond_sustained_balanced"
    else:
        rec_strategy = "flip_heavy_conservative"
    rec_plan = strategies_out[rec_strategy]

    # Build top-5 immediate actions ordered by ROI & prerequisite urgency
    core_and_bal = [u for u in unlocks_ranked if u["unlock_id"] in set(rec_plan["unlocks_funded_ids"])]
    # Prioritize day-1 travel + survival + passive GP engine + highest hours_saved_per_m_gp
    core_and_bal.sort(key=lambda u: (int(u["unlock_day"]), -float(u["roi_score"])))
    next_5_actions: List[Dict[str, Any]] = []
    for rank, u in enumerate(core_and_bal[:5], start=1):
        next_5_actions.append({
            "priority": rank,
            "unlock_id": u["unlock_id"],
            "action": u["name"],
            "gp_cost": u["gp_cost"],
            "setup_min": u["setup_min"],
            "hours_saved": u["hours_saved"],
            "hours_saved_per_m_gp": u["hours_saved_per_m_gp"],
            "passive_gp_per_day_unlocked": u["passive_gp_per_day_unlocked"],
            "rationale": u["rationale"],
        })

    inv_layouts = optimize_inventory_layouts()
    replan_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    return {
        "schema": ACCOUNT_MPC_SCHEMA,
        "account_state": {
            "cash_gp": state.cash_gp,
            "p2p_days_left": state.p2p_days_left,
            "bond_gp": state.bond_gp,
            "goal": state.goal,
            "active_moneymaking_hours_policy": 0.0,
            "key_skills": {
                "Magic": state.skill("Magic"),
                "Prayer": state.skill("Prayer"),
                "Attack": state.skill("Attack"),
                "Mining": state.skill("Mining"),
                "Hitpoints": state.skill("Hitpoints"),
            },
            "quests_done_count": len(state.quests_done),
            "already_completed_unlocks": completed_ids,
        },
        "replan_ms": replan_ms,
        "recommended_strategy": rec_strategy,
        "next_5_actions": next_5_actions,
        "day1_ge_shopping_list": day1_list,
        "capital_plan": {
            "recommended_strategy": rec_strategy,
            "starting_gp": state.cash_gp,
            "progression_spend_gp": rec_plan["progression_spend_gp"],
            "liquid_reserve_gp": rec_plan["liquid_reserve_gp"],
            "working_flip_capital_gp": rec_plan["working_flip_capital_gp"],
            "strategies_comparison": strategies_out,
        },
        "bond_runway": {
            "strategy": rec_strategy,
            "p2p_days_left": state.p2p_days_left,
            "bond_cost_gp": state.bond_gp,
            "active_moneymaking_hours": rec_plan["active_moneymaking_hours"],
            "projected_daily_gp": rec_plan["projected_daily_gp"],
            "projected_period_income_gp": rec_plan["projected_period_income_gp"],
            "day_end_cash_gp_mean": rec_plan["day_end_cash_gp_mean"],
            "day_end_cash_gp_p10": rec_plan["day_end_cash_gp_p10"],
            "day_end_cash_gp_p90": rec_plan["day_end_cash_gp_p90"],
            "net_gp_positive_passively": rec_plan["net_gp_positive_passively"],
            "bond_covered": rec_plan["bond_covered"],
            "bond_coverage_prob_pct": rec_plan["bond_coverage_prob_pct"],
            "surplus_after_bond_gp_mean": rec_plan["surplus_after_bond_gp_mean"],
            "surplus_after_bond_gp_p10": rec_plan["surplus_after_bond_gp_p10"],
        },
        "unlocks_ranked": unlocks_ranked,
        "inventory_layouts": inv_layouts,
    }


def run_account_mpc_verdict(
    *,
    cash_gp: Optional[int] = None,
    p2p_days_left: Optional[int] = None,
    bond_gp: int = 14_500_000,
    magic: Optional[int] = None,
    prayer: Optional[int] = None,
    attack: Optional[int] = None,
    mining: Optional[int] = None,
    quests_done: Optional[str] = None,
    state_json: Optional[Union[str, Path]] = None,
    goal: str = "funded_ehp_net_positive",
    runs: int = 200,
    seed: int = 42,
    mock: bool = True,
) -> Dict[str, Any]:
    """Run ``account-mpc`` and return a ``freerunescape.twin.v1`` schema-valid verdict."""
    t0 = time.perf_counter()
    state = build_account_state(
        cash_gp=cash_gp,
        p2p_days_left=p2p_days_left,
        bond_gp=bond_gp,
        magic=magic,
        prayer=prayer,
        attack=attack,
        mining=mining,
        quests_done=quests_done,
        state_json=state_json,
        goal=goal,
    )
    plan = run_account_mpc(state, runs=runs, seed=seed)

    strats = plan["capital_plan"]["strategies_comparison"]
    checks: Dict[str, Any] = {
        "schema_valid": plan["schema"] == ACCOUNT_MPC_SCHEMA,
        "replan_under_300ms": float(plan["replan_ms"]) < 300.0,
        "four_strategies_simulated": len(strats) == 4,
        "five_phase_layouts_optimized": len(plan["inventory_layouts"]) == 5,
        "next_actions_nonempty": len(plan["next_5_actions"]) >= 1,
        "day1_shopping_list_present": len(plan["day1_ge_shopping_list"]["items"]) >= 5,
        "funded_ehp_zero_active_moneymaking": strats["funded_ehp_net_positive"]["active_moneymaking_hours"] == 0.0,
        "balanced_outperforms_rush_on_surplus": (
            strats["bond_sustained_balanced"]["surplus_after_bond_gp_mean"]
            > strats["max_rush_spend"]["surplus_after_bond_gp_mean"]
        ),
        "ge_tax_2pct_exact": compute_ge_tax(10_000) == 200 and compute_ge_tax(49) == 0,
    }
    passed = all(bool(v) for v in checks.values())
    diagnostics: List[Dict[str, Any]] = []
    if not passed:
        bad = [k for k, v in checks.items() if not v]
        diagnostics.append({
            "code": "ACCOUNT_MPC_CHECK_FAILED",
            "severity": "error",
            "field": ",".join(bad),
            "message": f"Failed account-mpc checks: {', '.join(bad)}",
        })

    return {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "domain": "account-mpc",
        "target": "osrs-twin-v05",
        "workload": f"account-mpc-gp{state.cash_gp}-d{state.p2p_days_left}-r{int(runs)}",
        "mock_mode": bool(mock and state_json is None),
        "pass": passed,
        "reward": 1.0 if passed else -0.5,
        "fault_reason": None if passed else diagnostics[0]["message"],
        "eval_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        "checks": checks,
        "metrics": plan,
        "diagnostics": diagnostics,
    }


__all__ = [
    "ACCOUNT_MPC_SCHEMA",
    "PHASES",
    "STRATEGIES",
    "AccountState",
    "build_account_state",
    "build_day1_ge_shopping_list",
    "compute_ge_tax",
    "evaluate_p2p_unlocks",
    "optimize_inventory_layouts",
    "run_account_mpc",
    "run_account_mpc_verdict",
]
