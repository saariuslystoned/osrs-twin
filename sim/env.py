"""Clean-room deterministic 600ms-tick multi-agent & Gymnasium OSRS simulator."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import random
from typing import Any, Dict, List, Optional, Tuple

from .combat import (
    CHICKEN_SPEC,
    CombatStyle,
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
from .pathfinding import (
    CollisionFlag,
    Coord,
    TileMap,
    has_line_of_sight,
    osrs_bfs_path,
    osrs_bfs_path_to_any,
)

TICK_MS = 600
MAX_INVENTORY_SLOTS = 28

DEFAULT_BRONZE_SWORD = WeaponSpec(
    name="Bronze sword",
    attack_bonus=4,
    strength_bonus=3,
    attack_speed_ticks=4,
    hitsplat_delay_ticks=1,
)


@dataclass
class PendingHitsplat:
    apply_tick: int
    agent_id: str
    npc_id: str
    damage: int
    landed: bool


@dataclass
class GroundItem:
    item_id: int
    item: str
    qty: int
    pos: Coord
    owner_agent_id: str
    spawn_tick: int


@dataclass
class NpcState:
    npc_id: str
    spec: NpcSpec
    spawn_pos: Coord
    pos: Coord
    hp: int
    alive: bool = True
    dying_until_tick: Optional[int] = None
    respawn_tick: Optional[int] = None
    last_attacker: Optional[str] = None
    wander_bounds: Optional[Tuple[int, int, int, int]] = None


@dataclass
class AgentState:
    agent_id: str
    pos: Coord
    attack_lvl: int = 1
    strength_lvl: int = 1
    defence_lvl: int = 1
    hitpoints_lvl: int = 10
    style: CombatStyle = CombatStyle.AGGRESSIVE
    weapon: WeaponSpec = field(default_factory=lambda: DEFAULT_BRONZE_SWORD)
    running: bool = False
    path_queue: List[Coord] = field(default_factory=list)
    target_npc_id: Optional[str] = None
    target_npc_last_pos: Optional[Coord] = None
    attack_cooldown: int = 0
    xp: Dict[str, float] = field(
        default_factory=lambda: {
            "attack": 0.0,
            "strength": 0.0,
            "defence": 0.0,
            "hitpoints": 1154.0,
        }
    )
    inventory: List[Tuple[str, int]] = field(default_factory=list)
    kills: int = 0


def _is_melee_adjacent(tile_map: TileMap, a: Coord, b: Coord) -> bool:
    """OSRS 1-tile melee adjacency: strictly cardinal with no separating walk wall/fence."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    if abs(dx) + abs(dy) != 1:
        return False
    fa = tile_map.get_flags(a[0], a[1])
    fb = tile_map.get_flags(b[0], b[1])
    if dx == 1:
        return (fa & int(CollisionFlag.W_E)) == 0 and (fb & int(CollisionFlag.W_W)) == 0
    if dx == -1:
        return (fa & int(CollisionFlag.W_W)) == 0 and (fb & int(CollisionFlag.W_E)) == 0
    if dy == 1:
        return (fa & int(CollisionFlag.W_N)) == 0 and (fb & int(CollisionFlag.W_S)) == 0
    return (fa & int(CollisionFlag.W_S)) == 0 and (fb & int(CollisionFlag.W_N)) == 0


class OSRSMultiAgentEnv:
    """Deterministic 600ms-tick multi-agent headless OSRS environment.

    Supports ``N`` concurrent agents in one synchronous tick loop, 32-bit OSRS
    collision bitmasks, exact OSRS BFS pathing, 16.16 fixed-point DDA LoS/LoW,
    exact melee combat + XP-before-hitsplat timing, NPC death/respawn timers,
    weighted loot drops, and structured JSONL trace export.
    """

    def __init__(
        self,
        tile_map: TileMap,
        agent_spawns: Dict[str, Coord],
        npc_spawns: List[Tuple[str, NpcSpec, Coord, Optional[Tuple[int, int, int, int]]]],
        seed: int = 42,
        max_ticks: int = 10_000,
        record_trace: bool = False,
        enable_npc_wander: bool = True,
        compute_obs_los: bool = True,
    ) -> None:
        self._initial_tile_map = tile_map
        self._agent_spawns = dict(agent_spawns)
        self._npc_spawns = list(npc_spawns)
        self.max_ticks = max_ticks
        self.record_trace = record_trace
        self.enable_npc_wander = enable_npc_wander
        self.compute_obs_los = compute_obs_los

        self.seed = seed
        self.rng = random.Random(seed)
        self.tile_map = tile_map
        self.tick = 0
        self.agents: Dict[str, AgentState] = {}
        self.npcs: Dict[str, NpcState] = {}
        self.pending_hitsplats: List[PendingHitsplat] = []
        self.ground_items: List[GroundItem] = []
        self._next_ground_item_id = 1
        self.trace: List[Dict[str, Any]] = []
        self.reset(seed=seed)

    def reset(self, seed: Optional[int] = None) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
        if seed is not None:
            self.seed = seed
        self.rng = random.Random(self.seed)
        self.tick = 0
        self.pending_hitsplats = []
        self.ground_items = []
        self._next_ground_item_id = 1
        self.trace = []

        self.agents = {
            aid: AgentState(agent_id=aid, pos=pos)
            for aid, pos in self._agent_spawns.items()
        }
        self.npcs = {
            nid: NpcState(
                npc_id=nid,
                spec=spec,
                spawn_pos=pos,
                pos=pos,
                hp=spec.max_hp,
                wander_bounds=bounds,
            )
            for nid, spec, pos, bounds in self._npc_spawns
        }
        obs = {aid: self._observe_agent(aid) for aid in self.agents}
        info = {"tick": self.tick, "sim_time_ms": self.tick * TICK_MS, "events": []}
        return obs, info

    def _observe_agent(self, agent_id: str) -> Dict[str, Any]:
        agent = self.agents[agent_id]
        visible_npcs = []
        calc_los = self.compute_obs_los
        for npc in self.npcs.values():
            if not npc.alive:
                continue
            visible_npcs.append(
                {
                    "npc_id": npc.npc_id,
                    "name": npc.spec.name,
                    "pos": npc.pos,
                    "hp": npc.hp,
                    "max_hp": npc.spec.max_hp,
                    "in_los": has_line_of_sight(self.tile_map, agent.pos, npc.pos) if calc_los else True,
                }
            )
        return {
            "tick": self.tick,
            "pos": agent.pos,
            "style": agent.style.value,
            "attack_cooldown": agent.attack_cooldown,
            "xp": dict(agent.xp),
            "kills": agent.kills,
            "inventory_count": len(agent.inventory),
            "npcs": visible_npcs,
        }

    def _add_to_inventory(self, agent: AgentState, item: str, qty: int) -> bool:
        stackable = item == "feathers"
        if stackable:
            for idx, (existing, count) in enumerate(agent.inventory):
                if existing == item:
                    agent.inventory[idx] = (existing, count + qty)
                    return True
        if len(agent.inventory) >= MAX_INVENTORY_SLOTS:
            return False
        agent.inventory.append((item, qty))
        return True

    def _move_agent_one_tick(self, agent: AgentState) -> None:
        steps = 2 if agent.running else 1
        for _ in range(steps):
            if not agent.path_queue:
                break
            nxt = agent.path_queue[0]
            dx = nxt[0] - agent.pos[0]
            dy = nxt[1] - agent.pos[1]
            if self.tile_map.can_step_player(agent.pos[0], agent.pos[1], dx, dy):
                agent.pos = nxt
                agent.path_queue.pop(0)
            else:
                agent.path_queue.clear()
                break

    def _path_to_melee_tile(self, agent: AgentState, npc_pos: Coord) -> List[Coord]:
        """Single-pass OSRS BFS to the nearest unobstructed cardinal tile adjacent to `npc_pos`."""
        candidates = (
            (npc_pos[0] - 1, npc_pos[1]),
            (npc_pos[0] + 1, npc_pos[1]),
            (npc_pos[0], npc_pos[1] - 1),
            (npc_pos[0], npc_pos[1] + 1),
        )
        goals = tuple(
            g for g in candidates
            if self.tile_map.in_bounds(g[0], g[1]) and _is_melee_adjacent(self.tile_map, g, npc_pos)
        )
        if not goals:
            return []
        return osrs_bfs_path_to_any(self.tile_map, agent.pos, goals, allow_partial=False, actor="player")

    def _process_npc_lifecycle(self, events: List[Dict[str, Any]]) -> None:
        for npc in self.npcs.values():
            if not npc.alive and npc.respawn_tick is not None and self.tick >= npc.respawn_tick:
                npc.alive = True
                npc.hp = npc.spec.max_hp
                npc.pos = npc.spawn_pos
                npc.dying_until_tick = None
                npc.respawn_tick = None
                npc.last_attacker = None
                events.append(
                    {
                        "type": "npc_respawn",
                        "tick": self.tick,
                        "npc_id": npc.npc_id,
                        "pos": npc.pos,
                    }
                )
                continue

            if npc.alive and npc.dying_until_tick is not None and self.tick >= npc.dying_until_tick:
                npc.alive = False
                npc.dying_until_tick = None
                npc.respawn_tick = self.tick + npc.spec.respawn_ticks
                owner = npc.last_attacker or ""
                if owner in self.agents:
                    self.agents[owner].kills += 1
                dropped = roll_drops(self.rng, npc.spec.drops)
                for item, qty in dropped:
                    gid = self._next_ground_item_id
                    self._next_ground_item_id += 1
                    self.ground_items.append(
                        GroundItem(
                            item_id=gid,
                            item=item,
                            qty=qty,
                            pos=npc.pos,
                            owner_agent_id=owner,
                            spawn_tick=self.tick,
                        )
                    )
                events.append(
                    {
                        "type": "npc_death",
                        "tick": self.tick,
                        "npc_id": npc.npc_id,
                        "killer": owner,
                        "pos": npc.pos,
                        "drops": dropped,
                    }
                )

    def _process_pending_hitsplats(
        self,
        events: List[Dict[str, Any]],
        rewards: Dict[str, float],
    ) -> None:
        remaining: List[PendingHitsplat] = []
        for splat in self.pending_hitsplats:
            if splat.apply_tick > self.tick:
                remaining.append(splat)
                continue
            npc = self.npcs.get(splat.npc_id)
            if npc is None or not npc.alive or npc.dying_until_tick is not None:
                continue
            applied = min(npc.hp, splat.damage)
            npc.hp -= applied
            npc.last_attacker = splat.agent_id
            events.append(
                {
                    "type": "hitsplat",
                    "tick": self.tick,
                    "agent_id": splat.agent_id,
                    "npc_id": splat.npc_id,
                    "damage": applied,
                    "landed": splat.landed,
                    "npc_hp_after": npc.hp,
                }
            )
            if npc.hp <= 0:
                npc.dying_until_tick = self.tick + npc.spec.death_ticks
                if splat.agent_id in rewards:
                    rewards[splat.agent_id] += 10.0
        self.pending_hitsplats = remaining

    def _wander_npcs(self) -> None:
        if not self.enable_npc_wander:
            return
        for npc in self.npcs.values():
            if not npc.alive or npc.dying_until_tick is not None:
                continue
            if self.rng.random() >= 0.25:
                continue
            dx, dy = self.rng.choice(((-1, 0), (1, 0), (0, -1), (0, 1)))
            nx, ny = npc.pos[0] + dx, npc.pos[1] + dy
            if npc.wander_bounds is not None:
                x0, y0, x1, y1 = npc.wander_bounds
                if not (x0 <= nx <= x1 and y0 <= ny <= y1):
                    continue
            if self.tile_map.can_step_npc(npc.pos[0], npc.pos[1], dx, dy):
                npc.pos = (nx, ny)

    def step(
        self,
        actions: Dict[str, Dict[str, Any]],
    ) -> Tuple[
        Dict[str, Dict[str, Any]],
        Dict[str, float],
        Dict[str, bool],
        Dict[str, bool],
        Dict[str, Any],
    ]:
        """Advance the deterministic 600ms game tick by exactly one tick."""
        self.tick += 1
        events: List[Dict[str, Any]] = []
        rewards: Dict[str, float] = {aid: 0.0 for aid in self.agents}

        # 1. Resolve NPC deaths/respawns and queued hitsplats scheduled for this tick.
        self._process_npc_lifecycle(events)
        self._process_pending_hitsplats(events, rewards)

        # 2. Apply agent actions deterministically in sorted agent_id order.
        for aid in sorted(self.agents.keys()):
            agent = self.agents[aid]
            if agent.attack_cooldown > 0:
                agent.attack_cooldown -= 1

            act = actions.get(aid) or {"type": "noop"}
            act_type = act.get("type", "noop")

            if act_type == "set_style":
                agent.style = CombatStyle(act["style"])
            elif act_type == "toggle_run":
                agent.running = bool(act.get("running", not agent.running))
            elif act_type == "toggle_gate":
                target = tuple(act["pos"]) if "pos" in act and act["pos"] is not None else None
                res = self.tile_map.toggle_gate_near(agent.pos, target=target)
                if res is not None:
                    events.append(
                        {
                            "type": "gate_toggle",
                            "tick": self.tick,
                            "agent_id": aid,
                            "is_open": res,
                        }
                    )
            elif act_type == "move":
                goal = tuple(act["target"])
                agent.target_npc_id = None
                agent.path_queue = osrs_bfs_path(self.tile_map, agent.pos, goal, actor="player")
            elif act_type == "attack":
                agent.target_npc_id = str(act["npc_id"])
            elif act_type == "pickup":
                wanted = act.get("item")
                for idx, gitem in enumerate(self.ground_items):
                    if gitem.pos == agent.pos and (wanted is None or gitem.item == wanted):
                        if self._add_to_inventory(agent, gitem.item, gitem.qty):
                            self.ground_items.pop(idx)
                            rewards[aid] += 1.0
                            events.append(
                                {
                                    "type": "pickup",
                                    "tick": self.tick,
                                    "agent_id": aid,
                                    "item": gitem.item,
                                    "qty": gitem.qty,
                                }
                            )
                        break

            # Movement step (or approach target NPC for melee).
            if agent.target_npc_id is not None:
                npc = self.npcs.get(agent.target_npc_id)
                if npc is None or not npc.alive or npc.dying_until_tick is not None:
                    agent.target_npc_id = None
                    agent.target_npc_last_pos = None
                else:
                    if not _is_melee_adjacent(self.tile_map, agent.pos, npc.pos):
                        if not agent.path_queue or agent.target_npc_last_pos != npc.pos:
                            agent.path_queue = self._path_to_melee_tile(agent, npc.pos)
                            agent.target_npc_last_pos = npc.pos
                        self._move_agent_one_tick(agent)
                    # Swing if now cardinally adjacent without a separating wall and cooldown ready.
                    if _is_melee_adjacent(self.tile_map, agent.pos, npc.pos) and agent.attack_cooldown == 0:
                        atk_s, str_s, _ = agent.style.bonuses()
                        eff_atk = compute_effective_level(agent.attack_lvl, atk_s)
                        eff_str = compute_effective_level(agent.strength_lvl, str_s)
                        atk_roll = compute_attack_roll(eff_atk, agent.weapon.attack_bonus)
                        def_roll = compute_npc_defence_roll(npc.spec.def_level, npc.spec.def_bonus)
                        max_hit = compute_max_hit(eff_str, agent.weapon.strength_bonus)
                        landed, raw_dmg = roll_melee_hit(self.rng, atk_roll, def_roll, max_hit)
                        capped_dmg = min(raw_dmg, npc.hp)
                        agent.attack_cooldown = agent.weapon.attack_speed_ticks

                        # Exact OSRS timing: XP drops immediately on the hit-roll tick,
                        # BEFORE the hitsplat lands on tick + hitsplat_delay_ticks.
                        xp_gain = compute_combat_xp(agent.style, capped_dmg)
                        for skill, amt in xp_gain.items():
                            agent.xp[skill] = round(agent.xp.get(skill, 0.0) + amt, 2)
                        if xp_gain:
                            rewards[aid] += float(capped_dmg)
                            events.append(
                                {
                                    "type": "xp_drop",
                                    "tick": self.tick,
                                    "agent_id": aid,
                                    "npc_id": npc.npc_id,
                                    "damage_rolled": capped_dmg,
                                    "xp_gain": xp_gain,
                                }
                            )
                        self.pending_hitsplats.append(
                            PendingHitsplat(
                                apply_tick=self.tick + agent.weapon.hitsplat_delay_ticks,
                                agent_id=aid,
                                npc_id=npc.npc_id,
                                damage=capped_dmg,
                                landed=landed,
                            )
                        )
            else:
                self._move_agent_one_tick(agent)

        # 3. Deterministic NPC wander.
        self._wander_npcs()

        truncated_flag = self.tick >= self.max_ticks
        obs = {aid: self._observe_agent(aid) for aid in self.agents}
        terminated = {aid: False for aid in self.agents}
        truncated = {aid: truncated_flag for aid in self.agents}
        info = {
            "tick": self.tick,
            "sim_time_ms": self.tick * TICK_MS,
            "events": events,
            "ground_item_count": len(self.ground_items),
        }

        if self.record_trace:
            self.trace.append(
                {
                    "tick": self.tick,
                    "sim_time_ms": self.tick * TICK_MS,
                    "agents": {
                        aid: {
                            "pos": list(a.pos),
                            "kills": a.kills,
                            "xp": dict(a.xp),
                        }
                        for aid, a in sorted(self.agents.items())
                    },
                    "npcs": {
                        nid: {
                            "pos": list(n.pos),
                            "hp": n.hp,
                            "alive": n.alive,
                        }
                        for nid, n in sorted(self.npcs.items())
                    },
                    "events": events,
                }
            )

        return obs, rewards, terminated, truncated, info

    def export_trace_jsonl(self, path: str | Path) -> int:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for row in self.trace:
                fh.write(json.dumps(row, sort_keys=True) + "\n")
        return len(self.trace)


class OSRSSingleAgentGymEnv:
    """Thin Gymnasium-compatible single-agent wrapper over `OSRSMultiAgentEnv`."""

    def __init__(self, env: OSRSMultiAgentEnv, agent_id: str = "agent_0") -> None:
        self.env = env
        self.agent_id = agent_id

    def reset(self, seed: Optional[int] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        obs, info = self.env.reset(seed=seed)
        return obs[self.agent_id], info

    def step(
        self,
        action: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], float, bool, bool, Dict[str, Any]]:
        obs, rewards, terminated, truncated, info = self.env.step({self.agent_id: action})
        return (
            obs[self.agent_id],
            rewards[self.agent_id],
            terminated[self.agent_id],
            truncated[self.agent_id],
            info,
        )


OSRSGymEnv = OSRSSingleAgentGymEnv


def create_lumbridge_chicken_pen(
    num_agents: int = 1,
    num_chickens: int = 6,
    seed: int = 42,
    gate_open: bool = False,
    record_trace: bool = False,
    enable_npc_wander: bool = True,
) -> OSRSMultiAgentEnv:
    """Build a 24x24 Lumbridge-style fenced chicken pen benchmark environment."""
    tmap = TileMap(24, 24)
    # Fenced pen interior: [6..17] x [6..17] (walk-blocked fence, projectile LoS-open)
    tmap.add_fence_rect(6, 6, 17, 17, blocks_projectile=False)
    # Gate on West side connecting (5, 11) <-> (6, 11)
    tmap.add_gate(6, 11, "W", is_open=gate_open, blocks_projectile=False)
    # Solid stone coop wall on North-East corner blocking both movement and LoS
    tmap.add_edge_wall(15, 15, "N", blocks_projectile=True)
    tmap.add_edge_wall(15, 15, "E", blocks_projectile=True)

    agent_spawns: Dict[str, Coord] = {}
    for i in range(num_agents):
        if gate_open:
            agent_spawns[f"agent_{i}"] = (7 + (i % 9), 7 + ((i // 9) % 9))
        else:
            agent_spawns[f"agent_{i}"] = (4 - (i % 4), 11 + ((i // 4) % 5) - 2)

    pen_bounds = (6, 6, 17, 17)
    npc_spawns = []
    for i in range(num_chickens):
        cx = 8 + (i * 2) % 9
        cy = 8 + ((i * 3) % 9)
        npc_spawns.append((f"chicken_{i}", CHICKEN_SPEC, (cx, cy), pen_bounds))

    return OSRSMultiAgentEnv(
        tile_map=tmap,
        agent_spawns=agent_spawns,
        npc_spawns=npc_spawns,
        seed=seed,
        record_trace=record_trace,
        enable_npc_wander=enable_npc_wander,
    )


make_lumbridge_chicken_env = create_lumbridge_chicken_pen


def create_fenced_arena(
    num_agents: int = 100,
    num_npcs: int = 25,
    seed: int = 1337,
) -> OSRSMultiAgentEnv:
    """Build a 48x48 multi-tile fenced arena benchmark for N-agent parallel scaling."""
    tmap = TileMap(48, 48)
    tmap.add_fence_rect(10, 10, 37, 37, blocks_projectile=False)
    tmap.add_gate(10, 24, "W", is_open=True, blocks_projectile=False)
    tmap.add_gate(37, 24, "E", is_open=True, blocks_projectile=False)

    agent_spawns: Dict[str, Coord] = {}
    for i in range(num_agents):
        agent_spawns[f"agent_{i}"] = (12 + (i % 24), 12 + ((i // 24) % 24))

    arena_bounds = (11, 11, 36, 36)
    npc_spawns = [
        (f"chicken_{i}", CHICKEN_SPEC, (14 + (i * 3) % 20, 14 + (i * 5) % 20), arena_bounds)
        for i in range(num_npcs)
    ]

    return OSRSMultiAgentEnv(
        tile_map=tmap,
        agent_spawns=agent_spawns,
        npc_spawns=npc_spawns,
        seed=seed,
        record_trace=False,
        enable_npc_wander=True,
        compute_obs_los=False,
    )
