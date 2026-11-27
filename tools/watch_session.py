#!/usr/bin/env python3
"""Strictly READ-ONLY live session watcher for OSRS F2P Quest & Engine Coverage.

Passive telemetry watcher for manual gameplay in unmodified RuneLite:
- Polls localhost WikiSync WebSocket (127.0.0.1:37767) and cookie-free public WikiSync REST
  (extracting the RSN transiently in memory only, discarding immediately before any storage/log).
- Tails sanitized Dink JSONL traces read-only.
- Caches cookie-free F2P Grand Exchange flips + starter quest prep prices (5m TTL) via
  `tools/osrs_copilot.py` with exact 2% GE tax (<50 gp & Old School Bond exempt).
- Emits strictly sanitized `freerunescape.session_delta.v1` JSONL lines ONLY when state changes
  (plus the initial baseline), and atomically refreshes `COVERAGE.md` with zero leftover `.tmp` files.
- Zero gameplay input/automation, zero credential/cookie access, stdlib only.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import importlib.util
import json
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, TextIO, Tuple

# Support both direct script execution and package import
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

try:
    from . import track_session as ts  # type: ignore[no-redef]
except ImportError:
    import track_session as ts  # type: ignore[no-redef]

DELTA_SCHEMA_VERSION = "freerunescape.session_delta.v1"
DEFAULT_RUNS_DIR = Path(os.environ.get("FREERUNESCAPE_RUNS_DIR", "/tmp/freerunescape-runs"))
DEFAULT_DELTAS_JSONL = DEFAULT_RUNS_DIR / "session-deltas.jsonl"
DEFAULT_COVERAGE_MD = DEFAULT_RUNS_DIR / "COVERAGE.md"
DEFAULT_INTERVAL_SECONDS = 10.0
DEFAULT_GE_CACHE_TTL_SECONDS = 300.0
DEFAULT_BUDGET_GP = 50_000

STARTER_QUEST_PREP_ITEMS: Tuple[Dict[str, Any], ...] = (
    {"id": 288, "name": "Goblin mail", "purpose": "Goblin Diplomacy (need 3)"},
    {"id": 1767, "name": "Blue dye", "purpose": "Goblin Diplomacy (or Aggie)"},
    {"id": 1769, "name": "Orange dye", "purpose": "Goblin Diplomacy (or Aggie)"},
    {"id": 526, "name": "Bones", "purpose": "Prayer XP / GE >=50 gp tax probe"},
    {"id": 314, "name": "Feather", "purpose": "GE <50 gp tax-exempt probe"},
    {"id": 1759, "name": "Ball of wool", "purpose": "Sheep Shearer (need 20)"},
    {"id": 556, "name": "Air rune", "purpose": "Magic / Rune Mysteries (<50 gp)"},
    {"id": 558, "name": "Mind rune", "purpose": "Magic strike spells (<50 gp)"},
)

# Deterministic offline mock prices for STARTER_QUEST_PREP_ITEMS (zero network)
_MOCK_PREP_LATEST: Dict[int, Dict[str, int]] = {
    288: {"low": 420, "high": 480},
    1767: {"low": 165, "high": 195},
    1769: {"low": 240, "high": 285},
    526: {"low": 88, "high": 102},
    314: {"low": 2, "high": 3},
    1759: {"low": 145, "high": 175},
    556: {"low": 5, "high": 6},
    558: {"low": 3, "high": 4},
}


# ---------------------------------------------------------------------------
# Clean-room loader for tools/osrs_copilot.py
# ---------------------------------------------------------------------------

_OSRS_COPILOT_MOD: Any = None


def _load_osrs_copilot() -> Any:
    global _OSRS_COPILOT_MOD
    if _OSRS_COPILOT_MOD is not None:
        return _OSRS_COPILOT_MOD
    try:
        from . import osrs_copilot as mod  # type: ignore[no-redef]
        _OSRS_COPILOT_MOD = mod
        return mod
    except ImportError:
        pass
    module_path = Path(__file__).resolve().parent / "osrs_copilot.py"
    if not module_path.exists():
        raise FileNotFoundError(f"Expected clean-room copilot module at {module_path.name}")
    spec = importlib.util.spec_from_file_location("freerunescape_osrs_copilot", module_path)
    if spec is None or spec.loader is None:
        raise ImportError("Could not build import spec for osrs_copilot")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _OSRS_COPILOT_MOD = mod
    return mod


def _format_tax_note(sell_price: Optional[int], tax_gp: Optional[int], *, item_id: int, item_name: str) -> str:
    if sell_price is None or tax_gp is None:
        return "n/a"
    if item_id in (13190, 13192) or "old school bond" in item_name.lower():
        return "0 gp (Old School Bond exempt)"
    if sell_price < 50:
        return "0 gp (<50 gp exempt)"
    return f"{tax_gp:,} gp (2% floor)"


# ---------------------------------------------------------------------------
# 5-minute TTL GE Flip & Starter Quest Prep Cache
# ---------------------------------------------------------------------------


class GEPrepCache:
    """In-memory TTL cache for cookie-free F2P GE flips and starter quest prep prices."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_GE_CACHE_TTL_SECONDS,
        budget_gp: int = DEFAULT_BUDGET_GP,
        min_volume_1h: int = 100,
        max_flips: int = 5,
        mock_mode: bool = False,
        clock: Optional[Callable[[], float]] = None,
        fetcher: Optional[Callable[[int, int, int, bool], Dict[str, Any]]] = None,
    ) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.budget_gp = max(1, int(budget_gp))
        self.min_volume_1h = max(0, int(min_volume_1h))
        self.max_flips = max(1, int(max_flips))
        self.mock_mode = bool(mock_mode)
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._fetcher = fetcher
        self._cached: Optional[Dict[str, Any]] = None
        self._fetched_at_mono: Optional[float] = None
        self.refresh_count: int = 0

    def _default_fetch(
        self,
        budget_gp: int,
        min_volume_1h: int,
        max_flips: int,
        mock_mode: bool,
    ) -> Dict[str, Any]:
        copilot = _load_osrs_copilot()
        flips_res = copilot.best_flips(
            budget_gp=budget_gp,
            min_volume_1h=min_volume_1h,
            max_results=200,
            mock_mode=mock_mode,
        )
        f2p_flips = [f for f in flips_res.get("flips", []) if not bool(f.get("members", False))][:max_flips]

        latest_map: Dict[str, Dict[str, Any]] = {}
        if mock_mode:
            for item_id, pair in _MOCK_PREP_LATEST.items():
                latest_map[str(item_id)] = dict(pair)
            for k, v in copilot.MOCK_LATEST.get("data", {}).items():
                latest_map.setdefault(str(k), dict(v))
        else:
            raw_latest = copilot._http_get_json(f"{copilot.WIKI_PRICES_BASE}/latest")
            if isinstance(raw_latest, dict) and isinstance(raw_latest.get("data"), dict):
                latest_map = raw_latest["data"]

        prep_rows: List[Dict[str, Any]] = []
        for spec in STARTER_QUEST_PREP_ITEMS:
            item_id = int(spec["id"])
            item_name = str(spec["name"])
            entry = latest_map.get(str(item_id)) or {}
            low_raw = entry.get("low")
            high_raw = entry.get("high")
            buy_price = int(low_raw) if isinstance(low_raw, int) else None
            sell_price = int(high_raw) if isinstance(high_raw, int) else None
            sell_tax = (
                int(copilot.compute_ge_tax(sell_price, item_id=item_id, item_name=item_name))
                if sell_price is not None
                else None
            )
            prep_rows.append(
                {
                    "id": item_id,
                    "name": item_name,
                    "purpose": str(spec["purpose"]),
                    "buy_price": buy_price,
                    "sell_price": sell_price,
                    "sell_tax_gp": sell_tax,
                    "tax_note": _format_tax_note(sell_price, sell_tax, item_id=item_id, item_name=item_name),
                }
            )

        return {
            "source": flips_res.get("source", "mock_fixture" if mock_mode else "wiki_prices"),
            "mock_mode": mock_mode,
            "budget_gp": budget_gp,
            "min_volume_1h": min_volume_1h,
            "ge_tax_policy": dict(flips_res.get("ge_tax_policy") or {}),
            "flips": f2p_flips,
            "quest_prep_items": prep_rows,
            "fetched_at_utc": (
                "2026-01-01T00:00:00Z"
                if mock_mode
                else dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
            ),
        }

    def get(self, *, force: bool = False) -> Dict[str, Any]:
        """Return cached F2P GE flips + quest prep prices, refreshing when TTL expires."""
        now = float(self._clock())
        if (
            not force
            and self._cached is not None
            and self._fetched_at_mono is not None
            and (now - self._fetched_at_mono) < self.ttl_seconds
        ):
            out = copy.deepcopy(self._cached)
            out["cache_hit"] = True
            out["cache_age_seconds"] = round(max(0.0, now - self._fetched_at_mono), 1)
            out["cache_ttl_seconds"] = self.ttl_seconds
            return out

        fetch_fn = self._fetcher if self._fetcher is not None else self._default_fetch
        try:
            fresh = fetch_fn(self.budget_gp, self.min_volume_1h, self.max_flips, self.mock_mode)
            sanitized = ts.sanitize_record(fresh)
            # Ensure strictly F2P flips even with custom fetcher
            if isinstance(sanitized.get("flips"), list):
                sanitized["flips"] = [f for f in sanitized["flips"] if not bool(f.get("members", False))][: self.max_flips]
            self._cached = sanitized
            self._fetched_at_mono = now
            self.refresh_count += 1
            out = copy.deepcopy(self._cached)
            out["cache_hit"] = False
            out["cache_age_seconds"] = 0.0
            out["cache_ttl_seconds"] = self.ttl_seconds
            return out
        except Exception as exc:
            err_tag = f"ge_fetch_{type(exc).__name__}"
            if self._cached is not None and self._fetched_at_mono is not None:
                out = copy.deepcopy(self._cached)
                out["cache_hit"] = True
                out["stale"] = True
                out["error"] = err_tag
                out["cache_age_seconds"] = round(max(0.0, now - self._fetched_at_mono), 1)
                out["cache_ttl_seconds"] = self.ttl_seconds
                return out
            return {
                "source": "unavailable",
                "mock_mode": self.mock_mode,
                "budget_gp": self.budget_gp,
                "min_volume_1h": self.min_volume_1h,
                "ge_tax_policy": {"rate_pct": 2.0, "cap_gp": 5_000_000, "exempt_below_gp": 50, "exempt_item_ids": [13190, 13192]},
                "flips": [],
                "quest_prep_items": [],
                "cache_hit": False,
                "cache_age_seconds": 0.0,
                "cache_ttl_seconds": self.ttl_seconds,
                "error": err_tag,
            }


# ---------------------------------------------------------------------------
# Deterministic state fingerprinting & session delta computation
# ---------------------------------------------------------------------------


def extract_state_fingerprint(report: Dict[str, Any]) -> Dict[str, Any]:
    """Extract deterministic 6-dimension state fingerprint from a session report."""
    base = report.get("baseline") or {}
    dink = report.get("dink_summary") or {}
    quests_raw = report.get("quests") or []

    skills = {
        str(k): int(v)
        for k, v in sorted((base.get("skills") or {}).items())
        if isinstance(v, (int, float))
    }
    combat_level = int(base.get("combat_level", 3) or 3)

    quests: Dict[str, Dict[str, str]] = {}
    for q in quests_raw:
        if isinstance(q, dict) and q.get("name"):
            quests[str(q["name"])] = {
                "status": str(q.get("status", "NOT_STARTED")),
                "stage_hint": str(q.get("stage_hint", "")),
            }
    quests = dict(sorted(quests.items()))

    music_tracks_unlocked = int(base.get("music_tracks_unlocked", 0) or 0)

    equipment: Dict[str, Dict[str, Any]] = {}
    for slot, item in sorted((base.get("equipment") or {}).items()):
        if isinstance(item, dict):
            equipment[str(slot)] = {
                "id": item.get("id"),
                "name": item.get("name"),
            }

    dink_fp = {
        "total_events": int(dink.get("total_events", 0) or 0),
        "event_counts": {str(k): int(v) for k, v in sorted((dink.get("event_counts") or {}).items())},
        "regions": sorted(int(r) for r in (dink.get("regions") or []) if isinstance(r, int)),
        "planes": sorted(int(p) for p in (dink.get("planes") or []) if isinstance(p, int)),
        "last_event_utc": dink.get("last_event_utc"),
    }

    return {
        "skills": skills,
        "combat_level": combat_level,
        "quests": quests,
        "music_tracks_unlocked": music_tracks_unlocked,
        "equipment": equipment,
        "dink": dink_fp,
    }


def _diff_mapping(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    diff: Dict[str, Dict[str, Any]] = {}
    for key in sorted(set(before.keys()) | set(after.keys())):
        old_val = before.get(key)
        new_val = after.get(key)
        if old_val != new_val:
            diff[key] = {"before": old_val, "after": new_val}
    return diff


def compute_session_delta(
    previous_fp: Optional[Dict[str, Any]],
    current_fp: Dict[str, Any],
    report: Dict[str, Any],
    *,
    ts_utc: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Compute a strictly sanitized `freerunescape.session_delta.v1` record, or None if unchanged."""
    if previous_fp is not None and previous_fp == current_fp:
        return None

    clean_report = ts.sanitize_record(report)
    base = clean_report.get("baseline") or {}
    qsum = clean_report.get("quest_summary") or {}
    csum = clean_report.get("coverage_summary") or {}
    dink = clean_report.get("dink_summary") or {}
    rec = clean_report.get("recommendation") or {}
    nq = rec.get("next_quest_step") or {}
    probe = rec.get("one_param_probe") or {}

    pseudonyms = [p for p in (base.get("player_pseudonyms") or []) if isinstance(p, str) and ts.PSEUDONYM_RE.match(p)]
    player_id = pseudonyms[0] if pseudonyms else "player_anonymous"

    event_ts = (
        ts_utc
        or clean_report.get("generated_at_utc")
        or dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    )

    qp_earned = int(qsum.get("earned_qp", 0) or 0)
    qp_possible = int(qsum.get("possible_qp", 19) or 19)
    cov_avg = float(csum.get("average_score", 0.0) or 0.0)
    dink_total = int(dink.get("total_events", 0) or 0)
    next_quest = str(nq.get("quest_name", ""))
    probe_param = str(probe.get("parameter", ""))

    if previous_fp is None:
        kind = "baseline"
        changes: Dict[str, Any] = {
            "baseline": {
                "combat_level": current_fp.get("combat_level", 3),
                "skills_tracked": len(current_fp.get("skills") or {}),
                "quests_completed": int(qsum.get("completed", 0) or 0),
                "music_tracks_unlocked": int(current_fp.get("music_tracks_unlocked", 0) or 0),
                "equipment_slots": sorted((current_fp.get("equipment") or {}).keys()),
                "dink_total_events": dink_total,
            }
        }
        summary = (
            f"baseline: cb {current_fp.get('combat_level', 3)}, {qp_earned}/{qp_possible} QP, "
            f"cov {cov_avg}/100, dink {dink_total} events, next={next_quest}"
        )
    else:
        kind = "delta"
        changes = {}
        summary_parts: List[str] = []

        skill_diff = _diff_mapping(previous_fp.get("skills") or {}, current_fp.get("skills") or {})
        if skill_diff:
            changes["skills"] = skill_diff
            bits = [f"{sk} {d['before']}->{d['after']}" for sk, d in skill_diff.items()]
            summary_parts.append("skills(" + ", ".join(bits[:4]) + (f", +{len(bits)-4}" if len(bits) > 4 else "") + ")")

        if previous_fp.get("combat_level") != current_fp.get("combat_level"):
            changes["combat_level"] = {
                "before": previous_fp.get("combat_level"),
                "after": current_fp.get("combat_level"),
            }
            summary_parts.append(f"cb({previous_fp.get('combat_level')}->{current_fp.get('combat_level')})")

        quest_diff = _diff_mapping(previous_fp.get("quests") or {}, current_fp.get("quests") or {})
        if quest_diff:
            changes["quests"] = quest_diff
            qbits = []
            for qn, d in quest_diff.items():
                b_st = (d["before"] or {}).get("status") if isinstance(d["before"], dict) else d["before"]
                a_st = (d["after"] or {}).get("status") if isinstance(d["after"], dict) else d["after"]
                qbits.append(f"{qn} {b_st}->{a_st}")
            summary_parts.append("quests(" + ", ".join(qbits[:3]) + ")")

        if previous_fp.get("music_tracks_unlocked") != current_fp.get("music_tracks_unlocked"):
            changes["music_tracks_unlocked"] = {
                "before": previous_fp.get("music_tracks_unlocked"),
                "after": current_fp.get("music_tracks_unlocked"),
            }
            summary_parts.append(
                f"music({previous_fp.get('music_tracks_unlocked')}->{current_fp.get('music_tracks_unlocked')})"
            )

        equip_diff = _diff_mapping(previous_fp.get("equipment") or {}, current_fp.get("equipment") or {})
        if equip_diff:
            changes["equipment"] = equip_diff
            summary_parts.append("equipment(" + ", ".join(sorted(equip_diff.keys())) + ")")

        dink_diff = _diff_mapping(previous_fp.get("dink") or {}, current_fp.get("dink") or {})
        if dink_diff:
            changes["dink"] = dink_diff
            if "total_events" in dink_diff:
                delta_n = int(dink_diff["total_events"]["after"] or 0) - int(dink_diff["total_events"]["before"] or 0)
                sign = "+" if delta_n >= 0 else ""
                summary_parts.append(f"dink({sign}{delta_n} events)")
            else:
                summary_parts.append("dink(" + ", ".join(sorted(dink_diff.keys())) + ")")

        summary = f"delta: {'; '.join(summary_parts)} | {qp_earned}/{qp_possible} QP, cov {cov_avg}/100"

    record = {
        "schema": DELTA_SCHEMA_VERSION,
        "ts_utc": event_ts,
        "kind": kind,
        "player_id": player_id,
        "changes": changes,
        "summary": summary,
        "qp_earned": qp_earned,
        "coverage_avg": cov_avg,
        "dink_total_events": dink_total,
        "next_quest": next_quest,
        "probe_parameter": probe_param,
    }
    return ts.sanitize_record(record)


# ---------------------------------------------------------------------------
# Atomic file write helper (zero leftover .tmp files)
# ---------------------------------------------------------------------------


def atomic_write_text(path: Path | str, content: str) -> None:
    """Atomically write UTF-8 text via same-directory temp file + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _append_jsonl_line(path: Path | str, record: Dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    clean_line = json.dumps(ts.sanitize_record(record), separators=(",", ":"), sort_keys=False)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(clean_line + "\n")
        fh.flush()


# ---------------------------------------------------------------------------
# Live Session Watcher
# ---------------------------------------------------------------------------


class SessionWatcher:
    """Strictly read-only polling watcher emitting sanitized deltas and atomic COVERAGE.md."""

    def __init__(
        self,
        *,
        interval: float = DEFAULT_INTERVAL_SECONDS,
        port: int = ts.WIKISYNC_DEFAULT_PORT,
        dink_jsonl: Path | str = ts.DEFAULT_DINK_JSONL,
        deltas_jsonl: Path | str = DEFAULT_DELTAS_JSONL,
        coverage_md: Path | str = DEFAULT_COVERAGE_MD,
        ge_cache_ttl: float = DEFAULT_GE_CACHE_TTL_SECONDS,
        budget_gp: int = DEFAULT_BUDGET_GP,
        mock: bool = False,
        no_live_ws: bool = False,
        no_public_sync: bool = False,
        timeout: float = 2.5,
        ge_cache: Optional[GEPrepCache] = None,
        snapshot_provider: Optional[Callable[[], Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Sequence[Dict[str, Any]]], Optional[Dict[str, Any]]]]] = None,
        clock: Optional[Callable[[], float]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        log_stream: Optional[TextIO] = None,
    ) -> None:
        self.interval = max(0.05, float(interval))
        self.port = int(port)
        self.dink_jsonl = Path(dink_jsonl)
        self.deltas_jsonl = Path(deltas_jsonl)
        self.coverage_md = Path(coverage_md)
        self.mock = bool(mock)
        self.no_live_ws = bool(no_live_ws)
        self.no_public_sync = bool(no_public_sync)
        self.timeout = float(timeout)
        self._clock = clock if clock is not None else time.monotonic
        self._sleep = sleep_fn if sleep_fn is not None else time.sleep
        self._log = log_stream if log_stream is not None else sys.stderr
        self._snapshot_provider = snapshot_provider
        self.ge_cache = (
            ge_cache
            if ge_cache is not None
            else GEPrepCache(
                ttl_seconds=ge_cache_ttl,
                budget_gp=budget_gp,
                mock_mode=mock,
                clock=self._clock,
            )
        )
        self.last_fingerprint: Optional[Dict[str, Any]] = None
        self.cycles_run: int = 0
        self.deltas_emitted: int = 0
        self._stop_requested: bool = False

    def request_stop(self, *_args: Any) -> None:
        self._stop_requested = True

    def _emit_log(self, level: str, message: str) -> None:
        ts_now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        safe_msg = ts._scrub_string(str(message))
        entry = {"ts_utc": ts_now, "level": level, "component": "watch_session", "msg": safe_msg}
        try:
            self._log.write(json.dumps(entry, separators=(",", ":")) + "\n")
            self._log.flush()
        except Exception:
            pass

    def _fetch_live_inputs(
        self,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Sequence[Dict[str, Any]]], Dict[str, Any]]:
        if self._snapshot_provider is not None:
            ws_s, pub_s, dink_ev, notes = self._snapshot_provider()
            # Ensure transient RSN is scrubbed even from custom test providers
            ws_rsn = ts._extract_transient_rsn(ws_s)
            extra = (ws_rsn,) if ws_rsn else ()
            clean_ws = ts.sanitize_record(ws_s, extra_redactions=extra) if ws_s is not None else None
            clean_pub = ts.sanitize_record(pub_s, extra_redactions=extra) if pub_s is not None else None
            ws_rsn = None
            return clean_ws, clean_pub, dink_ev, dict(notes or {})

        if self.mock:
            mock_ws, mock_pub, mock_dink = ts.build_mock_inputs()
            return mock_ws, mock_pub, mock_dink, {}

        ws_snapshot: Optional[Dict[str, Any]] = None
        public_snapshot: Optional[Dict[str, Any]] = None
        transient_rsn: Optional[str] = None
        source_notes: Dict[str, Any] = {}

        if not self.no_live_ws:
            try:
                raw_ws = ts._fetch_localhost_wikisync_raw(self.port, timeout=self.timeout)
                transient_rsn = ts._extract_transient_rsn(raw_ws)
                ws_snapshot = ts.sanitize_record(raw_ws, extra_redactions=(transient_rsn,) if transient_rsn else ())
            except Exception as exc:
                err_name = type(exc).__name__
                source_notes["ws_error"] = err_name
                self._emit_log("warn", f"localhost WikiSync WS unavailable ({err_name})")

        if not self.no_public_sync and transient_rsn:
            public_snapshot, pub_err = ts._fetch_public_wikisync_snapshot(
                transient_rsn,
                timeout=max(self.timeout, 4.0),
            )
            if pub_err:
                source_notes["public_sync_error"] = pub_err
                self._emit_log("warn", f"public WikiSync REST unavailable ({pub_err})")

        # Immediately discard transient RSN in memory
        transient_rsn = None
        return ws_snapshot, public_snapshot, None, source_notes

    def poll_once(self) -> Dict[str, Any]:
        """Execute one read-only poll cycle; emit delta + refresh COVERAGE.md if state changed."""
        self.cycles_run += 1
        ws_snapshot, public_snapshot, dink_events, source_notes = self._fetch_live_inputs()
        ge_prep = self.ge_cache.get()
        if ge_prep.get("error"):
            self._emit_log("warn", f"GE prep refresh degraded ({ge_prep['error']})")

        report = ts.build_session_report(
            ws_snapshot=ws_snapshot,
            public_snapshot=public_snapshot,
            dink_path=None if dink_events is not None else self.dink_jsonl,
            dink_events=dink_events,
            mock=self.mock and self._snapshot_provider is None,
            source_notes=source_notes or None,
            ge_prep=ge_prep,
        )

        current_fp = extract_state_fingerprint(report)
        delta = compute_session_delta(self.last_fingerprint, current_fp, report)

        if delta is not None:
            safe_delta = ts.sanitize_record(delta)
            _append_jsonl_line(self.deltas_jsonl, safe_delta)
            markdown = ts.render_coverage_markdown(report, ge_prep=ge_prep)
            atomic_write_text(self.coverage_md, markdown)
            self.last_fingerprint = current_fp
            self.deltas_emitted += 1
            self._emit_log("info", str(safe_delta["summary"]))
            return {"changed": True, "delta": safe_delta, "report": report}

        return {"changed": False, "delta": None, "report": report}

    def run(self, *, once: bool = False, max_cycles: Optional[int] = None) -> int:
        """Run polling loop with graceful SIGINT/SIGTERM shutdown."""
        self._stop_requested = False
        prev_sigint = None
        prev_sigterm = None
        installed_signals = threading.current_thread() is threading.main_thread()

        if installed_signals:
            prev_sigint = signal.getsignal(signal.SIGINT)
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGINT, self.request_stop)
            signal.signal(signal.SIGTERM, self.request_stop)

        try:
            limit = 1 if once else max_cycles
            completed = 0
            while not self._stop_requested:
                try:
                    self.poll_once()
                except Exception as exc:
                    self._emit_log("error", f"poll cycle error ({type(exc).__name__})")
                completed += 1
                if limit is not None and completed >= limit:
                    break
                if self._stop_requested:
                    break
                # Responsive sleep in <=0.5s slices when using real time.sleep
                if self._sleep is time.sleep:
                    remaining = self.interval
                    while remaining > 0 and not self._stop_requested:
                        step = min(0.5, remaining)
                        self._sleep(step)
                        remaining -= step
                else:
                    self._sleep(self.interval)
        finally:
            if installed_signals:
                if prev_sigint is not None:
                    signal.signal(signal.SIGINT, prev_sigint)
                if prev_sigterm is not None:
                    signal.signal(signal.SIGTERM, prev_sigterm)
        return 0


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Strictly read-only live OSRS F2P Quest & Engine Coverage session watcher."
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL_SECONDS,
        help="Polling interval in seconds (default: 10.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=ts.WIKISYNC_DEFAULT_PORT,
        help="Localhost WikiSync WS port (default: 37767)",
    )
    parser.add_argument(
        "--dink-jsonl",
        type=Path,
        default=ts.DEFAULT_DINK_JSONL,
        help="Read-only Dink JSONL trace file (default: /tmp/freerunescape-runs/dink-traces.jsonl)",
    )
    parser.add_argument(
        "--deltas-jsonl",
        type=Path,
        default=DEFAULT_DELTAS_JSONL,
        help="Output sanitized session deltas JSONL file (default: /tmp/freerunescape-runs/session-deltas.jsonl)",
    )
    parser.add_argument(
        "--coverage-md",
        type=Path,
        default=DEFAULT_COVERAGE_MD,
        help="Atomically refreshed COVERAGE.md path (default: /tmp/freerunescape-runs/COVERAGE.md)",
    )
    parser.add_argument(
        "--ge-cache-ttl",
        type=float,
        default=DEFAULT_GE_CACHE_TTL_SECONDS,
        help="GE flip & quest prep price cache TTL in seconds (default: 300)",
    )
    parser.add_argument(
        "--budget-gp",
        type=int,
        default=DEFAULT_BUDGET_GP,
        help="F2P GE flip budget cap in GP (default: 50000)",
    )
    parser.add_argument("--once", action="store_true", help="Run a single poll cycle and exit")
    parser.add_argument("--max-cycles", type=int, default=None, help="Stop cleanly after N poll cycles")
    parser.add_argument("--mock", action="store_true", help="Run deterministic offline mock fixtures (zero network)")
    parser.add_argument("--no-live-ws", action="store_true", help="Skip live localhost WikiSync WS queries")
    parser.add_argument("--no-public-sync", action="store_true", help="Skip cookie-free public WikiSync REST queries")
    parser.add_argument("--timeout", type=float, default=2.5, help="Network timeout in seconds (default: 2.5)")
    args = parser.parse_args(argv)

    watcher = SessionWatcher(
        interval=args.interval,
        port=args.port,
        dink_jsonl=args.dink_jsonl,
        deltas_jsonl=args.deltas_jsonl,
        coverage_md=args.coverage_md,
        ge_cache_ttl=args.ge_cache_ttl,
        budget_gp=args.budget_gp,
        mock=args.mock,
        no_live_ws=args.no_live_ws,
        no_public_sync=args.no_public_sync,
        timeout=args.timeout,
    )
    return watcher.run(once=args.once, max_cycles=args.max_cycles)


if __name__ == "__main__":
    raise SystemExit(main())
