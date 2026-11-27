"""Clean-room sub-millisecond OSRS multi-modal travel graph & loadout payback simulator.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Models OSRS F2P and P2P multi-modal travel (walking/running, Home/Minigame
teleports with real cooldowns, Chronicle, Canoes, Ships/Ferries, Magic spells,
Teleport Tablets, W330 PoH House Tabs, Jewellery, Rune Pouch, Spirit Trees,
Fairy Rings, and Gnome Gliders) via sub-millisecond Dijkstra shortest-path
routing.

Quantifies:
  1. Inventory slot vs GP vs travel-time tradeoffs across 7 concrete loadouts
     on Workload A (100 F2P legs) and Workload B (400 P2P global legs).
  2. Exact Magic power-training break-even (1->25, 31, 37, 45, 51 with & without
     Witch's Potion + Imp Catcher).
  3. Exact quest & PoH unlock ROI (Witch's Potion + Imp Catcher, Tree Gnome
     Village, Fairytale I+II partial, The Grand Tree, Plague City, W330 PoH).

Strictly offline (``--mock`` default, zero external dependencies, Python 3.12+
stdlib) with optional read-only OpenRS2 Atlas SQLite collision path sampling
(``--db``).
"""

from __future__ import annotations

import heapq
import math
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple, Union

from .max_cape_sim import level_to_xp

TICK_SECONDS = 0.6
VERDICT_SCHEMA_VERSION = "freerunescape.twin.v1"
TRAVEL_SIM_SCHEMA = "freerunescape.travel_sim.v1"

# =============================================================================
# Major Gielinor Hubs & Quest Sites (real world coordinates)
# =============================================================================

@dataclass(frozen=True)
class TravelHub:
    hub_id: str
    name: str
    x: int
    y: int
    plane: int
    members: bool
    landmass: str


HUBS: Dict[str, TravelHub] = {
    # F2P hubs
    "lumbridge": TravelHub("lumbridge", "Lumbridge", 3222, 3218, 0, False, "mainland"),
    "lumbridge_swamp": TravelHub("lumbridge_swamp", "Lumbridge Swamp", 3200, 3169, 0, False, "mainland"),
    "draynor": TravelHub("draynor", "Draynor Village", 3093, 3244, 0, False, "mainland"),
    "wizards_tower": TravelHub("wizards_tower", "Wizards' Tower", 3109, 3168, 0, False, "mainland"),
    "varrock": TravelHub("varrock", "Varrock Square", 3213, 3424, 0, False, "mainland"),
    "grand_exchange": TravelHub("grand_exchange", "Grand Exchange", 3165, 3487, 0, False, "mainland"),
    "champions_guild": TravelHub("champions_guild", "Champions' Guild", 3191, 3362, 0, False, "mainland"),
    "barbarian_village": TravelHub("barbarian_village", "Barbarian Village", 3082, 3420, 0, False, "mainland"),
    "edgeville": TravelHub("edgeville", "Edgeville", 3087, 3496, 0, False, "mainland"),
    "falador": TravelHub("falador", "Falador Square", 2965, 3379, 0, False, "mainland"),
    "port_sarim": TravelHub("port_sarim", "Port Sarim", 3023, 3208, 0, False, "mainland"),
    "rimmington": TravelHub("rimmington", "Rimmington", 2957, 3214, 0, False, "mainland"),
    "al_kharid": TravelHub("al_kharid", "Al Kharid", 3293, 3174, 0, False, "mainland"),
    "karamja": TravelHub("karamja", "Karamja (Musa Point)", 2918, 3176, 0, False, "karamja"),
    "corsair_cove": TravelHub("corsair_cove", "Corsair Cove", 2569, 2864, 0, False, "corsair"),
    "ferox_enclave": TravelHub("ferox_enclave", "Ferox Enclave", 3135, 3629, 0, False, "wilderness"),
    "castle_wars": TravelHub("castle_wars", "Castle Wars", 2440, 3090, 0, False, "mainland"),
    # P2P hubs
    "ardougne": TravelHub("ardougne", "East Ardougne", 2662, 3305, 0, True, "mainland"),
    "camelot": TravelHub("camelot", "Camelot Castle", 2757, 3477, 0, True, "mainland"),
    "seers_village": TravelHub("seers_village", "Seers' Village", 2725, 3485, 0, True, "mainland"),
    "catherby": TravelHub("catherby", "Catherby", 2809, 3439, 0, True, "mainland"),
    "yanille": TravelHub("yanille", "Yanille", 2606, 3093, 0, True, "mainland"),
    "gnome_stronghold": TravelHub("gnome_stronghold", "Tree Gnome Stronghold", 2461, 3444, 0, True, "mainland"),
    "tree_gnome_village": TravelHub("tree_gnome_village", "Tree Gnome Village", 2542, 3170, 0, True, "mainland"),
    "burthorpe": TravelHub("burthorpe", "Burthorpe", 2899, 3544, 0, True, "mainland"),
    "canifis": TravelHub("canifis", "Canifis", 3495, 3488, 0, True, "mainland"),
    "shilo_village": TravelHub("shilo_village", "Shilo Village", 2852, 2955, 0, True, "karamja"),
    "fossil_island": TravelHub("fossil_island", "Fossil Island", 3764, 3869, 0, True, "fossil_island"),
    "zanaris": TravelHub("zanaris", "Zanaris (Fairy Ring Hub)", 2412, 4434, 0, True, "zanaris"),
    "poh_w330": TravelHub("poh_w330", "W330 Host PoH (Rimmington)", 2954, 3224, 0, True, "poh"),
}

F2P_HUBS: Tuple[str, ...] = (
    "lumbridge", "lumbridge_swamp", "draynor", "wizards_tower", "varrock",
    "grand_exchange", "champions_guild", "barbarian_village", "edgeville",
    "falador", "port_sarim", "rimmington", "al_kharid", "karamja", "corsair_cove",
)

P2P_GLOBAL_HUBS: Tuple[str, ...] = (
    "lumbridge", "draynor", "wizards_tower", "varrock", "grand_exchange",
    "edgeville", "falador", "port_sarim", "rimmington", "al_kharid", "karamja",
    "ferox_enclave", "castle_wars", "ardougne", "camelot", "seers_village",
    "catherby", "yanille", "gnome_stronghold", "tree_gnome_village",
    "burthorpe", "canifis", "shilo_village", "fossil_island",
)

# Contiguous overland road corridors (bidirectional). Road detour factors capture
# walls, rivers, mountains (White Wolf Mountain), and non-straight paths.
OVERLAND_CORRIDORS: Tuple[Tuple[str, str, float], ...] = (
    ("lumbridge", "lumbridge_swamp", 1.15),
    ("lumbridge", "draynor", 1.15),
    ("lumbridge", "champions_guild", 1.15),
    ("lumbridge_swamp", "wizards_tower", 1.25),
    ("lumbridge_swamp", "draynor", 1.18),
    ("draynor", "wizards_tower", 1.25),
    ("draynor", "port_sarim", 1.15),
    ("draynor", "falador", 1.22),
    ("draynor", "barbarian_village", 1.22),
    ("port_sarim", "rimmington", 1.12),
    ("rimmington", "falador", 1.18),
    ("champions_guild", "varrock", 1.15),
    ("champions_guild", "barbarian_village", 1.18),
    ("varrock", "grand_exchange", 1.20),
    ("varrock", "barbarian_village", 1.18),
    ("varrock", "canifis", 1.35),
    ("grand_exchange", "edgeville", 1.15),
    ("edgeville", "barbarian_village", 1.12),
    ("barbarian_village", "falador", 1.20),
    ("falador", "burthorpe", 1.22),
    ("falador", "catherby", 1.38),  # White Wolf Mountain crossing
    ("burthorpe", "catherby", 1.32),
    ("catherby", "camelot", 1.12),
    ("camelot", "seers_village", 1.10),
    ("seers_village", "ardougne", 1.22),
    ("seers_village", "gnome_stronghold", 1.28),
    ("ardougne", "gnome_stronghold", 1.26),
    ("ardougne", "tree_gnome_village", 1.20),
    ("tree_gnome_village", "yanille", 1.18),
    ("yanille", "castle_wars", 1.15),
    ("karamja", "shilo_village", 1.30),
    ("al_kharid", "varrock", 1.28),  # Eastern bypass around Lumbridge fence
)

# Subset of key F2P links whose exact collision-valid path lengths can be
# measured directly from OpenRS2 Atlas SQLite when `--db` is supplied.
ATLAS_MEASURED_CORRIDORS: Tuple[Tuple[str, str], ...] = (
    ("lumbridge", "draynor"),
    ("lumbridge", "wizards_tower"),
    ("lumbridge", "varrock"),
    ("varrock", "grand_exchange"),
    ("falador", "draynor"),
    ("draynor", "port_sarim"),
    ("varrock", "edgeville"),
)


# =============================================================================
# Travel Edge & Loadout Profile Definitions
# =============================================================================

@dataclass(frozen=True)
class TravelEdge:
    src: str  # hub_id or "*" (global teleport available from any hub)
    dst: str
    kind: str
    label: str
    tick_cost: float
    gp_cost: int = 0
    cooldown_s: float = 0.0
    members_only: bool = False
    req_magic: int = 0
    req_wc: int = 0
    req_quest: Optional[str] = None
    requires_item: Optional[str] = None  # e.g. "chronicle", "tab_varrock", "glory", "w330_tab"


@dataclass(frozen=True)
class TravelProfile:
    profile_id: str
    name: str
    f2p_eligible: bool
    members_allowed: bool
    magic_lvl: int
    wc_lvl: int
    quests_done: FrozenSet[str]
    items_carried: FrozenSet[str]
    inv_slots_used: int
    effective_run_speed: float  # tiles/tick accounting for run energy regen
    setup_train_min: float
    setup_gp: int
    summary: str


def build_default_profiles() -> Tuple[TravelProfile, ...]:
    """Return the 7 concrete F2P & P2P travel loadout profiles."""
    return (
        TravelProfile(
            profile_id="f2p_walk_only",
            name="F2P Walk/Run Baseline",
            f2p_eligible=True,
            members_allowed=False,
            magic_lvl=1,
            wc_lvl=1,
            quests_done=frozenset(),
            items_carried=frozenset(),
            inv_slots_used=0,
            effective_run_speed=1.60,
            setup_train_min=0.0,
            setup_gp=0,
            summary="Overland walk/run + ships + Al Kharid gate + Home/Minigame cooldown teleports",
        ),
        TravelProfile(
            profile_id="f2p_chronicle_canoe",
            name="F2P Chronicle + Canoes (0 Magic)",
            f2p_eligible=True,
            members_allowed=False,
            magic_lvl=1,
            wc_lvl=57,
            quests_done=frozenset(),
            items_carried=frozenset({"chronicle", "axe"}),
            inv_slots_used=1,  # Chronicle 1 slot (axe equipped)
            effective_run_speed=1.65,
            setup_train_min=35.0,
            setup_gp=15_000,
            summary="Chronicle (Champions' Guild, 150 GP) + Waka Canoes (WC 57, Lumby/Champs/Barb/Edge)",
        ),
        TravelProfile(
            profile_id="f2p_magic_runes",
            name="F2P Magic 37 (Air Staff + Runes + Chronicle)",
            f2p_eligible=True,
            members_allowed=False,
            magic_lvl=37,
            wc_lvl=42,
            quests_done=frozenset({"witchs_potion", "imp_catcher"}),
            items_carried=frozenset({"air_staff_runes", "chronicle", "axe"}),
            inv_slots_used=5,  # Law + Fire + Earth + Water + Chronicle (Air staff equipped)
            effective_run_speed=1.68,
            setup_train_min=65.5,
            setup_gp=110_000,
            summary="Varrock/Lumbridge/Falador spells (Magic 37) + Chronicle + Canoes",
        ),
        TravelProfile(
            profile_id="p2p_tabs_only",
            name="P2P Teleport Tablets (0 Magic, 5 tabs)",
            f2p_eligible=False,
            members_allowed=True,
            magic_lvl=1,
            wc_lvl=1,
            quests_done=frozenset({"plague_city"}),
            items_carried=frozenset({"tab_varrock", "tab_lumbridge", "tab_falador", "tab_camelot", "tab_ardougne"}),
            inv_slots_used=5,
            effective_run_speed=1.85,
            setup_train_min=12.0,  # Plague City for Ardougne tab
            setup_gp=5_000,
            summary="5 city teleport tablets (~500-650 GP/trip, 0 Magic req, 5 inv slots)",
        ),
        TravelProfile(
            profile_id="p2p_jewellery_kit",
            name="P2P Jewellery Kit (0 Magic, 4 rings/amulets)",
            f2p_eligible=False,
            members_allowed=True,
            magic_lvl=1,
            wc_lvl=1,
            quests_done=frozenset(),
            items_carried=frozenset({"glory", "dueling", "games_neck", "wealth", "chronicle"}),
            inv_slots_used=5,  # Glory, Dueling, Games, Wealth, Chronicle
            effective_run_speed=1.85,
            setup_train_min=3.0,  # Buy kit at GE
            setup_gp=45_000,
            summary="Glory + Dueling + Games Neck + Ring of Wealth + Chronicle (16 hubs, ~95 GP/trip)",
        ),
        TravelProfile(
            profile_id="p2p_rune_pouch_quests",
            name="P2P Magic 51 + Rune Pouch + Quest Networks",
            f2p_eligible=False,
            members_allowed=True,
            magic_lvl=51,
            wc_lvl=57,
            quests_done=frozenset({
                "witchs_potion", "imp_catcher", "plague_city",
                "tree_gnome_village", "fairytale_ii_partial", "grand_tree", "bone_voyage",
            }),
            items_carried=frozenset({"rune_pouch_steam_dust_law", "glory", "dramen_staff", "digsite_pendant"}),
            inv_slots_used=3,  # Rune Pouch (1) + Glory (1) + Dramen Staff/Pendant (1, other worn)
            effective_run_speed=1.92,
            setup_train_min=260.0,  # Magic 51 + Plague City + TGV + Fairytale II partial + Grand Tree
            setup_gp=520_000,
            summary="Rune Pouch (Dust+Law+Steam = 1 slot) + Glory + Fairy Rings + Spirit Trees + Gliders",
        ),
        TravelProfile(
            profile_id="p2p_w330_house_tab",
            name="P2P W330 PoH House Tab (1 slot, 0 Magic)",
            f2p_eligible=False,
            members_allowed=True,
            magic_lvl=1,
            wc_lvl=1,
            quests_done=frozenset({"tree_gnome_village", "fairytale_ii_partial", "bone_voyage"}),
            items_carried=frozenset({"w330_house_tab", "dramen_staff"}),
            inv_slots_used=1,  # Just House Tabs! (Dramen worn or Lumby Elite; 2 if carried)
            effective_run_speed=2.00,  # Ornate Rejuvenation Pool keeps run energy at 100%
            setup_train_min=62.0,  # TGV + Fairytale II partial (0 Magic required!)
            setup_gp=25_000,
            summary="1 inv slot -> W330 PoH Nexus + Ornate Pool + Jewellery Box + Fairy Ring + Spirit Tree",
        ),
    )


# =============================================================================
# Graph Construction & Sub-Millisecond Dijkstra Router
# =============================================================================


class TravelGraph:
    """Weighted multi-modal OSRS travel graph with sub-millisecond Dijkstra solver."""

    def __init__(self, overland_tiles: Optional[Mapping[Tuple[str, str], int]] = None) -> None:
        self.hubs: Dict[str, TravelHub] = dict(HUBS)
        self.overland_tiles: Dict[Tuple[str, str], int] = dict(overland_tiles or {})
        self.edges: List[TravelEdge] = []
        self._adj: Dict[str, List[TravelEdge]] = {hid: [] for hid in self.hubs}
        self._global_edges: List[TravelEdge] = []
        self._build_edges()

    def _add(self, edge: TravelEdge) -> None:
        self.edges.append(edge)
        if edge.src == "*":
            self._global_edges.append(edge)
        else:
            self._adj[edge.src].append(edge)

    def _add_bidir(
        self,
        a: str,
        b: str,
        kind: str,
        label: str,
        tick_cost: float,
        *,
        gp_cost: int = 0,
        members_only: bool = False,
        req_wc: int = 0,
        req_quest: Optional[str] = None,
        requires_item: Optional[str] = None,
    ) -> None:
        self._add(
            TravelEdge(a, b, kind, label, tick_cost, gp_cost, 0.0, members_only, 0, req_wc, req_quest, requires_item)
        )
        self._add(
            TravelEdge(b, a, kind, label, tick_cost, gp_cost, 0.0, members_only, 0, req_wc, req_quest, requires_item)
        )

    def _corridor_tiles(self, a: str, b: str, detour: float) -> int:
        if (a, b) in self.overland_tiles:
            return self.overland_tiles[(a, b)]
        if (b, a) in self.overland_tiles:
            return self.overland_tiles[(b, a)]
        ha, hb = self.hubs[a], self.hubs[b]
        cheb = max(abs(ha.x - hb.x), abs(ha.y - hb.y))
        return max(8, int(round(cheb * detour)))

    def _build_edges(self) -> None:
        # 1. Overland walk/run corridors (tick_cost stores raw tile distance; divided by run speed at query time)
        for a, b, detour in OVERLAND_CORRIDORS:
            tiles = self._corridor_tiles(a, b, detour)
            members = self.hubs[a].members or self.hubs[b].members
            self._add_bidir(a, b, "walk_run", f"run {a}<->{b} ({tiles}t)", float(tiles), members_only=members)

        # 2. Al Kharid toll gate (F2P)
        self._add_bidir("lumbridge", "al_kharid", "gate", "Al Kharid toll gate", 28.0, gp_cost=10, members_only=False)

        # 3. F2P Ships & Ferries
        self._add_bidir("port_sarim", "karamja", "ship_ferry", "Port Sarim <-> Karamja ship", 22.0, gp_cost=30, members_only=False)
        self._add_bidir("port_sarim", "corsair_cove", "ship_ferry", "Corsair Cove ship", 24.0, gp_cost=0, members_only=False)
        self._add_bidir("varrock", "fossil_island", "ship_ferry", "Digsite Barge -> Fossil Island", 35.0, gp_cost=0, members_only=True, req_quest="bone_voyage")

        # 4. P2P Charter Ships
        charter_ports = ("port_sarim", "catherby", "karamja", "corsair_cove", "ardougne")
        for i, p1 in enumerate(charter_ports):
            for p2 in charter_ports[i + 1:]:
                self._add_bidir(p1, p2, "charter_ship", f"Charter {p1}<->{p2}", 22.0, gp_cost=1100, members_only=True)

        # 5. F2P Canoes along River Lum (Lumbridge -> Champions' Guild -> Barbarian Village -> Edgeville)
        canoe_stops = (
            ("lumbridge", "champions_guild", 12, 20.0),
            ("lumbridge", "barbarian_village", 27, 24.0),
            ("lumbridge", "edgeville", 42, 28.0),
            ("champions_guild", "barbarian_village", 12, 18.0),
            ("champions_guild", "edgeville", 27, 22.0),
            ("barbarian_village", "edgeville", 12, 18.0),
        )
        for src, dst, wc, ticks in canoe_stops:
            self._add_bidir(src, dst, "canoe", f"Canoe {src}<->{dst} (WC {wc})", ticks, req_wc=wc, requires_item="axe")

        # 6. Global Cooldown Teleports (free!)
        self._add(TravelEdge("*", "lumbridge", "home_teleport", "Home Teleport", 18.0, gp_cost=0, cooldown_s=1800.0))
        self._add(TravelEdge("*", "ferox_enclave", "minigame_teleport", "Minigame Tele (Ferox/Clan Wars)", 18.0, gp_cost=0, cooldown_s=1200.0))
        self._add(TravelEdge("*", "castle_wars", "minigame_teleport", "Minigame Tele (Castle Wars)", 18.0, gp_cost=0, cooldown_s=1200.0))
        self._add(TravelEdge("*", "burthorpe", "minigame_teleport", "Minigame Tele (Burthorpe)", 18.0, gp_cost=0, cooldown_s=1200.0, members_only=True))

        # 7. F2P Chronicle (0 Magic req, 150 GP/charge, 1 inv slot)
        self._add(TravelEdge("*", "champions_guild", "chronicle", "Chronicle -> Champions' Guild", 5.0, gp_cost=150, requires_item="chronicle"))

        # 8. F2P & P2P Standard Magic Teleports (Air staff + runes OR Rune Pouch)
        spell_defs = (
            ("varrock", "Varrock Teleport", 25, 140, False, None),
            ("lumbridge", "Lumbridge Teleport", 31, 140, False, None),
            ("falador", "Falador Teleport", 37, 140, False, None),
            ("camelot", "Camelot Teleport", 45, 140, True, None),
            ("ardougne", "Ardougne Teleport", 51, 270, True, "plague_city"),
        )
        for dst, label, req_m, gp, mem, rq in spell_defs:
            if not mem:
                self._add(TravelEdge("*", dst, "magic_spell", label, 5.0, gp_cost=gp, members_only=False, req_magic=req_m, req_quest=rq, requires_item="air_staff_runes"))
            self._add(TravelEdge("*", dst, "magic_spell", f"{label} (Rune Pouch)", 5.0, gp_cost=gp, members_only=True, req_magic=req_m, req_quest=rq, requires_item="rune_pouch_steam_dust_law"))

        # 9. P2P Teleport Tablets (0 Magic req!)
        tab_defs = (
            ("varrock", "tab_varrock", 500, None),
            ("lumbridge", "tab_lumbridge", 500, None),
            ("falador", "tab_falador", 550, None),
            ("camelot", "tab_camelot", 550, None),
            ("ardougne", "tab_ardougne", 650, "plague_city"),
        )
        for dst, item_key, gp, rq in tab_defs:
            self._add(TravelEdge("*", dst, "teleport_tab", f"{dst.title()} Tab", 5.0, gp_cost=gp, members_only=True, req_quest=rq, requires_item=item_key))

        # 10. P2P Jewellery (0 Magic req, rechargeable)
        for dst in ("edgeville", "karamja", "draynor", "al_kharid"):
            self._add(TravelEdge("*", dst, "jewellery", f"Glory -> {dst}", 5.0, gp_cost=40, members_only=True, requires_item="glory"))
        for dst in ("ferox_enclave", "castle_wars", "al_kharid"):
            self._add(TravelEdge("*", dst, "jewellery", f"Dueling -> {dst}", 5.0, gp_cost=110, members_only=True, requires_item="dueling"))
        for dst in ("burthorpe", "barbarian_village", "lumbridge_swamp"):
            self._add(TravelEdge("*", dst, "jewellery", f"Games Neck -> {dst}", 5.0, gp_cost=120, members_only=True, requires_item="games_neck"))
        for dst in ("grand_exchange", "falador"):
            self._add(TravelEdge("*", dst, "jewellery", f"Ring of Wealth -> {dst}", 5.0, gp_cost=150, members_only=True, requires_item="wealth"))
        self._add(TravelEdge("*", "fossil_island", "jewellery", "Digsite Pendant -> Fossil Island", 6.0, gp_cost=200, members_only=True, req_quest="bone_voyage", requires_item="digsite_pendant"))

        # 11. W330 PoH House Tab Hub (1 inv slot, 0 Magic req -> Nexus + Jewellery Box + Fairy Ring + Spirit Tree!)
        self._add(TravelEdge("*", "poh_w330", "w330_house_tab", "House Tab -> W330 Host PoH", 13.0, gp_cost=600, members_only=True, requires_item="w330_house_tab"))
        self._add(TravelEdge("poh_w330", "rimmington", "w330_poh_exit", "Exit Rimmington Portal", 4.0, members_only=True))
        # PoH Portal Nexus destinations (zero Magic req for guest!)
        for dst in ("varrock", "grand_exchange", "lumbridge", "falador", "camelot", "catherby", "ardougne", "yanille", "canifis"):
            self._add(TravelEdge("poh_w330", dst, "w330_nexus", f"W330 Nexus -> {dst}", 5.0, members_only=True))
        # PoH Ornate Jewellery Box
        for dst in ("edgeville", "draynor", "al_kharid", "karamja", "ferox_enclave", "castle_wars", "burthorpe", "barbarian_village"):
            self._add(TravelEdge("poh_w330", dst, "w330_jbox", f"W330 Ornate JBox -> {dst}", 5.0, members_only=True))
        # PoH Digsite Pendant mounted
        self._add(TravelEdge("poh_w330", "fossil_island", "w330_mounted", "W330 Mounted Digsite Pendant", 6.0, members_only=True, req_quest="bone_voyage"))
        # PoH Fairy Ring & Spirit Tree
        self._add(TravelEdge("poh_w330", "zanaris", "fairy_ring", "W330 PoH Fairy Ring", 6.0, members_only=True, req_quest="fairytale_ii_partial", requires_item="dramen_staff"))
        for dst in ("gnome_stronghold", "tree_gnome_village", "grand_exchange"):
            self._add(TravelEdge("poh_w330", dst, "spirit_tree", f"W330 PoH Spirit Tree -> {dst}", 6.0, members_only=True, req_quest="tree_gnome_village"))

        # 12. Quest Travel Networks (Spirit Trees, Fairy Rings, Gnome Gliders)
        spirit_hubs = ("grand_exchange", "gnome_stronghold", "tree_gnome_village", "ardougne")
        for i, s1 in enumerate(spirit_hubs):
            for s2 in spirit_hubs[i + 1:]:
                self._add_bidir(s1, s2, "spirit_tree", f"Spirit Tree {s1}<->{s2}", 9.0, members_only=True, req_quest="tree_gnome_village")

        fairy_hubs = ("wizards_tower", "edgeville", "canifis", "ardougne", "yanille", "karamja", "shilo_village", "fossil_island", "tree_gnome_village")
        for fh in fairy_hubs:
            self._add_bidir("zanaris", fh, "fairy_ring", f"Fairy Ring <-> {fh}", 8.0, members_only=True, req_quest="fairytale_ii_partial", requires_item="dramen_staff")

        glider_hubs = ("gnome_stronghold", "al_kharid", "karamja", "varrock", "yanille")
        for i, g1 in enumerate(glider_hubs):
            for g2 in glider_hubs[i + 1:]:
                self._add_bidir(g1, g2, "gnome_glider", f"Gnome Glider {g1}<->{g2}", 10.0, members_only=True, req_quest="grand_tree")

    def _edge_allowed(
        self,
        edge: TravelEdge,
        profile: TravelProfile,
        cooldowns_ready: Optional[Mapping[str, bool]] = None,
    ) -> bool:
        if edge.members_only and not profile.members_allowed:
            return False
        if edge.req_magic > profile.magic_lvl:
            return False
        if edge.req_wc > profile.wc_lvl:
            return False
        if edge.req_quest is not None and edge.req_quest not in profile.quests_done:
            return False
        if edge.requires_item is not None and edge.requires_item not in profile.items_carried:
            return False
        if edge.cooldown_s > 0.0 and cooldowns_ready is not None:
            if not cooldowns_ready.get(edge.kind, True):
                return False
        return True

    def query_route(
        self,
        origin: str,
        dest: str,
        profile: TravelProfile,
        *,
        cooldowns_ready: Optional[Mapping[str, bool]] = None,
    ) -> Dict[str, Any]:
        """Sub-millisecond Dijkstra shortest-time route between two hubs under ``profile``."""
        if origin not in self.hubs or dest not in self.hubs:
            raise KeyError(f"Unknown hub: origin={origin!r}, dest={dest!r}")
        if origin == dest:
            return {
                "found": True,
                "origin": origin,
                "dest": dest,
                "ticks": 0.0,
                "seconds": 0.0,
                "gp_cost": 0,
                "hops": [],
                "used_cooldown_kinds": [],
            }

        speed = max(0.5, float(profile.effective_run_speed))
        # Filter allowed global teleports once per query (very fast: <= 30 edges)
        allowed_globals = [
            e for e in self._global_edges if self._edge_allowed(e, profile, cooldowns_ready)
        ]

        dist: Dict[str, float] = {origin: 0.0}
        prev: Dict[str, Tuple[str, TravelEdge]] = {}
        pq: List[Tuple[float, str]] = [(0.0, origin)]

        while pq:
            d_cur, u = heapq.heappop(pq)
            if d_cur > dist.get(u, 1e18):
                continue
            if u == dest:
                break

            # Local outgoing edges
            for e in self._adj[u]:
                if not self._edge_allowed(e, profile, cooldowns_ready):
                    continue
                w = (e.tick_cost / speed) if e.kind == "walk_run" else e.tick_cost
                nd = d_cur + w
                if nd < dist.get(e.dst, 1e18):
                    dist[e.dst] = nd
                    prev[e.dst] = (u, e)
                    heapq.heappush(pq, (nd, e.dst))

            # Global teleports (only useful from origin or non-PoH nodes to avoid silly loops)
            if u == origin:
                for e in allowed_globals:
                    if e.dst == u:
                        continue
                    nd = d_cur + e.tick_cost
                    if nd < dist.get(e.dst, 1e18):
                        dist[e.dst] = nd
                        prev[e.dst] = (u, e)
                        heapq.heappush(pq, (nd, e.dst))

        if dest not in dist:
            return {
                "found": False,
                "origin": origin,
                "dest": dest,
                "ticks": math.inf,
                "seconds": math.inf,
                "gp_cost": 0,
                "hops": [],
                "used_cooldown_kinds": [],
            }

        hops: List[Dict[str, Any]] = []
        gp_total = 0
        used_cd: List[str] = []
        cur = dest
        while cur != origin:
            p_node, edge = prev[cur]
            w = (edge.tick_cost / speed) if edge.kind == "walk_run" else edge.tick_cost
            hops.append({
                "from": p_node,
                "to": cur,
                "kind": edge.kind,
                "label": edge.label,
                "ticks": round(w, 2),
                "seconds": round(w * TICK_SECONDS, 2),
                "gp_cost": edge.gp_cost,
            })
            gp_total += edge.gp_cost
            if edge.cooldown_s > 0.0:
                used_cd.append(edge.kind)
            cur = p_node
        hops.reverse()

        tot_ticks = dist[dest]
        return {
            "found": True,
            "origin": origin,
            "dest": dest,
            "ticks": round(tot_ticks, 2),
            "seconds": round(tot_ticks * TICK_SECONDS, 2),
            "gp_cost": gp_total,
            "hops": hops,
            "used_cooldown_kinds": used_cd,
        }


def load_atlas_corridor_tiles(db_path: Optional[Union[str, Path]] = None) -> Dict[Tuple[str, str], int]:
    """Optionally measure exact collision-valid overland corridor lengths from Atlas SQLite."""
    if db_path is None:
        return {}
    from .movement_bench import AtlasCollisionGrid

    grid = AtlasCollisionGrid(db_path)
    measured: Dict[Tuple[str, str], int] = {}
    try:
        for a, b in ATLAS_MEASURED_CORRIDORS:
            ha, hb = HUBS[a], HUBS[b]
            path = grid.find_path((ha.x, ha.y), (hb.x, hb.y), plane=0)
            if path:
                measured[(a, b)] = len(path)
    finally:
        grid.close()
    return measured


# =============================================================================
# Workload Generators & Profile Benchmarking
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


def _generate_f2p_legs(n_legs: int = 100, seed: int = 42) -> List[Tuple[str, str]]:
    """Generate representative F2P Quest + Skilling campaign leg sequence."""
    rng = random.Random(seed)
    # Weighted hub sampling matching real F2P quests & skilling traffic
    weights = {
        "lumbridge": 16, "varrock": 16, "grand_exchange": 14, "falador": 12,
        "draynor": 10, "port_sarim": 8, "wizards_tower": 6, "al_kharid": 6,
        "edgeville": 6, "barbarian_village": 5, "champions_guild": 5,
        "rimmington": 4, "lumbridge_swamp": 4, "karamja": 4, "corsair_cove": 2,
    }
    hubs = list(weights.keys())
    w_vals = [weights[h] for h in hubs]
    legs: List[Tuple[str, str]] = []
    cur = "lumbridge"
    for _ in range(n_legs):
        nxt = rng.choices(hubs, weights=w_vals, k=1)[0]
        while nxt == cur:
            nxt = rng.choices(hubs, weights=w_vals, k=1)[0]
        legs.append((cur, nxt))
        cur = nxt
    return legs


def _generate_p2p_legs(n_legs: int = 400, seed: int = 1337) -> List[Tuple[str, str]]:
    """Generate representative P2P Quest Cape + Early Maxing global leg sequence."""
    rng = random.Random(seed)
    weights = {
        "grand_exchange": 14, "varrock": 10, "lumbridge": 8, "falador": 9,
        "ardougne": 12, "camelot": 9, "seers_village": 7, "catherby": 7,
        "gnome_stronghold": 8, "tree_gnome_village": 6, "yanille": 6,
        "canifis": 8, "edgeville": 8, "draynor": 6, "burthorpe": 6,
        "al_kharid": 6, "karamja": 5, "shilo_village": 5, "fossil_island": 7,
        "ferox_enclave": 6, "castle_wars": 5, "port_sarim": 5, "rimmington": 4,
        "wizards_tower": 4,
    }
    hubs = list(weights.keys())
    w_vals = [weights[h] for h in hubs]
    legs: List[Tuple[str, str]] = []
    cur = "lumbridge"
    for _ in range(n_legs):
        nxt = rng.choices(hubs, weights=w_vals, k=1)[0]
        while nxt == cur:
            nxt = rng.choices(hubs, weights=w_vals, k=1)[0]
        legs.append((cur, nxt))
        cur = nxt
    return legs


def _evaluate_profile_on_workload(
    graph: TravelGraph,
    profile: TravelProfile,
    legs: Sequence[Tuple[str, str]],
    *,
    baseline_total_s: Optional[float] = None,
    dwell_between_legs_s: float = 240.0,
) -> Dict[str, Any]:
    """Evaluate a profile across a leg sequence with real Home/Minigame cooldown tracking."""
    home_ready_at = 0.0
    minigame_ready_at = 0.0
    sim_clock_s = 0.0

    total_travel_s = 0.0
    total_gp = 0
    unreached = 0
    query_ms_samples: List[float] = []
    mode_counts: Dict[str, int] = {}

    for origin, dest in legs:
        # For F2P profiles evaluated on P2P workload, allow overland fallback to mainland hubs
        # while marking unreachable island P2P hubs with realistic walk+charter penalty
        cd_ready = {
            "home_teleport": sim_clock_s >= home_ready_at,
            "minigame_teleport": sim_clock_s >= minigame_ready_at,
        }
        t0 = time.perf_counter()
        rt = graph.query_route(origin, dest, profile, cooldowns_ready=cd_ready)
        query_ms_samples.append((time.perf_counter() - t0) * 1000.0)

        if not rt["found"]:
            # Unreachable P2P-gated destination for an F2P profile -> fallback straight-line run estimate
            unreached += 1
            ha, hb = graph.hubs[origin], graph.hubs[dest]
            fallback_tiles = max(40, int(round(max(abs(ha.x - hb.x), abs(ha.y - hb.y)) * 1.35)))
            leg_s = (fallback_tiles / profile.effective_run_speed) * TICK_SECONDS
            leg_gp = 0
        else:
            leg_s = float(rt["seconds"])
            leg_gp = int(rt["gp_cost"])
            for cd_kind in rt["used_cooldown_kinds"]:
                if cd_kind == "home_teleport":
                    home_ready_at = sim_clock_s + 1800.0
                elif cd_kind == "minigame_teleport":
                    minigame_ready_at = sim_clock_s + 1200.0
            for hop in rt["hops"]:
                k = str(hop["kind"])
                mode_counts[k] = mode_counts.get(k, 0) + 1

        total_travel_s += leg_s
        total_gp += leg_gp
        sim_clock_s += leg_s + dwell_between_legs_s

    n = max(1, len(legs))
    total_min = total_travel_s / 60.0
    avg_leg_s = total_travel_s / float(n)
    base_s = total_travel_s if baseline_total_s is None else float(baseline_total_s)
    saved_s = max(0.0, base_s - total_travel_s)
    saved_min = saved_s / 60.0
    saved_per_trip_s = saved_s / float(n)
    gp_per_min_saved = (float(total_gp) / saved_min) if saved_min > 0.01 else 0.0
    net_saved_min = saved_min - profile.setup_train_min
    if profile.setup_train_min <= 0.0:
        breakeven_trips: Optional[int] = 0
    elif saved_per_trip_s > 0.01:
        breakeven_trips = int(math.ceil((profile.setup_train_min * 60.0) / saved_per_trip_s))
    else:
        breakeven_trips = None

    return {
        "profile_id": profile.profile_id,
        "name": profile.name,
        "f2p_eligible": profile.f2p_eligible,
        "legs": len(legs),
        "unreachable_fallback_legs": unreached,
        "total_travel_min": round(total_min, 2),
        "avg_leg_s": round(avg_leg_s, 2),
        "time_saved_min": round(saved_min, 2),
        "avg_saved_per_trip_s": round(saved_per_trip_s, 2),
        "inv_slots_used": profile.inv_slots_used,
        "gp_spent": int(total_gp),
        "gp_per_trip": round(total_gp / float(n), 1),
        "gp_per_min_saved": round(gp_per_min_saved, 1),
        "setup_train_min": round(profile.setup_train_min, 1),
        "setup_gp": profile.setup_gp,
        "net_time_saved_min": round(net_saved_min, 2),
        "breakeven_trips": breakeven_trips,
        "dijkstra_p50_ms": round(_percentile(query_ms_samples, 50.0), 4),
        "dijkstra_p95_ms": round(_percentile(query_ms_samples, 95.0), 4),
        "dijkstra_max_ms": round(max(query_ms_samples) if query_ms_samples else 0.0, 4),
        "top_modes": sorted(mode_counts.items(), key=lambda kv: kv[1], reverse=True)[:5],
    }


# =============================================================================
# Magic Power-Training & Quest Unlock Payback Calculator
# =============================================================================


def compute_magic_and_quest_payback(
    graph: TravelGraph,
    f2p_legs: Sequence[Tuple[str, str]],
    p2p_legs: Sequence[Tuple[str, str]],
) -> Dict[str, Any]:
    """Compute exact Magic power-train & Quest/PoH unlock break-even tables."""
    # Exact quest Magic XP jumps (F2P): Witch's Potion (325) + Imp Catcher (875) = 1,200 XP (Lvl 10)
    witchs_potion_xp = 325
    imp_catcher_xp = 875
    quest_jump_xp = witchs_potion_xp + imp_catcher_xp  # 1,200 XP
    quest_jump_min = 6.5  # ~2.5m Witch's Potion + ~4.0m Imp Catcher (GE beads)
    quest_jump_gp = 6_000

    # Measure actual avg seconds saved per leg for each Magic tier on F2P/P2P workloads
    base_f2p_prof = TravelProfile(
        "tmp_base_f2p", "base", True, False, 1, 1, frozenset(), frozenset(), 0, 1.60, 0.0, 0, ""
    )
    base_f2p_eval = _evaluate_profile_on_workload(graph, base_f2p_prof, f2p_legs)
    base_f2p_s = base_f2p_eval["total_travel_min"] * 60.0

    base_p2p_walk = TravelProfile(
        "tmp_base_p2p", "base", False, True, 1, 1, frozenset(), frozenset(), 0, 1.80, 0.0, 0, ""
    )
    base_p2p_eval = _evaluate_profile_on_workload(graph, base_p2p_walk, p2p_legs)
    base_p2p_s = base_p2p_eval["total_travel_min"] * 60.0

    # Piecewise realistic Magic XP/hr and GP/XP training rates
    # 1->13 Air/Water Strike on chickens/goblins (~5.2k/hr with misses/respawns, 2.5 gp/xp),
    # 13->25 Fire Strike (~20k/hr, 2.8 gp/xp), 25->37 Varrock Tele / Crumble Undead (~35k/hr, 4.0 gp/xp),
    # 37->45 Falador Tele (~46k/hr, 4.2 gp/xp), 45->51 Camelot Tele (~55.5k/hr, 4.3 gp/xp)
    magic_brackets = (
        (1, 13, 5_200.0, 2.5),
        (13, 25, 20_000.0, 2.8),
        (25, 37, 35_000.0, 4.0),
        (37, 45, 46_000.0, 4.2),
        (45, 51, 55_500.0, 4.3),
    )

    def _train_magic_cost(target_lvl: int, with_quests: bool) -> Tuple[float, int, int]:
        target_xp = level_to_xp(target_lvl)
        cur_xp = float(quest_jump_xp if with_quests else 0)
        minutes = quest_jump_min if with_quests else 0.0
        gp = float(quest_jump_gp if with_quests else 0)
        for lo_l, hi_l, xp_hr, gp_per_xp in magic_brackets:
            lo_xp = float(level_to_xp(lo_l))
            hi_xp = float(level_to_xp(hi_l))
            seg_lo = max(cur_xp, lo_xp)
            seg_hi = min(float(target_xp), hi_xp)
            if seg_hi > seg_lo:
                seg_xp = seg_hi - seg_lo
                minutes += (seg_xp / xp_hr) * 60.0
                gp += seg_xp * gp_per_xp
        return round(minutes, 1), int(round(gp)), target_xp

    magic_milestones = (
        (25, "Varrock Teleport", False, "f2p"),
        (31, "Lumbridge Teleport", False, "f2p"),
        (37, "Falador Teleport", False, "f2p"),
        (45, "Camelot Teleport", True, "p2p"),
        (51, "Ardougne Teleport (+Plague City)", True, "p2p"),
    )

    magic_table: List[Dict[str, Any]] = []
    for lvl, unlock_name, is_p2p, wl_kind in magic_milestones:
        min_q, gp_q, xp_req = _train_magic_cost(lvl, with_quests=True)
        min_noq, gp_noq, _ = _train_magic_cost(lvl, with_quests=False)
        extra_quest_min = 12.0 if lvl == 51 else 0.0  # Plague City for Ardougne
        total_min_q = round(min_q + extra_quest_min, 1)
        total_min_noq = round(min_noq + extra_quest_min, 1)

        if wl_kind == "f2p":
            prof = TravelProfile(
                f"tmp_m{lvl}", unlock_name, True, False, lvl, 1,
                frozenset(), frozenset({"air_staff_runes"}), 4, 1.60, total_min_q, gp_q, "",
            )
            ev = _evaluate_profile_on_workload(graph, prof, f2p_legs, baseline_total_s=base_f2p_s)
        else:
            q_set = frozenset({"plague_city"}) if lvl >= 51 else frozenset()
            prof = TravelProfile(
                f"tmp_m{lvl}", unlock_name, False, True, lvl, 1,
                q_set, frozenset({"rune_pouch_steam_dust_law"}), 1, 1.80, total_min_q, gp_q, "",
            )
            ev = _evaluate_profile_on_workload(graph, prof, p2p_legs, baseline_total_s=base_p2p_s)

        saved_s_trip = max(0.1, float(ev["avg_saved_per_trip_s"]))
        be_trips_q = int(math.ceil((total_min_q * 60.0) / saved_s_trip))
        be_trips_noq = int(math.ceil((total_min_noq * 60.0) / saved_s_trip))
        # Assume ~12 active travel legs per hour of questing/skilling
        be_play_hrs_q = round(be_trips_q / 12.0, 1)

        magic_table.append({
            "target_magic_lvl": lvl,
            "unlock": unlock_name,
            "xp_required": xp_req,
            "workload": wl_kind,
            "train_min_with_quests": total_min_q,
            "train_min_without_quests": total_min_noq,
            "quest_shortcut_saved_min": round(total_min_noq - total_min_q, 1),
            "gp_cost_with_quests": gp_q,
            "gp_cost_without_quests": gp_noq,
            "avg_saved_per_trip_s": round(saved_s_trip, 2),
            "breakeven_trips_with_quests": be_trips_q,
            "breakeven_trips_without_quests": be_trips_noq,
            "breakeven_play_hours_with_quests": be_play_hrs_q,
        })

    # Quest & PoH unlock payback table (measured directly against P2P overland baseline)
    quest_unlock_specs = (
        (
            "witchs_potion_imp_catcher",
            "Witch's Potion + Imp Catcher (F2P Magic 1->10 jump)",
            6.5,
            6_000,
            "f2p_magic_shortcut",
            frozenset(),
            frozenset(),
        ),
        (
            "tree_gnome_village",
            "Tree Gnome Village (Spirit Trees: GE/Stronghold/TGV/Ardy)",
            18.0,
            2_000,
            "p2p_network",
            frozenset({"tree_gnome_village"}),
            frozenset(),
        ),
        (
            "fairytale_ii_partial",
            "Fairytale I + II partial (All Fairy Rings)",
            42.0,
            10_000,
            "p2p_network",
            frozenset({"fairytale_ii_partial"}),
            frozenset({"dramen_staff"}),
        ),
        (
            "grand_tree",
            "The Grand Tree (Gnome Gliders)",
            25.0,
            3_000,
            "p2p_network",
            frozenset({"grand_tree"}),
            frozenset(),
        ),
        (
            "plague_city",
            "Plague City (Ardougne Teleport / Tab unlock)",
            12.0,
            2_000,
            "p2p_network",
            frozenset({"plague_city"}),
            frozenset({"tab_ardougne"}),
        ),
        (
            "w330_poh_jewellery",
            "W330 PoH House Tab + Jewellery Kit (0 Magic, 1-5 slots)",
            2.0,
            30_000,
            "p2p_network",
            frozenset(),
            frozenset({"w330_house_tab"}),
        ),
    )

    quest_payback: List[Dict[str, Any]] = []
    for qid, label, setup_min, setup_gp, kind, qset, items in quest_unlock_specs:
        if kind == "f2p_magic_shortcut":
            saved_m = round(magic_table[0]["quest_shortcut_saved_min"], 1)
            quest_payback.append({
                "unlock_id": qid,
                "name": label,
                "setup_min": setup_min,
                "setup_gp": setup_gp,
                "avg_saved_per_trip_s": None,
                "total_saved_on_workload_min": saved_m,
                "breakeven_trips": 0,
                "notes": f"Immediate +1,200 Magic XP (Lvl 1->10) & 2 QP; cuts 1->25 Magic training by {saved_m:.1f} min",
            })
            continue
        prof = TravelProfile(
            f"tmp_{qid}", label, False, True, 1, 1, qset, items, max(1, len(items)), 1.80, setup_min, setup_gp, ""
        )
        ev = _evaluate_profile_on_workload(graph, prof, p2p_legs, baseline_total_s=base_p2p_s)
        saved_s_trip = float(ev["avg_saved_per_trip_s"])
        be_trips = int(math.ceil((setup_min * 60.0) / saved_s_trip)) if saved_s_trip > 0.01 else None
        quest_payback.append({
            "unlock_id": qid,
            "name": label,
            "setup_min": setup_min,
            "setup_gp": setup_gp,
            "avg_saved_per_trip_s": round(saved_s_trip, 2),
            "total_saved_on_workload_min": ev["time_saved_min"],
            "breakeven_trips": be_trips,
            "net_saved_400_legs_min": round(ev["time_saved_min"] - setup_min, 2),
        })

    return {
        "magic_power_train": magic_table,
        "quest_and_poh_unlocks": quest_payback,
    }


# =============================================================================
# Public Simulation & Verdict Entrypoints
# =============================================================================


def run_travel_simulation(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
    runs: int = 100,
    seed: int = 42,
) -> Dict[str, Any]:
    """Run full multi-modal travel loadout & payback simulation."""
    use_mock = bool(mock or db_path is None)
    measured_tiles = {} if use_mock else load_atlas_corridor_tiles(db_path)
    graph = TravelGraph(overland_tiles=measured_tiles)
    profiles = build_default_profiles()

    # Workload A (100 F2P legs) & Workload B (400 P2P global legs)
    f2p_legs = _generate_f2p_legs(n_legs=100, seed=int(seed))
    p2p_legs = _generate_p2p_legs(n_legs=400, seed=int(seed) + 1000)

    # Evaluate Workload A (baseline = f2p_walk_only)
    wl_a_base = _evaluate_profile_on_workload(graph, profiles[0], f2p_legs)
    wl_a_base_s = wl_a_base["total_travel_min"] * 60.0
    workload_a_rows = [wl_a_base]
    for prof in profiles[1:]:
        workload_a_rows.append(
            _evaluate_profile_on_workload(graph, prof, f2p_legs, baseline_total_s=wl_a_base_s)
        )

    # Evaluate Workload B (baseline = f2p_walk_only overland)
    wl_b_base = _evaluate_profile_on_workload(graph, profiles[0], p2p_legs)
    wl_b_base_s = wl_b_base["total_travel_min"] * 60.0
    workload_b_rows = [wl_b_base]
    for prof in profiles[1:]:
        workload_b_rows.append(
            _evaluate_profile_on_workload(graph, prof, p2p_legs, baseline_total_s=wl_b_base_s)
        )

    # Benchmark sub-millisecond Dijkstra latency across `runs` * 10 random queries
    rng = random.Random(int(seed) + 999)
    bench_profile = profiles[-1]  # Full graph with W330 PoH + Fairy Rings + Spirit Trees
    hub_ids = list(P2P_GLOBAL_HUBS)
    n_bench = max(100, int(runs) * 10)
    bench_ms: List[float] = []
    for _ in range(n_bench):
        o = rng.choice(hub_ids)
        d = rng.choice(hub_ids)
        t0 = time.perf_counter()
        graph.query_route(o, d, bench_profile)
        bench_ms.append((time.perf_counter() - t0) * 1000.0)

    payback = compute_magic_and_quest_payback(graph, f2p_legs, p2p_legs)

    return {
        "schema": TRAVEL_SIM_SCHEMA,
        "mode": "mock" if use_mock else "atlas",
        "hubs_count": len(graph.hubs),
        "edges_count": len(graph.edges),
        "atlas_corridors_measured": measured_tiles_str(measured_tiles),
        "dijkstra_bench": {
            "queries": n_bench,
            "mean_ms": round(sum(bench_ms) / float(len(bench_ms)), 4),
            "p50_ms": round(_percentile(bench_ms, 50.0), 4),
            "p95_ms": round(_percentile(bench_ms, 95.0), 4),
            "max_ms": round(max(bench_ms), 4),
            "sub_1ms_p95": _percentile(bench_ms, 95.0) < 1.0,
        },
        "workload_a_f2p_100_legs": workload_a_rows,
        "workload_b_p2p_400_legs": workload_b_rows,
        "payback": payback,
    }


def measured_tiles_str(measured: Mapping[Tuple[str, str], int]) -> Dict[str, int]:
    return {f"{a}->{b}": int(v) for (a, b), v in measured.items()}


def run_travel_sim_verdict(
    *,
    db_path: Optional[Union[str, Path]] = None,
    mock: bool = False,
    runs: int = 100,
    seed: int = 42,
) -> Dict[str, Any]:
    """Execute ``travel-sim`` and wrap results in a ``freerunescape.twin.v1`` verdict."""
    t0 = time.perf_counter()
    use_mock = bool(mock or db_path is None)

    res = run_travel_simulation(
        db_path=None if use_mock else db_path,
        mock=use_mock,
        runs=int(runs),
        seed=int(seed),
    )

    wl_a = {r["profile_id"]: r for r in res["workload_a_f2p_100_legs"]}
    wl_b = {r["profile_id"]: r for r in res["workload_b_p2p_400_legs"]}

    checks: Dict[str, Any] = {
        "dijkstra_sub_1ms_p95": bool(res["dijkstra_bench"]["sub_1ms_p95"]),
        "seven_profiles_evaluated": len(wl_a) == 7 and len(wl_b) == 7,
        "f2p_magic_beats_walk_only": wl_a["f2p_magic_runes"]["total_travel_min"] < wl_a["f2p_walk_only"]["total_travel_min"],
        "f2p_chronicle_beats_walk_only": wl_a["f2p_chronicle_canoe"]["total_travel_min"] < wl_a["f2p_walk_only"]["total_travel_min"],
        "p2p_w330_beats_walk_and_tabs": (
            wl_b["p2p_w330_house_tab"]["total_travel_min"] < wl_b["f2p_walk_only"]["total_travel_min"]
            and wl_b["p2p_w330_house_tab"]["inv_slots_used"] < wl_b["p2p_tabs_only"]["inv_slots_used"]
        ),
        "p2p_rune_pouch_quests_beats_walk": wl_b["p2p_rune_pouch_quests"]["total_travel_min"] < wl_b["f2p_walk_only"]["total_travel_min"],
        "magic_payback_table_complete": len(res["payback"]["magic_power_train"]) == 5,
        "quest_payback_table_complete": len(res["payback"]["quest_and_poh_unlocks"]) == 6,
    }
    passed = all(bool(v) for v in checks.values())
    diagnostics: List[Dict[str, Any]] = []
    if not passed:
        bad = [k for k, v in checks.items() if not v]
        diagnostics.append({
            "code": "TRAVEL_SIM_CHECK_FAILED",
            "severity": "error",
            "field": ",".join(bad),
            "message": f"Failed travel-sim checks: {', '.join(bad)}",
        })

    return {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "domain": "travel-sim",
        "target": "osrs-twin-v05",
        "workload": f"travel-sim-{'mock' if use_mock else 'openrs2'}-r{int(runs)}",
        "mock_mode": use_mock,
        "pass": passed,
        "reward": 1.0 if passed else -0.5,
        "fault_reason": None if passed else diagnostics[0]["message"],
        "eval_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        "checks": checks,
        "metrics": res,
        "diagnostics": diagnostics,
    }


__all__ = [
    "HUBS",
    "TRAVEL_SIM_SCHEMA",
    "TravelEdge",
    "TravelGraph",
    "TravelHub",
    "TravelProfile",
    "build_default_profiles",
    "compute_magic_and_quest_payback",
    "run_travel_sim_verdict",
    "run_travel_simulation",
]
