"""Local C11 + OpenRS2 Atlas playable world backend (`local-c11`).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Streams real 64x64 32-bit collision & safespot regions on demand from `AtlasDB`
into OSRS BFS pathfinding, 16.16 DDA LoS, and 600ms tick combat/XP/loot.
"""

from __future__ import annotations

import random
import sqlite3
import struct
import zlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from atlas.query import AtlasDB, decode_safespot_byte
from sim.combat import (
    CHICKEN_SPEC,
    CombatStyle,
    DropEntry,
    NpcSpec,
    WeaponSpec,
    compute_attack_roll,
    compute_combat_xp,
    compute_effective_level,
    compute_max_hit,
    compute_npc_defence_roll,
    roll_drops,
    roll_melee_hit,
)
from sim.pathfinding import (
    SQ_BLOCKED,
    CollisionFlag,
    TileMap,
    has_line_of_sight,
    has_line_of_walk,
    osrs_bfs_path,
)

from .backend_base import ActionResult, WorldBackend

LANDMARKS: Dict[str, Tuple[int, int, int]] = {
    "lumbridge": (3222, 3218, 0),
    "lumbridge_castle": (3222, 3218, 0),
    "lumbridge_bank": (3208, 3220, 2),
    "varrock": (3213, 3424, 0),
    "grand_exchange": (3165, 3487, 0),
    "ge": (3165, 3487, 0),
    "falador": (2965, 3379, 0),
    "draynor": (3093, 3244, 0),
    "alkharid": (3293, 3174, 0),
    "edgeville": (3087, 3496, 0),
}

GOBLIN_SPEC = NpcSpec(
    name="Goblin",
    combat_level=2,
    max_hp=5,
    def_level=1,
    def_bonus=-15,
    respawn_ticks=15,
    drops=(
        DropEntry(item="Bones", weight=1.0, min_qty=1, max_qty=1, always=True),
        DropEntry(item="Coins", weight=0.65, min_qty=5, max_qty=15, always=False),
        DropEntry(item="Bronze spear", weight=0.35, min_qty=1, max_qty=1, always=False),
    ),
)

COW_SPEC = NpcSpec(
    name="Cow",
    combat_level=2,
    max_hp=8,
    def_level=1,
    def_bonus=-21,
    respawn_ticks=20,
    drops=(
        DropEntry(item="Bones", weight=1.0, min_qty=1, max_qty=1, always=True),
        DropEntry(item="Cowhide", weight=1.0, min_qty=1, max_qty=1, always=True),
        DropEntry(item="Raw beef", weight=1.0, min_qty=1, max_qty=1, always=True),
    ),
)

DEFAULT_SCIMITAR = WeaponSpec(
    name="Iron scimitar",
    attack_bonus=10,
    strength_bonus=9,
    attack_speed_ticks=4,
    hitsplat_delay_ticks=1,
)


@dataclass
class _RegionCacheEntry:
    rx: int
    rz: int
    plane: int
    area_label: str
    flags: Tuple[int, ...]
    safespot: bytes


@dataclass
class _LocalNpc:
    npc_id: str
    spec: NpcSpec
    x: int
    y: int
    plane: int
    spawn_x: int
    spawn_y: int
    hp: int
    alive: bool = True
    respawn_tick: Optional[int] = None


@dataclass
class _GroundDrop:
    drop_id: int
    item_id: int
    name: str
    qty: int
    x: int
    y: int
    plane: int


@dataclass
class _PendingHit:
    apply_tick: int
    npc_id: str
    damage: int
    landed: bool


class LocalC11Backend(WorldBackend):
    """Real OpenRS2 Atlas + C11 collision/safespot/combat local backend."""

    backend_name = "local-c11"

    def __init__(
        self,
        atlas: AtlasDB,
        *,
        start_x: int = 3222,
        start_y: int = 3218,
        plane: int = 0,
        player_name: str = "terminal_poc",
        seed: int = 20261127,
    ) -> None:
        self.atlas = atlas
        self.rng = random.Random(seed)
        self.player_name = player_name
        self.tick = 0
        self.plane = int(plane)

        self._regions: Dict[Tuple[int, int, int], Optional[_RegionCacheEntry]] = {}
        self._ro_conn = sqlite3.connect(str(self.atlas.db_path), check_same_thread=False)
        self._ro_conn.row_factory = sqlite3.Row
        self.x, self.y = self._nearest_walkable(int(start_x), int(start_y), self.plane)

        self.attack_lvl = 15
        self.strength_lvl = 15
        self.defence_lvl = 10
        self.hitpoints_lvl = 20
        self.hp = 20
        self.run_energy = 100
        self.running = True
        self.weapon = DEFAULT_SCIMITAR
        self.style = CombatStyle.AGGRESSIVE
        self.xp: Dict[str, float] = {
            "attack": 2411.0,
            "strength": 2411.0,
            "defence": 1154.0,
            "hitpoints": 4470.0,
        }
        self.kills = 0
        self.inventory: List[Dict[str, Any]] = [
            {"item_id": 1323, "name": "Iron scimitar", "qty": 1},
            {"item_id": 315, "name": "Shrimps", "qty": 4},
        ]
        self.path_queue: List[Tuple[int, int]] = []
        self.target_npc_id: Optional[str] = None
        self.attack_cooldown = 0
        self.pending_hits: List[_PendingHit] = []
        self.ground_items: List[_GroundDrop] = []
        self._next_drop_id = 1
        self.chat_log: List[str] = [f"Spawned in local-c11 world at ({self.x}, {self.y}, P{self.plane})."]
        self.npcs: List[_LocalNpc] = []
        self._spawn_nearby_npcs()

    def _load_region(self, rx: int, rz: int, plane: int) -> Optional[_RegionCacheEntry]:
        key = (rx, rz, plane)
        if key in self._regions:
            return self._regions[key]
        rid = ((rx & 0xFF) << 8) | (rz & 0xFF)
        row = self._ro_conn.execute(
            """
            SELECT area_label, col_flags_zlib, safespot_zlib
            FROM regions
            WHERE region_id = ? AND plane = ?
            """,
            (rid, plane),
        ).fetchone()
        if row is None:
            self._regions[key] = None
            return None
        col_raw = zlib.decompress(row["col_flags_zlib"])
        flags = struct.unpack("<4096I", col_raw)
        safe_raw = zlib.decompress(row["safespot_zlib"]) if row["safespot_zlib"] else bytes(4096)
        entry = _RegionCacheEntry(
            rx=rx,
            rz=rz,
            plane=plane,
            area_label=row["area_label"] or f"Region {rx}_{rz}",
            flags=flags,
            safespot=safe_raw,
        )
        self._regions[key] = entry
        return entry

    def get_collision_flag(self, x: int, y: int, plane: int = 0) -> int:
        rx, rz = x >> 6, y >> 6
        entry = self._load_region(rx, rz, plane)
        if entry is None:
            return 0
        lx, ly = x & 63, y & 63
        return entry.flags[lx * 64 + ly]

    def is_safespot(self, x: int, y: int, plane: int = 0) -> Dict[str, Any]:
        rx, rz = x >> 6, y >> 6
        entry = self._load_region(rx, rz, plane)
        if entry is None:
            return {"safe_1x1": False, "safe_2x2": False, "target_score": 0}
        lx, ly = x & 63, y & 63
        return decode_safespot_byte(entry.safespot[lx * 64 + ly])

    def _build_local_tilemap(self, cx: int, cy: int, radius: int = 32, plane: Optional[int] = None) -> Tuple[int, int, TileMap]:
        p = self.plane if plane is None else plane
        ox = cx - radius
        oy = cy - radius
        size = radius * 2 + 1
        tm = TileMap(width=size, height=size)
        for dy in range(size):
            wy = oy + dy
            for dx in range(size):
                wx = ox + dx
                fl = self.get_collision_flag(wx, wy, p)
                if fl:
                    tm.set_flags(dx, dy, fl)
        return ox, oy, tm

    def _nearest_walkable(self, x: int, y: int, plane: int) -> Tuple[int, int]:
        if (self.get_collision_flag(x, y, plane) & SQ_BLOCKED) == 0:
            return x, y
        for r in range(1, 12):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if (self.get_collision_flag(x + dx, y + dy, plane) & SQ_BLOCKED) == 0:
                        return x + dx, y + dy
        return x, y

    def _spawn_nearby_npcs(self) -> None:
        self.npcs.clear()
        specs = [
            ("goblin_1", GOBLIN_SPEC, 4, 2),
            ("goblin_2", GOBLIN_SPEC, 6, -3),
            ("chicken_1", CHICKEN_SPEC, -5, 3),
            ("cow_1", COW_SPEC, -4, -5),
        ]
        for nid, spec, dx, dy in specs:
            nx, ny = self._nearest_walkable(self.x + dx, self.y + dy, self.plane)
            self.npcs.append(
                _LocalNpc(
                    npc_id=nid,
                    spec=spec,
                    x=nx,
                    y=ny,
                    plane=self.plane,
                    spawn_x=nx,
                    spawn_y=ny,
                    hp=spec.max_hp,
                )
            )

    def line_of_sight(self, x1: int, y1: int, x2: int, y2: int, plane: int = 0) -> bool:
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        rad = max(12, abs(x2 - x1) + 4, abs(y2 - y1) + 4)
        ox, oy, tm = self._build_local_tilemap(cx, cy, radius=min(rad, 48), plane=plane)
        return has_line_of_sight(tm, (x1 - ox, y1 - oy), (x2 - ox, y2 - oy))

    def line_of_walk(self, x1: int, y1: int, x2: int, y2: int, plane: int = 0) -> bool:
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        rad = max(12, abs(x2 - x1) + 4, abs(y2 - y1) + 4)
        ox, oy, tm = self._build_local_tilemap(cx, cy, radius=min(rad, 48), plane=plane)
        return has_line_of_walk(tm, (x1 - ox, y1 - oy), (x2 - ox, y2 - oy))

    def teleport(self, landmark_or_x: Any, y: Optional[int] = None, plane: int = 0) -> ActionResult:
        if isinstance(landmark_or_x, str) and y is None:
            key = landmark_or_x.strip().lower().replace(" ", "_")
            if key not in LANDMARKS:
                return ActionResult(False, "teleport", f"Unknown landmark '{landmark_or_x}'. Known: {', '.join(sorted(LANDMARKS))}")
            tx, ty, tp = LANDMARKS[key]
        else:
            tx, ty, tp = int(landmark_or_x), int(y or self.y), int(plane)
        self.plane = tp
        self.x, self.y = self._nearest_walkable(tx, ty, tp)
        self.path_queue.clear()
        self.target_npc_id = None
        self._spawn_nearby_npcs()
        self._log(f"Teleported to ({self.x}, {self.y}, P{self.plane}).")
        return ActionResult(True, "teleport", f"Teleported to ({self.x}, {self.y}, P{self.plane})", {"x": self.x, "y": self.y, "plane": self.plane})

    def walk_to(self, x: int, y: int, *, run: bool = True) -> ActionResult:
        self.running = bool(run)
        self.target_npc_id = None
        dist = max(abs(x - self.x), abs(y - self.y))
        if dist == 0:
            self.path_queue.clear()
            return ActionResult(True, "walk", f"Already at ({x}, {y})", {"steps": 0})
        if dist > 45:
            # Step toward distant targets in bounded 40-tile chunks so BFS stays fast
            scale = 40.0 / float(dist)
            tx = int(round(self.x + (x - self.x) * scale))
            ty = int(round(self.y + (y - self.y) * scale))
            tx, ty = self._nearest_walkable(tx, ty, self.plane)
        else:
            tx, ty = x, y
        rad = min(48, max(24, max(abs(tx - self.x), abs(ty - self.y)) + 8))
        ox, oy, tm = self._build_local_tilemap(self.x, self.y, radius=rad, plane=self.plane)
        steps = osrs_bfs_path(tm, (self.x - ox, self.y - oy), (tx - ox, ty - oy))
        if not steps:
            return ActionResult(False, "walk", f"No walkable BFS path to ({tx}, {ty})")
        self.path_queue = [(ox + c[0], oy + c[1]) for c in steps]
        self._log(f"Walking to ({tx}, {ty}) via {len(self.path_queue)} tiles.")
        return ActionResult(
            True,
            "walk",
            f"Queued {len(self.path_queue)}-tile OSRS BFS path to ({self.path_queue[-1][0]}, {self.path_queue[-1][1]})",
            {"steps": len(self.path_queue), "destination": list(self.path_queue[-1])},
        )

    def attack(self, target: str) -> ActionResult:
        q = target.strip().lower()
        candidates = [
            n
            for n in self.npcs
            if n.alive and (n.npc_id.lower() == q or q in n.spec.name.lower() or not q)
        ]
        if not candidates:
            return ActionResult(False, "attack", f"No live NPC matching '{target}'")
        candidates.sort(key=lambda n: max(abs(n.x - self.x), abs(n.y - self.y)))
        npc = candidates[0]
        self.target_npc_id = npc.npc_id
        self._log(f"Targeting {npc.spec.name} ({npc.npc_id}) at ({npc.x}, {npc.y}).")
        return ActionResult(
            True,
            "attack",
            f"Engaging {npc.spec.name} ({npc.npc_id}) HP {npc.hp}/{npc.spec.max_hp}",
            {"npc_id": npc.npc_id, "name": npc.spec.name, "x": npc.x, "y": npc.y},
        )

    def loot(self) -> ActionResult:
        if not self.ground_items:
            return ActionResult(False, "loot", "No ground items nearby")
        self.ground_items.sort(key=lambda g: max(abs(g.x - self.x), abs(g.y - self.y)))
        drop = self.ground_items[0]
        dist = max(abs(drop.x - self.x), abs(drop.y - self.y))
        if dist > 1:
            walk_res = self.walk_to(drop.x, drop.y)
            return ActionResult(
                walk_res.ok,
                "loot",
                f"Walking toward {drop.name} x{drop.qty} at ({drop.x}, {drop.y})",
                {"drop": drop.name, "x": drop.x, "y": drop.y},
            )
        if len(self.inventory) >= 28:
            return ActionResult(False, "loot", "Inventory full (28/28)")
        self.ground_items.pop(0)
        self.inventory.append({"item_id": drop.item_id, "name": drop.name, "qty": drop.qty})
        self._log(f"Picked up {drop.name} x{drop.qty}.")
        return ActionResult(True, "loot", f"Picked up {drop.name} x{drop.qty}", {"item": drop.name, "qty": drop.qty})

    def say(self, text: str) -> ActionResult:
        msg = text.strip()
        if msg.startswith("::tele "):
            parts = msg.split()
            if len(parts) == 2:
                return self.teleport(parts[1])
            if len(parts) >= 3:
                return self.teleport(int(parts[1]), int(parts[2]), int(parts[3]) if len(parts) > 3 else 0)
        self._log(f"{self.player_name}: {msg}")
        return ActionResult(True, "say", f"Said: {msg}")

    def _log(self, msg: str) -> None:
        self.chat_log.append(f"[t{self.tick}] {msg}")
        if len(self.chat_log) > 40:
            self.chat_log = self.chat_log[-40:]

    def step_ticks(self, n: int = 1) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        for _ in range(max(1, int(n))):
            self.tick += 1

            # 1. Respawn dead NPCs
            for npc in self.npcs:
                if not npc.alive and npc.respawn_tick is not None and self.tick >= npc.respawn_tick:
                    npc.alive = True
                    npc.hp = npc.spec.max_hp
                    npc.x, npc.y = npc.spawn_x, npc.spawn_y
                    npc.respawn_tick = None

            # 2. Apply pending hitsplats due this tick
            remaining_hits: List[_PendingHit] = []
            for hit in self.pending_hits:
                if hit.apply_tick > self.tick:
                    remaining_hits.append(hit)
                    continue
                npc = next((x for x in self.npcs if x.npc_id == hit.npc_id and x.alive), None)
                if npc is None:
                    continue
                npc.hp = max(0, npc.hp - hit.damage)
                self._log(f"Hit {npc.spec.name} for {hit.damage} (HP {npc.hp}/{npc.spec.max_hp}).")
                if npc.hp <= 0:
                    npc.alive = False
                    npc.respawn_tick = self.tick + npc.spec.respawn_ticks
                    self.kills += 1
                    drops = roll_drops(self.rng, npc.spec.drops)
                    for d_name, d_qty in drops:
                        self.ground_items.append(
                            _GroundDrop(self._next_drop_id, 526, d_name, d_qty, npc.x, npc.y, npc.plane)
                        )
                        self._next_drop_id += 1
                    drop_names = ", ".join(f"{nm}x{q}" for nm, q in drops)
                    self._log(f"Defeated {npc.spec.name}! Drops: {drop_names or 'none'}.")
                    if self.target_npc_id == npc.npc_id:
                        self.target_npc_id = None
            self.pending_hits = remaining_hits

            # 3. Chase target NPC if engaged
            target_npc = (
                next((x for x in self.npcs if x.npc_id == self.target_npc_id and x.alive), None)
                if self.target_npc_id
                else None
            )
            if target_npc is not None:
                dist = abs(target_npc.x - self.x) + abs(target_npc.y - self.y)
                if dist > 1 and not self.path_queue:
                    # Path to an adjacent cardinal tile
                    adj = [
                        (target_npc.x + dx, target_npc.y + dy)
                        for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0))
                        if (self.get_collision_flag(target_npc.x + dx, target_npc.y + dy, self.plane) & SQ_BLOCKED) == 0
                    ]
                    if adj:
                        adj.sort(key=lambda pt: abs(pt[0] - self.x) + abs(pt[1] - self.y))
                        self.walk_to(adj[0][0], adj[0][1], run=self.running)
                        self.target_npc_id = target_npc.npc_id

            # 4. Movement (1 tile walk, 2 tiles run)
            steps = 2 if (self.running and self.run_energy > 0) else 1
            for _ in range(steps):
                if not self.path_queue:
                    break
                nx, ny = self.path_queue.pop(0)
                self.x, self.y = nx, ny

            # 5. Combat swing (XP awarded before hitsplat lands — bit-exact OSRS invariant)
            if self.attack_cooldown > 0:
                self.attack_cooldown -= 1
            if target_npc is not None and target_npc.alive:
                dist = abs(target_npc.x - self.x) + abs(target_npc.y - self.y)
                if dist == 1 and self.attack_cooldown == 0:
                    atk_b, str_b, _ = self.style.bonuses()
                    eff_atk = compute_effective_level(self.attack_lvl, atk_b)
                    eff_str = compute_effective_level(self.strength_lvl, str_b)
                    atk_roll = compute_attack_roll(eff_atk, self.weapon.attack_bonus)
                    def_roll = compute_npc_defence_roll(target_npc.spec.def_level, target_npc.spec.def_bonus)
                    max_hit = compute_max_hit(eff_str, self.weapon.strength_bonus)
                    landed, dmg = roll_melee_hit(self.rng, atk_roll, def_roll, max_hit)
                    dmg = min(dmg, target_npc.hp)
                    if dmg > 0:
                        xp_delta = compute_combat_xp(self.style, dmg)
                        for sk, amt in xp_delta.items():
                            self.xp[sk] = round(self.xp.get(sk, 0.0) + amt, 2)
                        events.append({"event": "ON_STAT_TRANSMIT", "tick": self.tick, "xp_delta": xp_delta})
                    self.pending_hits.append(
                        _PendingHit(
                            apply_tick=self.tick + self.weapon.hitsplat_delay_ticks,
                            npc_id=target_npc.npc_id,
                            damage=dmg,
                            landed=landed,
                        )
                    )
                    self.attack_cooldown = self.weapon.attack_speed_ticks

            events.append({"event": "ON_GAME_TICK", "tick": self.tick, "x": self.x, "y": self.y, "plane": self.plane})
        return events

    def get_state(self) -> Dict[str, Any]:
        rx, rz = self.x >> 6, self.y >> 6
        reg = self._load_region(rx, rz, self.plane)
        return {
            "backend": self.backend_name,
            "connected": True,
            "tick": self.tick,
            "region_key": f"{rx}_{rz}",
            "area_label": reg.area_label if reg else f"Region {rx}_{rz}",
            "player": {
                "name": self.player_name,
                "x": self.x,
                "y": self.y,
                "plane": self.plane,
                "hp": self.hp,
                "max_hp": self.hitpoints_lvl,
                "run_energy": self.run_energy,
                "running": self.running,
                "kills": self.kills,
                "target_npc_id": self.target_npc_id,
                "path_queue": [list(p) for p in self.path_queue[:32]],
                "skills": {
                    "Attack": self.attack_lvl,
                    "Strength": self.strength_lvl,
                    "Defence": self.defence_lvl,
                    "Hitpoints": self.hitpoints_lvl,
                },
                "xp": dict(self.xp),
                "inventory": list(self.inventory),
            },
            "npcs": [
                {
                    "id": n.npc_id,
                    "name": n.spec.name,
                    "x": n.x,
                    "y": n.y,
                    "plane": n.plane,
                    "hp": n.hp,
                    "max_hp": n.spec.max_hp,
                    "alive": n.alive,
                }
                for n in self.npcs
            ],
            "ground_items": [
                {
                    "id": g.drop_id,
                    "item_id": g.item_id,
                    "name": g.name,
                    "qty": g.qty,
                    "x": g.x,
                    "y": g.y,
                    "plane": g.plane,
                }
                for g in self.ground_items
            ],
            "chat_log": list(self.chat_log[-15:]),
        }

    def close(self) -> None:
        try:
            self._ro_conn.close()
        except Exception:
            pass
