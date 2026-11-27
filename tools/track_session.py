#!/usr/bin/env python3
"""Strictly READ-ONLY clean-room OSRS F2P Quest & Engine Coverage Tracker.

Passive telemetry analyzer for manual gameplay in unmodified RuneLite:
- Reads localhost WikiSync WebSocket (127.0.0.1:37767, read-only RFC 6455 client).
- Optionally queries the public cookie-free WikiSync REST snapshot using an in-memory
  transient lookup that is immediately discarded and never logged or written.
- Reads sanitized Dink JSONL webhook traces (read-only).
- Evaluates 8 F2P starter/novice quests, 5 orthogonal engine coverage buckets,
  clean-room melee DPS/max-hit previews, and recommends the single highest-information-gain
  next quest step plus a 1-parameter manual probe.
- Zero gameplay input/automation, zero credential/cookie access, stdlib only.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import math
import os
import re
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMA_VERSION = "freerunescape.quest_copilot.v1"
WIKISYNC_HOST = "127.0.0.1"
WIKISYNC_DEFAULT_PORT = 37767
WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
PUBLIC_WIKISYNC_BASE = "https://sync.runescape.wiki/runelite/player"
PUBLIC_USER_AGENT = "freerunescape-quest-copilot/0.1 (clean-room read-only)"
DEFAULT_RUNS_DIR = Path(os.environ.get("FREERUNESCAPE_RUNS_DIR", "/tmp/freerunescape-runs"))
DEFAULT_DINK_JSONL = DEFAULT_RUNS_DIR / "dink-traces.jsonl"
DEFAULT_PSEUDONYM_SALT = "freerunescape.quest_copilot.v1"

# ---------------------------------------------------------------------------
# Clean-room domain catalogs
# ---------------------------------------------------------------------------

COVERAGE_BUCKETS: Tuple[Dict[str, str], ...] = (
    {
        "id": "movement_world",
        "name": "Movement & World",
        "description": "Movement / run / BFS / doors / planes / teleports",
    },
    {
        "id": "combat_prayer",
        "name": "Combat & Prayer",
        "description": "Melee / ranged / magic / prayer / safespot",
    },
    {
        "id": "skilling_processing",
        "name": "Skilling & Processing",
        "description": "Gathering / processing / cooking / smithing / crafting",
    },
    {
        "id": "dialogue_quests_varbits",
        "name": "Dialogue, Quests & Varbits",
        "description": "Dialogue / quest / puzzle Varbits",
    },
    {
        "id": "economy_banking_ge",
        "name": "Economy, Banking & GE",
        "description": "Banking / shops / GE 2% tax",
    },
)

TRACKED_F2P_QUESTS: Tuple[Dict[str, Any], ...] = (
    {
        "name": "Cook's Assistant",
        "qp": 1,
        "varp_or_varbit": "varp:29",
        "buckets": ("movement_world", "skilling_processing", "dialogue_quests_varbits"),
        "clue_items": {
            1927: {
                "name": "Bucket of milk",
                "inferred_active": False,
                "stage_hint": "Ingredient collected: Bucket of milk",
                "next_step": "Gather Egg + Pot of flour (Mill Lane Mill) and deliver all three to the Lumbridge Cook.",
            },
            1933: {
                "name": "Pot of flour",
                "inferred_active": False,
                "stage_hint": "Ingredient collected: Pot of flour",
                "next_step": "Gather Egg + Bucket of milk and deliver all three to the Lumbridge Cook.",
            },
            1944: {
                "name": "Egg",
                "inferred_active": False,
                "stage_hint": "Ingredient collected: Egg",
                "next_step": "Gather Bucket of milk + Pot of flour and deliver all three to the Lumbridge Cook.",
            },
        },
        "steps_hint": (
            "Speak to the Cook in Lumbridge Castle kitchen; collect an Egg, Bucket of milk, "
            "and Pot of flour (mill wheat on plane 2 of Mill Lane Mill), then return to the Cook."
        ),
        "skill_reqs": {},
    },
    {
        "name": "X Marks the Spot",
        "qp": 1,
        "varp_or_varbit": "varbit:8063",
        "buckets": ("movement_world", "dialogue_quests_varbits"),
        "clue_items": {
            23067: {
                "name": "Treasure scroll",
                "inferred_active": True,
                "stage_hint": "Clue 1-3: Treasure scroll active in Lumbridge/Draynor",
                "next_step": (
                    "Follow the Treasure scroll dig spots (Bob's Axes -> Lumbridge Castle kitchen garden "
                    "-> Draynor Jail -> Draynor Pig Pen) with a Spade."
                ),
            },
            23068: {
                "name": "Treasure scroll",
                "inferred_active": True,
                "stage_hint": "Clue 2-3: Treasure scroll active",
                "next_step": "Dig at the next clue tile (Lumbridge Castle back door or Draynor Village).",
            },
            23069: {
                "name": "Mysterious orb",
                "inferred_active": True,
                "stage_hint": "Clue 4 (Draynor Pig Pen): Mysterious orb detected in Dink inventory trace",
                "next_step": (
                    "Dig inside the Draynor Village pig pen (north of Martin the Master Gardener) "
                    "to unearth the Ancient casket, then deliver it to Veos at Port Sarim docks."
                ),
            },
            23070: {
                "name": "Ancient casket",
                "inferred_active": True,
                "stage_hint": "Final turn-in: Ancient casket obtained",
                "next_step": "Deliver the Ancient casket to Veos at Port Sarim docks to finish X Marks the Spot (1 QP + 300 XP lamp).",
            },
        },
        "steps_hint": (
            "Talk to Veos in the Sheared Ram pub (Lumbridge) with a Spade, dig the 4 clue spots "
            "(Bob's Axes, Lumbridge Castle west, Draynor Jail, Draynor Pig Pen), and deliver the Ancient casket to Veos at Port Sarim."
        ),
        "skill_reqs": {},
    },
    {
        "name": "Sheep Shearer",
        "qp": 1,
        "varp_or_varbit": "varp:179",
        "buckets": ("movement_world", "skilling_processing", "dialogue_quests_varbits"),
        "clue_items": {
            1737: {
                "name": "Wool",
                "inferred_active": False,
                "stage_hint": "Prep: Raw wool collected",
                "next_step": "Spin 20 Wool into Balls of wool on Lumbridge Castle plane 1 spinning wheel and deliver to Fred the Farmer.",
            },
            1759: {
                "name": "Ball of wool",
                "inferred_active": False,
                "stage_hint": "Prep: Ball of wool crafted",
                "next_step": "Deliver 20 Balls of wool to Fred the Farmer north-west of Lumbridge.",
            },
        },
        "steps_hint": (
            "Talk to Fred the Farmer north-west of Lumbridge, shear 20 non-penguin sheep with Shears, "
            "spin 20 Balls of wool on Lumbridge Castle plane 1, and turn them in to Fred."
        ),
        "skill_reqs": {},
    },
    {
        "name": "The Restless Ghost",
        "qp": 1,
        "varp_or_varbit": "varp:107",
        "buckets": ("movement_world", "combat_prayer", "dialogue_quests_varbits"),
        "clue_items": {
            552: {
                "name": "Ghostspeak amulet",
                "inferred_active": True,
                "stage_hint": "Mid-quest: Ghostspeak amulet equipped/held",
                "next_step": "Equip Ghostspeak amulet, speak to the ghost in Lumbridge Graveyard, then retrieve the skull from Wizards' Tower basement.",
            },
            553: {
                "name": "Ghost's skull",
                "inferred_active": True,
                "stage_hint": "Final turn-in: Ghost's skull retrieved from Wizards' Tower basement",
                "next_step": "Return to Lumbridge Graveyard and use the Ghost's skull on the coffin to finish (1 QP + 1,125 Prayer XP).",
            },
        },
        "steps_hint": (
            "Start with Father Aereck in Lumbridge Church, get the Ghostspeak amulet from Father Urhney in Lumbridge Swamp, "
            "speak to the ghost, search the altar in Wizards' Tower basement (run/fight lvl 13 skeleton), and place the skull in the coffin."
        ),
        "skill_reqs": {},
    },
    {
        "name": "Rune Mysteries",
        "qp": 1,
        "varp_or_varbit": "varp:63",
        "buckets": ("movement_world", "dialogue_quests_varbits", "economy_banking_ge"),
        "clue_items": {
            1438: {
                "name": "Air talisman",
                "inferred_active": False,
                "stage_hint": "Prep/Stage 1: Air talisman observed",
                "next_step": "Bring the Air talisman (from Duke Horacio) to Archmage Sedridor in the Wizards' Tower basement.",
            },
            290: {
                "name": "Research package",
                "inferred_active": True,
                "stage_hint": "Stage 2: Research package for Aubury in Varrock",
                "next_step": "Deliver the Research package to Aubury's Rune Shop in south-east Varrock.",
            },
            291: {
                "name": "Notes",
                "inferred_active": True,
                "stage_hint": "Stage 3: Aubury's research notes ready for return",
                "next_step": "Return Aubury's Notes to Archmage Sedridor in Wizards' Tower basement to unlock Rune Essence mining.",
            },
        },
        "steps_hint": (
            "Talk to Duke Horacio on Lumbridge Castle plane 1, deliver the Air talisman to Sedridor in Wizards' Tower basement, "
            "take the Research package to Aubury in Varrock Rune Shop, and bring Aubury's Notes back to Sedridor."
        ),
        "skill_reqs": {},
    },
    {
        "name": "Romeo & Juliet",
        "qp": 5,
        "varp_or_varbit": "varp:144",
        "buckets": ("movement_world", "dialogue_quests_varbits", "economy_banking_ge"),
        "clue_items": {
            755: {
                "name": "Message",
                "inferred_active": True,
                "stage_hint": "Stage 2: Juliet's message obtained",
                "next_step": "Deliver Juliet's message to Romeo in Varrock Square, then speak with Father Lawrence.",
            },
            753: {
                "name": "Cadava berries",
                "inferred_active": False,
                "stage_hint": "Prep: Cadava berries gathered",
                "next_step": "Bring Cadava berries to the Varrock Apothecary for a Cadava potion.",
            },
            756: {
                "name": "Cadava potion",
                "inferred_active": True,
                "stage_hint": "Stage 4: Cadava potion brewed at Apothecary",
                "next_step": "Bring the Cadava potion to Juliet (plane 1 west Varrock), then return to Romeo in Varrock Square (5 QP).",
            },
        },
        "steps_hint": (
            "Speak to Romeo in Varrock Square -> Juliet (west Varrock plane 1) -> Romeo -> Father Lawrence (NE Varrock church) "
            "-> Apothecary with Cadava berries -> Juliet -> Romeo for 5 QP."
        ),
        "skill_reqs": {},
    },
    {
        "name": "Goblin Diplomacy",
        "qp": 5,
        "varp_or_varbit": "varp:62",
        "buckets": (
            "movement_world",
            "combat_prayer",
            "skilling_processing",
            "dialogue_quests_varbits",
            "economy_banking_ge",
        ),
        "clue_items": {
            288: {
                "name": "Goblin mail",
                "inferred_active": False,
                "stage_hint": "Prep: Goblin mail observed in Dink trace (need 3 total + Orange & Blue dye)",
                "next_step": (
                    "Collect 3 Goblin mail + Orange dye (Red+Yellow) and Blue dye (Aggie in Draynor or GE), "
                    "dye 1 orange and 1 blue, then bring all 3 to General Bentnoze/Wartface in Goblin Village (5 QP)."
                ),
            },
            286: {
                "name": "Orange goblin mail",
                "inferred_active": True,
                "stage_hint": "Prep/Active: Orange goblin mail dyed",
                "next_step": "Bring Orange, Blue, and plain brown Goblin mail to Goblin Village generals.",
            },
            287: {
                "name": "Blue goblin mail",
                "inferred_active": True,
                "stage_hint": "Prep/Active: Blue goblin mail dyed",
                "next_step": "Bring Orange, Blue, and plain brown Goblin mail to Goblin Village generals.",
            },
        },
        "steps_hint": (
            "Gather 3 Goblin mail (goblin drops or GE), Orange dye + Blue dye (Aggie in Draynor or GE), "
            "dye 1 orange and 1 blue, and show orange -> blue -> brown armor to Generals Bentnoze & Wartface in Goblin Village."
        ),
        "skill_reqs": {},
    },
    {
        "name": "Ernest the Chicken",
        "qp": 4,
        "varp_or_varbit": "varp:32",
        "buckets": ("movement_world", "skilling_processing", "dialogue_quests_varbits"),
        "clue_items": {
            274: {
                "name": "Poisoned fish food",
                "inferred_active": True,
                "stage_hint": "Mid-quest: Poisoned fish food prepared",
                "next_step": "Use Poisoned fish food on the Draynor Manor fountain to obtain the Pressure gauge.",
            },
            271: {
                "name": "Pressure gauge",
                "inferred_active": True,
                "stage_hint": "Part collected: Pressure gauge",
                "next_step": "Collect Oil can (basement lever puzzle) + Rubber tube (closet via Spade/Key) and return to Professor Oddenstein.",
            },
            276: {
                "name": "Rubber tube",
                "inferred_active": True,
                "stage_hint": "Part collected: Rubber tube",
                "next_step": "Collect Pressure gauge + Oil can and return to Professor Oddenstein on Draynor Manor top floor.",
            },
            277: {
                "name": "Oil can",
                "inferred_active": True,
                "stage_hint": "Basement lever puzzle solved: Oil can collected",
                "next_step": "Deliver Oil can, Pressure gauge, and Rubber tube to Professor Oddenstein on Draynor Manor plane 2 (4 QP).",
            },
        },
        "steps_hint": (
            "Speak to Veronica outside Draynor Manor, talk to Professor Oddenstein (plane 2), solve the basement lever puzzle "
            "for the Oil can, get the Pressure gauge (poisoned fish food on fountain) and Rubber tube (compost heap key), and return to Oddenstein."
        ),
        "skill_reqs": {},
    },
)

WEAPON_CATALOG: Dict[int, Dict[str, Any]] = {
    0: {"name": "Unarmed", "style": "crush", "attack_speed_ticks": 4, "equip_atk": 0, "equip_str": 0},
    1205: {"name": "Bronze dagger", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 4, "equip_str": 3},
    1203: {"name": "Iron dagger", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 5, "equip_str": 4},
    1207: {"name": "Steel dagger", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 8, "equip_str": 7},
    1213: {"name": "Rune dagger", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 25, "equip_str": 24},
    1265: {"name": "Bronze pickaxe", "style": "stab", "attack_speed_ticks": 5, "equip_atk": 4, "equip_str": 5},
    1267: {"name": "Iron pickaxe", "style": "stab", "attack_speed_ticks": 5, "equip_atk": 5, "equip_str": 6},
    1269: {"name": "Steel pickaxe", "style": "stab", "attack_speed_ticks": 5, "equip_atk": 7, "equip_str": 8},
    1277: {"name": "Bronze sword", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 4, "equip_str": 5},
    1279: {"name": "Iron sword", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 6, "equip_str": 7},
    1281: {"name": "Steel sword", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 11, "equip_str": 12},
    1291: {"name": "Bronze longsword", "style": "slash", "attack_speed_ticks": 5, "equip_atk": 5, "equip_str": 7},
    1293: {"name": "Iron longsword", "style": "slash", "attack_speed_ticks": 5, "equip_atk": 7, "equip_str": 10},
    1321: {"name": "Bronze scimitar", "style": "slash", "attack_speed_ticks": 4, "equip_atk": 7, "equip_str": 6},
    1323: {"name": "Iron scimitar", "style": "slash", "attack_speed_ticks": 4, "equip_atk": 10, "equip_str": 9},
    1325: {"name": "Steel scimitar", "style": "slash", "attack_speed_ticks": 4, "equip_atk": 15, "equip_str": 14},
    1329: {"name": "Mithril scimitar", "style": "slash", "attack_speed_ticks": 4, "equip_atk": 21, "equip_str": 20},
    1331: {"name": "Adamant scimitar", "style": "slash", "attack_speed_ticks": 4, "equip_atk": 29, "equip_str": 28},
    1333: {"name": "Rune scimitar", "style": "slash", "attack_speed_ticks": 4, "equip_atk": 45, "equip_str": 44},
    1349: {"name": "Iron axe", "style": "slash", "attack_speed_ticks": 5, "equip_atk": 5, "equip_str": 6},
    1351: {"name": "Bronze axe", "style": "slash", "attack_speed_ticks": 5, "equip_atk": 4, "equip_str": 5},
    1353: {"name": "Steel axe", "style": "slash", "attack_speed_ticks": 5, "equip_atk": 8, "equip_str": 9},
    9703: {"name": "Training sword", "style": "stab", "attack_speed_ticks": 4, "equip_atk": 4, "equip_str": 5},
    841: {"name": "Shortbow", "style": "ranged", "attack_speed_ticks": 3, "equip_atk": 8, "equip_str": 0},
    843: {"name": "Oak shortbow", "style": "ranged", "attack_speed_ticks": 3, "equip_atk": 14, "equip_str": 0},
    849: {"name": "Willow shortbow", "style": "ranged", "attack_speed_ticks": 3, "equip_atk": 20, "equip_str": 0},
    853: {"name": "Maple shortbow", "style": "ranged", "attack_speed_ticks": 3, "equip_atk": 29, "equip_str": 0},
    1381: {"name": "Staff of air", "style": "magic", "attack_speed_ticks": 5, "equip_atk": 10, "equip_str": 3},
    1383: {"name": "Staff of water", "style": "magic", "attack_speed_ticks": 5, "equip_atk": 10, "equip_str": 3},
    1385: {"name": "Staff of earth", "style": "magic", "attack_speed_ticks": 5, "equip_atk": 10, "equip_str": 3},
    1387: {"name": "Staff of fire", "style": "magic", "attack_speed_ticks": 5, "equip_atk": 10, "equip_str": 3},
}

F2P_COMBAT_TARGETS: Tuple[Dict[str, Any], ...] = (
    {"name": "Lumbridge Chicken", "combat_level": 1, "max_hp": 3, "def_level": 1, "def_bonus": -42},
    {"name": "Lumbridge Goblin", "combat_level": 2, "max_hp": 5, "def_level": 1, "def_bonus": -15},
    {"name": "Lumbridge Cow", "combat_level": 2, "max_hp": 8, "def_level": 1, "def_bonus": -21},
)

SKILL_ALIASES: Dict[str, str] = {
    "atk": "Attack",
    "attack": "Attack",
    "str": "Strength",
    "strength": "Strength",
    "def": "Defence",
    "defence": "Defence",
    "defense": "Defence",
    "hp": "Hitpoints",
    "hitpoints": "Hitpoints",
    "ranged": "Ranged",
    "range": "Ranged",
    "prayer": "Prayer",
    "pray": "Prayer",
    "magic": "Magic",
    "mage": "Magic",
    "cooking": "Cooking",
    "cook": "Cooking",
    "woodcutting": "Woodcutting",
    "wc": "Woodcutting",
    "fletching": "Fletching",
    "fishing": "Fishing",
    "fish": "Fishing",
    "firemaking": "Firemaking",
    "fm": "Firemaking",
    "crafting": "Crafting",
    "craft": "Crafting",
    "smithing": "Smithing",
    "smith": "Smithing",
    "mining": "Mining",
    "mine": "Mining",
    "herblore": "Herblore",
    "agility": "Agility",
    "thieving": "Thieving",
    "slayer": "Slayer",
    "farming": "Farming",
    "runecraft": "Runecraft",
    "runecrafting": "Runecraft",
    "rc": "Runecraft",
    "hunter": "Hunter",
    "construction": "Construction",
    "sailing": "Sailing",
}

COMBAT_SKILLS = frozenset({"Attack", "Strength", "Defence", "Hitpoints", "Ranged", "Prayer", "Magic"})
GATHERING_SKILLS = frozenset({"Woodcutting", "Mining", "Fishing"})
PROCESSING_SKILLS = frozenset({"Cooking", "Firemaking", "Smithing", "Crafting", "Runecraft"})
NON_COMBAT_F2P_SKILLS = GATHERING_SKILLS | PROCESSING_SKILLS

QUEST_STATUS_RANK = {"NOT_STARTED": 0, "IN_PROGRESS": 1, "FINISHED": 2}

# ---------------------------------------------------------------------------
# Strict privacy & clean-room sanitization
# ---------------------------------------------------------------------------

PSEUDONYM_RE = re.compile(r"^player_[0-9a-f]{12}$")

DROP_KEYS_EXACT = frozenset(
    {
        "embeds",
        "discorduser",
        "discord_user",
        "discordid",
        "discord_id",
        "discordtag",
        "discord_tag",
        "discordusername",
        "discord_username",
        "username",
        "rsn",
        "displayname",
        "display_name",
        "account",
        "accountname",
        "account_name",
        "player",
        "author",
        "avatar",
        "avatar_url",
        "webhook",
        "webhookurl",
        "webhook_url",
    }
)

PSEUDONYMIZE_KEYS_EXACT = frozenset({"playername", "player_name"})

SENSITIVE_KEY_RE = re.compile(
    r"(?:token|secret|password|cookie|authorization|webhook|api[_-]?key|session|"
    r"account[_-]?hash|client[_-]?ip|ip[_-]?address|^ip$|email|discord[_-]?id|"
    r"user[_-]?id|^jx_|^auth$|auth_)",
    re.I,
)

# Dicts containing any of these keys represent player/account loadouts where `name` is an RSN.
PLAYER_DICT_HINT_KEYS = frozenset(
    {
        "skills",
        "equipment",
        "buffs",
        "loadouts",
        "quests",
        "levels",
        "_wstype",
        "accounttype",
        "account_type",
        "world_type",
        "worldtype",
        "playername",
        "player_name",
        "username",
        "rsn",
        "displayname",
        "display_name",
    }
)

# Dicts containing any of these keys represent game entities (items, quests, weapons, buckets, NPCs).
ENTITY_DICT_HINT_KEYS = frozenset(
    {
        "id",
        "itemid",
        "item_id",
        "quantity",
        "priceeach",
        "price_each",
        "qp",
        "varp_or_varbit",
        "buckets",
        "attack_speed_ticks",
        "equip_atk",
        "equip_str",
        "style",
        "status",
        "score",
        "max_hp",
        "def_level",
        "npcid",
        "killernpcid",
        "source_event",
    }
)

SENSITIVE_VALUE_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"([?&]user1=)[^&\s\"'<>]+", re.I), r"\1<redacted>"),
    (re.compile(r"https?://(?:discord(?:app)?\.com)/api/webhooks/[^\s\"']+"), "<redacted>"),
    (re.compile(r"\bey" + r"J[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "<redacted>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<redacted>"),
    (re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.I), "<redacted>"),
    (re.compile(r"(?:Cookie|Set-Cookie)\s*:\s*[^\r\n]+", re.I), "<redacted>"),
    (re.compile(r"(?:" + "/Us" + "ers/" + "|" + "/ho" + "me/" + r")[^\s\"'<>]+"), "<redacted_path>"),
)


def _pseudonymize(value: str, salt: str = DEFAULT_PSEUDONYM_SALT) -> str:
    cleaned = value.strip()
    if PSEUDONYM_RE.match(cleaned):
        return cleaned
    digest = hashlib.sha256(f"{salt}:{cleaned.lower()}".encode("utf-8")).hexdigest()[:12]
    return f"player_{digest}"


def _is_player_dict(mapping: Dict[str, Any]) -> bool:
    lower_keys = {str(k).lower() for k in mapping.keys()}
    if lower_keys & PLAYER_DICT_HINT_KEYS:
        return True
    if lower_keys & ENTITY_DICT_HINT_KEYS:
        return False
    # Fail-closed on ambiguous dicts containing `name`
    return True


def _collect_plaintext_identities(node: Any, out: set[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect_plaintext_identities(item, out)
        return
    if not isinstance(node, dict):
        return

    player_like = _is_player_dict(node)
    for k, v in node.items():
        lk = str(k).lower()
        if isinstance(v, str):
            val = v.strip()
            if val and not PSEUDONYM_RE.match(val):
                if lk in PSEUDONYMIZE_KEYS_EXACT or lk in {
                    "username",
                    "rsn",
                    "displayname",
                    "display_name",
                    "discorduser",
                    "discord_user",
                    "discordusername",
                    "discord_username",
                    "accountname",
                    "account_name",
                }:
                    out.add(val)
                elif lk == "name" and player_like:
                    out.add(val)
        elif lk in {"discorduser", "discord_user"} and isinstance(v, dict):
            for dk, dv in v.items():
                if (
                    str(dk).lower() in {"name", "username", "displayname", "display_name", "globalname", "global_name", "tag"}
                    and isinstance(dv, str)
                ):
                    dval = dv.strip()
                    if dval and not PSEUDONYM_RE.match(dval):
                        out.add(dval)
            _collect_plaintext_identities(v, out)
        else:
            _collect_plaintext_identities(v, out)


def _scrub_string(value: str, redactions: Sequence[str] = ()) -> str:
    out = value
    for pat, repl in SENSITIVE_VALUE_PATTERNS:
        out = pat.sub(repl, out)
    for secret in redactions:
        if len(secret) >= 3:
            out = re.sub(re.escape(secret), "<redacted>", out, flags=re.I)
            encoded = urllib.parse.quote(secret, safe="")
            if encoded and encoded != secret:
                out = re.sub(re.escape(encoded), "<redacted>", out, flags=re.I)
    return out


def sanitize_record(
    obj: Any,
    *,
    extra_redactions: Iterable[str] = (),
    salt: str = DEFAULT_PSEUDONYM_SALT,
) -> Any:
    """Recursively strip plaintext RSNs, loadout names, Discord embeds/users, and sensitive values."""
    discovered: set[str] = set()
    _collect_plaintext_identities(obj, discovered)
    for extra in extra_redactions:
        if isinstance(extra, str) and extra.strip() and not PSEUDONYM_RE.match(extra.strip()):
            discovered.add(extra.strip())
    redactions = tuple(sorted(discovered, key=len, reverse=True))

    def clean(node: Any) -> Any:
        if isinstance(node, list):
            return [clean(item) for item in node]
        if isinstance(node, tuple):
            return [clean(item) for item in node]
        if isinstance(node, dict):
            player_like = _is_player_dict(node)
            is_pvp = bool(node.get("isPvp") or node.get("is_pvp"))
            cleaned: Dict[str, Any] = {}
            for k, v in node.items():
                key = str(k)
                lk = key.lower()
                if lk in DROP_KEYS_EXACT or SENSITIVE_KEY_RE.search(key):
                    continue
                if lk == "name" and player_like:
                    continue
                if lk in PSEUDONYMIZE_KEYS_EXACT:
                    if isinstance(v, str) and v.strip():
                        cleaned[key] = _pseudonymize(v, salt=salt)
                    continue
                if lk in {"killername", "killer_name"} and is_pvp:
                    if isinstance(v, str) and v.strip():
                        cleaned[key] = _pseudonymize(v, salt=salt)
                    continue
                cleaned[key] = clean(v)
            return cleaned
        if isinstance(node, str):
            return _scrub_string(node, redactions)
        if isinstance(node, (int, float, bool)) or node is None:
            return node
        return _scrub_string(str(node), redactions)

    return clean(obj)


# ---------------------------------------------------------------------------
# Localhost WikiSync WS (RFC 6455 stdlib) + Public WikiSync REST (read-only)
# ---------------------------------------------------------------------------


def _build_ws_handshake(host: str, port: int, path: str = "/") -> Tuple[bytes, str]:
    sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {sec_key}",
        "Sec-WebSocket-Version: 13",
        "Origin: http://localhost",
        "",
        "",
    ]
    return "\r\n".join(lines).encode("ascii"), sec_key


def _verify_ws_handshake(raw_response: bytes, sec_key: str) -> bool:
    try:
        header_text = raw_response.decode("latin-1")
    except Exception:
        return False
    lines = header_text.split("\r\n")
    if not lines or "101" not in lines[0]:
        return False
    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    expected = base64.b64encode(hashlib.sha1((sec_key + WS_MAGIC_GUID).encode("ascii")).digest()).decode("ascii")
    return headers.get("upgrade", "").lower() == "websocket" and headers.get("sec-websocket-accept", "") == expected


def _encode_ws_frame(payload: bytes, *, opcode: int = 0x1, masked: bool = True) -> bytes:
    first_byte = 0x80 | (opcode & 0x0F)
    mask_bit = 0x80 if masked else 0x00
    length = len(payload)
    header = bytearray([first_byte])
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if masked:
        mask_key = os.urandom(4)
        header.extend(mask_key)
        masked_payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        return bytes(header) + masked_payload
    return bytes(header) + payload


def _recv_exact(sock: socket.socket, count: int, leftover: bytearray) -> bytes:
    chunks = bytearray()
    if leftover:
        take = min(count, len(leftover))
        chunks.extend(leftover[:take])
        del leftover[:take]
    while len(chunks) < count:
        chunk = sock.recv(count - len(chunks))
        if not chunk:
            raise ConnectionError("Unexpected EOF while reading WebSocket frame")
        chunks.extend(chunk)
    return bytes(chunks)


def _recv_ws_frame(sock: socket.socket, leftover: bytearray) -> Tuple[int, bytes]:
    b1, b2 = _recv_exact(sock, 2, leftover)
    opcode = b1 & 0x0F
    is_masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", _recv_exact(sock, 2, leftover))
    elif length == 127:
        (length,) = struct.unpack("!Q", _recv_exact(sock, 8, leftover))
    mask_key = _recv_exact(sock, 4, leftover) if is_masked else b""
    payload = _recv_exact(sock, length, leftover) if length > 0 else b""
    if is_masked:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def _read_http_header_and_leftover(sock: socket.socket) -> Tuple[bytes, bytearray]:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > 16384:
            raise ConnectionError("HTTP handshake header exceeded 16 KiB limit")
    idx = buf.find(b"\r\n\r\n")
    if idx == -1:
        return bytes(buf), bytearray()
    end = idx + 4
    return bytes(buf[:end]), bytearray(buf[end:])


def _extract_transient_rsn(raw_ws_payload: Any) -> Optional[str]:
    """Extract player RSN in memory ONLY for cookie-free public WikiSync lookup."""
    if not isinstance(raw_ws_payload, dict):
        return None
    node = raw_ws_payload.get("data", raw_ws_payload)
    if not isinstance(node, dict):
        return None
    payload = node.get("payload")
    if isinstance(payload, dict):
        loadouts = payload.get("loadouts")
        if isinstance(loadouts, list) and loadouts and isinstance(loadouts[0], dict):
            candidate = loadouts[0].get("name")
            if isinstance(candidate, str) and candidate.strip() and not PSEUDONYM_RE.match(candidate.strip()):
                return candidate.strip()
    for key in ("username", "playerName", "player_name", "rsn", "displayName", "name"):
        candidate = node.get(key)
        if isinstance(candidate, str) and candidate.strip() and not PSEUDONYM_RE.match(candidate.strip()):
            return candidate.strip()
    return None


def _fetch_localhost_wikisync_single(port: int, *, timeout: float = 2.5) -> Dict[str, Any]:
    with socket.create_connection((WIKISYNC_HOST, int(port)), timeout=timeout) as sock:
        sock.settimeout(timeout)
        req, sec_key = _build_ws_handshake(WIKISYNC_HOST, int(port))
        sock.sendall(req)
        raw_resp, leftover = _read_http_header_and_leftover(sock)
        if not _verify_ws_handshake(raw_resp, sec_key):
            raise ConnectionError(f"Port {port} did not complete a valid WebSocket handshake")

        query = json.dumps({"_wsType": "GetPlayer", "sequenceId": 1}).encode("utf-8")
        sock.sendall(_encode_ws_frame(query, opcode=0x1, masked=True))

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            opcode, payload = _recv_ws_frame(sock, leftover)
            if opcode == 0x9:
                sock.sendall(_encode_ws_frame(payload, opcode=0xA, masked=True))
                continue
            if opcode == 0x8:
                raise ConnectionError("WikiSync server closed WebSocket before sending player data")
            if opcode == 0x1:
                parsed = json.loads(payload.decode("utf-8"))
                if isinstance(parsed, dict) and parsed.get("_wsType") == "UsernameChanged":
                    continue
                return {
                    "schema": "freerunescape.wikisync.v1",
                    "source": "wikisync",
                    "host": WIKISYNC_HOST,
                    "port": int(port),
                    "ts_ms": int(time.time() * 1000),
                    "data": parsed,
                }
        raise TimeoutError(f"Timed out waiting for WikiSync payload on 127.0.0.1:{port}")


def _fetch_localhost_wikisync_raw(port: int = WIKISYNC_DEFAULT_PORT, *, timeout: float = 2.5) -> Dict[str, Any]:
    """Fetch WikiSync WS payload, auto-scanning 37767..37776 if the preferred port is closed."""
    preferred = int(port)
    try:
        return _fetch_localhost_wikisync_single(preferred, timeout=timeout)
    except OSError as primary_exc:
        if not (37767 <= preferred <= 37776):
            raise
        for candidate in range(37767, 37777):
            if candidate == preferred:
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.2)
                if probe.connect_ex((WIKISYNC_HOST, candidate)) == 0:
                    return _fetch_localhost_wikisync_single(candidate, timeout=timeout)
        raise primary_exc


def _fetch_public_wikisync_snapshot(transient_rsn: str, *, timeout: float = 4.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Fetch public cookie-free WikiSync snapshot and immediately discard transient RSN."""
    encoded = urllib.parse.quote(transient_rsn, safe="")
    url = f"{PUBLIC_WIKISYNC_BASE}/{encoded}/STANDARD"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": PUBLIC_USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return None, "public_sync_non_object"
            return sanitize_record(parsed, extra_redactions=(transient_rsn,)), None
    except urllib.error.HTTPError as exc:
        return None, f"public_sync_http_{exc.code}"
    except urllib.error.URLError:
        return None, "public_sync_network_error"
    except TimeoutError:
        return None, "public_sync_timeout"
    except Exception:
        return None, "public_sync_parse_error"


# ---------------------------------------------------------------------------
# Dink JSONL ingestion (read-only)
# ---------------------------------------------------------------------------


def _extract_items_from_field(raw_field: Any, source_event: str) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if isinstance(raw_field, dict):
        raw_list = [raw_field]
    elif isinstance(raw_field, list):
        raw_list = raw_field
    else:
        return items

    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        item_id = entry.get("id", entry.get("itemId", entry.get("item_id")))
        try:
            norm_id = int(item_id) if item_id is not None else None
        except (TypeError, ValueError):
            norm_id = None
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            name = WEAPON_CATALOG[norm_id]["name"] if norm_id in WEAPON_CATALOG else f"item_{norm_id}" if norm_id is not None else "unknown_item"
        try:
            qty = int(entry.get("quantity", 1))
        except (TypeError, ValueError):
            qty = 1
        try:
            price_each = int(entry.get("priceEach", entry.get("price_each", 0)) or 0)
        except (TypeError, ValueError):
            price_each = 0
        items.append(
            {
                "id": norm_id,
                "name": name.strip(),
                "quantity": qty,
                "price_each": price_each,
                "source_event": source_event,
            }
        )
    return items


def _summarize_dink_records(raw_records: Iterable[Any], *, exists: bool, parse_errors: int, source_path: Optional[str]) -> Dict[str, Any]:
    events: List[Dict[str, Any]] = []
    event_counts: Dict[str, int] = {}
    worlds: set[int] = set()
    regions: set[int] = set()
    planes: set[int] = set()
    killer_npcs: set[str] = set()
    player_pseudonyms: set[str] = set()
    observed_items: List[Dict[str, Any]] = []
    observed_item_ids: set[int] = set()
    observed_item_names: set[str] = set()
    seen_item_keys: set[Tuple[Optional[int], str, str]] = set()

    quest_events: List[Dict[str, Any]] = []
    level_events: List[Dict[str, Any]] = []
    ge_events: List[Dict[str, Any]] = []
    loot_events: List[Dict[str, Any]] = []
    death_events: List[Dict[str, Any]] = []
    last_event_utc: Optional[str] = None

    for raw in raw_records:
        if not isinstance(raw, dict):
            parse_errors += 1
            continue
        clean = sanitize_record(raw)
        if not isinstance(clean, dict):
            parse_errors += 1
            continue

        if isinstance(clean.get("event"), dict):
            event = clean["event"]
            received_at = clean.get("received_at_utc")
            event_type = str(clean.get("event_type") or event.get("type") or "UNKNOWN").upper()
        else:
            event = clean
            received_at = clean.get("received_at_utc")
            event_type = str(event.get("type") or "UNKNOWN").upper()

        if isinstance(received_at, str) and received_at:
            if last_event_utc is None or received_at > last_event_utc:
                last_event_utc = received_at

        event_counts[event_type] = event_counts.get(event_type, 0) + 1
        events.append(
            {
                "event_type": event_type,
                "received_at_utc": received_at,
                "event": event,
            }
        )

        world = event.get("world")
        if isinstance(world, int) and world > 0:
            worlds.add(world)
        region_id = event.get("regionId", event.get("region_id"))
        if isinstance(region_id, int) and region_id > 0:
            regions.add(region_id)

        pname = event.get("playerName", event.get("player_name"))
        if isinstance(pname, str) and PSEUDONYM_RE.match(pname):
            player_pseudonyms.add(pname)

        extra = event.get("extra") if isinstance(event.get("extra"), dict) else {}

        # Plane extraction from extra.location ([x, y, plane] or {"plane": ...}) or event.plane
        loc = extra.get("location")
        if isinstance(loc, list) and len(loc) >= 3 and isinstance(loc[2], int):
            planes.add(loc[2])
        elif isinstance(loc, dict) and isinstance(loc.get("plane"), int):
            planes.add(loc["plane"])
        elif isinstance(event.get("plane"), int):
            planes.add(event["plane"])

        # Item extraction across keptItems, lostItems, items, loot, item
        extracted_items: List[Dict[str, Any]] = []
        for field in ("keptItems", "lostItems", "items", "loot", "item"):
            if field in extra:
                extracted_items.extend(_extract_items_from_field(extra.get(field), event_type))
        for item in extracted_items:
            if item["id"] is not None:
                observed_item_ids.add(item["id"])
            if item["name"]:
                observed_item_names.add(item["name"])
            dedupe_key = (item["id"], item["name"], item["source_event"])
            if dedupe_key not in seen_item_keys:
                seen_item_keys.add(dedupe_key)
                observed_items.append(item)

        if event_type == "DEATH":
            is_pvp = bool(extra.get("isPvp") or extra.get("is_pvp"))
            killer = extra.get("killerName", extra.get("killer_name"))
            if not is_pvp and isinstance(killer, str) and killer.strip():
                killer_npcs.add(killer.strip())
            death_events.append(
                {
                    "received_at_utc": received_at,
                    "killer_name": killer if isinstance(killer, str) else None,
                    "killer_npc_id": extra.get("killerNpcId"),
                    "is_pvp": is_pvp,
                    "value_lost": extra.get("valueLost", 0),
                    "location": loc,
                    "kept_count": len(extra.get("keptItems", [])) if isinstance(extra.get("keptItems"), list) else 0,
                    "lost_count": len(extra.get("lostItems", [])) if isinstance(extra.get("lostItems"), list) else 0,
                }
            )
        elif event_type == "QUEST":
            quest_events.append(
                {
                    "received_at_utc": received_at,
                    "quest_name": extra.get("questName", extra.get("quest_name")),
                    "completed_quests": extra.get("completedQuests"),
                    "quest_points": extra.get("questPoints"),
                }
            )
        elif event_type == "LEVEL":
            level_events.append(
                {
                    "received_at_utc": received_at,
                    "levelled_skills": extra.get("levelledSkills", {}),
                    "all_skills": extra.get("allSkills", {}),
                    "combat_level": extra.get("combatLevel"),
                }
            )
        elif event_type == "GRAND_EXCHANGE":
            ge_events.append(
                {
                    "received_at_utc": received_at,
                    "status": extra.get("status"),
                    "slot": extra.get("slot"),
                    "market_price": extra.get("marketPrice"),
                    "item": _extract_items_from_field(extra.get("item"), "GRAND_EXCHANGE"),
                }
            )
        elif event_type == "LOOT":
            loot_events.append(
                {
                    "received_at_utc": received_at,
                    "source": extra.get("source"),
                    "category": extra.get("category"),
                    "items": _extract_items_from_field(extra.get("items", extra.get("loot")), "LOOT"),
                }
            )

    return {
        "exists": exists,
        "source_path": _scrub_string(source_path) if source_path else None,
        "total_events": len(events),
        "parse_errors": parse_errors,
        "event_counts": dict(sorted(event_counts.items())),
        "worlds": sorted(worlds),
        "regions": sorted(regions),
        "planes": sorted(planes),
        "observed_items": observed_items,
        "observed_item_ids": sorted(observed_item_ids),
        "observed_item_names": sorted(observed_item_names),
        "killer_npcs": sorted(killer_npcs),
        "player_pseudonyms": sorted(player_pseudonyms),
        "quest_events": quest_events,
        "level_events": level_events,
        "ge_events": ge_events,
        "loot_events": loot_events,
        "death_events": death_events,
        "last_event_utc": last_event_utc,
        "events": events,
    }


def load_dink_traces(path: Optional[Path | str]) -> Dict[str, Any]:
    """Read a Dink JSONL trace file read-only, scrubbing all PII and tolerating missing/malformed lines."""
    if path is None:
        return _summarize_dink_records([], exists=False, parse_errors=0, source_path=None)

    p = Path(path)
    if not p.exists() or not p.is_file():
        return _summarize_dink_records([], exists=False, parse_errors=0, source_path=str(p))

    records: List[Any] = []
    parse_errors = 0
    with p.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
            if not isinstance(parsed, dict):
                parse_errors += 1
                continue
            records.append(parsed)

    return _summarize_dink_records(records, exists=True, parse_errors=parse_errors, source_path=str(p))


# ---------------------------------------------------------------------------
# WikiSync state normalization & merging
# ---------------------------------------------------------------------------


def _normalize_skill_name(raw_name: str) -> str:
    cleaned = raw_name.strip().lower()
    if cleaned in SKILL_ALIASES:
        return SKILL_ALIASES[cleaned]
    return raw_name.strip().title()


def _normalize_quest_status(raw_status: Any) -> str:
    if isinstance(raw_status, bool):
        return "FINISHED" if raw_status else "NOT_STARTED"
    if isinstance(raw_status, int):
        if raw_status >= 2:
            return "FINISHED"
        if raw_status == 1:
            return "IN_PROGRESS"
        return "NOT_STARTED"
    if isinstance(raw_status, str):
        upper = raw_status.strip().upper().replace(" ", "_")
        if upper in {"FINISHED", "COMPLETE", "COMPLETED", "2"}:
            return "FINISHED"
        if upper in {"IN_PROGRESS", "STARTED", "ACTIVE", "1"}:
            return "IN_PROGRESS"
        return "NOT_STARTED"
    return "NOT_STARTED"


def _compute_combat_level(skills: Dict[str, int]) -> int:
    atk = max(1, int(skills.get("Attack", 1)))
    st = max(1, int(skills.get("Strength", 1)))
    dfn = max(1, int(skills.get("Defence", 1)))
    hp = max(10, int(skills.get("Hitpoints", 10)))
    pray = max(1, int(skills.get("Prayer", 1)))
    rng = max(1, int(skills.get("Ranged", 1)))
    mag = max(1, int(skills.get("Magic", 1)))

    base = 0.25 * (dfn + hp + math.floor(pray / 2))
    melee = 0.325 * (atk + st)
    ranged = 0.325 * (math.floor(rng / 2) + rng)
    magic = 0.325 * (math.floor(mag / 2) + mag)
    return int(math.floor(base + max(melee, ranged, magic)))


def _enrich_equipment(raw_equipment: Any) -> Dict[str, Dict[str, Any]]:
    equipment: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw_equipment, dict):
        return equipment
    for slot, item in raw_equipment.items():
        if not isinstance(item, dict):
            continue
        slot_key = str(slot).strip().lower()
        entry = dict(item)
        raw_id = entry.get("id", entry.get("itemId"))
        try:
            item_id = int(raw_id) if raw_id is not None else None
        except (TypeError, ValueError):
            item_id = None
        if item_id is not None:
            entry["id"] = item_id
            if item_id in WEAPON_CATALOG:
                spec = WEAPON_CATALOG[item_id]
                entry.setdefault("name", spec["name"])
                entry.setdefault("style", spec["style"])
                entry.setdefault("attack_speed_ticks", spec["attack_speed_ticks"])
                entry.setdefault("equip_atk", spec["equip_atk"])
                entry.setdefault("equip_str", spec["equip_str"])
            elif slot_key == "weapon" and item_id > 0:
                entry.setdefault("name", "Unknown weapon")
                entry.setdefault("style", "unknown")
                entry.setdefault("attack_speed_ticks", 4)
                entry.setdefault("equip_atk", 0)
                entry.setdefault("equip_str", 0)
        equipment[slot_key] = entry
    return equipment


def _count_diaries_started(raw_diaries: Any) -> int:
    if not isinstance(raw_diaries, dict):
        return 0
    started = 0
    for region_val in raw_diaries.values():
        if isinstance(region_val, bool):
            if region_val:
                started += 1
        elif isinstance(region_val, dict):
            region_has_progress = False
            for tier_val in region_val.values():
                if isinstance(tier_val, bool) and tier_val:
                    region_has_progress = True
                elif isinstance(tier_val, dict):
                    if tier_val.get("complete") is True:
                        region_has_progress = True
                    tasks = tier_val.get("tasks")
                    if isinstance(tasks, list) and any(bool(t) for t in tasks):
                        region_has_progress = True
            if region_has_progress:
                started += 1
    return started


def extract_wikisync_state(
    ws_snapshot: Optional[Dict[str, Any]],
    public_snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Merge local WikiSync WS loadout + public WikiSync REST snapshot into normalized sanitized state."""
    clean_ws = sanitize_record(ws_snapshot) if isinstance(ws_snapshot, dict) else None
    clean_pub = sanitize_record(public_snapshot) if isinstance(public_snapshot, dict) else None

    skills: Dict[str, int] = {}
    equipment: Dict[str, Dict[str, Any]] = {}
    quests: Dict[str, str] = {}
    buffs: Dict[str, Any] = {}
    music_tracks_unlocked = 0
    music_tracks_total = 0
    diaries_started = 0
    combat_achievements_count = 0

    ws_shape = "none"
    ws_ts_ms: Optional[int] = None

    def merge_skills(raw_skills: Any) -> None:
        if not isinstance(raw_skills, dict):
            return
        for k, v in raw_skills.items():
            try:
                lvl = int(v)
            except (TypeError, ValueError):
                continue
            name = _normalize_skill_name(str(k))
            skills[name] = max(skills.get(name, 0), lvl)

    def merge_quests(raw_quests: Any) -> None:
        if not isinstance(raw_quests, dict):
            return
        for qname, raw_st in raw_quests.items():
            norm_st = _normalize_quest_status(raw_st)
            prev = quests.get(str(qname), "NOT_STARTED")
            if QUEST_STATUS_RANK[norm_st] >= QUEST_STATUS_RANK.get(prev, 0):
                quests[str(qname)] = norm_st

    if clean_ws is not None:
        if isinstance(clean_ws.get("ts_ms"), int):
            ws_ts_ms = clean_ws["ts_ms"]
        data = clean_ws.get("data", clean_ws)
        if isinstance(data, dict):
            payload = data.get("payload")
            if isinstance(payload, dict) and isinstance(payload.get("loadouts"), list) and payload["loadouts"]:
                ws_shape = "loadouts"
                loadout = payload["loadouts"][0]
                if isinstance(loadout, dict):
                    merge_skills(loadout.get("skills"))
                    equipment.update(_enrich_equipment(loadout.get("equipment")))
                    if isinstance(loadout.get("buffs"), dict):
                        buffs.update(loadout["buffs"])
                    merge_quests(loadout.get("quests"))
            else:
                ws_shape = "flat"
                merge_skills(data.get("skills", data.get("levels")))
                equipment.update(_enrich_equipment(data.get("equipment")))
                if isinstance(data.get("buffs"), dict):
                    buffs.update(data["buffs"])
                merge_quests(data.get("quests"))
                if isinstance(data.get("music_tracks"), dict):
                    music_tracks_total = max(music_tracks_total, len(data["music_tracks"]))
                    music_tracks_unlocked = max(
                        music_tracks_unlocked,
                        sum(1 for v in data["music_tracks"].values() if bool(v)),
                    )
                diaries_started = max(diaries_started, _count_diaries_started(data.get("achievement_diaries")))
                if isinstance(data.get("combat_achievements"), list):
                    combat_achievements_count = max(combat_achievements_count, len(data["combat_achievements"]))

    public_timestamp: Optional[str] = None
    if clean_pub is not None:
        ts = clean_pub.get("timestamp")
        if isinstance(ts, str) and ts.strip():
            public_timestamp = ts.strip()
        merge_skills(clean_pub.get("levels", clean_pub.get("skills")))
        merge_quests(clean_pub.get("quests"))
        if isinstance(clean_pub.get("music_tracks"), dict):
            music_tracks_total = max(music_tracks_total, len(clean_pub["music_tracks"]))
            music_tracks_unlocked = max(
                music_tracks_unlocked,
                sum(1 for v in clean_pub["music_tracks"].values() if bool(v)),
            )
        diaries_started = max(diaries_started, _count_diaries_started(clean_pub.get("achievement_diaries")))
        if isinstance(clean_pub.get("combat_achievements"), list):
            combat_achievements_count = max(combat_achievements_count, len(clean_pub["combat_achievements"]))

    sorted_skills = dict(sorted(skills.items()))
    total_level = sum(sorted_skills.values()) if sorted_skills else 0
    combat_level = _compute_combat_level(sorted_skills) if sorted_skills else 3

    return {
        "skills": sorted_skills,
        "total_level": total_level,
        "combat_level": combat_level,
        "equipment": equipment,
        "quests": dict(sorted(quests.items())),
        "music_tracks_unlocked": music_tracks_unlocked,
        "music_tracks_total": music_tracks_total,
        "diaries_started": diaries_started,
        "combat_achievements_count": combat_achievements_count,
        "buffs": buffs,
        "source_flags": {
            "has_ws": clean_ws is not None,
            "has_public": clean_pub is not None,
            "ws_shape": ws_shape,
            "ws_ts_ms": ws_ts_ms,
            "public_timestamp": public_timestamp,
        },
    }


# ---------------------------------------------------------------------------
# Quest & orthogonal engine coverage evaluation
# ---------------------------------------------------------------------------


def evaluate_quests(state: Dict[str, Any], dink_summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Evaluate all 8 tracked F2P quests combining WikiSync status and live Dink item/quest clues."""
    raw_quests = state.get("quests", {}) if isinstance(state, dict) else {}
    quests_ci = {str(k).strip().lower(): _normalize_quest_status(v) for k, v in raw_quests.items()}

    dink_completed_ci: set[str] = set()
    for qe in dink_summary.get("quest_events", []) if isinstance(dink_summary, dict) else []:
        qname = qe.get("quest_name")
        if isinstance(qname, str) and qname.strip():
            dink_completed_ci.add(qname.strip().lower())

    observed_item_ids = set(dink_summary.get("observed_item_ids", []) if isinstance(dink_summary, dict) else [])
    observed_item_names_ci = {
        str(n).strip().lower() for n in (dink_summary.get("observed_item_names", []) if isinstance(dink_summary, dict) else [])
    }

    rows: List[Dict[str, Any]] = []
    for spec in TRACKED_F2P_QUESTS:
        qname = spec["name"]
        qname_ci = qname.lower()
        qp = int(spec["qp"])
        status = quests_ci.get(qname_ci, "NOT_STARTED")
        evidence: List[str] = []
        clue_items_seen: List[str] = []
        stage_hint = "Not started"
        next_step = str(spec["steps_hint"])

        if qname_ci in quests_ci:
            evidence.append(f"WikiSync quest status: {status}")

        if qname_ci in dink_completed_ci:
            status = "FINISHED"
            evidence.append("Dink QUEST completion event observed")

        # Match Dink item clues (by exact item ID or lowercase item name)
        matched_clues: List[Tuple[int, Dict[str, Any]]] = []
        for item_id, clue in spec.get("clue_items", {}).items():
            cname = str(clue["name"])
            if int(item_id) in observed_item_ids or cname.lower() in observed_item_names_ci:
                matched_clues.append((int(item_id), clue))
                clue_items_seen.append(f"{cname} ({item_id})")
                evidence.append(f"Dink item clue: {cname} ({item_id})")

        if status == "FINISHED":
            stage_hint = f"Completed ({qp} QP earned)"
            next_step = "Complete — no further action needed."
        else:
            if matched_clues:
                # Prefer the highest-priority (later-stage) matched clue
                _, best_clue = matched_clues[-1]
                stage_hint = str(best_clue["stage_hint"])
                next_step = str(best_clue["next_step"])
                if status == "NOT_STARTED" and best_clue.get("inferred_active"):
                    status = "IN_PROGRESS"
                    evidence.append("Status inferred IN_PROGRESS from quest-specific item clue")
            elif status == "IN_PROGRESS":
                stage_hint = "In progress (WikiSync)"

        rows.append(
            {
                "name": qname,
                "status": status,
                "qp": qp,
                "earned_qp": qp if status == "FINISHED" else 0,
                "varp_or_varbit": spec["varp_or_varbit"],
                "buckets": list(spec["buckets"]),
                "evidence": evidence,
                "clue_items_seen": clue_items_seen,
                "stage_hint": stage_hint,
                "next_step": next_step,
            }
        )

    return rows


def _bucket_status(score: int) -> str:
    if score <= 0:
        return "UNCOVERED"
    if score < 70:
        return "PARTIAL"
    return "COVERED"


def evaluate_coverage(
    state: Dict[str, Any],
    dink_summary: Dict[str, Any],
    quest_rows: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Score the 5 orthogonal OSRS engine coverage buckets (0..100, UNCOVERED/PARTIAL/COVERED)."""
    skills = state.get("skills", {}) if isinstance(state, dict) else {}
    equipment = state.get("equipment", {}) if isinstance(state, dict) else {}
    music_unlocked = int(state.get("music_tracks_unlocked", 0) or 0)
    diaries_started = int(state.get("diaries_started", 0) or 0)
    ca_count = int(state.get("combat_achievements_count", 0) or 0)

    regions = dink_summary.get("regions", []) if isinstance(dink_summary, dict) else []
    planes = dink_summary.get("planes", []) if isinstance(dink_summary, dict) else []
    ge_events = dink_summary.get("ge_events", []) if isinstance(dink_summary, dict) else []
    loot_events = dink_summary.get("loot_events", []) if isinstance(dink_summary, dict) else []
    death_events = dink_summary.get("death_events", []) if isinstance(dink_summary, dict) else []
    level_events = dink_summary.get("level_events", []) if isinstance(dink_summary, dict) else []
    quest_events = dink_summary.get("quest_events", []) if isinstance(dink_summary, dict) else []
    observed_item_ids = set(dink_summary.get("observed_item_ids", []) if isinstance(dink_summary, dict) else [])

    quest_by_name = {q["name"]: q for q in quest_rows}
    finished_quests = [q for q in quest_rows if q["status"] == "FINISHED"]
    active_quests = [q for q in quest_rows if q["status"] == "IN_PROGRESS"]
    earned_qp = sum(int(q.get("earned_qp", 0)) for q in quest_rows)
    any_quest_clue = any(bool(q.get("clue_items_seen")) for q in quest_rows)

    def has_skill_above(names: Iterable[str], floor: int = 1) -> List[str]:
        return [n for n in names if int(skills.get(n, 0)) > floor]

    # 1. movement_world
    mw_score = 0
    mw_signals: List[str] = []
    mw_missing: List[str] = []
    if regions:
        mw_score += 20
        mw_signals.append(f"Dink region telemetry ({len(regions)} region(s): {', '.join(map(str, regions[:5]))})")
    else:
        mw_missing.append("No Dink regionId location telemetry observed yet")

    if len(regions) >= 2 or music_unlocked >= 10:
        mw_score += 25
        mw_signals.append(f"Multi-region traversal ({music_unlocked} music tracks, {len(regions)} Dink regions)")
    else:
        mw_missing.append("Cross-region traversal (visit >=2 regions or unlock >=10 music tracks)")

    multi_plane_quests = {"Cook's Assistant", "Sheep Shearer", "Rune Mysteries", "Romeo & Juliet", "Ernest the Chicken"}
    if any(p > 0 for p in planes) or any(quest_by_name.get(q, {}).get("status") == "FINISHED" for q in multi_plane_quests):
        mw_score += 25
        mw_signals.append("Multi-plane movement (upper floor/basement quest or plane>0 telemetry)")
    else:
        mw_missing.append("Multi-plane stairs/ladder traversal (plane > 0)")

    if music_unlocked >= 1 or finished_quests or active_quests:
        mw_score += 15
        mw_signals.append(f"World exploration baseline ({music_unlocked} unlocked tracks)")
    else:
        mw_missing.append("World exploration baseline (music tracks / quest travel)")

    if (
        len(regions) >= 4
        or int(skills.get("Magic", 1)) >= 25
        or quest_by_name.get("Ernest the Chicken", {}).get("status") == "FINISHED"
        or quest_by_name.get("Rune Mysteries", {}).get("status") == "FINISHED"
    ):
        mw_score += 15
        mw_signals.append("Door/puzzle or teleport traversal verified")
    else:
        mw_missing.append("Locked-door/puzzle or teleport traversal (Rune Mysteries / Ernest the Chicken / Magic 25)")

    # 2. combat_prayer
    cp_score = 0
    cp_signals: List[str] = []
    cp_missing: List[str] = []
    weapon = equipment.get("weapon")
    if isinstance(weapon, dict) and weapon.get("id") is not None:
        cp_score += 15
        cp_signals.append(f"Equipped weapon observed: {weapon.get('name', 'id ' + str(weapon.get('id')))}")
    else:
        cp_missing.append("Equipped weapon readout from WikiSync")

    melee_trained = []
    if int(skills.get("Attack", 1)) > 1:
        melee_trained.append(f"Attack {skills['Attack']}")
    if int(skills.get("Strength", 1)) > 1:
        melee_trained.append(f"Strength {skills['Strength']}")
    if int(skills.get("Defence", 1)) > 1:
        melee_trained.append(f"Defence {skills['Defence']}")
    if int(skills.get("Hitpoints", 10)) > 10:
        melee_trained.append(f"Hitpoints {skills['Hitpoints']}")
    if melee_trained:
        cp_score += 20
        cp_signals.append("Melee combat progression: " + ", ".join(melee_trained))
    else:
        cp_missing.append("Melee skill progression (Attack/Strength/Defence > 1 or HP > 10)")

    ranged_magic = has_skill_above(("Ranged", "Magic"), 1)
    if ranged_magic:
        cp_score += 20
        cp_signals.append("Ranged/Magic trained: " + ", ".join(f"{s} {skills[s]}" for s in ranged_magic))
    else:
        cp_missing.append("Ranged or Magic combat training (> 1)")

    if int(skills.get("Prayer", 1)) > 1 or quest_by_name.get("The Restless Ghost", {}).get("status") == "FINISHED":
        cp_score += 20
        cp_signals.append(f"Prayer progression (Prayer {skills.get('Prayer', 1)})")
    else:
        cp_missing.append("Prayer XP / bone burying or The Restless Ghost (Prayer > 1)")

    combat_level_event = any(
        any(_normalize_skill_name(k) in COMBAT_SKILLS for k in (le.get("levelled_skills") or {}).keys())
        for le in level_events
    )
    if death_events or loot_events or ca_count > 0 or combat_level_event:
        cp_score += 25
        parts = []
        if death_events:
            parts.append(f"{len(death_events)} DEATH")
        if loot_events:
            parts.append(f"{len(loot_events)} LOOT")
        if combat_level_event:
            parts.append("combat LEVEL")
        if ca_count > 0:
            parts.append(f"{ca_count} CAs")
        cp_signals.append("Live combat telemetry (" + ", ".join(parts) + ")")
    else:
        cp_missing.append("Live combat Dink event (LOOT / combat LEVEL / DEATH)")

    # 3. skilling_processing
    sp_score = 0
    sp_signals: List[str] = []
    sp_missing: List[str] = []
    gathering_trained = has_skill_above(GATHERING_SKILLS, 1)
    if gathering_trained:
        sp_score += 25
        sp_signals.append("Gathering trained: " + ", ".join(f"{s} {skills[s]}" for s in gathering_trained))
    else:
        sp_missing.append("Gathering skill trained (Woodcutting/Mining/Fishing > 1)")

    processing_trained = has_skill_above(PROCESSING_SKILLS, 1)
    if processing_trained:
        sp_score += 25
        sp_signals.append("Processing trained: " + ", ".join(f"{s} {skills[s]}" for s in processing_trained))
    else:
        sp_missing.append("Processing skill trained (Cooking/Firemaking/Smithing/Crafting/Runecraft > 1)")

    all_skilling_trained = has_skill_above(NON_COMBAT_F2P_SKILLS, 1)
    if len(all_skilling_trained) >= 3:
        sp_score += 25
        sp_signals.append(f"Broad skilling coverage ({len(all_skilling_trained)} non-combat skills > 1)")
    else:
        sp_missing.append(f"Train >=3 distinct non-combat skills (currently {len(all_skilling_trained)})")

    skilling_level_event = any(
        any(_normalize_skill_name(k) in NON_COMBAT_F2P_SKILLS for k in (le.get("levelled_skills") or {}).keys())
        for le in level_events
    )
    if (
        skilling_level_event
        or quest_by_name.get("Cook's Assistant", {}).get("status") == "FINISHED"
        or quest_by_name.get("Sheep Shearer", {}).get("status") == "FINISHED"
    ):
        sp_score += 25
        sp_signals.append("Skilling quest or Dink skilling LEVEL telemetry observed")
    else:
        sp_missing.append("Skilling quest (Cook's Assistant / Sheep Shearer) or Dink skilling LEVEL event")

    # 4. dialogue_quests_varbits
    dq_score = 0
    dq_signals: List[str] = []
    dq_missing: List[str] = []
    if finished_quests or active_quests:
        dq_score += 25
        dq_signals.append(
            f"Quest state active ({len(finished_quests)} finished, {len(active_quests)} in progress)"
        )
    else:
        dq_missing.append("Start at least 1 F2P quest to trigger VarP/VarBit state")

    if finished_quests:
        dq_score += 25
        dq_signals.append("Completed quest(s): " + ", ".join(q["name"] for q in finished_quests))
    else:
        dq_missing.append("Complete at least 1 F2P quest (status=FINISHED)")

    if len(finished_quests) >= 3 or earned_qp >= 5:
        dq_score += 25
        dq_signals.append(f"Multi-quest dialogue/VarBit breadth ({earned_qp} QP across {len(finished_quests)} quests)")
    else:
        dq_missing.append(f"Complete >=3 tracked quests or earn >=5 QP (currently {earned_qp} QP)")

    if quest_events or any_quest_clue or diaries_started > 0:
        dq_score += 25
        dq_parts = []
        if quest_events:
            dq_parts.append(f"{len(quest_events)} Dink QUEST event(s)")
        if any_quest_clue:
            dq_parts.append("live quest item clue")
        if diaries_started > 0:
            dq_parts.append(f"{diaries_started} diary region(s)")
        dq_signals.append("Telemetry quest/varbit proof: " + ", ".join(dq_parts))
    else:
        dq_missing.append("Dink QUEST completion event, quest item clue, or achievement diary task")

    # 5. economy_banking_ge
    ec_score = 0
    ec_signals: List[str] = []
    ec_missing: List[str] = []
    if ge_events:
        ec_score += 50
        ec_signals.append(f"Grand Exchange telemetry observed ({len(ge_events)} GRAND_EXCHANGE event(s))")
    else:
        ec_missing.append("No GRAND_EXCHANGE Dink event observed (GE offers / 2% tax untested)")

    if len(ge_events) >= 2:
        ec_score += 20
        ec_signals.append("Multiple GE transactions captured (buy/sell & tax verification)")
    else:
        ec_missing.append("Capture >=2 GE events (e.g. 1 buy + 1 sell >=100 gp to verify 2% tax)")

    econ_quests = ("Rune Mysteries", "Romeo & Juliet", "Goblin Diplomacy")
    econ_finished = [q for q in econ_quests if quest_by_name.get(q, {}).get("status") == "FINISHED"]
    econ_active = [q for q in econ_quests if quest_by_name.get(q, {}).get("status") == "IN_PROGRESS"]
    if econ_finished:
        ec_score += 20
        ec_signals.append("Shop/NPC-trade quest completed: " + ", ".join(econ_finished))
    elif econ_active:
        ec_score += 10
        ec_signals.append("Shop/NPC-trade quest in progress: " + ", ".join(econ_active))
    else:
        ec_missing.append("Shop/NPC-trade quest (Rune Mysteries, Romeo & Juliet, or Goblin Diplomacy)")

    if 995 in observed_item_ids:
        ec_score += 10
        ec_signals.append("Coins (995) currency telemetry observed in Dink trace")
    else:
        ec_missing.append("Banking/shop currency signal (Coins id 995 or shop/GE trade)")

    scores_map = {
        "movement_world": (min(100, mw_score), mw_signals, mw_missing),
        "combat_prayer": (min(100, cp_score), cp_signals, cp_missing),
        "skilling_processing": (min(100, sp_score), sp_signals, sp_missing),
        "dialogue_quests_varbits": (min(100, dq_score), dq_signals, dq_missing),
        "economy_banking_ge": (min(100, ec_score), ec_signals, ec_missing),
    }

    rows: List[Dict[str, Any]] = []
    for bucket in COVERAGE_BUCKETS:
        bid = bucket["id"]
        score, signals, missing = scores_map[bid]
        rows.append(
            {
                "id": bid,
                "name": bucket["name"],
                "description": bucket["description"],
                "score": score,
                "status": _bucket_status(score),
                "signals": signals,
                "missing_signals": missing,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Clean-room OSRS melee DPS & max-hit preview
# ---------------------------------------------------------------------------


def compute_melee_preview(state: Dict[str, Any]) -> Dict[str, Any]:
    """Compute clean-room OSRS melee max-hit, accuracy, and DPS vs standard F2P targets."""
    skills = state.get("skills", {}) if isinstance(state, dict) else {}
    equipment = state.get("equipment", {}) if isinstance(state, dict) else {}

    atk_lvl = max(1, int(skills.get("Attack", 1)))
    str_lvl = max(1, int(skills.get("Strength", 1)))

    weapon_entry = equipment.get("weapon") if isinstance(equipment.get("weapon"), dict) else {}
    raw_wid = weapon_entry.get("id")
    parsed_wid: Optional[int] = None
    if raw_wid is not None:
        try:
            parsed_wid = int(raw_wid)
        except (TypeError, ValueError):
            parsed_wid = None

    if parsed_wid is not None and parsed_wid in WEAPON_CATALOG:
        wid = parsed_wid
        spec = WEAPON_CATALOG[wid]
        weapon_name = str(weapon_entry.get("name") or spec["name"])
        weapon_style = str(weapon_entry.get("style") or spec["style"])
        speed_ticks = max(1, int(weapon_entry.get("attack_speed_ticks") or spec["attack_speed_ticks"]))
        equip_atk = int(weapon_entry.get("equip_atk", spec["equip_atk"]))
        equip_str = int(weapon_entry.get("equip_str", spec["equip_str"]))
    elif parsed_wid is not None and parsed_wid > 0:
        wid = parsed_wid
        weapon_name = str(weapon_entry.get("name") or "Unknown weapon")
        weapon_style = str(weapon_entry.get("style") or "unknown")
        speed_ticks = max(1, int(weapon_entry.get("attack_speed_ticks") or 4))
        equip_atk = int(weapon_entry.get("equip_atk", 0))
        equip_str = int(weapon_entry.get("equip_str", 0))
    else:
        wid = 0
        spec = WEAPON_CATALOG[0]
        weapon_name = str(weapon_entry.get("name") or spec["name"])
        weapon_style = str(weapon_entry.get("style") or spec["style"])
        speed_ticks = max(1, int(weapon_entry.get("attack_speed_ticks") or spec["attack_speed_ticks"]))
        equip_atk = int(weapon_entry.get("equip_atk", spec["equip_atk"]))
        equip_str = int(weapon_entry.get("equip_str", spec["equip_str"]))

    # Standard OSRS melee formulas (prayer_mult=1.0, gear_mult=1.0)
    styles = (
        ("ACCURATE", 3, 0),
        ("AGGRESSIVE", 0, 3),
    )

    targets_out: List[Dict[str, Any]] = []
    for target in F2P_COMBAT_TARGETS:
        def_roll = (int(target["def_level"]) + 9) * (int(target["def_bonus"]) + 64)
        style_metrics: Dict[str, Dict[str, Any]] = {}
        for style_name, atk_bonus, str_bonus in styles:
            eff_atk = atk_lvl + atk_bonus + 8
            eff_str = str_lvl + str_bonus + 8
            max_hit = (eff_str * (equip_str + 64) + 320) // 640
            atk_roll = eff_atk * (equip_atk + 64)
            if atk_roll > def_roll:
                hit_chance = 1.0 - (def_roll + 2) / (2.0 * (atk_roll + 1))
            else:
                hit_chance = atk_roll / (2.0 * (def_roll + 1))
            avg_hit = hit_chance * (max_hit / 2.0)
            dps = avg_hit / (speed_ticks * 0.6)
            style_metrics[style_name] = {
                "max_hit": int(max_hit),
                "hit_chance": round(hit_chance, 4),
                "dps": round(dps, 3),
            }
        targets_out.append(
            {
                "name": target["name"],
                "combat_level": target["combat_level"],
                "max_hp": target["max_hp"],
                "accurate": style_metrics["ACCURATE"],
                "aggressive": style_metrics["AGGRESSIVE"],
            }
        )

    return {
        "weapon": {
            "id": wid,
            "name": weapon_name,
            "style": weapon_style,
            "attack_speed_ticks": speed_ticks,
            "equip_atk": equip_atk,
            "equip_str": equip_str,
        },
        "attack_level": atk_lvl,
        "strength_level": str_lvl,
        "targets": targets_out,
    }


# ---------------------------------------------------------------------------
# Deterministic recommender: next quest step + 1-parameter manual probe
# ---------------------------------------------------------------------------

ONE_PARAM_PROBES: Dict[str, Dict[str, str]] = {
    "economy_banking_ge": {
        "bucket": "economy_banking_ge",
        "parameter": "ge_2pct_tax_threshold",
        "action": (
            "At the Varrock Grand Exchange, buy 1 Feather (<=49 gp) and sell 1 item at >=100 gp "
            "(e.g. 1 Iron dagger or Bones) as single-unit offers."
        ),
        "expected_invariant": (
            "OSRS GE 2% tax floors to 0 gp on sales <50 gp, 1 gp on 50-99 gp, and 2 gp at 100 gp; "
            "buy offers incur 0% tax."
        ),
        "telemetry_signal": "Dink GRAND_EXCHANGE event (status=BOUGHT/SOLD, marketPrice, item.priceEach)",
    },
    "combat_prayer": {
        "bucket": "combat_prayer",
        "parameter": "melee_style_max_hit_and_bones_xp",
        "action": (
            "Switch combat style from Accurate (+3 Atk) to Aggressive (+3 Str), kill 1 Lumbridge Chicken "
            "or Goblin, and bury its Bones."
        ),
        "expected_invariant": (
            "Aggressive adds +3 effective Strength (crossing the next max-hit threshold when eligible); "
            "4-tick weapon swings every 2.4s; burying Bones awards 4.5 Prayer XP."
        ),
        "telemetry_signal": "WikiSync skills (str/prayer) + Dink LOOT/LEVEL events",
    },
    "skilling_processing": {
        "bucket": "skilling_processing",
        "parameter": "processing_tick_cadence",
        "action": (
            "Spin 1 Ball of wool on the Lumbridge Castle plane 1 spinning wheel (or cook 1 Raw chicken "
            "on the Lumbridge Castle kitchen range)."
        ),
        "expected_invariant": (
            "Spinning wheel crafts 1 Ball of wool per 3 ticks (1.8s, 2.5 Crafting XP); "
            "Lumbridge kitchen range cooks per 4 ticks (2.4s, 30 Cooking XP, reduced burn chance)."
        ),
        "telemetry_signal": "WikiSync public levels (Crafting/Cooking) + Dink LEVEL event",
    },
    "movement_world": {
        "bucket": "movement_world",
        "parameter": "plane_and_run_stride_transition",
        "action": (
            "Climb the Lumbridge Castle staircase from plane 0 -> plane 1 -> plane 2 (bank), "
            "walking 4 tiles with Run OFF then 4 tiles with Run ON."
        ),
        "expected_invariant": (
            "Walk advances 1 tile/tick and Run advances 2 tiles/tick along BFS path; "
            "staircase increments plane (z: 0->1->2) within regionId 12850."
        ),
        "telemetry_signal": "Dink regionId/location plane + WikiSync music_tracks",
    },
    "dialogue_quests_varbits": {
        "bucket": "dialogue_quests_varbits",
        "parameter": "quest_varbit_stage_advance",
        "action": "Complete one dialogue or objective step in your active F2P quest and allow ~10s for WikiSync sync.",
        "expected_invariant": (
            "Quest VarP/VarBit advances monotonically (0 NOT_STARTED -> 1 IN_PROGRESS -> 2 FINISHED) "
            "and awards QP/XP atomically on completion."
        ),
        "telemetry_signal": "WikiSync public quests map (0/1/2) + Dink QUEST event",
    },
}


def recommend_next_action(
    state: Dict[str, Any],
    dink_summary: Dict[str, Any],
    quest_rows: List[Dict[str, Any]],
    coverage_rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Deterministically select the single highest-information-gain next quest step and 1-param probe."""
    bucket_by_id = {b["id"]: b for b in coverage_rows}
    spec_by_name = {q["name"]: q for q in TRACKED_F2P_QUESTS}
    skills = state.get("skills", {}) if isinstance(state, dict) else {}

    def bucket_gain(bucket_ids: Sequence[str]) -> Tuple[int, List[str]]:
        gain = 0
        targeted: List[str] = []
        for bid in bucket_ids:
            row = bucket_by_id.get(bid)
            if not row:
                continue
            if row["status"] == "UNCOVERED":
                gain += 30 + (100 - int(row["score"]))
                targeted.append(bid)
            elif row["status"] == "PARTIAL":
                gain += 10 + (70 - int(row["score"])) // 2
                targeted.append(bid)
        return gain, targeted

    def reqs_met(qname: str) -> bool:
        reqs = spec_by_name.get(qname, {}).get("skill_reqs", {})
        return all(int(skills.get(sk, 1)) >= int(lvl) for sk, lvl in reqs.items())

    in_progress = [q for q in quest_rows if q["status"] == "IN_PROGRESS"]
    not_started = [q for q in quest_rows if q["status"] == "NOT_STARTED" and reqs_met(q["name"])]

    if in_progress:
        # Prioritize active quest with live Dink clue first, then highest uncovered-bucket gain, then canonical order
        def active_sort_key(q: Dict[str, Any]) -> Tuple[int, int, int]:
            has_clue = 1 if q.get("clue_items_seen") else 0
            gain, _ = bucket_gain(q.get("buckets", ()))
            order_idx = next((i for i, s in enumerate(TRACKED_F2P_QUESTS) if s["name"] == q["name"]), 99)
            return (-has_clue, -gain, order_idx)

        chosen = sorted(in_progress, key=active_sort_key)[0]
        gain, targeted = bucket_gain(chosen.get("buckets", ()))
        reason = (
            f"Active IN_PROGRESS quest with live clue ({', '.join(chosen['clue_items_seen'])}) — "
            f"finishing closes open VarBit state and yields {chosen['qp']} QP."
            if chosen.get("clue_items_seen")
            else f"Active IN_PROGRESS quest — completing it closes open quest VarBit state and yields {chosen['qp']} QP."
        )
        next_quest_step = {
            "quest_name": chosen["name"],
            "status": chosen["status"],
            "qp_reward": chosen["qp"],
            "varp_or_varbit": chosen["varp_or_varbit"],
            "buckets_targeted": targeted or list(chosen.get("buckets", ())),
            "information_gain": gain + 50,
            "reason": reason,
            "step": chosen["next_step"],
        }
    elif not_started:
        def unstarted_sort_key(q: Dict[str, Any]) -> Tuple[int, int, int]:
            gain, _ = bucket_gain(q.get("buckets", ()))
            has_prep = 1 if q.get("clue_items_seen") else 0
            order_idx = next((i for i, s in enumerate(TRACKED_F2P_QUESTS) if s["name"] == q["name"]), 99)
            return (-gain, -has_prep, order_idx)

        chosen = sorted(not_started, key=unstarted_sort_key)[0]
        gain, targeted = bucket_gain(chosen.get("buckets", ()))
        uncovered_hits = [b for b in targeted if bucket_by_id.get(b, {}).get("status") == "UNCOVERED"]
        if uncovered_hits:
            coverage_phrase = f"unlocks {len(uncovered_hits)} UNCOVERED bucket(s) ({', '.join(uncovered_hits)})"
        elif targeted:
            coverage_phrase = f"advances PARTIAL bucket(s) ({', '.join(targeted)})"
        else:
            coverage_phrase = "expands quest VarP/VarBit breadth"
        reason = (
            f"Highest information-gain unstarted quest with zero unmet skill reqs: {coverage_phrase} "
            f"and awards {chosen['qp']} QP."
        )
        next_quest_step = {
            "quest_name": chosen["name"],
            "status": chosen["status"],
            "qp_reward": chosen["qp"],
            "varp_or_varbit": chosen["varp_or_varbit"],
            "buckets_targeted": targeted or list(chosen.get("buckets", ())),
            "information_gain": gain,
            "reason": reason,
            "step": chosen["next_step"],
        }
    else:
        next_quest_step = {
            "quest_name": "All 8 starter F2P quests complete",
            "status": "FINISHED",
            "qp_reward": 0,
            "varp_or_varbit": "n/a",
            "buckets_targeted": [b["id"] for b in coverage_rows if b["status"] != "COVERED"],
            "information_gain": 0,
            "reason": "All 8 tracked F2P starter quests are FINISHED (19/19 QP).",
            "step": "Advance to mid-tier F2P quests (Vampyre Slayer, Demon Slayer, Dragon Slayer I) to stress boss/safespot mechanics.",
        }

    # Pick the single lowest-coverage orthogonal bucket for the 1-parameter manual probe
    # Priority: UNCOVERED first, then lowest score, then canonical bucket order
    bucket_order = {b["id"]: i for i, b in enumerate(COVERAGE_BUCKETS)}
    target_bucket = sorted(
        coverage_rows,
        key=lambda b: (0 if b["status"] == "UNCOVERED" else 1 if b["status"] == "PARTIAL" else 2, int(b["score"]), bucket_order.get(b["id"], 99)),
    )[0]
    probe = dict(ONE_PARAM_PROBES[target_bucket["id"]])
    probe["bucket_status"] = target_bucket["status"]
    probe["bucket_score"] = target_bucket["score"]

    return {
        "next_quest_step": next_quest_step,
        "one_param_probe": probe,
    }


# ---------------------------------------------------------------------------
# Offline deterministic mock fixtures
# ---------------------------------------------------------------------------


def build_mock_inputs() -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """Return deterministic offline mock fixtures (ws_snapshot, public_snapshot, dink_records)."""
    ws_snapshot: Dict[str, Any] = {
        "schema": "freerunescape.wikisync.v1",
        "source": "wikisync_mock",
        "host": WIKISYNC_HOST,
        "port": WIKISYNC_DEFAULT_PORT,
        "ts_ms": 1700000000000,
        "data": {
            "_wsType": "GetPlayer",
            "payload": {
                "loadouts": [
                    {
                        "name": "MockTestAdventurer",
                        "equipment": {
                            "weapon": {"id": 1203},
                        },
                        "skills": {
                            "atk": 4,
                            "def": 1,
                            "hp": 11,
                            "magic": 1,
                            "mining": 1,
                            "prayer": 1,
                            "ranged": 2,
                            "str": 5,
                        },
                        "buffs": {},
                    }
                ]
            },
        },
    }

    public_snapshot: Dict[str, Any] = {
        "timestamp": "2026-01-01T00:00:00Z",
        "quests": {
            "Cook's Assistant": 2,
            "X Marks the Spot": 1,
            "Sheep Shearer": 0,
            "The Restless Ghost": 0,
            "Rune Mysteries": 0,
            "Romeo & Juliet": 0,
            "Goblin Diplomacy": 0,
            "Ernest the Chicken": 0,
        },
        "levels": {
            "Attack": 4,
            "Strength": 5,
            "Defence": 1,
            "Hitpoints": 11,
            "Ranged": 2,
            "Prayer": 1,
            "Magic": 1,
            "Cooking": 4,
            "Woodcutting": 3,
            "Fishing": 1,
            "Firemaking": 2,
            "Crafting": 1,
            "Smithing": 1,
            "Mining": 1,
            "Runecraft": 1,
        },
        "music_tracks": {
            "Harmony": True,
            "Autumn Voyage": True,
            "Newbie Melody": True,
            "Start": True,
            "Book of Spells": True,
            "Spooky": True,
            "Yesteryear": True,
            "Dream": True,
        },
        "achievement_diaries": {
            "Lumbridge & Draynor": {"Easy": {"complete": False, "tasks": [False, False]}},
        },
        "combat_achievements": [],
    }

    dink_records: List[Dict[str, Any]] = [
        {
            "schema_version": "freerunescape.dink.v1",
            "received_at_utc": "2026-01-01T00:00:05Z",
            "event_type": "DEATH",
            "event": {
                "type": "DEATH",
                "world": 301,
                "regionId": 12338,
                "playerName": "MockTestAdventurer",
                "discordUser": {"id": "1234567890", "name": "MockDiscordUser"},
                "embeds": [
                    {
                        "title": "MockTestAdventurer died",
                        "url": "https://secure.runescape.com/m=hiscore_oldschool/hiscorepersonal.ws?user1=MockTestAdventurer",
                    }
                ],
                "extra": {
                    "isPvp": False,
                    "killerName": "Highwayman",
                    "killerNpcId": 2878,
                    "location": [3085, 3250, 0],
                    "valueLost": 0,
                    "keptItems": [
                        {"id": 23069, "name": "Mysterious orb", "quantity": 1, "priceEach": 0},
                        {"id": 1203, "name": "Iron dagger", "quantity": 1, "priceEach": 25},
                        {"id": 952, "name": "Spade", "quantity": 1, "priceEach": 3},
                    ],
                    "lostItems": [],
                },
            },
        },
        {
            "schema_version": "freerunescape.dink.v1",
            "received_at_utc": "2026-01-01T00:01:10Z",
            "event_type": "LOOT",
            "event": {
                "type": "LOOT",
                "world": 301,
                "regionId": 12850,
                "playerName": "MockTestAdventurer",
                "extra": {
                    "source": "Goblin",
                    "category": "NPC",
                    "items": [
                        {"id": 288, "name": "Goblin mail", "quantity": 1, "priceEach": 45},
                    ],
                },
            },
        },
    ]

    return ws_snapshot, public_snapshot, dink_records


# ---------------------------------------------------------------------------
# Report builder & Markdown renderer
# ---------------------------------------------------------------------------


def build_session_report(
    *,
    ws_snapshot: Optional[Dict[str, Any]] = None,
    public_snapshot: Optional[Dict[str, Any]] = None,
    dink_path: Optional[Path | str] = None,
    dink_events: Optional[Sequence[Dict[str, Any]]] = None,
    mock: bool = False,
    source_notes: Optional[Dict[str, Any]] = None,
    ge_prep: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble the complete sanitized `freerunescape.quest_copilot.v1` session report."""
    if mock:
        mock_ws, mock_pub, mock_dink = build_mock_inputs()
        if ws_snapshot is None:
            ws_snapshot = mock_ws
        if public_snapshot is None:
            public_snapshot = mock_pub
        if dink_path is None and dink_events is None:
            dink_events = mock_dink

    state = extract_wikisync_state(ws_snapshot, public_snapshot)

    if dink_events is not None:
        dink_summary = _summarize_dink_records(dink_events, exists=True, parse_errors=0, source_path="in-memory")
    else:
        dink_summary = load_dink_traces(dink_path)

    quest_rows = evaluate_quests(state, dink_summary)
    coverage_rows = evaluate_coverage(state, dink_summary, quest_rows)
    recommendation = recommend_next_action(state, dink_summary, quest_rows, coverage_rows)
    combat_preview = compute_melee_preview(state)

    completed_q = sum(1 for q in quest_rows if q["status"] == "FINISHED")
    in_prog_q = sum(1 for q in quest_rows if q["status"] == "IN_PROGRESS")
    not_started_q = sum(1 for q in quest_rows if q["status"] == "NOT_STARTED")
    earned_qp = sum(int(q["earned_qp"]) for q in quest_rows)
    possible_qp = sum(int(q["qp"]) for q in quest_rows)

    avg_cov = round(sum(int(c["score"]) for c in coverage_rows) / max(1, len(coverage_rows)), 1)
    cov_counts = {
        "covered": sum(1 for c in coverage_rows if c["status"] == "COVERED"),
        "partial": sum(1 for c in coverage_rows if c["status"] == "PARTIAL"),
        "uncovered": sum(1 for c in coverage_rows if c["status"] == "UNCOVERED"),
    }

    generated_at = (
        "2026-01-01T00:00:00Z"
        if mock
        else dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    )

    telemetry_sources: Dict[str, Any] = {
        "has_ws": state["source_flags"]["has_ws"],
        "ws_shape": state["source_flags"]["ws_shape"],
        "ws_ts_ms": state["source_flags"]["ws_ts_ms"],
        "has_public": state["source_flags"]["has_public"],
        "public_timestamp": state["source_flags"]["public_timestamp"],
        "dink_exists": dink_summary["exists"],
        "dink_total_events": dink_summary["total_events"],
        "dink_parse_errors": dink_summary["parse_errors"],
        "last_dink_event_utc": dink_summary["last_event_utc"],
    }
    if source_notes:
        telemetry_sources.update(sanitize_record(source_notes))

    # Strip raw per-event list bloat from top-level summary while keeping full structured fields
    dink_compact = {k: v for k, v in dink_summary.items() if k != "events"}

    report = {
        "schema": SCHEMA_VERSION,
        "generated_at_utc": generated_at,
        "mode": "mock" if mock else "live",
        "read_only": True,
        "telemetry_sources": telemetry_sources,
        "baseline": {
            "combat_level": state["combat_level"],
            "total_level": state["total_level"],
            "skills": state["skills"],
            "equipment": state["equipment"],
            "weapon_summary": combat_preview["weapon"],
            "worlds": dink_summary["worlds"],
            "regions": dink_summary["regions"],
            "planes": dink_summary["planes"],
            "music_tracks_unlocked": state["music_tracks_unlocked"],
            "music_tracks_total": state["music_tracks_total"],
            "diaries_started": state["diaries_started"],
            "combat_achievements_count": state["combat_achievements_count"],
            "buffs": state["buffs"],
            "player_pseudonyms": dink_summary["player_pseudonyms"],
        },
        "quests": quest_rows,
        "quest_summary": {
            "completed": completed_q,
            "in_progress": in_prog_q,
            "not_started": not_started_q,
            "total_tracked": len(quest_rows),
            "earned_qp": earned_qp,
            "possible_qp": possible_qp,
        },
        "coverage": coverage_rows,
        "coverage_summary": {
            "average_score": avg_cov,
            **cov_counts,
        },
        "combat_preview": combat_preview,
        "dink_summary": dink_compact,
        "recommendation": recommendation,
    }
    if ge_prep is not None:
        report["ge_prep"] = sanitize_record(ge_prep)

    return sanitize_record(report)


def render_coverage_markdown(
    report: Dict[str, Any],
    *,
    ge_prep: Optional[Dict[str, Any]] = None,
) -> str:
    """Render a clean-room, high-signal COVERAGE.md from a `freerunescape.quest_copilot.v1` report."""
    clean = sanitize_record(report)
    ge_block = sanitize_record(ge_prep) if ge_prep is not None else clean.get("ge_prep")
    ts = clean.get("telemetry_sources", {})
    base = clean.get("baseline", {})
    qsum = clean.get("quest_summary", {})
    csum = clean.get("coverage_summary", {})
    cprev = clean.get("combat_preview", {})
    dink = clean.get("dink_summary", {})
    rec = clean.get("recommendation", {})
    nq = rec.get("next_quest_step", {})
    probe = rec.get("one_param_probe", {})

    skills = base.get("skills", {})
    combat_stats = " / ".join(
        f"{abbr} {skills.get(full, '?')}"
        for abbr, full in (
            ("Atk", "Attack"),
            ("Str", "Strength"),
            ("Def", "Defence"),
            ("HP", "Hitpoints"),
            ("Rng", "Ranged"),
            ("Pray", "Prayer"),
            ("Mag", "Magic"),
        )
    )
    skilling_trained = [
        f"{s} {skills[s]}"
        for s in sorted(NON_COMBAT_F2P_SKILLS)
        if int(skills.get(s, 0)) > 1
    ]
    skilling_line = ", ".join(skilling_trained) if skilling_trained else "All level 1 (or not yet synced)"

    weapon = base.get("weapon_summary", {})
    weapon_line = (
        f"{weapon.get('name', 'Unarmed')} (id `{weapon.get('id', 0)}`, "
        f"{weapon.get('style', 'crush')}, {weapon.get('attack_speed_ticks', 4)}t, "
        f"+{weapon.get('equip_atk', 0)} atk / +{weapon.get('equip_str', 0)} str)"
    )

    pseudonyms = base.get("player_pseudonyms") or []
    identity_line = ", ".join(pseudonyms) if pseudonyms else "anonymized (no plaintext RSN stored)"

    worlds_str = ", ".join(map(str, base.get("worlds") or [])) or "none observed"
    regions_str = ", ".join(map(str, base.get("regions") or [])) or "none observed"
    planes_str = ", ".join(map(str, base.get("planes") or [])) or "none observed"
    killers_str = ", ".join(dink.get("killer_npcs") or []) or "none"

    lines: List[str] = [
        "# FreeRuneScape F2P Quest & Engine Coverage",
        "",
        f"- **Schema**: `{clean.get('schema', SCHEMA_VERSION)}` (`mode={clean.get('mode', 'live')}`, `read_only=true`)",
        f"- **Generated (UTC)**: `{clean.get('generated_at_utc', 'unknown')}`",
        (
            f"- **Telemetry Freshness**: "
            f"WikiSync WS={'OK (' + str(ts.get('ws_shape')) + ')' if ts.get('has_ws') else 'unavailable'} | "
            f"Public WikiSync={'OK (' + str(ts.get('public_timestamp') or 'synced') + ')' if ts.get('has_public') else 'unavailable'} | "
            f"Dink JSONL={ts.get('dink_total_events', 0)} events ({ts.get('dink_parse_errors', 0)} parse errors"
            + (f", last `{ts['last_dink_event_utc']}`" if ts.get("last_dink_event_utc") else "")
            + ")"
        ),
        "",
        "## Current Baseline (Anonymized)",
        "",
        f"- **Session Identity**: `{identity_line}`",
        f"- **Levels**: Combat `{base.get('combat_level', '?')}` | Total `{base.get('total_level', '?')}` | {combat_stats}",
        f"- **Trained Non-Combat Skills (>1)**: {skilling_line}",
        f"- **Equipped Weapon**: {weapon_line}",
        f"- **Observed World / Regions / Planes**: Worlds `{worlds_str}` | Regions `{regions_str}` | Planes `{planes_str}`",
        (
            f"- **World & Meta Signals**: Music tracks `{base.get('music_tracks_unlocked', 0)}/{base.get('music_tracks_total', 0)}` | "
            f"Diaries started `{base.get('diaries_started', 0)}` | "
            f"Combat Achievements `{base.get('combat_achievements_count', 0)}` | "
            f"Observed Killer NPCs: `{killers_str}`"
        ),
        "",
        "### Melee DPS & Max-Hit Preview (Equipped Weapon)",
        "",
        "| Target | HP | Accurate Max / Hit% / DPS | Aggressive Max / Hit% / DPS |",
        "| --- | ---: | --- | --- |",
    ]

    for t in cprev.get("targets", []):
        acc = t.get("accurate", {})
        agg = t.get("aggressive", {})
        lines.append(
            f"| {t.get('name')} (lvl {t.get('combat_level')}) | {t.get('max_hp')} | "
            f"{acc.get('max_hit', 0)} / {acc.get('hit_chance', 0.0) * 100:.1f}% / {acc.get('dps', 0.0):.3f} | "
            f"{agg.get('max_hit', 0)} / {agg.get('hit_chance', 0.0) * 100:.1f}% / {agg.get('dps', 0.0):.3f} |"
        )

    lines.extend(
        [
            "",
            f"## F2P Quest Progress ({qsum.get('earned_qp', 0)}/{qsum.get('possible_qp', 19)} QP — "
            f"{qsum.get('completed', 0)} Finished, {qsum.get('in_progress', 0)} In Progress, {qsum.get('not_started', 0)} Not Started)",
            "",
            "| Quest | Status | QP | VarP / VarBit | Stage Hint & Evidence |",
            "| --- | --- | ---: | --- | --- |",
        ]
    )

    for q in clean.get("quests", []):
        ev_bits = "; ".join(q.get("evidence") or [])
        hint_cell = q.get("stage_hint", "")
        if ev_bits:
            hint_cell = f"{hint_cell} ({ev_bits})"
        lines.append(
            f"| {q['name']} | `{q['status']}` | {q['earned_qp']}/{q['qp']} | `{q['varp_or_varbit']}` | {hint_cell} |"
        )

    lines.extend(
        [
            f"| **Total** | **{qsum.get('completed', 0)}/{qsum.get('total_tracked', 8)} Done** | "
            f"**{qsum.get('earned_qp', 0)}/{qsum.get('possible_qp', 19)}** | — | — |",
            "",
            f"## Orthogonal 5-Bucket Engine Coverage Matrix (Avg `{csum.get('average_score', 0.0)}/100` — "
            f"`{csum.get('covered', 0)}` Covered, `{csum.get('partial', 0)}` Partial, `{csum.get('uncovered', 0)}` Uncovered)",
            "",
            "| Bucket | Score | Status | Observed Signals | Missing Signals |",
            "| --- | ---: | --- | --- | --- |",
        ]
    )

    for b in clean.get("coverage", []):
        obs = "; ".join(b.get("signals") or ["None"])
        miss = "; ".join(b.get("missing_signals") or ["None"])
        lines.append(f"| **{b['name']}** (`{b['id']}`) | {b['score']}/100 | `{b['status']}` | {obs} | {miss} |")

    lines.extend(
        [
            "",
            "## Single Highest-Information-Gain Next Quest Step",
            "",
            f"- **Quest**: **{nq.get('quest_name', 'N/A')}** (`{nq.get('status', 'N/A')}`, `{nq.get('qp_reward', 0)} QP`, `{nq.get('varp_or_varbit', 'n/a')}`)",
            f"- **Buckets Targeted**: `{', '.join(nq.get('buckets_targeted') or [])}`",
            f"- **Why**: {nq.get('reason', '')}",
            f"- **Exact Next Step**: {nq.get('step', '')}",
            "",
            "## 1-Parameter Manual Probe (~15-30s)",
            "",
            f"- **Target Bucket**: `{probe.get('bucket', '')}` (`{probe.get('bucket_status', '')}`, `{probe.get('bucket_score', 0)}/100`)",
            f"- **Parameter**: `{probe.get('parameter', '')}`",
            f"- **Action**: {probe.get('action', '')}",
            f"- **Expected Invariant**: {probe.get('expected_invariant', '')}",
            f"- **Telemetry Signal**: {probe.get('telemetry_signal', '')}",
            "",
        ]
    )

    if isinstance(ge_block, dict):
        ttl_s = int(ge_block.get("cache_ttl_seconds", 300) or 300)
        age_s = ge_block.get("cache_age_seconds", 0.0)
        budget = int(ge_block.get("budget_gp", 0) or 0)
        tax_pol = ge_block.get("ge_tax_policy", {})
        flips = ge_block.get("flips") or []
        prep_items = ge_block.get("quest_prep_items") or []
        ge_err = ge_block.get("error")

        lines.extend(
            [
                "## Live F2P GE & Starter Quest Prep",
                "",
                (
                    f"- **GE Market Cache**: source `{ge_block.get('source', 'wiki_prices')}` | "
                    f"budget `{budget:,} gp` | cache age `{age_s}s` / TTL `{ttl_s}s` (`{ttl_s // 60}m`) | "
                    f"2% GE tax (`<{tax_pol.get('exempt_below_gp', 50)} gp` & Old School Bonds exempt, "
                    f"cap `{int(tax_pol.get('cap_gp', 5_000_000)):,} gp`)"
                    + (f" | note: `{ge_err}`" if ge_err else "")
                ),
                "",
            ]
        )

        if flips:
            lines.extend(
                [
                    "### Top F2P GE Flips",
                    "",
                    "| Item | Buy | Sell | 2% Tax | Net Margin | ROI % | 1h Vol | 4h Limit | Est. 4h Profit |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for f in flips:
                lines.append(
                    f"| {f.get('name')} (`{f.get('id')}`) | {int(f.get('buy_price', 0)):,} | "
                    f"{int(f.get('sell_price', 0)):,} | {int(f.get('ge_tax', 0)):,} | "
                    f"{int(f.get('net_margin_gp', 0)):,} | {float(f.get('roi_pct', 0.0)):.2f}% | "
                    f"{int(f.get('volume_1h', 0)):,} | {int(f.get('buy_limit_4h', 0)):,} | "
                    f"{int(f.get('est_profit_4h_limit_gp', 0)):,} |"
                )
            lines.append("")
        else:
            lines.extend(["_No F2P flips matched the current budget/volume threshold._", ""])

        if prep_items:
            lines.extend(
                [
                    "### Starter F2P Quest Prep Price Check",
                    "",
                    "| Item | Quest / Probe Use | Buy (gp) | Sell (gp) | 2% Sell Tax Note |",
                    "| --- | --- | ---: | ---: | --- |",
                ]
            )
            for it in prep_items:
                buy_v = f"{int(it['buy_price']):,}" if isinstance(it.get("buy_price"), int) else "n/a"
                sell_v = f"{int(it['sell_price']):,}" if isinstance(it.get("sell_price"), int) else "n/a"
                lines.append(
                    f"| {it.get('name')} (`{it.get('id')}`) | {it.get('purpose', '')} | "
                    f"{buy_v} | {sell_v} | {it.get('tax_note', 'n/a')} |"
                )
            lines.append("")

    lines.extend(
        [
            "## Live Check-In Command (Read-Only)",
            "",
            "```bash",
            "python3 -m tools.track_session \\",
            "  --port 37767 \\",
            "  --dink-jsonl /tmp/freerunescape-runs/dink-traces.jsonl \\",
            "  --write-md /tmp/freerunescape-runs/COVERAGE.md",
            "```",
            "",
        ]
    )

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _load_json_file(path: Path) -> Dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path.name}")
    return raw


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Strictly read-only clean-room OSRS F2P Quest & Engine Coverage Tracker."
    )
    parser.add_argument("--port", type=int, default=WIKISYNC_DEFAULT_PORT, help="Localhost WikiSync WS port (default: 37767)")
    parser.add_argument("--no-live-ws", action="store_true", help="Skip live localhost WikiSync WebSocket query")
    parser.add_argument("--no-public-sync", action="store_true", help="Skip cookie-free public WikiSync REST query")
    parser.add_argument(
        "--dink-jsonl",
        type=Path,
        default=DEFAULT_DINK_JSONL,
        help="Path to read-only Dink JSONL trace file (default: /tmp/freerunescape-runs/dink-traces.jsonl)",
    )
    parser.add_argument("--wikisync-json", type=Path, default=None, help="Load local WikiSync snapshot JSON from file")
    parser.add_argument(
        "--wikisync-public-json",
        type=Path,
        default=None,
        help="Load public WikiSync REST snapshot JSON from file",
    )
    parser.add_argument("--mock", action="store_true", help="Run deterministic offline mock fixtures (zero network)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print sanitized JSON report to stdout")
    parser.add_argument("--write-md", type=Path, default=None, help="Write rendered Markdown report to path")
    parser.add_argument("--timeout", type=float, default=2.5, help="Network timeout in seconds (default: 2.5)")
    args = parser.parse_args(argv)

    if args.mock:
        report = build_session_report(mock=True)
    else:
        ws_snapshot: Optional[Dict[str, Any]] = None
        public_snapshot: Optional[Dict[str, Any]] = None
        transient_rsn: Optional[str] = None
        source_notes: Dict[str, Any] = {}

        if args.wikisync_json is not None:
            raw_ws = _load_json_file(args.wikisync_json)
            transient_rsn = _extract_transient_rsn(raw_ws)
            ws_snapshot = sanitize_record(raw_ws, extra_redactions=(transient_rsn,) if transient_rsn else ())
        elif not args.no_live_ws:
            try:
                raw_ws = _fetch_localhost_wikisync_raw(args.port, timeout=args.timeout)
                transient_rsn = _extract_transient_rsn(raw_ws)
                ws_snapshot = sanitize_record(raw_ws, extra_redactions=(transient_rsn,) if transient_rsn else ())
            except Exception as exc:
                source_notes["ws_error"] = type(exc).__name__

        if args.wikisync_public_json is not None:
            raw_pub = _load_json_file(args.wikisync_public_json)
            public_snapshot = sanitize_record(raw_pub, extra_redactions=(transient_rsn,) if transient_rsn else ())
        elif not args.no_public_sync and transient_rsn:
            public_snapshot, pub_err = _fetch_public_wikisync_snapshot(transient_rsn, timeout=max(args.timeout, 4.0))
            if pub_err:
                source_notes["public_sync_error"] = pub_err

        # Immediately discard transient RSN before report assembly
        transient_rsn = None

        report = build_session_report(
            ws_snapshot=ws_snapshot,
            public_snapshot=public_snapshot,
            dink_path=args.dink_jsonl,
            mock=False,
            source_notes=source_notes or None,
        )

    markdown = render_coverage_markdown(report)
    if args.write_md is not None:
        args.write_md.parent.mkdir(parents=True, exist_ok=True)
        args.write_md.write_text(markdown, encoding="utf-8")

    if args.as_json:
        print(json.dumps(report, indent=2))
    elif args.write_md is None:
        print(markdown)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
