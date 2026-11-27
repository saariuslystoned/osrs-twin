"""Clean-room Python mock runtime for the OSRS Lua 5.1 Plugin SDK.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Provides strictly offline, zero-disk-write test primitives:
  - PersistenceDBMock  : In-memory SQLite (`:memory:`) matching the `PluginData` schema
  - LuaEventBusMock    : Global event bus validating IDs 0..62 (rejecting -1 and >= 63)
  - run_with_watchdog  : Configurable execution watchdog (default 1000 ms)
  - parse_lua_enum     : Parser for LuaLS `.lua` stub tables
  - run_lua_sdk_self_test : End-to-end verification hook for `freerunescape-twin self-test`
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import re
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

DEFAULT_WATCHDOG_MS: int = 1000

LUA_EVENT_GLOBAL_MIN: int = 0
LUA_EVENT_GLOBAL_MAX: int = 62
LUA_EVENT_TOTAL_COUNT: int = 65
GAME_STATE_TRIGGER_COUNT: int = 5
CLIENT_TRIGGER_TYPE_COUNT: int = 39
EXPOSED_COLLISION_FLAG_COUNT: int = 45

SDK_DIR: Path = Path(__file__).resolve().parent

# Canonical 65-entry LuaEventType table (-1..63) matching include/freerunescape.h
LUA_EVENT_TYPES: Dict[str, int] = {
    "NULL_EVENT": -1,
    "POINTER_MOVE": 0,
    "POINTER_PRESS": 1,
    "POINTER_RELEASE": 2,
    "POINTER_DRAG": 3,
    "POINTER_CANCEL": 4,
    "KEYBOARD_INPUT_FOCUS_CHANGE": 5,
    "TEXT_COMMAND_RECEIVED": 6,
    "WHEEL_SCROLL": 7,
    "KEY_DOWN": 8,
    "KEY_UP": 9,
    "KEY_TYPE": 10,
    "ON_VAR_TRANSMIT": 11,
    "ON_INV_TRANSMIT": 12,
    "ON_STAT_TRANSMIT": 13,
    "ON_CHAT_TRANSMIT": 14,
    "ON_FRIEND_TRANSMIT": 15,
    "ON_STOCK_TRANSMIT": 16,
    "ON_ACTIVE_OFFERS_TRANSMIT": 17,
    "ON_CLAN_RECORD_TRANSMIT": 18,
    "ON_CLAN_CHANNEL_TRANSMIT": 19,
    "ON_FRIEND_CHANNEL_TRANSMIT": 20,
    "ON_TARGET_ENTER": 21,
    "ON_TARGET_LEAVE": 22,
    "ON_NPC_OP": 23,
    "ON_LOC_OP": 24,
    "ON_TILE_OP": 25,
    "ON_PLAYER_OP": 26,
    "ON_OBJ_OP": 27,
    "ON_COMPONENT_OP": 28,
    "ON_RUN_ENERGY_TRANSMIT": 29,
    "ON_RUN_WEIGHT_TRANSMIT": 30,
    "ON_REBOOT_TIMER_TRANSMIT": 31,
    "ON_DIALOG_ABORT": 32,
    "ON_SUB_CHANGE": 33,
    "ON_MAP_REBUILD_PRE": 34,
    "ON_MAP_REBUILD_POST": 35,
    "ON_MINIMENU_REBUILD": 36,
    "ON_MINIMENU_CLICK": 37,
    "ON_CLIENTSCRIPT": 38,
    "ON_GAME_STATE_CHANGED": 39,
    "ON_LOC_LOAD": 40,
    "ON_LOC_UNLOAD": 41,
    "ON_NPC_LOAD": 42,
    "ON_NPC_UNLOAD": 43,
    "ON_GAME_TICK": 44,
    "ON_SCREEN_RESIZE": 45,
    "ON_VARBIT_UPDATE": 46,
    "ON_IF_LOAD": 47,
    "ON_IF_CLICK": 48,
    "ON_IF_CLICK_REPEAT": 49,
    "ON_IF_HOLD": 50,
    "ON_IF_MOUSEOVER": 51,
    "ON_IF_MOUSEREPEAT": 52,
    "ON_IF_MOUSELEAVE": 53,
    "ON_IF_DRAG": 54,
    "ON_IF_DRAG_COMPLETE": 55,
    "ON_IF_OP": 56,
    "ON_IF_OPT": 57,
    "ON_IF_TIMER": 58,
    "ON_IF_MISC_TRANSMIT": 59,
    "ON_IF_COMPONENT_CHANGED": 60,
    "ON_PERF_CAPTURE_START": 61,
    "ON_PERF_CAPTURE_END": 62,
    "COUNT": 63,
}

GAME_STATE_TRIGGERS: Dict[str, int] = {
    "ENTER_TITLE_STATE": 0,
    "ENTER_LOADING_STATE": 1,
    "ENTER_WORLD_STATE": 2,
    "LEAVE_WORLD_STATE": 3,
    "ENTER_WORLD_HOP_STATE": 4,
}

CLIENT_TRIGGER_TYPES: Dict[str, int] = {
    "OPWORLDMAPELEMENT1": 10,
    "OPWORLDMAPELEMENT2": 11,
    "OPWORLDMAPELEMENT3": 12,
    "OPWORLDMAPELEMENT4": 13,
    "OPWORLDMAPELEMENT5": 14,
    "WORLDMAPELEMENTMOUSEOVER": 15,
    "WORLDMAPELEMENTMOUSELEAVE": 16,
    "WORLDMAPELEMENTMOUSEREPEAT": 17,
    "INV_CHANGED": 18,
    "GCLIENTCLICKNPC": 30,
    "GCLIENTCLICKLOC": 31,
    "GCLIENTCLICKOBJ": 32,
    "GCLIENTCLICKPLAYER": 33,
    "GCLIENTCLICKTILE": 34,
    "LOADNPC": 35,
    "UNLOADNPC": 36,
    "LOADLOC": 37,
    "LOCCHANGE": 38,
    "LOADOBJ": 39,
    "UNLOADOBJ": 40,
    "LOADPLAYER": 41,
    "UNLOADPLAYER": 42,
    "UPDATEOBJSTACK": 45,
    "UPDATEOBJCOUNT": 46,
    "COORDDESTINATION": 47,
    "COORDMOUSEOVER": 48,
    "PLAYERROUTEUPDATE": 49,
    "NPCROUTEUPDATE": 50,
    "PROC": 73,
    "CLIENTSCRIPT": 76,
    "HELDOBJOVERLAY": 77,
    "ONCLICKLOC": 78,
    "ONCLICKOBJ": 79,
    "ONCLICKNPC": 80,
    "ONCLICKPLAYER": 81,
    "ONMINIMENUOPEN": 82,
    "ONMINIMENUCLOSE": 83,
    "GROUPCHANGE": 85,
    "INTERPOLATE": 86,
}

# Canonical 32-bit CollisionFlag constants matching include/freerunescape.h & spec/lua-collision-flags.json
EXPOSED_COLLISION_FLAGS: Dict[str, int] = {
    "WALK_BLOCK_FLAGS": 0x000000FF,
    "VIS_BLOCK_FLAGS": 0x0001FE00,
    "V_NW": 0x00000200,
    "V_N": 0x00000400,
    "V_NE": 0x00000800,
    "V_E": 0x00001000,
    "V_SE": 0x00002000,
    "V_S": 0x00004000,
    "V_SW": 0x00008000,
    "V_W": 0x00010000,
    "WR_GROUND_DECOR": 0x00040000,
    "BLOCK_NPC_AND_PLAYERS": 0x00080000,
    "ROOF": 0x00100000,
    "WR_GRND": 0x00200000,
    "NPCS_OR_PLAYERS": 0x02000000,
    "SQ_BLOCKED": 0x01240100,
    "VIS_N_NON_PC": 0x01020400,
    "VIS_E_NON_PC": 0x01021000,
    "VIS_S_NON_PC": 0x01024000,
    "VIS_W_NON_PC": 0x01030000,
    "PL_WALK_NW": 0x01240183,
    "PL_WALK_N": 0x01240102,
    "PL_WALK_NE": 0x0124010E,
    "PL_WALK_E": 0x01240108,
    "PL_WALK_SE": 0x01240138,
    "PL_WALK_S": 0x01240120,
    "PL_WALK_SW": 0x012401E0,
    "PL_WALK_W": 0x01240180,
    "PL_WALK_NWSW": 0x012401E3,
    "PL_WALK_NESE": 0x0124013E,
    "PL_WALK_NWNE": 0x0124018F,
    "PL_WALK_SWSE": 0x012401F8,
    "NPC_WALK_NW": 0x01040183,
    "NPC_WALK_N": 0x01040102,
    "NPC_WALK_NE": 0x0104010E,
    "NPC_WALK_E": 0x01040108,
    "NPC_WALK_SE": 0x01040138,
    "NPC_WALK_S": 0x01040120,
    "NPC_WALK_SW": 0x010401E0,
    "NPC_WALK_W": 0x01040180,
    "NPC_WALK_NWSW": 0x010401E3,
    "NPC_WALK_NESE": 0x0104013E,
    "NPC_WALK_NWNE": 0x0104018F,
    "NPC_WALK_SWSE": 0x010401F8,
    "NPC_WALK_NESW": 0x010401EE,
}

PRIMITIVE_AND_INTERNAL_COLLISION_FLAGS: Dict[str, int] = {
    "NONE": 0x00000000,
    "W_NW": 0x00000001,
    "W_N": 0x00000002,
    "W_NE": 0x00000004,
    "W_E": 0x00000008,
    "W_SE": 0x00000010,
    "W_S": 0x00000020,
    "W_SW": 0x00000040,
    "W_W": 0x00000080,
    "LOC": 0x00000100,
    "VIS_LOC": 0x00020000,
    "BLOCK_ALL": 0x01000000,
    "NPC_SQ_BLOCKED": 0x01040100,
    "LOS_INTERMEDIATE_N": 0x010A0400,
    "LOS_INTERMEDIATE_E": 0x010A1000,
    "LOS_INTERMEDIATE_S": 0x010A4000,
    "LOS_INTERMEDIATE_W": 0x010B0000,
    "LOS_START_BLOCKED": 0x01020000,
}

ALL_COLLISION_FLAGS: Dict[str, int] = {
    **EXPOSED_COLLISION_FLAGS,
    **PRIMITIVE_AND_INTERNAL_COLLISION_FLAGS,
}


class WatchdogTimeoutError(TimeoutError):
    """Raised when a Lua plugin callback exceeds its configured execution watchdog budget."""


def _inject_async_exception(thread_id: int, exc_type: type[BaseException]) -> None:
    """Best-effort CPython async exception injection for blocking C calls (e.g. time.sleep)."""
    try:
        set_async_exc = ctypes.pythonapi.PyThreadState_SetAsyncExc
        set_async_exc.argtypes = [ctypes.c_ulong, ctypes.py_object]
        set_async_exc.restype = ctypes.c_int
        count = set_async_exc(ctypes.c_ulong(thread_id), ctypes.py_object(exc_type))
        if count > 1:
            set_async_exc(ctypes.c_ulong(thread_id), None)
    except Exception:
        pass


def run_with_watchdog(
    fn: Callable[..., Any],
    *args: Any,
    timeout_ms: int = DEFAULT_WATCHDOG_MS,
    **kwargs: Any,
) -> Any:
    """Execute `fn(*args, **kwargs)` under a wall-clock execution watchdog.

    Default budget is `DEFAULT_WATCHDOG_MS` (1000 ms), matching the native Lua 5.1
    debug-hook watchdog (`Max pcall time of %d ms exceeded`).
    Aborts both tight Python loops (via `sys.settrace`) and blocking sleeps (via a
    backup timer) with `WatchdogTimeoutError`.
    """
    if timeout_ms <= 0:
        raise ValueError("timeout_ms must be positive")

    timeout_sec = timeout_ms / 1000.0
    deadline = time.monotonic() + timeout_sec
    target_tid = threading.get_ident()
    finished = False
    timed_out = False

    def _trace(frame: Any, event: str, arg: Any) -> Any:  # noqa: ARG001
        nonlocal timed_out
        if time.monotonic() >= deadline:
            timed_out = True
            raise WatchdogTimeoutError(f"Max pcall time of {timeout_ms} ms exceeded")
        return _trace

    use_sigalrm = (
        hasattr(signal, "SIGALRM")
        and hasattr(signal, "setitimer")
        and threading.current_thread() is threading.main_thread()
    )

    prev_alarm_handler: Any = None
    prev_itimer: Tuple[float, float] = (0.0, 0.0)
    timer: Optional[threading.Timer] = None

    def _sigalrm_handler(_signum: int, _frame: Any) -> None:
        nonlocal timed_out
        if finished:
            return
        # Strictly lock-free: never touch threading.Event/Lock in a signal handler
        # (calling Event.set() while interrupted inside _trace's Event.set() deadlocks).
        timed_out = True
        raise WatchdogTimeoutError(f"Max pcall time of {timeout_ms} ms exceeded")

    def _timer_fire() -> None:
        nonlocal timed_out
        if not finished:
            timed_out = True
            _inject_async_exception(target_tid, WatchdogTimeoutError)

    prev_trace = sys.gettrace()
    if use_sigalrm:
        prev_alarm_handler = signal.getsignal(signal.SIGALRM)
        signal.signal(signal.SIGALRM, _sigalrm_handler)
        prev_itimer = signal.setitimer(signal.ITIMER_REAL, timeout_sec)
    else:
        timer = threading.Timer(timeout_sec + 0.005, _timer_fire)
        timer.daemon = True
        timer.start()

    try:
        sys.settrace(_trace)
        result = fn(*args, **kwargs)
    except WatchdogTimeoutError:
        raise WatchdogTimeoutError(f"Max pcall time of {timeout_ms} ms exceeded") from None
    finally:
        finished = True
        if use_sigalrm:
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            if prev_alarm_handler is not None:
                signal.signal(signal.SIGALRM, prev_alarm_handler)
            if prev_itimer[0] > 0.0 or prev_itimer[1] > 0.0:
                signal.setitimer(signal.ITIMER_REAL, prev_itimer[0], prev_itimer[1])
        elif timer is not None:
            timer.cancel()
        sys.settrace(prev_trace)

    if timed_out or time.monotonic() > deadline + 0.05:
        raise WatchdogTimeoutError(f"Max pcall time of {timeout_ms} ms exceeded")
    return result


class PersistenceDBMock:
    """Clean-room in-memory SQLite (`:memory:`) mock for `Persistence.db` (`PluginData`).

    Never creates `.db` files on disk. Supports both `"account"` and `"global"` scopes,
    parameterized CRUD operations, key prefix listing, and atomic transactions.
    """

    VALID_SCOPES = frozenset({"account", "global"})

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._conns: Dict[str, sqlite3.Connection] = {}
        for scope in self.VALID_SCOPES:
            conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS PluginData (
                    pluginName TEXT NOT NULL,
                    plugKey    TEXT NOT NULL,
                    plugValue  TEXT NOT NULL,
                    PRIMARY KEY (pluginName, plugKey)
                )
                """
            )
            self._conns[scope] = conn

    def _conn(self, scope: str) -> sqlite3.Connection:
        if scope not in self._conns:
            raise ValueError(f"Invalid persistence scope '{scope}'; expected one of {sorted(self.VALID_SCOPES)}")
        return self._conns[scope]

    def get(
        self,
        plugin_name: str,
        key: str,
        *,
        default: Optional[str] = None,
        scope: str = "account",
    ) -> Optional[str]:
        with self._lock:
            row = self._conn(scope).execute(
                "SELECT plugValue FROM PluginData WHERE pluginName = ? AND plugKey = ?",
                (str(plugin_name), str(key)),
            ).fetchone()
            return str(row[0]) if row is not None else default

    def set(
        self,
        plugin_name: str,
        key: str,
        value: str,
        *,
        scope: str = "account",
    ) -> bool:
        with self._lock:
            self._conn(scope).execute(
                """
                INSERT INTO PluginData (pluginName, plugKey, plugValue)
                VALUES (?, ?, ?)
                ON CONFLICT(pluginName, plugKey) DO UPDATE SET plugValue = excluded.plugValue
                """,
                (str(plugin_name), str(key), str(value)),
            )
            return True

    def delete(
        self,
        plugin_name: str,
        key: str,
        *,
        scope: str = "account",
    ) -> bool:
        with self._lock:
            cur = self._conn(scope).execute(
                "DELETE FROM PluginData WHERE pluginName = ? AND plugKey = ?",
                (str(plugin_name), str(key)),
            )
            return cur.rowcount > 0

    def keys(
        self,
        plugin_name: str,
        *,
        prefix: Optional[str] = None,
        scope: str = "account",
    ) -> List[str]:
        with self._lock:
            if prefix:
                rows = self._conn(scope).execute(
                    "SELECT plugKey FROM PluginData WHERE pluginName = ? AND plugKey LIKE ? ORDER BY plugKey ASC",
                    (str(plugin_name), f"{prefix}%"),
                ).fetchall()
            else:
                rows = self._conn(scope).execute(
                    "SELECT plugKey FROM PluginData WHERE pluginName = ? ORDER BY plugKey ASC",
                    (str(plugin_name),),
                ).fetchall()
            return [str(r[0]) for r in rows]

    def delete_plugin(self, plugin_name: str, *, scope: str = "account") -> int:
        with self._lock:
            cur = self._conn(scope).execute(
                "DELETE FROM PluginData WHERE pluginName = ?",
                (str(plugin_name),),
            )
            return int(cur.rowcount)

    def wipe_all(self, *, scope: str = "account") -> int:
        with self._lock:
            cur = self._conn(scope).execute("DELETE FROM PluginData")
            return int(cur.rowcount)

    @contextlib.contextmanager
    def transaction(self, *, scope: str = "account") -> Iterator["PersistenceDBMock"]:
        with self._lock:
            conn = self._conn(scope)
            conn.execute("BEGIN")
            try:
                yield self
            except Exception:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            for conn in self._conns.values():
                conn.close()


class LuaEventBusMock:
    """Clean-room mock of the `osrs.Events` global event bus.

    - Accepts global event IDs `0..62` (`POINTER_MOVE` .. `ON_PERF_CAPTURE_END`).
    - Rejects `-1` (`NULL_EVENT`), negative IDs, and `>= 63` (`COUNT` and above).
    - Deduplicates identical `(callback, event_id)` registrations.
    - Runs dispatched callbacks under the execution watchdog (default 1000 ms).
    """

    def __init__(self, *, default_timeout_ms: int = DEFAULT_WATCHDOG_MS) -> None:
        if default_timeout_ms <= 0:
            raise ValueError("default_timeout_ms must be positive")
        self.default_timeout_ms = int(default_timeout_ms)
        self._next_handle: int = 1
        self._subs: Dict[int, List[Tuple[int, Callable[[Any], Any], int]]] = {}

    @staticmethod
    def is_valid_global_event_id(event_id: int) -> bool:
        return isinstance(event_id, int) and not isinstance(event_id, bool) and (
            LUA_EVENT_GLOBAL_MIN <= event_id <= LUA_EVENT_GLOBAL_MAX
        )

    def subscribe(
        self,
        callback: Callable[[Any], Any],
        event_id: int,
        *,
        plugin_id: int = 0,
    ) -> int:
        if not callable(callback):
            raise TypeError(f"Attempted to subscribe a non-callable callback to event type {event_id}")
        if not self.is_valid_global_event_id(event_id):
            raise ValueError(f"Invalid event: {event_id}")

        bucket = self._subs.setdefault(event_id, [])
        for handle, existing_cb, _ in bucket:
            if existing_cb is callback:
                return handle

        handle = self._next_handle
        self._next_handle += 1
        bucket.append((handle, callback, int(plugin_id)))
        return handle

    def unsubscribe(
        self,
        handle_or_callback: Any,
        event_id: Optional[int] = None,
    ) -> bool:
        if event_id is not None:
            bucket = self._subs.get(event_id)
            if not bucket:
                return False
            for idx, (_, cb, _) in enumerate(bucket):
                if cb is handle_or_callback:
                    bucket.pop(idx)
                    return True
            return False

        if not isinstance(handle_or_callback, int) or isinstance(handle_or_callback, bool):
            return False
        for bucket in self._subs.values():
            for idx, (handle, _, _) in enumerate(bucket):
                if handle == handle_or_callback:
                    bucket.pop(idx)
                    return True
        return False

    def subscriber_count(self, event_id: int) -> int:
        return len(self._subs.get(event_id, ()))

    def emit(
        self,
        event_id: int,
        payload: Any = None,
        *,
        timeout_ms: Optional[int] = None,
    ) -> List[Any]:
        if not self.is_valid_global_event_id(event_id):
            raise ValueError(f"Invalid event: {event_id}")
        budget_ms = self.default_timeout_ms if timeout_ms is None else int(timeout_ms)
        results: List[Any] = []
        for _, cb, _ in list(self._subs.get(event_id, ())):
            results.append(run_with_watchdog(cb, payload, timeout_ms=budget_ms))
        return results


def parse_lua_enum_table(lua_path: Path, table_name: str) -> Dict[str, int]:
    """Parse a `local <table_name> = { KEY = VALUE, ... }` table from a LuaLS `.lua` stub."""
    text = Path(lua_path).read_text(encoding="utf-8")
    pattern = re.compile(
        rf"local\s+{re.escape(table_name)}\s*=\s*\{{(.*?)\n\}}",
        re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        raise ValueError(f"Table '{table_name}' not found in {lua_path.name}")
    body = match.group(1)
    entries: Dict[str, int] = {}
    for line in body.splitlines():
        stripped = line.split("--", 1)[0].strip()
        if not stripped:
            continue
        kv = re.match(r"^([A-Z0-9_]+)\s*=\s*(-?0x[0-9A-Fa-f]+|-?\d+)\s*,?$", stripped)
        if kv:
            entries[kv.group(1)] = int(kv.group(2), 0)
    return entries


def run_lua_sdk_self_test() -> Dict[str, Any]:
    """Verify LuaLS stubs (65 events, 5 state triggers, 39 client triggers, 32-bit flags),
    Persistence.db in-memory SQLite roundtrip, global event bus bounds, and 1000 ms watchdog.
    """
    checks: Dict[str, Any] = {}

    # 1. Parse and verify osrs_events.lua (65 LuaEventType, 5 GameStateTrigger, 39 ClientTriggerType)
    events_lua = SDK_DIR / "osrs_events.lua"
    parsed_events = parse_lua_enum_table(events_lua, "LuaEventType")
    parsed_states = parse_lua_enum_table(events_lua, "GameStateTrigger")
    parsed_triggers = parse_lua_enum_table(events_lua, "ClientTriggerType")

    events_ok = (
        len(parsed_events) == LUA_EVENT_TOTAL_COUNT
        and parsed_events == LUA_EVENT_TYPES
        and min(parsed_events.values()) == -1
        and max(parsed_events.values()) == 63
    )
    states_ok = len(parsed_states) == GAME_STATE_TRIGGER_COUNT and parsed_states == GAME_STATE_TRIGGERS
    triggers_ok = len(parsed_triggers) == CLIENT_TRIGGER_TYPE_COUNT and parsed_triggers == CLIENT_TRIGGER_TYPES

    checks["lua_events_65"] = {
        "pass": events_ok,
        "count": len(parsed_events),
        "expected": LUA_EVENT_TOTAL_COUNT,
    }
    checks["game_state_triggers_5"] = {
        "pass": states_ok,
        "count": len(parsed_states),
        "expected": GAME_STATE_TRIGGER_COUNT,
    }
    checks["client_triggers_39"] = {
        "pass": triggers_ok,
        "count": len(parsed_triggers),
        "expected": CLIENT_TRIGGER_TYPE_COUNT,
    }

    # 2. Parse and verify osrs_collision.lua 32-bit hex flags
    collision_lua = SDK_DIR / "osrs_collision.lua"
    parsed_flags = parse_lua_enum_table(collision_lua, "CollisionFlag")
    exposed_parity = all(parsed_flags.get(k) == v for k, v in EXPOSED_COLLISION_FLAGS.items())
    full_parity = all(parsed_flags.get(k) == v for k, v in ALL_COLLISION_FLAGS.items())
    mask_invariants = (
        parsed_flags.get("SQ_BLOCKED") == 0x01240100
        and (parsed_flags.get("PL_WALK_N", 0) ^ parsed_flags.get("NPC_WALK_N", 0)) == parsed_flags.get("WR_GRND")
        and parsed_flags.get("LOS_INTERMEDIATE_N")
        == (parsed_flags.get("VIS_N_NON_PC", 0) | parsed_flags.get("BLOCK_NPC_AND_PLAYERS", 0))
    )
    checks["collision_flags_32bit"] = {
        "pass": bool(exposed_parity and full_parity and mask_invariants),
        "parsed_count": len(parsed_flags),
        "exposed_expected": EXPOSED_COLLISION_FLAG_COUNT,
    }

    # 3. Cross-check spec/*.json if available alongside tools/
    repo_root = SDK_DIR.parent.parent
    spec_events_path = repo_root / "spec" / "lua-event-registry.json"
    spec_flags_path = repo_root / "spec" / "lua-collision-flags.json"
    if spec_events_path.exists() and spec_flags_path.exists():
        spec_ev = json.loads(spec_events_path.read_text(encoding="utf-8"))
        spec_fl = json.loads(spec_flags_path.read_text(encoding="utf-8"))
        spec_ev_map = {e["enum_name"]: int(e["id"]) for e in spec_ev["events"]}
        spec_tr_map = {t["enum_name"]: int(t["id"]) for t in spec_ev["client_trigger_types"]}
        spec_fl_map = {k: int(v["hex"], 16) for k, v in spec_fl["constants"].items()}
        spec_match = (
            spec_ev_map == parsed_events
            and spec_tr_map == parsed_triggers
            and all(parsed_flags.get(k) == v for k, v in spec_fl_map.items())
        )
        checks["spec_json_parity"] = {"pass": spec_match}

    # 4. Persistence.db in-memory SQLite roundtrip + transaction rollback
    db = PersistenceDBMock()
    try:
        db.set("demo_plugin", "theme", "dark")
        db.set("demo_plugin", "counter", "1")
        db.set("demo_plugin", "counter", "2")  # upsert
        db.set("demo_plugin", "global_flag", "true", scope="global")
        rollback_ok = False
        try:
            with db.transaction():
                db.set("demo_plugin", "tx_temp", "should_rollback")
                raise RuntimeError("abort_tx")
        except RuntimeError:
            rollback_ok = db.get("demo_plugin", "tx_temp") is None
        with db.transaction():
            db.set("demo_plugin", "tx_commit", "persisted")
        persistence_ok = (
            db.get("demo_plugin", "theme") == "dark"
            and db.get("demo_plugin", "counter") == "2"
            and db.get("demo_plugin", "global_flag", scope="global") == "true"
            and db.get("demo_plugin", "global_flag", scope="account") is None
            and db.get("demo_plugin", "tx_commit") == "persisted"
            and db.keys("demo_plugin") == ["counter", "theme", "tx_commit"]
            and db.delete("demo_plugin", "theme") is True
            and db.get("demo_plugin", "theme") is None
            and rollback_ok
        )
    finally:
        db.close()
    checks["persistence_db_mock"] = {"pass": persistence_ok}

    # 5. Global event bus validation (accepts 0..62, rejects -1 and >= 63)
    bus = LuaEventBusMock()
    seen: List[Any] = []

    def _on_tick(ev: Any) -> str:
        seen.append(ev)
        return "ok"

    h1 = bus.subscribe(_on_tick, LUA_EVENT_TYPES["ON_GAME_TICK"])
    h2 = bus.subscribe(_on_tick, LUA_EVENT_TYPES["ON_GAME_TICK"])  # dedupe
    out = bus.emit(LUA_EVENT_TYPES["ON_GAME_TICK"], {"tick": 42}, timeout_ms=50)
    rejected_neg = False
    try:
        bus.subscribe(_on_tick, LUA_EVENT_TYPES["NULL_EVENT"])
    except ValueError:
        rejected_neg = True
    rejected_count = False
    try:
        bus.subscribe(_on_tick, LUA_EVENT_TYPES["COUNT"])
    except ValueError:
        rejected_count = True
    unsub_ok = bus.unsubscribe(h1) and bus.subscriber_count(LUA_EVENT_TYPES["ON_GAME_TICK"]) == 0
    checks["event_bus_bounds"] = {
        "pass": bool(h1 == h2 and out == ["ok"] and seen == [{"tick": 42}] and rejected_neg and rejected_count and unsub_ok),
        "global_min": LUA_EVENT_GLOBAL_MIN,
        "global_max": LUA_EVENT_GLOBAL_MAX,
    }

    # 6. Watchdog verification: default 1000 ms constant + fast pass + 20 ms runaway abort
    fast_val = run_with_watchdog(lambda x: x * 2, 21, timeout_ms=20)
    t0 = time.monotonic()
    aborted = False

    def _runaway() -> None:
        i = 0
        while True:
            i += 1

    try:
        run_with_watchdog(_runaway, timeout_ms=20)
    except WatchdogTimeoutError:
        aborted = True
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    checks["watchdog_1000ms"] = {
        "pass": bool(DEFAULT_WATCHDOG_MS == 1000 and fast_val == 42 and aborted and elapsed_ms < 500.0),
        "default_timeout_ms": DEFAULT_WATCHDOG_MS,
        "test_budget_ms": 20,
        "abort_elapsed_ms": elapsed_ms,
    }

    overall = all(bool(entry.get("pass")) for entry in checks.values())
    return {
        "pass": overall,
        "checks": checks,
    }
