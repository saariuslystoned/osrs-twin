"""Real Lua 5.1 Plugin Host & Hot-Reloader for FreeRuneScape.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Drives a sandboxed Lua 5.1 interpreter (`osrs_runtime.lua`) over NDJSON stdio
with real `debug.sethook` execution watchdog, C11/Atlas collision queries,
SQLite `Persistence.db`, live plugin overlays, and `mtime` hot-reload on save.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .runtime_mock import (
    ALL_COLLISION_FLAGS,
    CLIENT_TRIGGER_TYPES,
    DEFAULT_WATCHDOG_MS,
    GAME_STATE_TRIGGERS,
    LUA_EVENT_TYPES,
    PersistenceDBMock,
)

SDK_DIR = Path(__file__).resolve().parent
RUNTIME_LUA = SDK_DIR / "osrs_runtime.lua"
DEFAULT_PLUGINS_DIR = SDK_DIR / "plugins"


def find_lua51_binary() -> Optional[str]:
    """Locate a real Lua 5.1 (or LuaJIT) binary without hardcoding host usernames."""
    env_bin = os.environ.get("FRS_LUA_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin

    home = Path.home()
    candidates = [
        home / ".local" / "share" / "mise" / "installs" / "lua" / "5.1.5" / "bin" / "lua",
        home / ".local" / "share" / "mise" / "shims" / "lua",
    ]
    for p in candidates:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    for name in ("lua5.1", "lua51", "luajit", "lua"):
        found = shutil.which(name)
        if found:
            try:
                out = subprocess.run(
                    [found, "-v"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                banner = (out.stdout + out.stderr).strip()
                if "5.1" in banner or "LuaJIT" in banner:
                    return found
            except Exception:
                continue
    return None


class LuaPluginHost:
    """Manages a persistent sandboxed Lua 5.1 VM running real `osrs.*` plugins."""

    def __init__(
        self,
        *,
        plugins_dir: Optional[Path] = None,
        watchdog_ms: int = DEFAULT_WATCHDOG_MS,
        persistence: Optional[PersistenceDBMock] = None,
        collision_provider: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        world_provider: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        lua_bin: Optional[str] = None,
    ) -> None:
        self.plugins_dir = Path(plugins_dir) if plugins_dir is not None else DEFAULT_PLUGINS_DIR
        self.watchdog_ms = int(watchdog_ms)
        self.persistence = persistence if persistence is not None else PersistenceDBMock()
        self._owns_persistence = persistence is None
        self._collision_provider = collision_provider
        self._world_provider = world_provider
        self.lua_bin = lua_bin or find_lua51_binary()

        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.RLock()
        self._seq = 0
        self._lua_version: str = "unavailable"
        self._plugin_mtimes: Dict[str, Tuple[Path, float]] = {}
        self._last_snapshot: Dict[str, Any] = {}

    @property
    def available(self) -> bool:
        return self.lua_bin is not None

    @property
    def lua_version(self) -> str:
        return self._lua_version

    def start(self) -> bool:
        """Start the sandboxed Lua 5.1 worker process if a Lua 5.1 binary is available."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if not self.lua_bin:
                return False

            self._proc = subprocess.Popen(
                [self.lua_bin, str(RUNTIME_LUA)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            assert self._proc.stdout is not None
            ready_line = self._proc.stdout.readline()
            if not ready_line:
                err = self._proc.stderr.read() if self._proc.stderr else ""
                raise RuntimeError(f"Lua 5.1 runtime exited before ready: {err}")
            ready = json.loads(ready_line)
            if ready.get("kind") != "ready":
                raise RuntimeError(f"Unexpected Lua runtime banner: {ready}")
            self._lua_version = str(ready.get("lua_version", "Lua 5.1"))

            init_resp = self._send_cmd(
                {
                    "cmd": "init",
                    "lua_events": LUA_EVENT_TYPES,
                    "game_state_triggers": GAME_STATE_TRIGGERS,
                    "client_triggers": CLIENT_TRIGGER_TYPES,
                    "collision_flags": ALL_COLLISION_FLAGS,
                    "watchdog_ms": self.watchdog_ms,
                }
            )
            return bool(init_resp.get("ok"))

    def _handle_host_call(self, method: str, params: Dict[str, Any]) -> Any:
        if method.startswith("persistence."):
            op = method.split(".", 1)[1]
            plugin = str(params.get("plugin", "default"))
            scope = str(params.get("scope", "account"))
            if op == "get":
                return self.persistence.get(plugin, str(params.get("key", "")), scope=scope)
            if op == "set":
                return self.persistence.set(
                    plugin, str(params.get("key", "")), str(params.get("value", "")), scope=scope
                )
            if op == "delete":
                return self.persistence.delete(plugin, str(params.get("key", "")), scope=scope)
            if op == "keys":
                return self.persistence.keys(plugin, prefix=params.get("prefix"), scope=scope)
            raise ValueError(f"unknown persistence op: {op}")

        if method.startswith("collision."):
            if self._collision_provider is not None:
                return self._collision_provider(method.split(".", 1)[1], params)
            op = method.split(".", 1)[1]
            if op == "getBitFlags":
                return 0
            if op in ("lineOfSight", "lineOfWalk"):
                return True
            if op == "isSafespot":
                return {"safe_1x1": False, "safe_2x2": False, "target_score": 0}
            raise ValueError(f"unknown collision op: {op}")

        if method.startswith("world."):
            if self._world_provider is not None:
                return self._world_provider(method.split(".", 1)[1], params)
            op = method.split(".", 1)[1]
            if op == "getState":
                return {}
            if op == "nearestPoi":
                return []
            if op == "inspectTile":
                return {"found": False}
            raise ValueError(f"unknown world op: {op}")

        raise ValueError(f"unknown host_call method: {method}")

    def _send_cmd(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                if not self.start():
                    return {"ok": False, "error": "lua_5_1_unavailable"}
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            self._seq += 1
            req_id = self._seq
            msg = dict(payload)
            msg["id"] = req_id
            self._proc.stdin.write(json.dumps(msg, separators=(",", ":")) + "\n")
            self._proc.stdin.flush()

            while True:
                line = self._proc.stdout.readline()
                if not line:
                    err = self._proc.stderr.read() if self._proc.stderr else ""
                    raise RuntimeError(f"Lua 5.1 process terminated unexpectedly: {err}")
                resp = json.loads(line)
                kind = resp.get("kind")
                if kind == "host_call":
                    call_id = resp.get("id")
                    try:
                        res = self._handle_host_call(str(resp.get("method", "")), resp.get("params") or {})
                        reply = {"id": call_id, "result": res}
                    except Exception as exc:
                        reply = {"id": call_id, "error": str(exc)}
                    self._proc.stdin.write(json.dumps(reply, separators=(",", ":")) + "\n")
                    self._proc.stdin.flush()
                elif kind == "reply":
                    return resp

    def load_plugin_source(self, name: str, source: str, *, timeout_ms: Optional[int] = None) -> Dict[str, Any]:
        resp = self._send_cmd(
            {
                "cmd": "load_plugin",
                "name": name,
                "source": source,
                "timeout_ms": timeout_ms or self.watchdog_ms,
            }
        )
        if resp.get("ok") and resp.get("snapshot"):
            self._last_snapshot[name] = resp["snapshot"]
        return resp

    def load_plugin_file(self, name: str, path: Path) -> Dict[str, Any]:
        src = path.read_text(encoding="utf-8")
        mtime = path.stat().st_mtime
        resp = self.load_plugin_source(name, src)
        self._plugin_mtimes[name] = (path, mtime)
        return resp

    def discover_and_load_plugins(self) -> Dict[str, Any]:
        """Load every `*/index.lua` or `*.lua` plugin inside `self.plugins_dir`."""
        loaded: Dict[str, Any] = {}
        if not self.plugins_dir.is_dir():
            return loaded
        for entry in sorted(self.plugins_dir.iterdir()):
            if entry.is_dir() and (entry / "index.lua").is_file():
                idx = entry / "index.lua"
                loaded[entry.name] = self.load_plugin_file(entry.name, idx)
            elif entry.is_file() and entry.suffix == ".lua":
                loaded[entry.stem] = self.load_plugin_file(entry.stem, entry)
        return loaded

    def check_hot_reload(self) -> List[str]:
        """Reload any modified or newly added plugins in `self.plugins_dir`."""
        reloaded: List[str] = []
        if not self.available or not self.plugins_dir.is_dir():
            return reloaded

        found_names = set()
        for entry in sorted(self.plugins_dir.iterdir()):
            name: Optional[str] = None
            path: Optional[Path] = None
            if entry.is_dir() and (entry / "index.lua").is_file():
                name, path = entry.name, entry / "index.lua"
            elif entry.is_file() and entry.suffix == ".lua":
                name, path = entry.stem, entry
            if name is None or path is None:
                continue
            found_names.add(name)
            mtime = path.stat().st_mtime
            prev = self._plugin_mtimes.get(name)
            if prev is None or prev[1] != mtime:
                self.load_plugin_file(name, path)
                reloaded.append(name)

        for old_name in list(self._plugin_mtimes.keys()):
            if old_name not in found_names:
                self._send_cmd({"cmd": "unload_plugin", "name": old_name})
                self._plugin_mtimes.pop(old_name, None)
                self._last_snapshot.pop(old_name, None)
                reloaded.append(f"-{old_name}")
        return reloaded

    def emit(self, event_name_or_id: Any, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if isinstance(event_name_or_id, str):
            event_id = LUA_EVENT_TYPES[event_name_or_id]
        else:
            event_id = int(event_name_or_id)
        resp = self._send_cmd(
            {
                "cmd": "emit",
                "event_id": event_id,
                "payload": payload or {},
                "timeout_ms": self.watchdog_ms,
            }
        )
        if resp.get("ok") and isinstance(resp.get("plugins"), dict):
            self._last_snapshot = resp["plugins"]
        return resp

    def eval_code(self, code: str, *, plugin: str = "__repl__", timeout_ms: Optional[int] = None) -> Dict[str, Any]:
        return self._send_cmd(
            {
                "cmd": "eval",
                "code": code,
                "plugin": plugin,
                "timeout_ms": timeout_ms or self.watchdog_ms,
            }
        )

    def get_snapshot(self) -> Dict[str, Any]:
        if not self.available or self._proc is None:
            return {
                "available": self.available,
                "lua_version": self._lua_version,
                "plugins_dir": str(self.plugins_dir),
                "plugins": self._last_snapshot,
            }
        resp = self._send_cmd({"cmd": "snapshot"})
        if resp.get("ok") and isinstance(resp.get("plugins"), dict):
            self._last_snapshot = resp["plugins"]
        return {
            "available": True,
            "lua_version": self._lua_version,
            "plugins_dir": str(self.plugins_dir),
            "plugins": self._last_snapshot,
        }

    def close(self) -> None:
        with self._lock:
            if self._proc is not None:
                if self._proc.poll() is None:
                    try:
                        self._send_cmd({"cmd": "shutdown"})
                    except Exception:
                        pass
                    try:
                        self._proc.terminate()
                        self._proc.wait(timeout=2)
                    except Exception:
                        self._proc.kill()
                for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
            self._proc = None
            if self._owns_persistence:
                self.persistence.close()
