"""Unified PlaySession: Backend (`local-c11` | `lostcity`) + AtlasDB + Real Lua 5.1 Plugins.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import base64
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from atlas.query import AtlasDB
from tools.osrs_lua_sdk.lua_engine import DEFAULT_PLUGINS_DIR, LuaPluginHost

from .backend_base import ActionResult, WorldBackend
from .backend_local import LANDMARKS, LocalC11Backend
from .backend_lostcity import LostCityBackend


def parse_rsa_public_pem(pem_path: Path) -> Tuple[int, int]:
    """Parse an RSA SubjectPublicKeyInfo or PKCS#1 public PEM into `(modulus_n, exponent_e)` using stdlib only."""
    lines = [
        ln.strip()
        for ln in pem_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("-----")
    ]
    der = base64.b64decode("".join(lines))

    def read_tlv(buf: bytes, pos: int) -> Tuple[int, bytes, int]:
        tag = buf[pos]
        pos += 1
        length = buf[pos]
        pos += 1
        if length & 0x80:
            nbytes = length & 0x7F
            length = int.from_bytes(buf[pos : pos + nbytes], "big")
            pos += nbytes
        return tag, buf[pos : pos + length], pos + length

    def extract_ints(seq_bytes: bytes) -> Optional[Tuple[int, int]]:
        p = 0
        ints: List[int] = []
        while p < len(seq_bytes):
            tag, val, p = read_tlv(seq_bytes, p)
            if tag == 0x02:
                ints.append(int.from_bytes(val, "big"))
            elif tag == 0x03 and len(val) > 1:
                # BIT STRING wrapping PKCS#1 RSAPublicKey SEQUENCE
                inner_tag, inner_val, _ = read_tlv(val[1:], 0)
                if inner_tag == 0x30:
                    res = extract_ints(inner_val)
                    if res is not None:
                        return res
            elif tag == 0x30:
                res = extract_ints(val)
                if res is not None:
                    return res
        if len(ints) >= 2:
            return ints[0], ints[1]
        return None

    tag, body, _ = read_tlv(der, 0)
    if tag != 0x30:
        raise ValueError("Invalid DER public key")
    res = extract_ints(body)
    if res is None:
        raise ValueError("Could not extract RSA modulus & exponent from public PEM")
    n, e = res
    # Handle LostCityRS dev public.pem files where modulus (512-bit) and exponent (256-bit) are stored swapped
    if e > n:
        n, e = e, n
    return n, e


class PlaySession:
    """Thread-safe controller unifying world backend, OpenRS2 Atlas, and live Lua 5.1 plugins."""

    def __init__(
        self,
        *,
        atlas: AtlasDB,
        backend: WorldBackend,
        plugins_dir: Optional[Path] = None,
        enable_lua: bool = True,
        watchdog_ms: int = 1000,
    ) -> None:
        self.atlas = atlas
        self.backend = backend
        self.lock = threading.RLock()
        self.active_route: Optional[Dict[str, Any]] = None
        self.last_reloaded: List[str] = []
        self._ticker_stop = threading.Event()
        self._ticker_thread: Optional[threading.Thread] = None

        self.lua = LuaPluginHost(
            plugins_dir=plugins_dir or DEFAULT_PLUGINS_DIR,
            watchdog_ms=watchdog_ms,
            collision_provider=self._lua_collision_rpc,
            world_provider=self._lua_world_rpc,
        )
        if enable_lua and self.lua.available:
            self.lua.start()
            self.lua.discover_and_load_plugins()
            self._emit_lua_tick(0)

    def _lua_collision_rpc(self, op: str, params: Dict[str, Any]) -> Any:
        plane = int(params.get("plane", 0))
        if op == "getBitFlags":
            return self.backend.get_collision_flag(int(params["x"]), int(params["y"]), plane)
        if op == "lineOfSight":
            return self.backend.line_of_sight(
                int(params["x1"]), int(params["y1"]), int(params["x2"]), int(params["y2"]), plane
            )
        if op == "lineOfWalk":
            return self.backend.line_of_walk(
                int(params["x1"]), int(params["y1"]), int(params["x2"]), int(params["y2"]), plane
            )
        if op == "isSafespot":
            return self.backend.is_safespot(int(params["x"]), int(params["y"]), plane)
        raise ValueError(f"Unsupported collision RPC: {op}")

    def _lua_world_rpc(self, op: str, params: Dict[str, Any]) -> Any:
        if op == "getState":
            return self.backend.get_state()
        if op == "nearestPoi":
            st = self.backend.get_state()
            p = st["player"]
            return self.atlas.nearest_pois(
                world_x=int(p["x"]),
                world_y=int(p["y"]),
                plane=int(p.get("plane", 0)),
                category=params.get("category") or None,
                limit=int(params.get("limit", 5)),
            )
        if op == "inspectTile":
            return self.atlas.inspect_tile(
                int(params["x"]), int(params["y"]), int(params.get("plane", 0))
            )
        raise ValueError(f"Unsupported world RPC: {op}")

    def _emit_lua_tick(self, tick_num: int) -> None:
        if not self.lua.available:
            return
        reloaded = self.lua.check_hot_reload()
        if reloaded:
            self.last_reloaded = reloaded
        st = self.backend.get_state()
        p = st["player"]
        self.lua.emit("ON_GAME_TICK", {"tick": tick_num, "x": p["x"], "y": p["y"], "plane": p.get("plane", 0)})

    def start_background_ticker(self, tick_ms: int = 600) -> None:
        """Optionally drive real-time 600ms ticks in a background thread."""
        if self._ticker_thread is not None and self._ticker_thread.is_alive():
            return
        self._ticker_stop.clear()
        interval = max(0.05, float(tick_ms) / 1000.0)

        def _loop() -> None:
            while not self._ticker_stop.wait(interval):
                try:
                    self.step_ticks(1)
                except Exception:
                    pass

        self._ticker_thread = threading.Thread(target=_loop, daemon=True)
        self._ticker_thread.start()

    def stop_background_ticker(self) -> None:
        self._ticker_stop.set()
        if self._ticker_thread is not None:
            self._ticker_thread.join(timeout=1.5)
            self._ticker_thread = None

    def step_ticks(self, n: int = 1) -> Dict[str, Any]:
        with self.lock:
            events = self.backend.step_ticks(n)
            st = self.backend.get_state()
            if self.lua.available:
                self._emit_lua_tick(int(st.get("tick", 0)))
            return {"tick": st.get("tick", 0), "events": events, "reloaded_plugins": list(self.last_reloaded)}

    def get_full_state(self) -> Dict[str, Any]:
        with self.lock:
            if self.lua.available:
                reloaded = self.lua.check_hot_reload()
                if reloaded:
                    self.last_reloaded = reloaded
                    st_now = self.backend.get_state()
                    self._emit_lua_tick(int(st_now.get("tick", 0)))
            world = self.backend.get_state()
            lua_snap = self.lua.get_snapshot()
            merged_tiles: List[Dict[str, Any]] = []
            merged_lines: List[Dict[str, Any]] = []
            merged_paths: List[Dict[str, Any]] = []
            panels: List[Dict[str, Any]] = []
            for pname, pdata in sorted((lua_snap.get("plugins") or {}).items()):
                ov = pdata.get("overlays") or {}
                for t in ov.get("tiles") or []:
                    merged_tiles.append({**t, "plugin": pname})
                for ln in ov.get("lines") or []:
                    merged_lines.append({**ln, "plugin": pname})
                for pa in ov.get("paths") or []:
                    merged_paths.append({**pa, "plugin": pname})
                for title, lines in (pdata.get("panels") or {}).items():
                    panels.append({"plugin": pname, "title": title, "lines": lines})
            return {
                "world": world,
                "route": self.active_route,
                "lua": {
                    "available": lua_snap.get("available", False),
                    "lua_version": lua_snap.get("lua_version", "unavailable"),
                    "plugins_dir": lua_snap.get("plugins_dir", ""),
                    "plugins": lua_snap.get("plugins") or {},
                    "last_reloaded": list(self.last_reloaded),
                    "overlays": {
                        "tiles": merged_tiles,
                        "lines": merged_lines,
                        "paths": merged_paths,
                    },
                    "panels": panels,
                },
            }

    def go_nearest_poi(self, category_or_name: str) -> ActionResult:
        with self.lock:
            st = self.backend.get_state()
            p = st["player"]
            q = category_or_name.strip().lower()
            known_cats = {
                "bank", "altar", "anvil", "furnace", "range", "spinning_wheel",
                "fairy_ring", "spirit_tree", "teleport", "dungeon", "stairs_ladder",
                "shortcut", "door_gate", "tree", "rock", "shop_stall", "farming", "crafting",
            }
            if q in known_cats:
                pois = self.atlas.nearest_pois(int(p["x"]), int(p["y"]), plane=int(p.get("plane", 0)), category=q, limit=5)
            else:
                pois = self.atlas.nearest_pois(int(p["x"]), int(p["y"]), plane=int(p.get("plane", 0)), name_query=q, limit=5)
            if not pois:
                return ActionResult(False, "go_poi", f"No POI found for '{category_or_name}' on plane {p.get('plane', 0)}")
            target = pois[0]
            res = self.backend.walk_to(int(target["x"]), int(target["y"]))
            return ActionResult(
                res.ok,
                "go_poi",
                f"{target['name']} ({target['x']},{target['y']}, {target['chebyshev_tiles']}t): {res.message}",
                {"poi": target, "walk": res.data},
            )

    def execute_command(self, raw_cmd: str) -> Dict[str, Any]:
        """Execute a unified terminal / RPC / MCP text command against the live session."""
        with self.lock:
            cmd = raw_cmd.strip()
            if not cmd:
                return ActionResult(True, "noop", "").to_dict()
            parts = cmd.split()
            verb = parts[0].lower()
            rest = cmd[len(parts[0]) :].strip()

            if verb in ("help", "?"):
                return ActionResult(
                    True,
                    "help",
                    "Commands: look | walk <x> <y> | go <bank|altar|anvil|name> | tp <landmark|x y> | "
                    "attack <npc> | loot | tick [n] | route <dest> | search <q> | tile [x y] | "
                    "lua list|reload|eval <code> | say <text>",
                ).to_dict()

            if verb == "look":
                full = self.get_full_state()
                p = full["world"]["player"]
                return ActionResult(
                    True,
                    "look",
                    f"[{full['world']['backend']}] tick={full['world']['tick']} pos=({p['x']},{p['y']},P{p['plane']}) "
                    f"area={full['world']['area_label']} hp={p['hp']}/{p['max_hp']} npcs={len(full['world']['npcs'])} "
                    f"lua_plugins={len(full['lua']['plugins'])}",
                    full,
                ).to_dict()

            if verb in ("walk", "w", "move") and len(parts) >= 3:
                res = self.backend.walk_to(int(parts[1]), int(parts[2]))
                self.step_ticks(1)
                return res.to_dict()

            if verb == "go" and rest:
                res = self.go_nearest_poi(rest)
                if res.ok:
                    self.step_ticks(1)
                return res.to_dict()

            if verb in ("tp", "teleport") and len(parts) >= 2:
                if isinstance(self.backend, LocalC11Backend):
                    if len(parts) == 2:
                        res = self.backend.teleport(parts[1])
                    else:
                        res = self.backend.teleport(int(parts[1]), int(parts[2]), int(parts[3]) if len(parts) > 3 else 0)
                    self._emit_lua_tick(self.backend.tick)
                    return res.to_dict()
                return self.backend.say(f"::tele {rest}").to_dict()

            if verb in ("attack", "atk", "fight"):
                res = self.backend.attack(rest or "goblin")
                if res.ok:
                    self.step_ticks(1)
                return res.to_dict()

            if verb in ("loot", "pickup"):
                res = self.backend.loot()
                if res.ok:
                    self.step_ticks(1)
                return res.to_dict()

            if verb in ("tick", "t", "step"):
                n = int(parts[1]) if len(parts) >= 2 else 1
                out = self.step_ticks(max(1, min(n, 200)))
                return ActionResult(True, "tick", f"Advanced {n} tick(s) -> tick {out['tick']}", out).to_dict()

            if verb == "route" and rest:
                st = self.backend.get_state()
                p = st["player"]
                rt = self.atlas.route(f"{p['x']},{p['y']},{p.get('plane', 0)}", rest, magic_lvl=25, agility_lvl=20)
                self.active_route = rt
                if rt.get("found"):
                    return ActionResult(
                        True,
                        "route",
                        f"Route to {rest}: {rt['total_ticks']} ticks ({rt['total_seconds']}s), {len(rt['waypoints'])} waypoints",
                        rt,
                    ).to_dict()
                return ActionResult(False, "route", f"No route found to '{rest}'", rt).to_dict()

            if verb == "search" and rest:
                hits = self.atlas.search(rest, limit=8)
                summary = "; ".join(f"{h['kind']}:{h['title']} (#{h['id']})" for h in hits[:5])
                return ActionResult(True, "search", summary or f"No Atlas matches for '{rest}'", {"hits": hits}).to_dict()

            if verb == "tile":
                st = self.backend.get_state()
                p = st["player"]
                tx = int(parts[1]) if len(parts) >= 3 else int(p["x"])
                ty = int(parts[2]) if len(parts) >= 3 else int(p["y"])
                info = self.atlas.inspect_tile(tx, ty, int(p.get("plane", 0)))
                return ActionResult(
                    True,
                    "tile",
                    f"Tile ({tx},{ty}) flags={info.get('collision_flags_hex')} safespot={info.get('safespot')}",
                    info,
                ).to_dict()

            if verb == "lua":
                sub = parts[1].lower() if len(parts) >= 2 else "list"
                if not self.lua.available:
                    return ActionResult(False, "lua", "Lua 5.1 runtime binary not installed").to_dict()
                if sub == "list":
                    snap = self.lua.get_snapshot()
                    names = sorted((snap.get("plugins") or {}).keys())
                    return ActionResult(
                        True,
                        "lua_list",
                        f"{snap['lua_version']} | {len(names)} plugins: {', '.join(names) or 'none'}",
                        snap,
                    ).to_dict()
                if sub == "reload":
                    loaded = self.lua.discover_and_load_plugins()
                    st = self.backend.get_state()
                    self._emit_lua_tick(int(st.get("tick", 0)))
                    return ActionResult(
                        True,
                        "lua_reload",
                        f"Reloaded {len(loaded)} Lua plugins: {', '.join(sorted(loaded.keys()))}",
                        {"loaded": list(loaded.keys())},
                    ).to_dict()
                if sub == "eval":
                    code = cmd.split("eval", 1)[1].strip() if "eval" in cmd else ""
                    res = self.lua.eval_code(code)
                    if res.get("ok"):
                        return ActionResult(True, "lua_eval", f"=> {res.get('result_str')}", res).to_dict()
                    return ActionResult(False, "lua_eval", f"Lua error: {res.get('error')}", res).to_dict()
                return ActionResult(False, "lua", "Usage: lua list | lua reload | lua eval <code>").to_dict()

            if verb == "say" and rest:
                return self.backend.say(rest).to_dict()

            return ActionResult(False, "unknown", f"Unknown command '{cmd}'. Type 'help'.").to_dict()

    def close(self) -> None:
        self.stop_background_ticker()
        self.lua.close()
        self.backend.close()
