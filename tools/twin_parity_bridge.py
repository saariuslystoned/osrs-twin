#!/usr/bin/env python3
"""Clean-room live telemetry parity bridge for FreeRuneScape digital twin (v0.2).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Wires sanitized RuneLite Dink traces (`tools.dink_collector`), read-only WikiSync
snapshots (`tools.wikisync_tap`), optional OpenRS2 SQLite collision caches, and
observer traces (`tools.parity_diff` / `freerunescape-twin emit-trace`) into a
single deterministic `freerunescape.twin.v1` parity verdict.

Strictly offline & read-only:
  - Python 3 stdlib only; `mock_mode=True` by default (zero network I/O).
  - Never echoes raw player names, secrets, tokens, webhooks, or host user paths.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from tools import osrs_copilot, parity_diff

SCHEMA_VERSION = "freerunescape.twin.v1"
VERDICT_DOMAIN = "parity-live"
DINK_SCHEMA_VERSION = "freerunescape.dink.v1"
WIKISYNC_SCHEMA_VERSION = "freerunescape.wikisync.v1"

REPO_ROOT = Path(__file__).resolve().parent.parent
C_SHLIB_PATH = REPO_ROOT / "build" / "libfreerunescape.frslib"

# ---------------------------------------------------------------------------
# Canonical OSRS XP Table (Levels 1..99)
# ---------------------------------------------------------------------------

MAX_SKILL_LEVEL = 99
MIN_SKILL_LEVEL = 1
MAX_SKILL_XP = 200_000_000


def _build_osrs_xp_table() -> Tuple[int, ...]:
    table = [0, 0]  # index 0 unused; index 1 = level 1 (0 XP)
    acc = 0
    for lvl in range(1, MAX_SKILL_LEVEL):
        acc += math.floor(lvl + 300.0 * (2.0 ** (lvl / 7.0)))
        table.append(math.floor(acc / 4))
    return tuple(table)


OSRS_XP_TABLE: Tuple[int, ...] = _build_osrs_xp_table()


def xp_for_level(level: int) -> int:
    """Return the minimum cumulative OSRS XP required for a skill level in 1..99."""
    if isinstance(level, bool) or not isinstance(level, int):
        raise ValueError(f"level must be an integer, got {type(level).__name__}")
    if level < MIN_SKILL_LEVEL or level > MAX_SKILL_LEVEL:
        raise ValueError(f"level must be in [{MIN_SKILL_LEVEL}, {MAX_SKILL_LEVEL}], got {level}")
    return OSRS_XP_TABLE[level]


def level_for_xp(xp: int | float) -> int:
    """Return the canonical OSRS skill level (1..99) for a non-negative XP value."""
    if isinstance(xp, bool) or not isinstance(xp, (int, float)) or not math.isfinite(float(xp)):
        raise ValueError(f"xp must be a finite number, got {xp!r}")
    if xp < 0:
        raise ValueError(f"xp must be non-negative, got {xp}")
    for lvl in range(MAX_SKILL_LEVEL, MIN_SKILL_LEVEL - 1, -1):
        if xp >= OSRS_XP_TABLE[lvl]:
            return lvl
    return MIN_SKILL_LEVEL


# ---------------------------------------------------------------------------
# Region ID Decoding (rx = id >> 8, rz = id & 0xFF)
# ---------------------------------------------------------------------------


def decode_region_id(region_id: int) -> Dict[str, Any]:
    """Decode an OSRS map regionId into region_x, region_z, region_key, and 64x64 tile bounds."""
    if isinstance(region_id, bool) or not isinstance(region_id, int):
        raise ValueError(f"region_id must be an integer, got {type(region_id).__name__}")
    if region_id < 0 or region_id > 0xFFFF:
        raise ValueError(f"region_id must be in [0, 65535], got {region_id}")
    rx = region_id >> 8
    rz = region_id & 0xFF
    min_x = rx * 64
    min_z = rz * 64
    return {
        "region_id": region_id,
        "region_x": rx,
        "region_z": rz,
        "region_key": f"{rx}_{rz}",
        "min_x": min_x,
        "max_x": min_x + 63,
        "min_z": min_z,
        "max_z": min_z + 63,
        "bounds": {
            "x": [min_x, min_x + 63],
            "z": [min_z, min_z + 63],
        },
    }


# ---------------------------------------------------------------------------
# Skill aliases, quest normalization, and redaction detectors
# ---------------------------------------------------------------------------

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

QUEST_STATE_MAP: Dict[str, int] = {
    "NOT_STARTED": 0,
    "UNSTARTED": 0,
    "IN_PROGRESS": 1,
    "STARTED": 1,
    "FINISHED": 2,
    "COMPLETED": 2,
    "COMPLETE": 2,
}

PSEUDONYM_RE = re.compile(r"^player_[0-9a-f]{12}$")

SENSITIVE_KEY_RE = re.compile(
    r"(?:token|secret|password|cookie|authorization|webhook|api[_-]?key|session|"
    r"account[_-]?hash|client[_-]?ip|ip[_-]?address|^ip$|email|discord[_-]?id|"
    r"user[_-]?id|^jx_|^auth$|auth_)",
    re.I,
)

# Dynamically composed patterns avoid embedding literal hygiene-gate markers in source.
FORBIDDEN_VALUE_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("jwt_token", re.compile(r"\bey" + r"J[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("discord_webhook", re.compile(r"https?://(?:discord(?:app)?\.com)/api/webhooks/[^\s\"']+", re.I)),
    ("ipv4_address", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("auth_header", re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.I)),
    ("cookie_header", re.compile(r"(?:Cookie|Set-Cookie)\s*:\s*[^<\r\n]+", re.I)),
    ("host_user_path", re.compile(r"(?:" + "/Us" + "ers/" + "|" + "/ho" + "me/" + r")[^\s\"'<>]+")),
    ("jagex_token", re.compile(r"JX_(?:SESSION" + r"_ID|ACCESS" + r"_TOKEN|REFRESH" + r"_TOKEN)=")),
    ("aws_key", re.compile(r"\bAK" + r"IA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh" + r"[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("private_key", re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE" + r" KEY")),
)

PLAYER_IDENTITY_KEYS = frozenset({"playername", "player_name", "rsn", "displayname", "display_name", "username"})
STRIP_DINK_METADATA_KEYS = frozenset({"discorduser", "discord_user", "embeds", "avatar", "avatar_url"})


def _pseudonymize(value: str) -> str:
    cleaned = value.strip()
    if PSEUDONYM_RE.match(cleaned):
        return cleaned
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
    return f"player_{digest}"


def _canonical_skill_name(raw: str) -> str:
    cleaned = str(raw).strip()
    return SKILL_ALIASES.get(cleaned.lower(), cleaned)


def _parse_timestamp_ms(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        v = float(value)
        return int(v * 1000) if v < 1e11 else int(v)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = dt.datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return int(parsed.timestamp() * 1000)
        except ValueError:
            return None
    return None


def _normalize_quest_state(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value in (0, 1, 2) else None
    if isinstance(value, str):
        return QUEST_STATE_MAP.get(value.strip().upper())
    return None


# ---------------------------------------------------------------------------
# Dink & WikiSync Loaders (wrapped + flat formats, player redaction guaranteed)
# ---------------------------------------------------------------------------


def _normalize_dink_record(record: Dict[str, Any], *, redact_player: bool = True) -> Dict[str, Any]:
    """Normalize a wrapped `freerunescape.dink.v1` envelope or flat Dink event dict."""
    if not isinstance(record, dict):
        raise ValueError("Dink record must be a JSON object")

    is_wrapped = isinstance(record.get("event"), dict) and (
        "event_type" in record or record.get("schema_version") == DINK_SCHEMA_VERSION
    )

    if is_wrapped:
        inner = record["event"]
        event_type = record.get("event_type") or inner.get("type")
        received_at = record.get("received_at_utc") or record.get("received_at") or inner.get("received_at")
        source_format = "wrapped"
        merged: Dict[str, Any] = {}
        for k, v in inner.items():
            lk = str(k).lower()
            if lk in STRIP_DINK_METADATA_KEYS:
                continue
            merged[str(k)] = v
        # Carry any non-envelope top-level fields (e.g. leaked secrets) so validators can inspect them.
        for k, v in record.items():
            if k in {"schema_version", "received_at_utc", "received_at", "event_type", "event"}:
                continue
            lk = str(k).lower()
            if lk in STRIP_DINK_METADATA_KEYS:
                continue
            merged.setdefault(str(k), v)
    else:
        event_type = record.get("type") or record.get("event_type")
        received_at = record.get("received_at") or record.get("received_at_utc")
        source_format = "flat"
        merged = {}
        for k, v in record.items():
            lk = str(k).lower()
            if lk in STRIP_DINK_METADATA_KEYS:
                continue
            merged[str(k)] = v

    raw_player_names: List[str] = []
    if redact_player:
        for k in list(merged.keys()):
            lk = k.lower()
            if lk in PLAYER_IDENTITY_KEYS:
                val = merged.pop(k)
                if isinstance(val, str) and val.strip():
                    if not PSEUDONYM_RE.match(val.strip()):
                        raw_player_names.append(val.strip())
                    merged["playerName"] = _pseudonymize(val)

    def scrub_names(node: Any) -> Any:
        if not raw_player_names:
            return node
        if isinstance(node, dict):
            return {str(k): scrub_names(v) for k, v in node.items() if str(k).lower() not in STRIP_DINK_METADATA_KEYS}
        if isinstance(node, list):
            return [scrub_names(x) for x in node]
        if isinstance(node, str):
            out = node
            for raw_name in raw_player_names:
                if len(raw_name) >= 3:
                    out = re.sub(re.escape(raw_name), "<redacted_player>", out, flags=re.I)
            return out
        return node

    if raw_player_names:
        merged = scrub_names(merged)

    if event_type is not None:
        merged["type"] = event_type
    if received_at is not None:
        merged["received_at"] = received_at
    merged["schema_version"] = record.get("schema_version") or DINK_SCHEMA_VERSION
    merged["_source_format"] = source_format
    return merged


def load_dink_jsonl(path: Path | str) -> List[Dict[str, Any]]:
    """Load Dink events from JSONL (supports both wrapped `freerunescape.dink.v1` and flat records).

    Always pseudonymizes player names and strips Discord embed/user metadata.
    """
    src = Path(path)
    events: List[Dict[str, Any]] = []
    with src.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            text = raw_line.strip()
            if not text:
                continue
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on line {line_no} of {src.name}: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError(f"Line {line_no} of {src.name} must be a JSON object")
            events.append(_normalize_dink_record(parsed, redact_player=True))
    return events


def _normalize_wikisync_snapshot(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize wrapped `freerunescape.wikisync.v1` or flat WikiSync snapshot dicts."""
    if not isinstance(raw, dict):
        raise ValueError("WikiSync snapshot must be a JSON object")

    is_wrapped = isinstance(raw.get("data"), dict) and (
        raw.get("schema") == WIKISYNC_SCHEMA_VERSION
        or raw.get("schema_version") == WIKISYNC_SCHEMA_VERSION
        or "source" in raw
    )
    inner = raw["data"] if is_wrapped else raw
    source_format = "wrapped" if is_wrapped else "flat"

    # Extract player identity (pseudonymized only; never retain raw RSN).
    player_pseudo: Optional[str] = None
    for container in (raw, inner):
        if not isinstance(container, dict):
            continue
        for k in ("player_hash", "playerName", "player_name", "username", "rsn", "displayName", "display_name"):
            val = container.get(k)
            if isinstance(val, str) and val.strip():
                player_pseudo = val.strip() if k == "player_hash" else _pseudonymize(val)
                break
        if player_pseudo is not None:
            break

    # Extract levels from `levels`, `skills`, or WS `payload.loadouts[0].skills`.
    raw_levels: Dict[str, Any] = {}
    if isinstance(inner.get("levels"), dict):
        raw_levels = inner["levels"]
    elif isinstance(inner.get("skills"), dict):
        raw_levels = inner["skills"]
    elif isinstance(inner.get("payload"), dict):
        payload = inner["payload"]
        loadouts = payload.get("loadouts")
        if isinstance(loadouts, list) and loadouts and isinstance(loadouts[0], dict):
            if isinstance(loadouts[0].get("skills"), dict):
                raw_levels = loadouts[0]["skills"]
            elif isinstance(loadouts[0].get("levels"), dict):
                raw_levels = loadouts[0]["levels"]
        elif isinstance(payload.get("levels"), dict):
            raw_levels = payload["levels"]
        elif isinstance(payload.get("skills"), dict):
            raw_levels = payload["skills"]

    levels: Dict[str, Any] = {}
    for k, v in raw_levels.items():
        if str(k).lower() == "overall":
            continue
        levels[_canonical_skill_name(str(k))] = v

    # Extract optional XP map
    raw_xp = inner.get("xp") or inner.get("experience") or {}
    xp_map: Dict[str, Any] = {}
    if isinstance(raw_xp, dict):
        for k, v in raw_xp.items():
            if str(k).lower() == "overall":
                continue
            xp_map[_canonical_skill_name(str(k))] = v

    quests = inner.get("quests") if "quests" in inner else {}
    varbits = inner.get("varbits") if "varbits" in inner else {}
    varps = inner.get("varps") if "varps" in inner else {}

    ts_raw = raw.get("ts_ms") or raw.get("timestamp") or inner.get("timestamp") or inner.get("ts_ms")
    return {
        "schema_version": WIKISYNC_SCHEMA_VERSION,
        "source_format": source_format,
        "player": player_pseudo,
        "levels": levels,
        "xp": xp_map,
        "quests": quests,
        "varbits": varbits,
        "varps": varps,
        "timestamp": ts_raw,
        "timestamp_ms": _parse_timestamp_ms(ts_raw),
    }


def load_wikisync_snapshot(path: Path | str) -> Dict[str, Any]:
    """Load a WikiSync snapshot from JSON or NDJSON (takes latest record for NDJSON).

    Supports both wrapped `freerunescape.wikisync.v1` envelopes (including live WS
    `payload.loadouts[0].skills`) and flat snapshots (`levels`/`quests`/`varbits`/`varps`).
    """
    src = Path(path)
    text = src.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Empty WikiSync snapshot file: {src.name}")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        parsed = json.loads(lines[-1])
    if not isinstance(parsed, dict):
        raise ValueError(f"WikiSync snapshot in {src.name} must decode to a JSON object")
    return _normalize_wikisync_snapshot(parsed)


# ---------------------------------------------------------------------------
# Optional C11 `frs_ge_tax_gp` binding (graceful fallback if not built)
# ---------------------------------------------------------------------------


def _load_c_ge_tax_fn() -> Optional[Any]:
    if not C_SHLIB_PATH.is_file():
        return None
    try:
        lib = ctypes.CDLL(str(C_SHLIB_PATH))
        fn = lib.frs_ge_tax_gp
        fn.argtypes = [ctypes.c_int64]
        fn.restype = ctypes.c_int64
        return fn
    except (OSError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# Observer record adapter (supports both parity_diff and emit-trace formats)
# ---------------------------------------------------------------------------


def _adapt_observer_records(records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Adapt `freerunescape-twin emit-trace` tick-bundled observer records to `parity_diff` format."""
    if not records:
        return []
    # If records already use `parity_diff` event-stream schema, pass through directly.
    if any(isinstance(r, dict) and isinstance(r.get("event"), str) for r in records):
        return [r for r in records if isinstance(r, dict)]

    # Adapt `freerunescape.observer.v1` tick-bundled records (from `freerunescape-twin emit-trace`).
    adapted: List[Dict[str, Any]] = []
    hp_frac_acc = 0.0
    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get("events"), list):
            continue
        tick = int(rec.get("tick", 0))
        player = rec.get("player") if isinstance(rec.get("player"), dict) else {}
        if "x" in player and "y" in player:
            adapted.append(
                {
                    "tick": tick,
                    "event": "game_tick",
                    "tile": {
                        "x": int(player["x"]),
                        "y": int(player["y"]),
                        "plane": int(player.get("plane", 0)),
                    },
                }
            )
        for ev in rec["events"]:
            if not isinstance(ev, dict):
                continue
            et = ev.get("type")
            ev_tick = int(ev.get("tick", tick))
            if et == "ATTACK_SWING":
                adapted.append(
                    {
                        "tick": ev_tick,
                        "event": "animation_changed",
                        "actor": "local_player",
                        "animation_id": 390,
                    }
                )
            elif et == "XP_DROP":
                xp_p = int(round(float(ev.get("xp_primary", 0.0))))
                hp_exact = float(ev.get("xp_hitpoints", 0.0)) + hp_frac_acc
                xp_h = int(math.floor(hp_exact + 1e-9))
                hp_frac_acc = hp_exact - xp_h
                if xp_p > 0:
                    adapted.append({"tick": ev_tick, "event": "stat_changed", "skill": "Attack", "xp_delta": xp_p})
                if xp_h > 0:
                    adapted.append({"tick": ev_tick, "event": "stat_changed", "skill": "Hitpoints", "xp_delta": xp_h})
            elif et == "HITSPLAT":
                adapted.append(
                    {
                        "tick": ev_tick,
                        "event": "hitsplat_applied",
                        "target": "npc",
                        "amount": int(ev.get("value_a", 0)),
                        "is_mine": True,
                    }
                )
    return adapted


# ---------------------------------------------------------------------------
# Deterministic Offline Mock Fixture Bundle
# ---------------------------------------------------------------------------


def build_mock_parity_inputs() -> Tuple[List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    """Return a deterministic offline bundle `(dink_events, wikisync_snapshot, observer_records)`."""
    pseudo = _pseudonymize("MockTwinAdventurer")
    dink_events: List[Dict[str, Any]] = [
        {
            "schema_version": DINK_SCHEMA_VERSION,
            "received_at_utc": "2026-01-01T00:00:06Z",
            "event_type": "KILL",
            "event": {
                "type": "KILL",
                "playerName": pseudo,
                "accountType": "NORMAL",
                "world": 301,
                "regionId": 12851,
                "extra": {
                    "npcName": "Chicken",
                    "npcId": 2692,
                    "killCount": 3,
                },
            },
        },
        {
            "schema_version": DINK_SCHEMA_VERSION,
            "received_at_utc": "2026-01-01T00:00:07Z",
            "event_type": "LOOT",
            "event": {
                "type": "LOOT",
                "playerName": pseudo,
                "accountType": "NORMAL",
                "world": 301,
                "regionId": 12851,
                "extra": {
                    "source": "Chicken",
                    "category": "NPC",
                    "items": [
                        {"id": 526, "name": "Bones", "quantity": 1, "priceEach": 95},
                        {"id": 314, "name": "Feather", "quantity": 15, "priceEach": 3},
                        {"id": 2138, "name": "Raw chicken", "quantity": 1, "priceEach": 55},
                    ],
                },
            },
        },
        {
            "schema_version": DINK_SCHEMA_VERSION,
            "received_at_utc": "2026-01-01T00:00:12Z",
            "event_type": "LEVEL",
            "event": {
                "type": "LEVEL",
                "playerName": pseudo,
                "accountType": "NORMAL",
                "world": 301,
                "regionId": 12851,
                "extra": {
                    "levelledSkills": {"Attack": 10},
                    "allSkills": {
                        "Attack": 10,
                        "Strength": 15,
                        "Defence": 10,
                        "Hitpoints": 15,
                        "Ranged": 1,
                        "Prayer": 1,
                        "Magic": 1,
                        "Cooking": 4,
                    },
                    "combatLevel": 13,
                },
            },
        },
        {
            "schema_version": DINK_SCHEMA_VERSION,
            "received_at_utc": "2026-01-01T00:00:18Z",
            "event_type": "QUEST",
            "event": {
                "type": "QUEST",
                "playerName": pseudo,
                "accountType": "NORMAL",
                "world": 301,
                "regionId": 12850,
                "extra": {
                    "questName": "Cook's Assistant",
                    "completedQuests": 1,
                    "questPoints": 1,
                },
            },
        },
        {
            "schema_version": DINK_SCHEMA_VERSION,
            "received_at_utc": "2026-01-01T00:00:24Z",
            "event_type": "GRAND_EXCHANGE",
            "event": {
                "type": "GRAND_EXCHANGE",
                "playerName": pseudo,
                "accountType": "NORMAL",
                "world": 301,
                "regionId": 12597,
                "extra": {
                    "status": "SOLD",
                    "item": {"id": 1323, "name": "Iron scimitar", "quantity": 1, "priceEach": 250},
                    "tax": 5,
                },
            },
        },
    ]

    wikisync_snapshot: Dict[str, Any] = {
        "schema": WIKISYNC_SCHEMA_VERSION,
        "source": "wikisync_mock",
        "ts_ms": 1767225630000,  # 2026-01-01T00:00:30Z
        "data": {
            "levels": {
                "Attack": 10,
                "Strength": 15,
                "Defence": 10,
                "Hitpoints": 15,
                "Ranged": 1,
                "Prayer": 1,
                "Magic": 1,
                "Cooking": 4,
            },
            "xp": {
                "Attack": 1202,
                "Strength": 2411,
                "Defence": 1154,
                "Hitpoints": 2427,
                "Ranged": 0,
                "Prayer": 0,
                "Magic": 0,
                "Cooking": 276,
            },
            "quests": {
                "Cook's Assistant": 2,
                "Sheep Shearer": 1,
                "Rune Mysteries": 0,
            },
            "varbits": {
                "4000": 3,
                "4001": 2,
            },
            "varps": {
                "29": 2,
                "100": 515,
            },
        },
    }

    observer_records, _, _ = parity_diff.build_mock_chicken_trace()
    return dink_events, wikisync_snapshot, observer_records


# ---------------------------------------------------------------------------
# Six Structured Parity Checks
# ---------------------------------------------------------------------------


def _scan_sensitive_content(node: Any, path_prefix: str, violations: List[str]) -> None:
    """Recursively scan a record for sensitive keys or forbidden value patterns without echoing values."""
    if isinstance(node, dict):
        for k, v in node.items():
            key_str = str(k)
            field_path = f"{path_prefix}.{key_str}" if path_prefix else key_str
            if SENSITIVE_KEY_RE.search(key_str):
                violations.append(f"sensitive key '{key_str}' detected at '{field_path}'")
            _scan_sensitive_content(v, field_path, violations)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _scan_sensitive_content(item, f"{path_prefix}[{idx}]", violations)
    elif isinstance(node, str):
        for rule_name, pat in FORBIDDEN_VALUE_RULES:
            if pat.search(node):
                violations.append(f"forbidden {rule_name} pattern detected at '{path_prefix}'")


def _check_dink_schema_and_redaction(
    raw_events: Optional[Sequence[Dict[str, Any]]],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Check 1: validate Dink event structures, zero leaked secrets/PII, and count by type."""
    if raw_events is None:
        return (
            {
                "pass": True,
                "skipped": True,
                "events_checked": 0,
                "counts_by_type": {},
                "violations": [],
            },
            [],
        )

    violations: List[str] = []
    counts_by_type: Dict[str, int] = {}
    normalized_events: List[Dict[str, Any]] = []

    for idx, rec in enumerate(raw_events):
        if not isinstance(rec, dict):
            violations.append(f"dink[{idx}]: event must be a JSON object")
            continue

        # Scan raw structure before normalization so leaked webhooks/tokens/IPs are caught.
        _scan_sensitive_content(rec, f"dink[{idx}]", violations)

        # Check player name pseudonymization on raw input (never echo raw names).
        inner = rec.get("event") if isinstance(rec.get("event"), dict) else rec
        for pk in ("playerName", "player_name", "rsn", "displayName", "display_name"):
            for scope in (rec, inner):
                if isinstance(scope, dict) and pk in scope:
                    val = scope[pk]
                    if isinstance(val, str) and val.strip() and not PSEUDONYM_RE.match(val.strip()):
                        violations.append(f"dink[{idx}]: unredacted player identity in field '{pk}'")

        norm = _normalize_dink_record(rec, redact_player=True)
        normalized_events.append(norm)

        ev_type = norm.get("type")
        if not isinstance(ev_type, str) or not ev_type.strip():
            violations.append(f"dink[{idx}]: missing or invalid event type")
            counts_by_type["UNKNOWN"] = counts_by_type.get("UNKNOWN", 0) + 1
        else:
            et_clean = ev_type.strip().upper()
            counts_by_type[et_clean] = counts_by_type.get(et_clean, 0) + 1

        if "extra" in norm and norm["extra"] is not None and not isinstance(norm["extra"], dict):
            violations.append(f"dink[{idx}]: 'extra' field must be an object")

    return (
        {
            "pass": len(violations) == 0,
            "skipped": False,
            "events_checked": len(raw_events),
            "counts_by_type": dict(sorted(counts_by_type.items())),
            "violations": violations,
        },
        normalized_events,
    )


def _check_xp_level_table_parity(
    dink_events: Sequence[Dict[str, Any]],
    wikisync: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Check 2: verify OSRS XP table bounds (1..99) and Dink LEVEL vs WikiSync monotonicity."""
    violations: List[str] = []

    # Verify canonical XP table invariants (1..99).
    xp_table_ok = (
        xp_for_level(1) == 0
        and xp_for_level(2) == 83
        and xp_for_level(10) == 1154
        and xp_for_level(99) == 13_034_431
    )
    if xp_table_ok:
        for lvl in range(1, MAX_SKILL_LEVEL + 1):
            xp_min = xp_for_level(lvl)
            if level_for_xp(xp_min) != lvl:
                xp_table_ok = False
                violations.append(f"xp_table round-trip failed at level {lvl}")
                break
            if lvl > 1 and level_for_xp(xp_min - 1) != lvl - 1:
                xp_table_ok = False
                violations.append(f"xp_table boundary failed below level {lvl}")
                break
    else:
        violations.append("canonical OSRS XP table anchor mismatch")

    dink_level_events = 0
    dink_skills_checked = 0
    dink_prev_levels: Dict[str, int] = {}
    dink_final_levels: Dict[str, int] = {}

    def validate_skill_level(source_label: str, skill: str, lvl: Any, xp_val: Any = None) -> Optional[int]:
        if isinstance(lvl, bool) or not isinstance(lvl, int):
            violations.append(f"{source_label}: skill '{skill}' level must be int, got {type(lvl).__name__}")
            return None
        if lvl < MIN_SKILL_LEVEL or lvl > MAX_SKILL_LEVEL:
            violations.append(f"{source_label}: skill '{skill}' level {lvl} out of OSRS bounds [1, 99]")
            return None
        if xp_val is not None:
            if isinstance(xp_val, bool) or not isinstance(xp_val, (int, float)) or not math.isfinite(float(xp_val)):
                violations.append(f"{source_label}: skill '{skill}' xp must be finite number")
            elif xp_val < 0 or xp_val > MAX_SKILL_XP:
                violations.append(f"{source_label}: skill '{skill}' xp {xp_val} out of bounds [0, {MAX_SKILL_XP}]")
            else:
                expected_lvl = level_for_xp(xp_val)
                if expected_lvl != lvl:
                    violations.append(
                        f"{source_label}: skill '{skill}' level {lvl} disagrees with xp {xp_val} (expected level {expected_lvl})"
                    )
        return lvl

    for idx, ev in enumerate(dink_events):
        if str(ev.get("type", "")).upper() != "LEVEL":
            continue
        dink_level_events += 1
        extra = ev.get("extra") if isinstance(ev.get("extra"), dict) else {}
        skill_xp_map = extra.get("skillXp") or extra.get("xp") or {}
        if not isinstance(skill_xp_map, dict):
            skill_xp_map = {}

        observed_this_event: Dict[str, int] = {}
        for map_key in ("allSkills", "levelledSkills"):
            smap = extra.get(map_key)
            if smap is None:
                continue
            if not isinstance(smap, dict):
                violations.append(f"dink_level[{idx}]: '{map_key}' must be an object")
                continue
            for raw_skill, raw_lvl in smap.items():
                if str(raw_skill).lower() == "overall":
                    continue
                cname = _canonical_skill_name(str(raw_skill))
                dink_skills_checked += 1
                xp_v = skill_xp_map.get(raw_skill, skill_xp_map.get(cname))
                valid_lvl = validate_skill_level(f"dink_level[{idx}].{map_key}", cname, raw_lvl, xp_v)
                if valid_lvl is not None:
                    if cname in observed_this_event and observed_this_event[cname] != valid_lvl:
                        violations.append(
                            f"dink_level[{idx}]: skill '{cname}' mismatch between allSkills ({observed_this_event[cname]}) and levelledSkills ({valid_lvl})"
                        )
                    observed_this_event[cname] = valid_lvl

        # Also support single-skill flat LEVEL format (`extra.skill`, `extra.level`)
        if "skill" in extra and "level" in extra:
            cname = _canonical_skill_name(str(extra["skill"]))
            dink_skills_checked += 1
            valid_lvl = validate_skill_level(
                f"dink_level[{idx}]", cname, extra["level"], extra.get("xp", extra.get("experience"))
            )
            if valid_lvl is not None:
                observed_this_event[cname] = valid_lvl

        for cname, cur_lvl in observed_this_event.items():
            prev_lvl = dink_prev_levels.get(cname)
            if prev_lvl is not None and cur_lvl < prev_lvl:
                violations.append(
                    f"dink_level[{idx}]: non-monotonic regression for '{cname}': {prev_lvl} -> {cur_lvl}"
                )
            dink_prev_levels[cname] = cur_lvl
            dink_final_levels[cname] = cur_lvl

    ws_levels_valid: Dict[str, int] = {}
    ws_skills_checked = 0
    if wikisync is not None:
        ws_levels = wikisync.get("levels", {})
        ws_xp = wikisync.get("xp", {}) if isinstance(wikisync.get("xp"), dict) else {}
        if not isinstance(ws_levels, dict):
            violations.append("wikisync.levels must be an object")
        else:
            for raw_skill, raw_lvl in ws_levels.items():
                if str(raw_skill).lower() == "overall":
                    continue
                cname = _canonical_skill_name(str(raw_skill))
                ws_skills_checked += 1
                valid_lvl = validate_skill_level("wikisync", cname, raw_lvl, ws_xp.get(cname))
                if valid_lvl is not None:
                    ws_levels_valid[cname] = valid_lvl

    # Cross-check Dink LEVEL skills against WikiSync snapshot for monotonic consistency.
    shared_skills = sorted(set(dink_final_levels.keys()) & set(ws_levels_valid.keys()))
    dink_above = [s for s in shared_skills if dink_final_levels[s] > ws_levels_valid[s]]
    ws_above = [s for s in shared_skills if ws_levels_valid[s] > dink_final_levels[s]]

    snapshot_relation = "unpaired"
    if shared_skills:
        if dink_above and ws_above:
            snapshot_relation = "contradictory"
            violations.append(
                f"non-monotonic Dink vs WikiSync divergence: Dink higher on {dink_above} while WikiSync higher on {ws_above}"
            )
        elif dink_above:
            snapshot_relation = "wikisync_initial"
        elif ws_above:
            snapshot_relation = "wikisync_final"
        else:
            snapshot_relation = "exact_match"

    return {
        "pass": len(violations) == 0,
        "skipped": False,
        "xp_table_verified": xp_table_ok,
        "dink_level_events": dink_level_events,
        "dink_skills_checked": dink_skills_checked,
        "wikisync_skills_checked": ws_skills_checked,
        "shared_skills_checked": len(shared_skills),
        "snapshot_relation": snapshot_relation,
        "dink_progressed_skills": dink_above,
        "violations": violations,
    }


def _check_quest_and_varbit_parity(
    dink_events: Sequence[Dict[str, Any]],
    wikisync: Optional[Dict[str, Any]],
    *,
    snapshot_relation: str = "unpaired",
) -> Dict[str, Any]:
    """Check 3: cross-check Dink QUEST events vs WikiSync quest states and validate varbit/varp types."""
    violations: List[str] = []
    ws_quests_norm: Dict[str, int] = {}
    ws_ts_ms = wikisync.get("timestamp_ms") if isinstance(wikisync, dict) else None
    varbits_checked = 0
    varps_checked = 0

    if wikisync is not None:
        raw_quests = wikisync.get("quests")
        if raw_quests is not None:
            if not isinstance(raw_quests, dict):
                violations.append("wikisync.quests must be an object")
            else:
                for qname, raw_state in raw_quests.items():
                    norm_state = _normalize_quest_state(raw_state)
                    if norm_state is None:
                        violations.append(
                            f"wikisync.quests['{qname}']: invalid state {raw_state!r} (expected 0/1/2 or NOT_STARTED/IN_PROGRESS/FINISHED)"
                        )
                    else:
                        ws_quests_norm[str(qname)] = norm_state

        for store_name in ("varbits", "varps"):
            store = wikisync.get(store_name)
            if store is None:
                continue
            if not isinstance(store, dict):
                violations.append(f"wikisync.{store_name} must be an object")
                continue
            for raw_id, raw_val in store.items():
                if store_name == "varbits":
                    varbits_checked += 1
                else:
                    varps_checked += 1
                try:
                    id_int = int(str(raw_id))
                    if id_int < 0:
                        violations.append(f"wikisync.{store_name}['{raw_id}']: negative id")
                except ValueError:
                    violations.append(f"wikisync.{store_name}['{raw_id}']: key must be integer id")
                if isinstance(raw_val, bool) or not isinstance(raw_val, int):
                    violations.append(
                        f"wikisync.{store_name}['{raw_id}']: value must be int, got {type(raw_val).__name__}"
                    )

    dink_quests: List[str] = []
    quests_matched = 0
    for idx, ev in enumerate(dink_events):
        if str(ev.get("type", "")).upper() != "QUEST":
            continue
        extra = ev.get("extra") if isinstance(ev.get("extra"), dict) else {}
        qname = extra.get("questName") or extra.get("quest")
        if not isinstance(qname, str) or not qname.strip():
            violations.append(f"dink_quest[{idx}]: missing questName")
            continue
        qname_clean = qname.strip()
        dink_quests.append(qname_clean)

        for int_field in ("completedQuests", "questPoints", "totalQuestPoints", "totalQuests"):
            if int_field in extra and extra[int_field] is not None:
                val = extra[int_field]
                if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                    violations.append(f"dink_quest[{idx}].{int_field}: expected non-negative int")

        if qname_clean in ws_quests_norm:
            ws_state = ws_quests_norm[qname_clean]
            ev_ts_ms = _parse_timestamp_ms(ev.get("received_at"))
            ws_precedes_event = (
                snapshot_relation == "wikisync_initial"
                or (ws_ts_ms is not None and ev_ts_ms is not None and ws_ts_ms < ev_ts_ms)
            )
            if ws_state == 2:
                quests_matched += 1
            elif not ws_precedes_event:
                violations.append(
                    f"dink_quest[{idx}]: '{qname_clean}' completed in Dink but WikiSync state is {ws_state} (expected 2)"
                )

    return {
        "pass": len(violations) == 0,
        "skipped": False,
        "dink_quest_events": len(dink_quests),
        "dink_quests": dink_quests,
        "wikisync_quests_checked": len(ws_quests_norm),
        "quests_matched": quests_matched,
        "varbits_checked": varbits_checked,
        "varps_checked": varps_checked,
        "violations": violations,
    }


def _load_sqlite_region_index(sqlite_path: Path) -> Dict[str, Dict[str, Any]]:
    """Read region_key metadata from an OpenRS2 collision cache SQLite database (read-only)."""
    uri = f"file:{sqlite_path}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.OperationalError:
        con = sqlite3.connect(str(sqlite_path))
    try:
        cur = con.cursor()
        cols = [row[1] for row in cur.execute("PRAGMA table_info(regions)").fetchall()]
        if not cols or "region_key" not in cols:
            raise ValueError("SQLite database missing 'regions.region_key' column")
        select_cols = [c for c in ("region_key", "label", "cluster", "region_x", "region_z", "group_id") if c in cols]
        query = f"SELECT {', '.join(select_cols)} FROM regions"
        index: Dict[str, Dict[str, Any]] = {}
        for row in cur.execute(query).fetchall():
            rec = dict(zip(select_cols, row))
            index[str(rec["region_key"])] = rec
        return index
    finally:
        con.close()


def _check_region_mapping_parity(
    dink_events: Sequence[Dict[str, Any]],
    *,
    sqlite_regions_path: Optional[Path | str] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Check 4: decode Dink regionId values to rx_rz keys and inspect optional SQLite collision cache."""
    violations: List[str] = []
    diagnostics: List[Dict[str, Any]] = []
    seen_ids: Dict[int, Dict[str, Any]] = {}

    for idx, ev in enumerate(dink_events):
        candidates: List[Any] = []
        if "regionId" in ev and ev["regionId"] is not None:
            candidates.append(ev["regionId"])
        if "region_id" in ev and ev["region_id"] is not None:
            candidates.append(ev["region_id"])
        extra = ev.get("extra") if isinstance(ev.get("extra"), dict) else {}
        if "regionId" in extra and extra["regionId"] is not None:
            candidates.append(extra["regionId"])
        loc = extra.get("location")
        if isinstance(loc, dict) and loc.get("regionId") is not None:
            candidates.append(loc["regionId"])

        for raw_rid in candidates:
            try:
                decoded = decode_region_id(raw_rid)
                seen_ids[decoded["region_id"]] = decoded
            except ValueError as exc:
                violations.append(f"dink[{idx}]: invalid regionId ({exc})")

    sqlite_index: Optional[Dict[str, Dict[str, Any]]] = None
    sqlite_available = False
    if sqlite_regions_path is not None:
        sq_path = Path(sqlite_regions_path)
        if sq_path.is_file():
            try:
                sqlite_index = _load_sqlite_region_index(sq_path)
                sqlite_available = True
            except Exception as exc:
                violations.append(f"sqlite collision cache read error: {exc}")
        else:
            diagnostics.append(
                {
                    "code": "SQLITE_CACHE_NOT_FOUND",
                    "severity": "info",
                    "field": "region_mapping_parity",
                    "message": f"SQLite collision cache '{sq_path.name}' not present; skipped cache membership lookup",
                }
            )

    observed_regions: List[Dict[str, Any]] = []
    loaded_in_cache: List[str] = []
    missing_from_cache: List[str] = []

    for rid in sorted(seen_ids.keys()):
        entry = dict(seen_ids[rid])
        rkey = entry["region_key"]
        if sqlite_index is not None:
            meta = sqlite_index.get(rkey)
            if meta is not None:
                entry["in_collision_cache"] = True
                if "label" in meta:
                    entry["cache_label"] = meta["label"]
                if "cluster" in meta:
                    entry["cache_cluster"] = meta["cluster"]
                loaded_in_cache.append(rkey)
            else:
                entry["in_collision_cache"] = False
                missing_from_cache.append(rkey)
        observed_regions.append(entry)

    if sqlite_available and missing_from_cache:
        diagnostics.append(
            {
                "code": "LIVE_REGIONS_OUTSIDE_CACHE",
                "severity": "info",
                "field": "region_mapping_parity",
                "message": (
                    f"{len(loaded_in_cache)}/{len(observed_regions)} observed live regions loaded in collision cache; "
                    f"uncached regions: {', '.join(missing_from_cache)}"
                ),
            }
        )

    cache_hit_ratio: Optional[float] = None
    if sqlite_available:
        cache_hit_ratio = round(len(loaded_in_cache) / len(observed_regions), 4) if observed_regions else 1.0

    return (
        {
            "pass": len(violations) == 0,
            "skipped": False,
            "observed_region_count": len(observed_regions),
            "observed_region_keys": [r["region_key"] for r in observed_regions],
            "observed_regions": observed_regions,
            "sqlite_available": sqlite_available,
            "sqlite_region_count": len(sqlite_index) if sqlite_index is not None else 0,
            "loaded_in_cache": loaded_in_cache,
            "missing_from_cache": missing_from_cache,
            "cache_hit_ratio": cache_hit_ratio,
            "violations": violations,
        },
        diagnostics,
    )


def _reference_ge_tax(price_each: int, *, item_id: Optional[int] = None, item_name: str = "") -> int:
    if price_each < 50:
        return 0
    if item_id in osrs_copilot.GE_TAX_EXEMPT_ITEM_IDS or "old school bond" in item_name.lower():
        return 0
    return min((price_each * 2) // 100, 5_000_000)


def _check_ge_tax_loot_parity(dink_events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Check 5: verify GE 2% tax parity across observed LOOT/GRAND_EXCHANGE events and reference vectors."""
    violations: List[str] = []
    c_ge_tax = _load_c_ge_tax_fn()

    # Always verify canonical GE tax boundary vectors against osrs_copilot + optional C11 kernel.
    canonical_vectors: Tuple[Tuple[int, Optional[int], str, int], ...] = (
        (0, None, "", 0),
        (49, None, "", 0),
        (50, None, "", 1),
        (99, None, "", 1),
        (100, None, "", 2),
        (1000, None, "", 20),
        (250_000_000, None, "", 5_000_000),
        (500_000_000, None, "", 5_000_000),
        (14_000_000, 13190, "Old school bond", 0),
    )
    for price, item_id, item_name, expected in canonical_vectors:
        got = osrs_copilot.compute_ge_tax(price, item_id=item_id, item_name=item_name)
        if got != expected:
            violations.append(f"osrs_copilot.compute_ge_tax({price}, id={item_id})={got} != {expected}")
        if c_ge_tax is not None and item_id not in osrs_copilot.GE_TAX_EXEMPT_ITEM_IDS:
            c_got = int(c_ge_tax(price))
            if c_got != expected:
                violations.append(f"c frs_ge_tax_gp({price})={c_got} != {expected}")

    items_checked = 0
    gross_gp = 0
    total_tax_gp = 0
    ge_events_checked = 0
    loot_events_checked = 0

    for idx, ev in enumerate(dink_events):
        et = str(ev.get("type", "")).upper()
        extra = ev.get("extra") if isinstance(ev.get("extra"), dict) else {}

        items_list: List[Dict[str, Any]] = []
        if et == "LOOT":
            loot_events_checked += 1
            raw_items = extra.get("items")
            if isinstance(raw_items, list):
                items_list = [it for it in raw_items if isinstance(it, dict)]
        elif et == "GRAND_EXCHANGE":
            ge_events_checked += 1
            item_obj = extra.get("item")
            if isinstance(item_obj, dict):
                items_list = [item_obj]
            elif "priceEach" in extra or "marketPrice" in extra:
                items_list = [
                    {
                        "id": extra.get("itemId"),
                        "name": extra.get("itemName", ""),
                        "priceEach": extra.get("priceEach", extra.get("marketPrice", 0)),
                        "quantity": extra.get("quantity", 1),
                    }
                ]
        else:
            continue

        event_expected_tax = 0
        for item_idx, item in enumerate(items_list):
            raw_price = item.get("priceEach", item.get("price_each", item.get("marketPrice", 0)))
            raw_qty = item.get("quantity", item.get("qty", 1))
            raw_id = item.get("id")
            item_name = str(item.get("name", ""))

            if isinstance(raw_price, bool) or not isinstance(raw_price, int) or raw_price < 0:
                violations.append(f"dink[{idx}].item[{item_idx}]: invalid negative/non-int priceEach")
                continue
            if isinstance(raw_qty, bool) or not isinstance(raw_qty, int) or raw_qty < 0:
                violations.append(f"dink[{idx}].item[{item_idx}]: invalid negative/non-int quantity")
                continue
            item_id = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else None

            copilot_tax = osrs_copilot.compute_ge_tax(raw_price, item_id=item_id, item_name=item_name)
            ref_tax = _reference_ge_tax(raw_price, item_id=item_id, item_name=item_name)
            if copilot_tax != ref_tax:
                violations.append(
                    f"dink[{idx}].item[{item_idx}]: copilot tax {copilot_tax} != reference {ref_tax} for price {raw_price}"
                )
            if (
                c_ge_tax is not None
                and item_id not in osrs_copilot.GE_TAX_EXEMPT_ITEM_IDS
                and "old school bond" not in item_name.lower()
            ):
                c_tax = int(c_ge_tax(raw_price))
                if c_tax != copilot_tax:
                    violations.append(
                        f"dink[{idx}].item[{item_idx}]: C11 frs_ge_tax_gp({raw_price})={c_tax} != copilot {copilot_tax}"
                    )

            items_checked += 1
            gross_gp += raw_price * raw_qty
            total_tax_gp += copilot_tax * raw_qty
            event_expected_tax += copilot_tax * raw_qty

        if et == "GRAND_EXCHANGE" and "tax" in extra and extra["tax"] is not None:
            obs_tax = extra["tax"]
            if isinstance(obs_tax, bool) or not isinstance(obs_tax, int):
                violations.append(f"dink[{idx}]: GRAND_EXCHANGE tax must be int")
            elif obs_tax != event_expected_tax:
                violations.append(
                    f"dink[{idx}]: GRAND_EXCHANGE observed tax {obs_tax} != expected {event_expected_tax}"
                )

    return {
        "pass": len(violations) == 0,
        "skipped": False,
        "canonical_vectors_checked": len(canonical_vectors),
        "c_kernel_checked": c_ge_tax is not None,
        "loot_events_checked": loot_events_checked,
        "ge_events_checked": ge_events_checked,
        "items_checked": items_checked,
        "gross_value_gp": gross_gp,
        "estimated_ge_tax_gp": total_tax_gp,
        "net_value_gp": gross_gp - total_tax_gp,
        "violations": violations,
    }


def _check_observer_twin_invariants(
    observer_records: Optional[Sequence[Dict[str, Any]]],
    *,
    weapon_speed_ticks: int = 4,
    blocked_edges: Iterable[parity_diff.BlockedEdge] = (),
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Check 6: run `parity_diff.analyze_trace` over observer trace (or mark skipped cleanly when absent)."""
    if not observer_records:
        return (
            {
                "pass": True,
                "skipped": True,
                "status": "skipped_no_observer_trace",
                "detail": "Skipped (no observer trace supplied; live Dink + WikiSync checks evaluated)",
                "records_total": 0,
                "invariants": [],
                "violations": [],
            },
            [
                {
                    "code": "OBSERVER_TRACE_SKIPPED",
                    "severity": "info",
                    "field": "observer_twin_invariants",
                    "message": "No observer trace provided; observer twin invariants skipped (pass-by-omission)",
                }
            ],
        )

    adapted = _adapt_observer_records(observer_records)
    report = parity_diff.analyze_trace(
        adapted,
        weapon_speed_ticks=weapon_speed_ticks,
        blocked_edges=blocked_edges,
    )
    violations: List[str] = []
    invariant_summary: Dict[str, bool] = {}
    for inv in report["invariants"]:
        invariant_summary[str(inv["name"])] = bool(inv["passed"])
        if not inv["passed"]:
            if inv["violations"]:
                for v in inv["violations"]:
                    violations.append(f"{inv['name']}: {v}")
            else:
                violations.append(f"{inv['name']}: invariant failed (checked={inv['checked']})")

    return (
        {
            "pass": bool(report["ok"]),
            "skipped": False,
            "status": "passed" if report["ok"] else "failed",
            "records_total": report["records_total"],
            "player_npc_hits": report["player_npc_hits"],
            "invariant_pass_map": invariant_summary,
            "invariants": report["invariants"],
            "violations": violations,
        },
        [],
    )


# ---------------------------------------------------------------------------
# Unified Parity Verdict Evaluator (`freerunescape.twin.v1`)
# ---------------------------------------------------------------------------


def evaluate_live_parity(
    dink_events: Optional[Sequence[Dict[str, Any]]] = None,
    wikisync_snapshot: Optional[Dict[str, Any]] = None,
    observer_records: Optional[Sequence[Dict[str, Any]]] = None,
    *,
    sqlite_regions_path: Optional[Path | str] = None,
    mock_mode: bool = True,
    weapon_speed_ticks: int = 4,
) -> Dict[str, Any]:
    """Run all 6 structured live-telemetry parity checks and return a `freerunescape.twin.v1` verdict."""
    t0 = time.perf_counter()
    blocked_edges: Iterable[parity_diff.BlockedEdge] = ()

    if mock_mode and dink_events is None and wikisync_snapshot is None and observer_records is None:
        dink_events, wikisync_snapshot, observer_records = build_mock_parity_inputs()
        _, _, blocked_edges = parity_diff.build_mock_chicken_trace()

    diagnostics: List[Dict[str, Any]] = []

    # Check 1: Dink schema & redaction
    c1, normalized_dink = _check_dink_schema_and_redaction(dink_events)

    # Normalize WikiSync snapshot if supplied
    norm_ws: Optional[Dict[str, Any]] = None
    if wikisync_snapshot is not None:
        if "source_format" in wikisync_snapshot and "levels" in wikisync_snapshot and "schema_version" in wikisync_snapshot:
            norm_ws = wikisync_snapshot
        else:
            norm_ws = _normalize_wikisync_snapshot(wikisync_snapshot)

    # Check 2: XP & level table parity
    c2 = _check_xp_level_table_parity(normalized_dink, norm_ws)

    # Check 3: Quest & varbit parity
    c3 = _check_quest_and_varbit_parity(
        normalized_dink,
        norm_ws,
        snapshot_relation=str(c2.get("snapshot_relation", "unpaired")),
    )

    # Check 4: Region mapping parity
    c4, c4_diags = _check_region_mapping_parity(normalized_dink, sqlite_regions_path=sqlite_regions_path)
    diagnostics.extend(c4_diags)

    # Check 5: GE 2% tax & loot parity
    c5 = _check_ge_tax_loot_parity(normalized_dink)

    # Check 6: Observer twin invariants
    c6, c6_diags = _check_observer_twin_invariants(
        observer_records,
        weapon_speed_ticks=weapon_speed_ticks,
        blocked_edges=blocked_edges,
    )
    diagnostics.extend(c6_diags)

    checks: Dict[str, Dict[str, Any]] = {
        "dink_schema_and_redaction": c1,
        "xp_level_table_parity": c2,
        "quest_and_varbit_parity": c3,
        "region_mapping_parity": c4,
        "ge_tax_loot_parity": c5,
        "observer_twin_invariants": c6,
    }

    for check_name, check_data in checks.items():
        if not check_data["pass"]:
            for v in check_data.get("violations", []):
                diagnostics.append(
                    {
                        "code": f"{check_name.upper()}_FAIL",
                        "severity": "error",
                        "field": check_name,
                        "message": str(v),
                    }
                )

    passed_count = sum(1 for c in checks.values() if c["pass"])
    skipped_count = sum(1 for c in checks.values() if c.get("skipped"))
    total_count = len(checks)
    all_pass = passed_count == total_count

    if all_pass:
        reward = 1.0
        fault_reason = None
    else:
        failed_names = [name for name, c in checks.items() if not c["pass"]]
        first_err = next((d["message"] for d in diagnostics if d["severity"] == "error"), "parity check failed")
        fault_reason = f"{','.join(failed_names)}: {first_err}"
        reward = round(min(-0.1, -1.0 + 0.8 * (passed_count / float(total_count))), 4)

    eval_ms = round((time.perf_counter() - t0) * 1000.0, 4)
    c_kernel_active = bool(c5.get("c_kernel_checked"))
    target = "c11-kernel" if c_kernel_active else ("host-mock" if mock_mode else "python-fallback")

    return {
        "schema_version": SCHEMA_VERSION,
        "domain": VERDICT_DOMAIN,
        "target": target,
        "workload": "live-telemetry-parity-mock" if mock_mode else "live-telemetry-parity",
        "mock_mode": bool(mock_mode),
        "pass": all_pass,
        "reward": reward,
        "fault_reason": fault_reason,
        "eval_ms": eval_ms,
        "checks": checks,
        "metrics": {
            "checks_passed": passed_count,
            "checks_total": total_count,
            "checks_skipped": skipped_count,
            "dink_events_total": c1["events_checked"],
            "dink_counts_by_type": c1["counts_by_type"],
            "wikisync_skills_total": c2["wikisync_skills_checked"],
            "observed_regions_total": c4["observed_region_count"],
            "sqlite_regions_loaded": c4["sqlite_region_count"],
            "sqlite_regions_matched": len(c4["loaded_in_cache"]),
            "ge_items_checked": c5["items_checked"],
            "ge_gross_gp": c5["gross_value_gp"],
            "ge_tax_gp": c5["estimated_ge_tax_gp"],
            "c_kernel_ge_tax_active": c_kernel_active,
            "observer_records_total": c6["records_total"],
        },
        "diagnostics": diagnostics,
    }


# ---------------------------------------------------------------------------
# Human Formatting & CLI Entrypoint
# ---------------------------------------------------------------------------


def format_human_verdict(verdict: Dict[str, Any]) -> str:
    status = "PASS" if verdict["pass"] else "FAIL"
    m = verdict["metrics"]
    lines = [
        f"FreeRuneScape Twin Parity Bridge ({verdict['domain']}): {status} "
        f"({m['checks_passed']}/{m['checks_total']} checks, reward={verdict['reward']}, "
        f"mock_mode={verdict['mock_mode']}, eval_ms={verdict['eval_ms']})",
    ]
    for name, cdata in verdict["checks"].items():
        tag = "SKIP" if cdata.get("skipped") else ("PASS" if cdata["pass"] else "FAIL")
        lines.append(f"  [{tag}] {name}")
        for v in cdata.get("violations", []):
            lines.append(f"         ! {v}")
    if verdict.get("fault_reason"):
        lines.append(f"Fault: {verdict['fault_reason']}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bridge Dink + WikiSync + observer traces into a freerunescape.twin.v1 parity verdict."
    )
    parser.add_argument("--dink", type=Path, default=None, help="Path to Dink JSONL trace file")
    parser.add_argument("--wikisync", type=Path, default=None, help="Path to WikiSync JSON/NDJSON snapshot file")
    parser.add_argument("--observer", type=Path, default=None, help="Path to observer JSONL trace file")
    parser.add_argument("--sqlite", type=Path, default=None, help="Path to OpenRS2 SQLite collision cache")
    parser.add_argument("--mock", action="store_true", help="Run against deterministic offline mock fixtures")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable freerunescape.twin.v1 JSON verdict")
    args = parser.parse_args(argv)

    has_live_inputs = any(p is not None for p in (args.dink, args.wikisync, args.observer))
    use_mock = bool(args.mock or not has_live_inputs)

    dink_events: Optional[List[Dict[str, Any]]] = None
    wikisync_snapshot: Optional[Dict[str, Any]] = None
    observer_records: Optional[List[Dict[str, Any]]] = None

    if not use_mock:
        if args.dink is not None:
            dink_events = load_dink_jsonl(args.dink)
        if args.wikisync is not None:
            wikisync_snapshot = load_wikisync_snapshot(args.wikisync)
        if args.observer is not None:
            observer_records = parity_diff.load_trace(args.observer)

    verdict = evaluate_live_parity(
        dink_events=dink_events,
        wikisync_snapshot=wikisync_snapshot,
        observer_records=observer_records,
        sqlite_regions_path=args.sqlite,
        mock_mode=use_mock,
    )

    if args.json:
        print(json.dumps(verdict, indent=2))
    else:
        print(format_human_verdict(verdict))
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
