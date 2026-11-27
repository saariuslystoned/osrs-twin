"""Self-Contained Zero-Dependency HTML5 Canvas 2D Interactive Twin Replay Viewer (v0.4).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Records a deterministic multi-agent 600 ms tick episode OR a trained RL policy
rollout on ``OSRSVecEnv`` (either on the default 64x64 arena, synthetic 64x64
Lumbridge Courtyard + River + Chicken Pen, OR a real OpenRS2 64x64 collision
region loaded from SQLite), and emits a 100% self-contained single-file HTML5
Canvas interactive viewer (zero external scripts, zero CDN URLs, works offline
via ``file://``).
"""

from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import random
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sim.combat import CHICKEN_SPEC, CombatStyle, NpcSpec, WeaponSpec
from sim.env import OSRSMultiAgentEnv, TICK_MS
from sim.pathfinding import (
    CollisionFlag,
    Coord,
    SQ_BLOCKED,
    TileMap,
    has_line_of_sight,
    osrs_bfs_path_to_any,
)

# Ordered 32-bit flag metadata matching include/freerunescape.h
FLAG_BIT_NAMES: Tuple[Tuple[int, str], ...] = (
    (1 << 0, "W_NW"),
    (1 << 1, "W_N"),
    (1 << 2, "W_NE"),
    (1 << 3, "W_E"),
    (1 << 4, "W_SE"),
    (1 << 5, "W_S"),
    (1 << 6, "W_SW"),
    (1 << 7, "W_W"),
    (1 << 8, "LOC"),
    (1 << 9, "V_NW"),
    (1 << 10, "V_N"),
    (1 << 11, "V_NE"),
    (1 << 12, "V_E"),
    (1 << 13, "V_SE"),
    (1 << 14, "V_S"),
    (1 << 15, "V_SW"),
    (1 << 16, "V_W"),
    (1 << 17, "VIS_LOC"),
    (1 << 18, "WR_GROUND_DECOR"),
    (1 << 19, "BLOCK_NPC_AND_PLAYERS"),
    (1 << 20, "ROOF"),
    (1 << 21, "WR_GRND"),
    (1 << 22, "RESERVED_22"),
    (1 << 23, "RESERVED_23"),
    (1 << 24, "BLOCK_ALL"),
    (1 << 25, "NPCS_OR_PLAYERS"),
)

_VIEWER_WEAPON = WeaponSpec(
    name="Iron scimitar",
    attack_bonus=18,
    strength_bonus=18,
    attack_speed_ticks=4,
    hitsplat_delay_ticks=1,
)

_EXTERNAL_URL_RE = re.compile(r"(?:https?://|//cdn\.|//fonts\.)", re.IGNORECASE)

VEC_ACTION_NAMES: Tuple[str, ...] = (
    "NOOP",
    "WALK_W",
    "WALK_E",
    "WALK_S",
    "WALK_N",
    "WALK_SW",
    "WALK_SE",
    "WALK_NW",
    "WALK_NE",
    "ATTACK_NEAREST",
)


def decode_collision_flags(flag: int) -> List[str]:
    """Decode a 32-bit OSRS tile collision bitmask into canonical flag names."""
    u = int(flag) & 0xFFFFFFFF
    if u == 0:
        return ["NONE"]
    names = [name for bit, name in FLAG_BIT_NAMES if (u & bit) != 0]
    return names if names else [f"RAW_0x{u:08X}"]


def _build_fallback_lumbridge_64x64() -> Tuple[TileMap, Dict[str, Any]]:
    """Build a rich 64x64 clean-room synthetic Lumbridge Courtyard + River Lum + Chicken Pen."""
    tmap = TileMap(64, 64)

    # River Lum along eastern strip (x=48..54): deep water (WR_GRND | LOC) + NPC-only shallows (WR_GRND only)
    for y in range(64):
        for x in range(48, 55):
            if 28 <= y <= 31:
                # Stone bridge crossing
                continue
            if x in (48, 54):
                # Shallows: WR_GRND only (player blocked, NPC walkable)
                tmap.add_flag(x, y, CollisionFlag.WR_GRND)
            else:
                tmap.add_flag(x, y, CollisionFlag.WR_GRND | CollisionFlag.LOC)
        # Bridge parapet walls on N/S edges of bridge
        if 48 <= 54:
            pass
    for bx in range(48, 55):
        tmap.add_edge_wall(bx, 28, "S", blocks_projectile=False)
        tmap.add_edge_wall(bx, 31, "N", blocks_projectile=False)

    # Lumbridge Courtyard stone castle keep (west, x=6..18, y=22..38) with roofs & open eastern doorway
    for x in range(6, 19):
        for y in range(22, 39):
            tmap.add_flag(x, y, CollisionFlag.ROOF)
            if x in (6, 18) or y in (22, 38):
                if x == 18 and 29 <= y <= 31:
                    continue
                tmap.set_solid_object(x, y, blocks_projectile=True)

    # Courtyard diagonal decorative pillars
    for px, py, rot in ((22, 26, 0), (22, 34, 3), (28, 26, 1), (28, 34, 2)):
        tmap.add_pillar(px, py, rot, blocks_projectile=True)

    # Fenced Chicken Pen in central-north courtyard [24..40] x [38..52] with open south gate
    tmap.add_fence_rect(24, 38, 40, 52, blocks_projectile=False)
    tmap.add_gate(32, 38, "S", is_open=True, blocks_projectile=False)
    tmap.add_gate(33, 38, "S", is_open=True, blocks_projectile=False)

    # Coop shed inside NE corner of pen (solid stone + roof)
    for x in range(37, 40):
        for y in range(49, 52):
            tmap.add_flag(x, y, CollisionFlag.ROOF)
            if x == 37 or y == 49:
                tmap.set_solid_object(x, y, blocks_projectile=True)

    # Southern cottage with roof and walls [22..32] x [10..18]
    for x in range(22, 33):
        for y in range(10, 19):
            tmap.add_flag(x, y, CollisionFlag.ROOF)
    for x in range(22, 33):
        tmap.add_edge_wall(x, 10, "S", blocks_projectile=True)
        if x != 27:
            tmap.add_edge_wall(x, 18, "N", blocks_projectile=True)
    for y in range(10, 19):
        tmap.add_edge_wall(22, y, "W", blocks_projectile=True)
        tmap.add_edge_wall(32, y, "E", blocks_projectile=True)

    # Scattered boulders / trees outside pen
    for ox, oy in ((21, 44), (43, 42), (43, 22), (38, 25), (36, 14), (14, 48)):
        tmap.set_solid_object(ox, oy, blocks_projectile=True)

    return tmap, {
        "region_key": "50_50",
        "label": "Synthetic Lumbridge Courtyard (50_50)",
        "source": "synthetic_mock",
        "width": 64,
        "height": 64,
        "plane": 0,
    }


def _load_viewer_map(
    sqlite_path: Optional[str | Path],
    region_key: str,
) -> Tuple[TileMap, Dict[str, Any]]:
    """Load OpenRS2 SQLite region, ``sim.region_loader`` mock region, or built-in 64x64 fallback."""
    if sqlite_path is not None:
        from sim.region_loader import load_region_from_sqlite, load_region_into_tilemap

        region = load_region_from_sqlite(sqlite_path, region_key=region_key)
        tmap = load_region_into_tilemap(region)
        return tmap, {
            "region_key": getattr(region, "region_key", region_key),
            "label": getattr(region, "label", region_key),
            "source": getattr(region, "source", "sqlite_cache"),
            "width": tmap.width,
            "height": tmap.height,
            "plane": getattr(region, "plane", 0),
        }

    try:
        from sim.region_loader import build_mock_lumbridge_region, load_region_into_tilemap

        region = build_mock_lumbridge_region()
        tmap = load_region_into_tilemap(region)
        return tmap, {
            "region_key": getattr(region, "region_key", region_key),
            "label": getattr(region, "label", "Mock Lumbridge (50_50)"),
            "source": getattr(region, "source", "synthetic_mock"),
            "width": tmap.width,
            "height": tmap.height,
            "plane": getattr(region, "plane", 0),
        }
    except Exception:
        return _build_fallback_lumbridge_64x64()


def _largest_walkable_cluster(tmap: TileMap) -> List[Coord]:
    """Find the largest 4-connected player-walkable component on ``tmap``."""
    visited = bytearray(tmap.width * tmap.height)
    best: List[Coord] = []
    for sy in range(tmap.height):
        for sx in range(tmap.width):
            idx = sy * tmap.width + sx
            if visited[idx]:
                continue
            if (tmap.get_flags(sx, sy) & SQ_BLOCKED) != 0:
                visited[idx] = 1
                continue
            comp: List[Coord] = []
            q: deque[Coord] = deque([(sx, sy)])
            visited[idx] = 1
            while q:
                cx, cy = q.popleft()
                comp.append((cx, cy))
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nx, ny = cx + dx, cy + dy
                    if not tmap.in_bounds(nx, ny):
                        continue
                    nidx = ny * tmap.width + nx
                    if visited[nidx]:
                        continue
                    if (tmap.get_flags(nx, ny) & SQ_BLOCKED) != 0:
                        visited[nidx] = 1
                        continue
                    if tmap.can_step_player(cx, cy, dx, dy):
                        visited[nidx] = 1
                        q.append((nx, ny))
            if len(comp) > len(best):
                best = comp
    return best


def _summarize_grid_flags(tmap: TileMap) -> Dict[str, int]:
    """Count key collision flag categories across the loaded grid."""
    non_zero = 0
    wr_grnd = 0
    loc = 0
    vis_loc = 0
    roof = 0
    cardinal_walls = 0
    diagonal_walls = 0
    npc_only = 0

    card_mask = int(CollisionFlag.W_N | CollisionFlag.W_E | CollisionFlag.W_S | CollisionFlag.W_W)
    diag_mask = int(CollisionFlag.W_NW | CollisionFlag.W_NE | CollisionFlag.W_SE | CollisionFlag.W_SW)
    wr_mask = int(CollisionFlag.WR_GRND)
    loc_mask = int(CollisionFlag.LOC)
    vis_mask = int(CollisionFlag.VIS_LOC)
    roof_mask = int(CollisionFlag.ROOF)

    for fl in tmap._flags:
        if fl == 0:
            continue
        non_zero += 1
        if fl & wr_mask:
            wr_grnd += 1
            if (fl & loc_mask) == 0:
                npc_only += 1
        if fl & loc_mask:
            loc += 1
        if fl & vis_mask:
            vis_loc += 1
        if fl & roof_mask:
            roof += 1
        if fl & card_mask:
            cardinal_walls += 1
        if fl & diag_mask:
            diagonal_walls += 1

    return {
        "total_tiles": tmap.width * tmap.height,
        "non_zero": non_zero,
        "wr_grnd": wr_grnd,
        "loc": loc,
        "vis_loc": vis_loc,
        "roof": roof,
        "cardinal_walls": cardinal_walls,
        "diagonal_walls": diagonal_walls,
        "npc_only_walkable": npc_only,
    }


def record_viewer_episode(
    *,
    ticks: int = 120,
    agents: int = 4,
    sqlite_path: Optional[str | Path] = None,
    region_key: str = "50_50",
    seed: int = 42,
) -> Dict[str, Any]:
    """Run a deterministic multi-agent episode and record per-tick frames for the 2D viewer."""
    ticks = max(10, int(ticks))
    agents = max(1, min(16, int(agents)))
    num_npcs = max(6, min(20, agents * 2 + 2))

    tmap, map_meta = _load_viewer_map(sqlite_path, region_key)
    comp = _largest_walkable_cluster(tmap)
    if not comp:
        raise ValueError("Loaded region contains zero player-walkable tiles")

    # Anchor spawns in a central walkable cluster so paths, LoS rays, and combat are rich & visible
    avg_x = sum(p[0] for p in comp) / len(comp)
    avg_y = sum(p[1] for p in comp) / len(comp)
    anchor = min(comp, key=lambda p: (p[0] - avg_x) ** 2 + (p[1] - avg_y) ** 2)
    ordered = sorted(comp, key=lambda p: ((p[0] - anchor[0]) ** 2 + (p[1] - anchor[1]) ** 2, p[0], p[1]))

    # Spread spawns inside a ~18-tile radius neighborhood around the anchor
    near_pool = [p for p in ordered if max(abs(p[0] - anchor[0]), abs(p[1] - anchor[1])) <= 12]
    if len(near_pool) < agents + num_npcs:
        near_pool = ordered[: max(agents + num_npcs + 8, 48)]

    rng = random.Random(seed ^ 0x4F2D)
    pool = list(near_pool)
    rng.shuffle(pool)

    agent_spawns = {f"agent_{i}": pool[i % len(pool)] for i in range(agents)}
    viewer_npc_spec = NpcSpec(
        name="Chicken",
        combat_level=CHICKEN_SPEC.combat_level,
        max_hp=6,
        def_level=1,
        def_bonus=-30,
        respawn_ticks=12,
        death_ticks=2,
        drops=CHICKEN_SPEC.drops,
    )
    npc_spawns = [
        (f"npc_{i}", viewer_npc_spec, pool[(agents + i) % len(pool)], None)
        for i in range(num_npcs)
    ]

    env = OSRSMultiAgentEnv(
        tile_map=tmap,
        agent_spawns=agent_spawns,
        npc_spawns=npc_spawns,
        seed=seed,
        max_ticks=ticks + 5,
        record_trace=False,
        enable_npc_wander=True,
        compute_obs_los=False,
    )
    initial_hp_xp = 1154.0
    for idx, aid in enumerate(sorted(env.agents.keys())):
        ag = env.agents[aid]
        ag.attack_lvl = 25 + idx * 5
        ag.strength_lvl = 25 + idx * 5
        ag.defence_lvl = 20
        ag.hitpoints_lvl = 30
        ag.style = CombatStyle.AGGRESSIVE
        ag.weapon = _VIEWER_WEAPON
        ag.running = (idx % 2 == 0)

    frames: List[Dict[str, Any]] = []
    total_xp_drops = 0
    total_hitsplats = 0
    total_deaths = 0
    total_respawns = 0

    for _ in range(ticks):
        alive_npcs = [
            n for n in env.npcs.values() if n.alive and n.dying_until_tick is None
        ]
        actions: Dict[str, Dict[str, Any]] = {}
        assigned_targets: Dict[str, Optional[str]] = {}

        for a_idx, aid in enumerate(sorted(env.agents.keys())):
            ag = env.agents[aid]
            if not alive_npcs:
                actions[aid] = {"type": "noop"}
                assigned_targets[aid] = None
                continue
            # Spread agents across nearby alive NPCs for clean visual action
            ranked = sorted(
                alive_npcs,
                key=lambda n: (
                    abs(n.pos[0] - ag.pos[0]) + abs(n.pos[1] - ag.pos[1]),
                    (int(n.npc_id.split("_")[-1]) + a_idx) % max(1, len(alive_npcs)),
                ),
            )
            chosen = ranked[0]
            actions[aid] = {"type": "attack", "npc_id": chosen.npc_id}
            assigned_targets[aid] = chosen.npc_id

        _, _, _, _, info = env.step(actions)
        tick_num = int(info["tick"])
        sim_ms = int(info["sim_time_ms"])
        raw_events = info["events"]

        popups: List[Dict[str, Any]] = []
        feed_events: List[Dict[str, Any]] = []

        for ev in raw_events:
            etype = ev.get("type")
            if etype == "xp_drop":
                total_xp_drops += 1
                aid = str(ev["agent_id"])
                ag = env.agents[aid]
                xp_sum = round(sum(float(v) for v in ev.get("xp_gain", {}).values()), 1)
                popups.append(
                    {
                        "kind": "xp",
                        "x": ag.pos[0],
                        "y": ag.pos[1],
                        "text": f"+{xp_sum:g} XP",
                        "actor_id": aid,
                        "target_id": str(ev.get("npc_id", "")),
                    }
                )
                feed_events.append(
                    {
                        "tick": tick_num,
                        "type": "XP_DROP",
                        "text": f"{aid} +{xp_sum:g} XP (swing T -> {ev.get('npc_id')})",
                    }
                )
            elif etype == "hitsplat":
                total_hitsplats += 1
                nid = str(ev["npc_id"])
                npc = env.npcs[nid]
                dmg = int(ev.get("damage", 0))
                landed = bool(ev.get("landed", dmg > 0))
                popups.append(
                    {
                        "kind": "hitsplat",
                        "x": npc.pos[0],
                        "y": npc.pos[1],
                        "text": str(dmg),
                        "landed": landed,
                        "actor_id": str(ev.get("agent_id", "")),
                        "target_id": nid,
                    }
                )
                feed_events.append(
                    {
                        "tick": tick_num,
                        "type": "HITSPLAT",
                        "text": f"{nid} hit for {dmg} (T+1 splat, hp={ev.get('npc_hp_after')})",
                    }
                )
            elif etype == "npc_death":
                total_deaths += 1
                pos = ev.get("pos", (0, 0))
                nid = str(ev["npc_id"])
                popups.append(
                    {
                        "kind": "death",
                        "x": pos[0],
                        "y": pos[1],
                        "text": "KO",
                        "actor_id": str(ev.get("killer", "")),
                        "target_id": nid,
                    }
                )
                feed_events.append(
                    {
                        "tick": tick_num,
                        "type": "NPC_DEATH",
                        "text": f"{nid} defeated by {ev.get('killer')}",
                    }
                )
            elif etype == "npc_respawn":
                total_respawns += 1
                pos = ev.get("pos", (0, 0))
                nid = str(ev["npc_id"])
                popups.append(
                    {
                        "kind": "respawn",
                        "x": pos[0],
                        "y": pos[1],
                        "text": "SPAWN",
                        "actor_id": nid,
                        "target_id": nid,
                    }
                )
                feed_events.append(
                    {
                        "tick": tick_num,
                        "type": "NPC_RESPAWN",
                        "text": f"{nid} respawned at ({pos[0]}, {pos[1]})",
                    }
                )

        # Capture agent states, active BFS paths, and 16.16 DDA LoS rays to targeted NPCs
        agent_frames: List[Dict[str, Any]] = []
        los_rays: List[Dict[str, Any]] = []

        for aid in sorted(env.agents.keys()):
            ag = env.agents[aid]
            tid = ag.target_npc_id or assigned_targets.get(aid)
            path_pts: List[List[int]] = [[ag.pos[0], ag.pos[1]]]
            if ag.path_queue:
                for px, py in ag.path_queue[:32]:
                    path_pts.append([px, py])
            elif tid and tid in env.npcs and env.npcs[tid].alive:
                npc_t = env.npcs[tid]
                if abs(npc_t.pos[0] - ag.pos[0]) + abs(npc_t.pos[1] - ag.pos[1]) > 1:
                    preview = osrs_bfs_path_to_any(
                        tmap,
                        ag.pos,
                        (
                            (npc_t.pos[0] - 1, npc_t.pos[1]),
                            (npc_t.pos[0] + 1, npc_t.pos[1]),
                            (npc_t.pos[0], npc_t.pos[1] - 1),
                            (npc_t.pos[0], npc_t.pos[1] + 1),
                        ),
                        allow_partial=True,
                        actor="player",
                    )
                    for px, py in preview[:32]:
                        path_pts.append([px, py])

            if tid and tid in env.npcs:
                npc_t = env.npcs[tid]
                if npc_t.alive:
                    clear = has_line_of_sight(tmap, ag.pos, npc_t.pos)
                    los_rays.append(
                        {
                            "from": [ag.pos[0], ag.pos[1]],
                            "to": [npc_t.pos[0], npc_t.pos[1]],
                            "clear": bool(clear),
                            "agent_id": aid,
                            "npc_id": tid,
                        }
                    )

            gained_xp = round(max(0.0, sum(ag.xp.values()) - initial_hp_xp), 1)
            agent_frames.append(
                {
                    "id": aid,
                    "x": ag.pos[0],
                    "y": ag.pos[1],
                    "kills": ag.kills,
                    "xp": gained_xp,
                    "running": ag.running,
                    "target_id": tid,
                    "path": path_pts if len(path_pts) > 1 else [],
                }
            )

        npc_frames: List[Dict[str, Any]] = []
        for nid in sorted(env.npcs.keys()):
            npc = env.npcs[nid]
            respawn_in = (
                max(0, int(npc.respawn_tick - tick_num))
                if (not npc.alive and npc.respawn_tick is not None)
                else 0
            )
            npc_frames.append(
                {
                    "id": nid,
                    "name": npc.spec.name,
                    "x": npc.pos[0],
                    "y": npc.pos[1],
                    "hp": npc.hp,
                    "max_hp": npc.spec.max_hp,
                    "alive": npc.alive,
                    "dying": npc.dying_until_tick is not None,
                    "respawn_in": respawn_in,
                }
            )

        frames.append(
            {
                "tick": tick_num,
                "sim_time_ms": sim_ms,
                "agents": agent_frames,
                "npcs": npc_frames,
                "los_rays": los_rays,
                "popups": popups,
                "events": feed_events,
            }
        )

    total_kills = sum(ag.kills for ag in env.agents.values())
    total_xp = round(
        sum(max(0.0, sum(ag.xp.values()) - initial_hp_xp) for ag in env.agents.values()),
        2,
    )

    return {
        "schema_version": "freerunescape.viewer.v1",
        "meta": {
            **map_meta,
            "seed": seed,
            "ticks": ticks,
            "tick_ms": TICK_MS,
            "agents": agents,
            "npcs": num_npcs,
            "flag_stats": _summarize_grid_flags(tmap),
            "episode_stats": {
                "total_kills": total_kills,
                "total_xp": total_xp,
                "xp_drops": total_xp_drops,
                "hitsplats": total_hitsplats,
                "deaths": total_deaths,
                "respawns": total_respawns,
            },
        },
        "grid": {
            "width": tmap.width,
            "height": tmap.height,
            "flags": list(tmap._flags),
        },
        "frames": frames,
    }


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  --bg: #0d1117;
  --panel: #161b22;
  --panel-alt: #1c2128;
  --border: #30363d;
  --text: #e6edf3;
  --muted: #8b949e;
  --accent: #58a6ff;
  --green: #3fb950;
  --red: #f85149;
  --gold: #e3b341;
  --purple: #a371f7;
  --cyan: #39c5cf;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--text);
  font-family: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
  height: 100%;
  overflow: hidden;
}
.app {
  display: grid;
  grid-template-rows: 52px 1fr 78px;
  grid-template-columns: 1fr 340px;
  height: 100vh;
}
header {
  grid-column: 1 / 3;
  background: var(--panel);
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 16px;
  gap: 12px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  font-weight: 700;
  font-size: 14px;
  letter-spacing: 0.02em;
}
.badge {
  background: #21262d;
  border: 1px solid var(--border);
  color: var(--cyan);
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.hud-stats {
  display: flex;
  gap: 14px;
  font-size: 12px;
  color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.hud-stats strong { color: var(--text); }
.stage {
  position: relative;
  background: #090d13;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}
canvas {
  display: block;
  image-rendering: pixelated;
  cursor: crosshair;
  border: 1px solid var(--border);
  background: #11161f;
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.55);
}
.sidebar {
  background: var(--panel);
  border-left: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  overflow-y: auto;
}
.policy-card { display: none; }
.policy-card.active { display: block; }
.policy-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-bottom: 8px;
}
.policy-pill {
  font-size: 10px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  padding: 2px 7px;
  border-radius: 999px;
  background: #21262d;
  border: 1px solid var(--border);
  color: var(--green);
}
.policy-pill.algo { color: var(--gold); }
.policy-pill.arch { color: var(--purple); }
.policy-stats {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px 8px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 11px;
  margin-bottom: 8px;
}
.policy-stats .k { color: var(--muted); }
.prob-list {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin-bottom: 9px;
}
.prob-row {
  display: grid;
  grid-template-columns: 92px 1fr 38px;
  align-items: center;
  gap: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 10px;
}
.prob-row.chosen .prob-lbl { color: var(--green); font-weight: 700; }
.prob-row.masked { opacity: 0.42; }
.prob-lbl { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.prob-track {
  height: 7px;
  background: #0d1117;
  border: 1px solid var(--border);
  border-radius: 3px;
  overflow: hidden;
}
.prob-fill {
  height: 100%;
  background: var(--accent);
  border-radius: 2px;
}
.prob-row.chosen .prob-fill { background: var(--green); }
.prob-pct { text-align: right; color: var(--text); }
.spark-wrap {
  background: #0d1117;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 6px 8px;
}
.spark-hdr {
  display: flex;
  justify-content: space-between;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 10px;
  color: var(--muted);
  margin-bottom: 4px;
}
.spark-hdr strong { color: var(--green); }
#policy-reward-sparkline {
  width: 100%;
  height: 44px;
  display: block;
}
.card {
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
}
.card h3 {
  margin: 0 0 8px 0;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--muted);
}
.layers {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
.layer-toggle {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  background: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 5px 8px;
  cursor: pointer;
  user-select: none;
}
.layer-toggle input { accent-color: var(--accent); margin: 0; }
.inspector-grid {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  line-height: 1.5;
}
.inspector-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
}
.inspector-row .k { color: var(--muted); }
.flag-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}
.flag-pill {
  font-size: 10px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  padding: 2px 6px;
  border-radius: 4px;
  background: #21262d;
  border: 1px solid var(--border);
  color: var(--accent);
}
.legend {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 5px 8px;
  font-size: 11px;
  color: var(--muted);
}
.legend-item { display: flex; align-items: center; gap: 6px; }
.swatch {
  width: 11px;
  height: 11px;
  border-radius: 2px;
  border: 1px solid rgba(255,255,255,0.2);
  flex-shrink: 0;
}
.feed-wrap {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 12px 14px;
}
.feed-wrap h3 {
  margin: 0 0 8px 0;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--muted);
}
.feed {
  flex: 1;
  overflow-y: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 11px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.feed-entry {
  padding: 4px 7px;
  border-radius: 4px;
  background: var(--panel-alt);
  border-left: 3px solid var(--border);
}
.feed-entry.XP_DROP { border-left-color: var(--gold); }
.feed-entry.HITSPLAT { border-left-color: var(--red); }
.feed-entry.NPC_DEATH { border-left-color: var(--purple); }
.feed-entry.NPC_RESPAWN { border-left-color: var(--green); }
.controls {
  grid-column: 1 / 3;
  background: var(--panel);
  border-top: 1px solid var(--border);
  padding: 10px 16px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 8px;
}
.ctrl-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
button, select {
  background: #21262d;
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 5px 11px;
  font-size: 12px;
  cursor: pointer;
}
button:hover, select:hover { border-color: var(--accent); }
button.primary { background: #1f6feb; border-color: #388bfd; font-weight: 600; }
input[type="range"] {
  flex: 1;
  accent-color: var(--accent);
}
.tick-readout {
  min-width: 190px;
  text-align: right;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  color: var(--muted);
}
.tick-readout strong { color: var(--text); }
</style>
</head>
<body>
<div class="app">
  <header>
    <div class="brand">
      <span>freerunescape-twin</span>
      <span class="badge" id="hdr-region">50_50</span>
      <span class="badge" id="hdr-source">offline</span>
    </div>
    <div class="hud-stats" id="hdr-stats"></div>
  </header>

  <main class="stage" id="stage">
    <canvas id="twin-canvas" width="768" height="768"></canvas>
  </main>

  <aside class="sidebar">
    <section class="card policy-card" id="policy-telemetry-card">
      <h3>Policy Telemetry</h3>
      <div class="policy-badges" id="policy-badges"></div>
      <div class="policy-stats" id="policy-stats"></div>
      <div class="prob-list" id="policy-prob-bars"></div>
      <div class="spark-wrap">
        <div class="spark-hdr">
          <span>RL Training Curve</span>
          <span id="policy-curve-delta">--</span>
        </div>
        <svg id="policy-reward-sparkline" viewBox="0 0 280 44" preserveAspectRatio="none"></svg>
      </div>
    </section>

    <section class="card">
      <h3>Layers</h3>
      <div class="layers">
        <label class="layer-toggle"><input type="checkbox" id="lyr-grid" checked> Grid</label>
        <label class="layer-toggle"><input type="checkbox" id="lyr-walls" checked> Walls / Coll.</label>
        <label class="layer-toggle"><input type="checkbox" id="lyr-roofs" checked> Roofs</label>
        <label class="layer-toggle"><input type="checkbox" id="lyr-paths" checked> BFS Paths</label>
        <label class="layer-toggle"><input type="checkbox" id="lyr-los" checked> LoS Rays</label>
        <label class="layer-toggle"><input type="checkbox" id="lyr-popups" checked> XP / Splats</label>
      </div>
    </section>

    <section class="card">
      <h3>Hover Tile Inspector</h3>
      <div class="inspector-grid" id="inspector">
        <div class="inspector-row"><span class="k">Tile (x, y)</span><span>hover canvas</span></div>
        <div class="inspector-row"><span class="k">Flag (32-bit)</span><span>0x00000000</span></div>
        <div class="inspector-row"><span class="k">Walkability</span><span>--</span></div>
        <div class="flag-pills" id="inspector-flags"><span class="flag-pill">NONE</span></div>
      </div>
    </section>

    <section class="card">
      <h3>Legend</h3>
      <div class="legend">
        <div class="legend-item"><span class="swatch" style="background:#163b66"></span>Water/Void (WR_GRND)</div>
        <div class="legend-item"><span class="swatch" style="background:#1f5e88"></span>NPC-Only Shallows</div>
        <div class="legend-item"><span class="swatch" style="background:#484f58"></span>Solid Object (LOC)</div>
        <div class="legend-item"><span class="swatch" style="background:rgba(163,113,247,0.45)"></span>Roof Overlay</div>
        <div class="legend-item"><span class="swatch" style="background:#3fb950"></span>Agent / Clear LoS</div>
        <div class="legend-item"><span class="swatch" style="background:#f85149"></span>Blocked LoS / Splat</div>
        <div class="legend-item"><span class="swatch" style="background:#e3b341"></span>XP Drop (Tick T)</div>
        <div class="legend-item"><span class="swatch" style="background:#d29922"></span>NPC / Fence Edge</div>
      </div>
    </section>

    <section class="feed-wrap">
      <h3>Live Event Feed</h3>
      <div class="feed" id="event-feed"></div>
    </section>
  </aside>

  <footer class="controls">
    <div class="ctrl-row">
      <button id="btn-play" class="primary">Play</button>
      <button id="btn-prev" title="Step Back (Left Arrow)">&lt; Step</button>
      <button id="btn-next" title="Step Forward (Right Arrow)">Step &gt;</button>
      <label style="font-size:12px;color:var(--muted);">Speed
        <select id="sel-speed">
          <option value="1">1x (600 ms)</option>
          <option value="2">2x</option>
          <option value="5" selected>5x</option>
          <option value="10">10x</option>
          <option value="25">25x</option>
          <option value="50">50x</option>
        </select>
      </label>
      <input type="range" id="scrubber" min="0" max="0" value="0">
      <div class="tick-readout" id="tick-readout">Tick <strong>1</strong> / 1</div>
    </div>
  </footer>
</div>

<script id="frs-viewer-data" type="application/json">__PAYLOAD_JSON__</script>
<script>
(function() {
  "use strict";
  const DATA = JSON.parse(document.getElementById("frs-viewer-data").textContent);
  const GRID = DATA.grid;
  const FRAMES = DATA.frames;
  const META = DATA.meta;
  const POLICY_META = DATA.policy_meta || META.policy_meta || null;
  const ACTION_NAMES = (POLICY_META && POLICY_META.action_names) || [
    "NOOP", "WALK_W", "WALK_E", "WALK_S", "WALK_N",
    "WALK_SW", "WALK_SE", "WALK_NW", "WALK_NE", "ATTACK_NEAREST"
  ];

  const FLAG_BITS = [
    [1 << 0, "W_NW"], [1 << 1, "W_N"], [1 << 2, "W_NE"], [1 << 3, "W_E"],
    [1 << 4, "W_SE"], [1 << 5, "W_S"], [1 << 6, "W_SW"], [1 << 7, "W_W"],
    [1 << 8, "LOC"], [1 << 9, "V_NW"], [1 << 10, "V_N"], [1 << 11, "V_NE"],
    [1 << 12, "V_E"], [1 << 13, "V_SE"], [1 << 14, "V_S"], [1 << 15, "V_SW"],
    [1 << 16, "V_W"], [1 << 17, "VIS_LOC"], [1 << 18, "WR_GROUND_DECOR"],
    [1 << 19, "BLOCK_NPC_AND_PLAYERS"], [1 << 20, "ROOF"], [1 << 21, "WR_GRND"],
    [1 << 24, "BLOCK_ALL"], [1 << 25, "NPCS_OR_PLAYERS"]
  ];
  const SQ_BLOCKED = 0x01240100;
  const NPC_SQ_BLOCKED = 0x01040100;

  const canvas = document.getElementById("twin-canvas");
  const ctx = canvas.getContext("2d");
  const stage = document.getElementById("stage");
  const scrubber = document.getElementById("scrubber");
  const tickReadout = document.getElementById("tick-readout");
  const eventFeed = document.getElementById("event-feed");
  const btnPlay = document.getElementById("btn-play");
  const btnPrev = document.getElementById("btn-prev");
  const btnNext = document.getElementById("btn-next");
  const selSpeed = document.getElementById("sel-speed");
  const inspector = document.getElementById("inspector");
  const policyCard = document.getElementById("policy-telemetry-card");
  const policyBadges = document.getElementById("policy-badges");
  const policyStats = document.getElementById("policy-stats");
  const policyProbBars = document.getElementById("policy-prob-bars");
  const policyCurveDelta = document.getElementById("policy-curve-delta");
  const policySparkline = document.getElementById("policy-reward-sparkline");

  function extractHistorySeries(hist) {
    if (!Array.isArray(hist)) return [];
    const pts = [];
    for (let i = 0; i < hist.length; i++) {
      const item = hist[i];
      if (typeof item === "number" && Number.isFinite(item)) {
        pts.push(item);
      } else if (item && typeof item === "object") {
        const cand = (item.eval_reward !== undefined) ? item.eval_reward
          : (item.mean_reward !== undefined) ? item.mean_reward
          : (item.reward !== undefined) ? item.reward
          : (item.return !== undefined) ? item.return : null;
        if (typeof cand === "number" && Number.isFinite(cand)) pts.push(cand);
      }
    }
    return pts;
  }

  function renderPolicySparkline() {
    if (!POLICY_META || !policyCard) return;
    policyCard.classList.add("active");
    const algo = String(POLICY_META.algo || "ppo").toUpperCase();
    const backend = String(POLICY_META.backend || "stdlib");
    const arch = String(POLICY_META.arch || "linear");
    policyBadges.innerHTML =
      '<span class="policy-pill algo">' + algo + "</span>" +
      '<span class="policy-pill">' + backend + "</span>" +
      '<span class="policy-pill arch">' + arch + "</span>";

    const pts = extractHistorySeries(POLICY_META.training_history || []);
    if (pts.length === 0) {
      policyCurveDelta.textContent = "no history";
      policySparkline.innerHTML =
        '<line x1="2" y1="22" x2="278" y2="22" stroke="#30363d" stroke-width="1" stroke-dasharray="3,3" />';
      return;
    }
    const first = pts[0];
    const last = pts[pts.length - 1];
    policyCurveDelta.innerHTML =
      first.toFixed(2) + " &rarr; <strong>" + last.toFixed(2) + "</strong>";

    let minV = pts[0], maxV = pts[0];
    for (let i = 1; i < pts.length; i++) {
      if (pts[i] < minV) minV = pts[i];
      if (pts[i] > maxV) maxV = pts[i];
    }
    const span = Math.max(1e-6, maxV - minV);
    const W = 280, H = 44, padX = 4, padY = 5;
    const coords = pts.map((v, i) => {
      const x = pts.length === 1 ? W * 0.5 : padX + (i / (pts.length - 1)) * (W - 2 * padX);
      const y = H - padY - ((v - minV) / span) * (H - 2 * padY);
      return [x, y];
    });
    const polyPts = coords.map(c => c[0].toFixed(1) + "," + c[1].toFixed(1)).join(" ");
    const areaPts =
      coords[0][0].toFixed(1) + "," + (H - 1) + " " +
      polyPts + " " +
      coords[coords.length - 1][0].toFixed(1) + "," + (H - 1);
    const lastPt = coords[coords.length - 1];
    policySparkline.innerHTML =
      '<polygon points="' + areaPts + '" fill="rgba(63,185,80,0.16)" />' +
      '<polyline points="' + polyPts + '" fill="none" stroke="#3fb950" stroke-width="2" />' +
      '<circle cx="' + lastPt[0].toFixed(1) + '" cy="' + lastPt[1].toFixed(1) + '" r="3" fill="#39c5cf" />';
  }

  function updatePolicyTelemetry() {
    if (!POLICY_META || !policyCard) return;
    const frame = FRAMES[frameIdx];
    const p = frame && frame.policy ? frame.policy : null;
    if (!p) return;

    const actName = p.action_name || ACTION_NAMES[p.action_id] || String(p.action_id);
    policyStats.innerHTML =
      '<div><span class="k">Action: </span><strong>' + actName + "</strong></div>" +
      '<div><span class="k">Kills: </span><strong>' + (p.kills || 0) + "</strong></div>" +
      '<div><span class="k">Step Rew: </span><strong>' + Number(p.step_reward || 0).toFixed(3) + "</strong></div>" +
      '<div><span class="k">Cum Rew: </span><strong>' + Number(p.cumulative_reward || 0).toFixed(2) + "</strong></div>";

    const probs = Array.isArray(p.probs) ? p.probs : [];
    const mask = Array.isArray(p.mask) ? p.mask : [];
    const rows = [];
    for (let a = 0; a < ACTION_NAMES.length; a++) {
      const pr = Number(probs[a] || 0);
      const pct = Math.max(0, Math.min(100, pr * 100));
      const isChosen = a === p.action_id;
      const isMasked = mask.length > a && mask[a] === 0;
      const cls = "prob-row" + (isChosen ? " chosen" : "") + (isMasked ? " masked" : "");
      rows.push(
        '<div class="' + cls + '">' +
          '<span class="prob-lbl">' + ACTION_NAMES[a] + "</span>" +
          '<div class="prob-track"><div class="prob-fill" style="width:' + pct.toFixed(1) + '%"></div></div>' +
          '<span class="prob-pct">' + pct.toFixed(0) + "%</span>" +
        "</div>"
      );
    }
    policyProbBars.innerHTML = rows.join("");
  }

  renderPolicySparkline();

  document.getElementById("hdr-region").textContent = META.label || META.region_key;
  document.getElementById("hdr-source").textContent = META.source + " | " + GRID.width + "x" + GRID.height;
  const es = META.episode_stats || {};
  document.getElementById("hdr-stats").innerHTML =
    "<span>Ticks: <strong>" + FRAMES.length + "</strong></span>" +
    "<span>Agents: <strong>" + META.agents + "</strong></span>" +
    "<span>Kills: <strong>" + (es.total_kills || 0) + "</strong></span>" +
    "<span>XP: <strong>" + (es.total_xp || 0) + "</strong></span>";

  scrubber.max = String(Math.max(0, FRAMES.length - 1));

  let frameIdx = 0;
  let playing = true;
  let speed = Number(selSpeed.value) || 5;
  let lastStepMs = performance.now();
  let hoverTile = null;

  const layers = {
    grid: true,
    walls: true,
    roofs: true,
    paths: true,
    los: true,
    popups: true
  };

  function bindLayer(id, key) {
    const el = document.getElementById(id);
    el.addEventListener("change", () => {
      layers[key] = el.checked;
      draw();
    });
  }
  bindLayer("lyr-grid", "grid");
  bindLayer("lyr-walls", "walls");
  bindLayer("lyr-roofs", "roofs");
  bindLayer("lyr-paths", "paths");
  bindLayer("lyr-los", "los");
  bindLayer("lyr-popups", "popups");

  function decodeFlags(u) {
    if (!u) return ["NONE"];
    const out = [];
    for (let i = 0; i < FLAG_BITS.length; i++) {
      if ((u & FLAG_BITS[i][0]) !== 0) out.push(FLAG_BITS[i][1]);
    }
    return out.length ? out : ["RAW_0x" + (u >>> 0).toString(16).toUpperCase().padStart(8, "0")];
  }

  function resizeCanvas() {
    const rect = stage.getBoundingClientRect();
    const side = Math.max(256, Math.floor(Math.min(rect.width - 24, rect.height - 24)));
    const tilePx = Math.max(4, Math.floor(side / Math.max(GRID.width, GRID.height)));
    canvas.width = tilePx * GRID.width;
    canvas.height = tilePx * GRID.height;
    draw();
  }

  function tileToCanvas(tx, ty, tilePx) {
    return [tx * tilePx, (GRID.height - 1 - ty) * tilePx];
  }

  function updateInspector() {
    if (!hoverTile) return;
    const tx = hoverTile[0], ty = hoverTile[1];
    const flag = (GRID.flags[ty * GRID.width + tx] >>> 0);
    const hex = "0x" + flag.toString(16).toUpperCase().padStart(8, "0");
    const playerOk = (flag & SQ_BLOCKED) === 0;
    const npcOk = (flag & NPC_SQ_BLOCKED) === 0;
    const walkText = playerOk ? "Player + NPC" : (npcOk ? "NPC-only (WR_GRND)" : "Blocked");
    const names = decodeFlags(flag);
    const f = FRAMES[frameIdx] || { agents: [], npcs: [] };
    const here = [];
    for (const a of f.agents) if (a.x === tx && a.y === ty) here.push(a.id);
    for (const n of f.npcs) if (n.x === tx && n.y === ty && n.alive) here.push(n.id + "(" + n.hp + "/" + n.max_hp + ")");
    inspector.innerHTML =
      '<div class="inspector-row"><span class="k">Tile (x, y)</span><span>(' + tx + ", " + ty + ")</span></div>" +
      '<div class="inspector-row"><span class="k">Flag (32-bit)</span><span>' + hex + "</span></div>" +
      '<div class="inspector-row"><span class="k">Walkability</span><span>' + walkText + "</span></div>" +
      (here.length ? '<div class="inspector-row"><span class="k">Entities</span><span>' + here.join(", ") + "</span></div>" : "") +
      '<div class="flag-pills">' + names.map(n => '<span class="flag-pill">' + n + "</span>").join("") + "</div>";
  }

  function updateFeed() {
    const start = Math.max(0, frameIdx - 14);
    const items = [];
    for (let i = frameIdx; i >= start; i--) {
      const evs = FRAMES[i].events || [];
      for (let j = evs.length - 1; j >= 0; j--) {
        const e = evs[j];
        items.push('<div class="feed-entry ' + e.type + '">[T' + e.tick + "] " + e.text + "</div>");
      }
    }
    eventFeed.innerHTML = items.length ? items.join("") : '<div class="feed-entry">No combat events in window yet.</div>';
  }

  function draw() {
    const W = GRID.width, H = GRID.height;
    const tilePx = canvas.width / W;
    ctx.fillStyle = "#121820";
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    // 1. Base collision terrain & objects
    for (let y = 0; y < H; y++) {
      const row = y * W;
      const cy = (H - 1 - y) * tilePx;
      for (let x = 0; x < W; x++) {
        const fl = (GRID.flags[row + x] >>> 0);
        const cx = x * tilePx;

        if (layers.walls && fl !== 0) {
          const isWr = (fl & (1 << 21)) !== 0;
          const isLoc = (fl & ((1 << 8) | (1 << 17))) !== 0;
          if (isWr && !isLoc) {
            // NPC-only walkable water/shallows
            ctx.fillStyle = "#1f5e88";
            ctx.fillRect(cx, cy, tilePx, tilePx);
            ctx.strokeStyle = "rgba(121, 192, 255, 0.35)";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(cx + 1, cy + tilePx - 1);
            ctx.lineTo(cx + tilePx - 1, cy + 1);
            ctx.stroke();
          } else if (isWr) {
            ctx.fillStyle = "#163b66";
            ctx.fillRect(cx, cy, tilePx, tilePx);
          } else if (isLoc) {
            ctx.fillStyle = "#484f58";
            ctx.fillRect(cx + 0.5, cy + 0.5, tilePx - 1, tilePx - 1);
            ctx.fillStyle = "#5c6570";
            ctx.fillRect(cx + 1.5, cy + 1.5, Math.max(1, tilePx - 3), Math.max(1, tilePx - 3));
          }
        }

        if (layers.roofs && (fl & (1 << 20)) !== 0) {
          ctx.fillStyle = "rgba(163, 113, 247, 0.22)";
          ctx.fillRect(cx, cy, tilePx, tilePx);
        }

        if (layers.grid) {
          ctx.strokeStyle = "rgba(48, 54, 61, 0.45)";
          ctx.lineWidth = 0.5;
          ctx.strokeRect(cx, cy, tilePx, tilePx);
        }

        // Cardinal & diagonal walls/fences
        if (layers.walls && (fl & 0xFF) !== 0) {
          const wallLine = Math.max(1.5, tilePx * 0.16);
          const drawEdge = (bitW, bitV, x1, y1, x2, y2) => {
            if ((fl & bitW) === 0) return;
            ctx.strokeStyle = (fl & bitV) !== 0 ? "#e6edf3" : "#d29922";
            ctx.lineWidth = wallLine;
            ctx.beginPath();
            ctx.moveTo(x1, y1);
            ctx.lineTo(x2, y2);
            ctx.stroke();
          };
          drawEdge(1 << 1, 1 << 10, cx, cy + 0.5, cx + tilePx, cy + 0.5);                 // W_N (top)
          drawEdge(1 << 5, 1 << 14, cx, cy + tilePx - 0.5, cx + tilePx, cy + tilePx - 0.5); // W_S (bottom)
          drawEdge(1 << 3, 1 << 12, cx + tilePx - 0.5, cy, cx + tilePx - 0.5, cy + tilePx); // W_E (right)
          drawEdge(1 << 7, 1 << 16, cx + 0.5, cy, cx + 0.5, cy + tilePx);                 // W_W (left)

          // Diagonal walls / corner pillars (W_NW, W_NE, W_SE, W_SW)
          const cLen = Math.max(2, tilePx * 0.42);
          drawEdge(1 << 0, 1 << 9, cx, cy + cLen, cx + cLen, cy);                                // W_NW
          drawEdge(1 << 2, 1 << 11, cx + tilePx - cLen, cy, cx + tilePx, cy + cLen);             // W_NE
          drawEdge(1 << 4, 1 << 13, cx + tilePx, cy + tilePx - cLen, cx + tilePx - cLen, cy + tilePx); // W_SE
          drawEdge(1 << 6, 1 << 15, cx + cLen, cy + tilePx, cx, cy + tilePx - cLen);             // W_SW
        }
      }
    }

    const frame = FRAMES[frameIdx];
    if (!frame) return;

    // 2. BFS Paths
    if (layers.paths) {
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.lineWidth = Math.max(1.5, tilePx * 0.14);
      ctx.strokeStyle = "rgba(88, 166, 255, 0.85)";
      for (const ag of frame.agents) {
        if (!ag.path || ag.path.length < 2) continue;
        ctx.beginPath();
        for (let i = 0; i < ag.path.length; i++) {
          const [px, py] = tileToCanvas(ag.path[i][0], ag.path[i][1], tilePx);
          const mx = px + tilePx * 0.5, my = py + tilePx * 0.5;
          if (i === 0) ctx.moveTo(mx, my); else ctx.lineTo(mx, my);
        }
        ctx.stroke();
      }
      ctx.restore();
    }

    // 3. 16.16 DDA LoS Rays
    if (layers.los) {
      for (const ray of frame.los_rays || []) {
        const [x0, y0] = tileToCanvas(ray.from[0], ray.from[1], tilePx);
        const [x1, y1] = tileToCanvas(ray.to[0], ray.to[1], tilePx);
        ctx.strokeStyle = ray.clear ? "rgba(63, 185, 80, 0.72)" : "rgba(248, 81, 73, 0.78)";
        ctx.lineWidth = Math.max(1.2, tilePx * 0.12);
        ctx.beginPath();
        ctx.moveTo(x0 + tilePx * 0.5, y0 + tilePx * 0.5);
        ctx.lineTo(x1 + tilePx * 0.5, y1 + tilePx * 0.5);
        ctx.stroke();
      }
    }

    // 4. NPCs (HP bars + respawn ring)
    for (const npc of frame.npcs) {
      const [px, py] = tileToCanvas(npc.x, npc.y, tilePx);
      const mx = px + tilePx * 0.5, my = py + tilePx * 0.5;
      const r = Math.max(2.5, tilePx * 0.34);
      if (!npc.alive) {
        ctx.strokeStyle = "rgba(163, 113, 247, 0.75)";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(mx, my, r * 0.9, 0, Math.PI * 2);
        ctx.stroke();
        continue;
      }
      ctx.fillStyle = npc.dying ? "#a371f7" : "#d29922";
      ctx.beginPath();
      ctx.arc(mx, my, r, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#0d1117";
      ctx.lineWidth = 1;
      ctx.stroke();

      // HP bar above NPC
      const bw = Math.max(10, tilePx * 0.9);
      const bh = Math.max(2.5, tilePx * 0.16);
      const bx = mx - bw * 0.5;
      const by = py - bh - 1;
      const ratio = Math.max(0, Math.min(1, npc.hp / Math.max(1, npc.max_hp)));
      ctx.fillStyle = "#f85149";
      ctx.fillRect(bx, by, bw, bh);
      ctx.fillStyle = "#3fb950";
      ctx.fillRect(bx, by, bw * ratio, bh);
    }

    // 5. Agents
    for (const ag of frame.agents) {
      const [px, py] = tileToCanvas(ag.x, ag.y, tilePx);
      const mx = px + tilePx * 0.5, my = py + tilePx * 0.5;
      const r = Math.max(3, tilePx * 0.38);
      ctx.fillStyle = "#39c5cf";
      ctx.beginPath();
      ctx.arc(mx, my, r, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#e6edf3";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }

    // 6. Gold XP drops (tick T) & Red Hitsplats (tick T+1)
    if (layers.popups) {
      ctx.font = "bold " + Math.max(9, Math.floor(tilePx * 0.72)) + "px ui-monospace, monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      for (const pop of frame.popups || []) {
        const [px, py] = tileToCanvas(pop.x, pop.y, tilePx);
        const mx = px + tilePx * 0.5;
        if (pop.kind === "xp") {
          const my = py - tilePx * 0.45;
          const tw = ctx.measureText(pop.text).width + 8;
          ctx.fillStyle = "rgba(227, 179, 65, 0.95)";
          ctx.fillRect(mx - tw * 0.5, my - 7, tw, 14);
          ctx.fillStyle = "#0d1117";
          ctx.fillText(pop.text, mx, my);
        } else if (pop.kind === "hitsplat") {
          const my = py + tilePx * 0.5;
          const sr = Math.max(6, tilePx * 0.42);
          ctx.fillStyle = pop.landed ? "#da3633" : "#1f6feb";
          ctx.beginPath();
          ctx.arc(mx, my, sr, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = "#ffffff";
          ctx.fillText(pop.text, mx, my);
        } else if (pop.kind === "respawn") {
          ctx.fillStyle = "#3fb950";
          ctx.fillText(pop.text, mx, py - 4);
        }
      }
    }

    // 7. Hover highlight
    if (hoverTile) {
      const [hx, hy] = tileToCanvas(hoverTile[0], hoverTile[1], tilePx);
      ctx.strokeStyle = "#58a6ff";
      ctx.lineWidth = 2;
      ctx.strokeRect(hx + 1, hy + 1, tilePx - 2, tilePx - 2);
    }

    scrubber.value = String(frameIdx);
    tickReadout.innerHTML =
      "Tick <strong>" + frame.tick + "</strong> / " + FRAMES.length +
      " (" + (frame.sim_time_ms / 1000).toFixed(1) + "s)";
  }

  function setFrame(idx) {
    frameIdx = Math.max(0, Math.min(FRAMES.length - 1, idx));
    draw();
    updateFeed();
    updateInspector();
    updatePolicyTelemetry();
  }

  btnPlay.addEventListener("click", () => {
    playing = !playing;
    btnPlay.textContent = playing ? "Pause" : "Play";
    lastStepMs = performance.now();
  });
  btnPrev.addEventListener("click", () => { playing = false; btnPlay.textContent = "Play"; setFrame(frameIdx - 1); });
  btnNext.addEventListener("click", () => { playing = false; btnPlay.textContent = "Play"; setFrame(frameIdx + 1); });
  selSpeed.addEventListener("change", () => { speed = Number(selSpeed.value) || 5; });
  scrubber.addEventListener("input", () => { playing = false; btnPlay.textContent = "Play"; setFrame(Number(scrubber.value)); });

  canvas.addEventListener("mousemove", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const tilePx = canvas.width / GRID.width;
    const tx = Math.floor(((ev.clientX - rect.left) * (canvas.width / rect.width)) / tilePx);
    const cy = Math.floor(((ev.clientY - rect.top) * (canvas.height / rect.height)) / tilePx);
    const ty = GRID.height - 1 - cy;
    if (tx >= 0 && tx < GRID.width && ty >= 0 && ty < GRID.height) {
      hoverTile = [tx, ty];
      updateInspector();
      draw();
    }
  });
  canvas.addEventListener("mouseleave", () => { hoverTile = null; draw(); });

  window.addEventListener("keydown", (ev) => {
    if (ev.code === "Space") { ev.preventDefault(); btnPlay.click(); }
    else if (ev.code === "ArrowLeft") { ev.preventDefault(); btnPrev.click(); }
    else if (ev.code === "ArrowRight") { ev.preventDefault(); btnNext.click(); }
  });
  window.addEventListener("resize", resizeCanvas);

  btnPlay.textContent = "Pause";
  resizeCanvas();
  setFrame(0);

  function loop(now) {
    if (playing && FRAMES.length > 1) {
      const interval = Math.max(12, 600 / speed);
      if (now - lastStepMs >= interval) {
        lastStepMs = now;
        setFrame((frameIdx + 1) % FRAMES.length);
      }
    }
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);
})();
</script>
</body>
</html>
"""


def render_viewer_html(
    episode_data: Dict[str, Any],
    *,
    title: Optional[str] = None,
) -> str:
    """Render a self-contained single-file HTML5 Canvas viewer for ``episode_data``."""
    meta = episode_data.get("meta", {})
    page_title = title or f"freerunescape-twin 2D Replay — {meta.get('label', meta.get('region_key', '50_50'))}"
    # Escape closing script sequences safely while preserving valid JSON
    payload_json = json.dumps(episode_data, separators=(",", ":")).replace("</", "<\\/")
    safe_title = (
        page_title.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    html = _HTML_TEMPLATE.replace("__TITLE__", safe_title).replace("__PAYLOAD_JSON__", payload_json)
    return html


def write_viewer_bundle(
    out_path: str | Path,
    *,
    ticks: int = 120,
    agents: int = 4,
    sqlite_path: Optional[str | Path] = None,
    region_key: str = "50_50",
    seed: int = 42,
) -> Dict[str, Any]:
    """Record a simulation episode, write the standalone HTML5 viewer, and return a ``freerunescape.twin.v1`` verdict."""
    t0 = time.perf_counter()
    target_path = Path(out_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    episode = record_viewer_episode(
        ticks=ticks,
        agents=agents,
        sqlite_path=sqlite_path,
        region_key=region_key,
        seed=seed,
    )
    html = render_viewer_html(episode)
    target_path.write_text(html, encoding="utf-8")

    has_canvas = "<canvas" in html
    has_payload_tag = 'id="frs-viewer-data"' in html
    ext_matches = _EXTERNAL_URL_RE.findall(html)
    zero_external_urls = len(ext_matches) == 0

    diagnostics: List[Dict[str, Any]] = []
    if not zero_external_urls:
        diagnostics.append(
            {
                "code": "EXTERNAL_URL_DETECTED",
                "severity": "error",
                "field": "html",
                "message": f"Self-contained viewer must contain zero external URLs; found {ext_matches[:3]}",
            }
        )
    if not (has_canvas and has_payload_tag):
        diagnostics.append(
            {
                "code": "VIEWER_HTML_MALFORMED",
                "severity": "error",
                "field": "html",
                "message": "Generated HTML missing canvas or embedded JSON payload tag",
            }
        )

    passed = has_canvas and has_payload_tag and zero_external_urls and target_path.is_file()
    eval_ms = round((time.perf_counter() - t0) * 1000.0, 4)
    meta = episode["meta"]

    return {
        "schema_version": "freerunescape.twin.v1",
        "domain": "render-viewer",
        "target": "host-mock",
        "workload": f"viewer-2d-{meta['region_key']}-{agents}a-{ticks}t",
        "mock_mode": True,
        "pass": passed,
        "reward": 1.0 if passed else -1.0,
        "fault_reason": None if passed else "; ".join(d["message"] for d in diagnostics),
        "eval_ms": eval_ms,
        "checks": {
            "html_written": target_path.is_file(),
            "has_canvas": has_canvas,
            "has_embedded_payload": has_payload_tag,
            "zero_external_urls": zero_external_urls,
        },
        "metrics": {
            "out_path": str(target_path),
            "bytes_written": len(html.encode("utf-8")),
            "region_key": meta["region_key"],
            "source": meta["source"],
            "width": meta["width"],
            "height": meta["height"],
            "ticks": meta["ticks"],
            "agents": meta["agents"],
            "npcs": meta["npcs"],
            "flag_stats": meta["flag_stats"],
            "episode_stats": meta["episode_stats"],
        },
        "diagnostics": diagnostics,
    }


def _build_default_vec_arena_tilemap(width: int = 64, height: int = 64) -> TileMap:
    """Mirror ``build_default_arena_map`` from ``src/frs_vec_env.c`` for 2D policy replay rendering."""
    tmap = TileMap(width, height)
    if width < 16 or height < 16:
        return tmap
    x0, y0 = 4, 4
    x1, y1 = width - 5, height - 5
    gate_y = (y0 + y1) // 2
    for x in range(x0, x1 + 1):
        tmap.add_edge_wall(x, y0, "S", blocks_projectile=False)
        tmap.add_edge_wall(x, y1, "N", blocks_projectile=False)
    for y in range(y0, y1 + 1):
        tmap.add_edge_wall(x0, y, "W", blocks_projectile=False)
        if y != gate_y:
            tmap.add_edge_wall(x1, y, "E", blocks_projectile=False)
    if width >= 20 and height >= 20:
        tmap.set_solid_object(width // 2, height // 2, blocks_projectile=True)
    return tmap


def _load_policy_object(policy: Any) -> Any:
    """Resolve a ``TrainedPolicy`` instance, JSON checkpoint path, or serialized dict."""
    from sim.rl_train import TrainedPolicy

    if isinstance(policy, (str, Path)):
        return TrainedPolicy.load(Path(policy))
    if isinstance(policy, dict):
        return TrainedPolicy.from_dict(policy)
    return policy


def _extract_policy_meta(policy_obj: Any) -> Dict[str, Any]:
    """Extract portable ``policy_meta`` fields cleanly from a ``TrainedPolicy``."""
    raw: Dict[str, Any] = {}
    if hasattr(policy_obj, "to_dict"):
        try:
            raw = dict(policy_obj.to_dict())
        except Exception:
            raw = {}
    meta_sub = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    algo = getattr(policy_obj, "algo", raw.get("algo", meta_sub.get("algo", "ppo")))
    backend = getattr(policy_obj, "backend", raw.get("backend", meta_sub.get("backend", "stdlib")))
    arch = getattr(policy_obj, "arch", raw.get("arch", meta_sub.get("arch", "linear")))
    history = getattr(
        policy_obj,
        "training_history",
        raw.get("training_history", meta_sub.get("training_history", [])),
    )
    if not isinstance(history, list):
        history = list(history) if history else []
    return {
        "schema_version": str(raw.get("schema_version", "freerunescape.policy.v1")),
        "algo": str(algo),
        "backend": str(backend),
        "arch": str(arch),
        "obs_dim": int(getattr(policy_obj, "obs_dim", raw.get("obs_dim", 12))),
        "action_dim": int(getattr(policy_obj, "action_dim", raw.get("action_dim", len(VEC_ACTION_NAMES)))),
        "action_names": list(VEC_ACTION_NAMES),
        "training_history": history,
    }


def _unpack_world_snapshot(snap: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Normalize ``OSRSVecEnv.snapshot_world`` output across flat or nested coordinate schemas."""
    ag = snap.get("agent", {})
    ag_pos = ag.get("pos")
    if isinstance(ag_pos, (list, tuple)) and len(ag_pos) >= 2:
        ax, ay = int(ag_pos[0]), int(ag_pos[1])
    elif isinstance(ag_pos, dict):
        ax, ay = int(ag_pos.get("x", 0)), int(ag_pos.get("y", 0))
    else:
        ax, ay = int(ag.get("x", 0)), int(ag.get("y", 0))

    if "xp_total" in ag:
        xp_total = float(ag["xp_total"])
    elif "xp" in ag and isinstance(ag["xp"], (int, float)):
        xp_total = float(ag["xp"])
    else:
        xp_total = (
            float(ag.get("xp_attack", 0.0))
            + float(ag.get("xp_strength", 0.0))
            + float(ag.get("xp_defence", 0.0))
            + float(ag.get("xp_hitpoints", 0.0))
        )

    agent_norm = {
        "x": ax,
        "y": ay,
        "kills": int(ag.get("kills", 0)),
        "xp_total": xp_total,
        "running": bool(ag.get("running", True)),
        "target_npc_id": int(ag.get("target_npc_id", -1)),
        "attack_cooldown": int(ag.get("attack_cooldown", 0)),
    }

    npcs_norm: List[Dict[str, Any]] = []
    for idx, n in enumerate(snap.get("npcs", [])):
        npos = n.get("pos")
        if isinstance(npos, (list, tuple)) and len(npos) >= 2:
            nx, ny = int(npos[0]), int(npos[1])
        elif isinstance(npos, dict):
            nx, ny = int(npos.get("x", 0)), int(npos.get("y", 0))
        else:
            nx, ny = int(n.get("x", 0)), int(n.get("y", 0))
        raw_id = n.get("id", n.get("npc_id", idx))
        nid = str(raw_id) if isinstance(raw_id, str) else f"npc_{int(raw_id)}"
        dying_val = n.get("dying")
        if dying_val is None:
            dying_val = int(n.get("dying_until_tick", -1)) >= 0
        npcs_norm.append(
            {
                "id": nid,
                "name": str(n.get("name", "Chicken")),
                "x": nx,
                "y": ny,
                "hp": int(n.get("hp", 0)),
                "max_hp": max(1, int(n.get("max_hp", 3))),
                "alive": bool(n.get("alive", True)),
                "dying": bool(dying_val),
                "respawn_in": max(0, int(n.get("respawn_in", 0))),
            }
        )
    return agent_norm, npcs_norm


def record_policy_replay(
    policy: Any,
    *,
    ticks: int = 120,
    region: Optional[Any] = None,
    sqlite_path: Optional[str | Path] = None,
    region_key: str = "50_50",
    seed: int = 42,
) -> Dict[str, Any]:
    """Run a trained ``TrainedPolicy`` tick-by-tick on ``OSRSVecEnv`` and record 2D Canvas replay frames."""
    from sim.region_loader import (
        build_mock_lumbridge_region,
        load_region_from_sqlite,
        load_region_into_tilemap,
    )
    from sim.vec_env import ACT_COUNT, FRS_VEC_OBS_DIM, OSRSVecEnv

    ticks = max(1, int(ticks))
    policy_obj = _load_policy_object(policy)
    policy_meta = _extract_policy_meta(policy_obj)

    region_obj: Optional[Any] = None
    if region is not None:
        if hasattr(region, "flags") and hasattr(region, "width") and hasattr(region, "height"):
            region_obj = region
        elif isinstance(region, str):
            if sqlite_path is not None:
                region_obj = load_region_from_sqlite(sqlite_path, region_key=region)
            else:
                region_obj = build_mock_lumbridge_region()
    elif sqlite_path is not None:
        region_obj = load_region_from_sqlite(sqlite_path, region_key=region_key)

    if region_obj is not None:
        tmap = load_region_into_tilemap(region_obj)
        map_meta = {
            "region_key": getattr(region_obj, "region_key", region_key),
            "label": getattr(region_obj, "label", str(region_key)),
            "source": getattr(region_obj, "source", "region_data"),
            "width": tmap.width,
            "height": tmap.height,
            "plane": getattr(region_obj, "plane", 0),
        }
        env_ctx = OSRSVecEnv.from_region(
            region_obj,
            num_envs=1,
            num_threads=1,
            max_ticks_per_episode=max(ticks + 10, 250),
            base_seed=seed,
        )
    else:
        tmap = _build_default_vec_arena_tilemap(64, 64)
        map_meta = {
            "region_key": "default_arena",
            "label": "Default C11 RL Arena (64x64)",
            "source": "c11_vec_env",
            "width": tmap.width,
            "height": tmap.height,
            "plane": 0,
        }
        env_ctx = OSRSVecEnv(
            1,
            num_threads=1,
            share_colmap=True,
            max_ticks_per_episode=max(ticks + 10, 250),
            base_seed=seed,
        )

    frames: List[Dict[str, Any]] = []
    action_counts: Dict[str, int] = {name: 0 for name in VEC_ACTION_NAMES}
    cum_reward = 0.0
    total_xp_gained = 0.0
    total_xp_drops = 0
    total_deaths = 0
    trail: List[List[int]] = []

    with env_ctx as env:
        obs_buf = env.reset(base_seed=seed)
        init_snap = env.snapshot_world(0)
        init_agent, init_npcs = _unpack_world_snapshot(init_snap)
        prev_xp = init_agent["xp_total"]
        prev_kills = init_agent["kills"]
        initial_xp = prev_xp
        trail.append([init_agent["x"], init_agent["y"]])
        num_npcs = len(init_npcs)

        for tick_num in range(1, ticks + 1):
            obs_row = [float(obs_buf[d]) for d in range(FRS_VEC_OBS_DIM)]
            mask_buf = env.action_masks()
            mask_row = [int(mask_buf[a]) for a in range(ACT_COUNT)]

            act_id, raw_probs = policy_obj.act(obs_row, action_mask=mask_row, deterministic=True)
            act_id = int(act_id)
            probs = [float(p) for p in raw_probs]
            if len(probs) < ACT_COUNT:
                probs.extend([0.0] * (ACT_COUNT - len(probs)))
            probs = probs[:ACT_COUNT]
            act_name = VEC_ACTION_NAMES[act_id] if 0 <= act_id < len(VEC_ACTION_NAMES) else f"ACT_{act_id}"
            action_counts[act_name] = action_counts.get(act_name, 0) + 1

            obs_buf, rew_buf, done_buf = env.step([act_id], steps=1, num_threads=1)
            step_reward = float(rew_buf[0])
            done_flag = bool(done_buf[0])
            cum_reward += step_reward

            snap = env.snapshot_world(0)
            ag_now, npcs_now = _unpack_world_snapshot(snap)
            num_npcs = max(num_npcs, len(npcs_now))

            xp_delta = max(0.0, ag_now["xp_total"] - prev_xp)
            kills_delta = max(0, ag_now["kills"] - prev_kills)
            total_xp_gained += xp_delta
            prev_xp = ag_now["xp_total"]
            prev_kills = ag_now["kills"]

            if not trail or trail[-1] != [ag_now["x"], ag_now["y"]]:
                trail.append([ag_now["x"], ag_now["y"]])
                if len(trail) > 24:
                    trail = trail[-24:]

            popups: List[Dict[str, Any]] = []
            feed_events: List[Dict[str, Any]] = []
            if xp_delta > 0.0:
                total_xp_drops += 1
                popups.append(
                    {
                        "kind": "xp",
                        "x": ag_now["x"],
                        "y": ag_now["y"],
                        "text": f"+{xp_delta:g} XP",
                        "actor_id": "policy_agent_0",
                        "target_id": "",
                    }
                )
                feed_events.append(
                    {
                        "tick": tick_num,
                        "type": "XP_DROP",
                        "text": f"policy_agent_0 +{xp_delta:g} XP via {act_name}",
                    }
                )
            if kills_delta > 0:
                total_deaths += kills_delta
                popups.append(
                    {
                        "kind": "death",
                        "x": ag_now["x"],
                        "y": ag_now["y"],
                        "text": "KO",
                        "actor_id": "policy_agent_0",
                        "target_id": "",
                    }
                )
                feed_events.append(
                    {
                        "tick": tick_num,
                        "type": "NPC_DEATH",
                        "text": f"policy_agent_0 kill #{ag_now['kills']} (cum_rew={cum_reward:.2f})",
                    }
                )
            if not feed_events and (tick_num == 1 or tick_num % 10 == 0 or done_flag):
                feed_events.append(
                    {
                        "tick": tick_num,
                        "type": "NPC_RESPAWN" if done_flag else "POLICY",
                        "text": f"{act_name} (p={probs[act_id]:.2f}, rew={step_reward:+.3f}, cum={cum_reward:.2f})",
                    }
                )

            # Compute LoS ray to nearest alive NPC
            los_rays: List[Dict[str, Any]] = []
            alive_npcs = [n for n in npcs_now if n["alive"]]
            target_npc_label: Optional[str] = None
            if alive_npcs:
                nearest = min(
                    alive_npcs,
                    key=lambda n: (abs(n["x"] - ag_now["x"]) + abs(n["y"] - ag_now["y"]), n["id"]),
                )
                target_npc_label = nearest["id"]
                clear = has_line_of_sight(tmap, (ag_now["x"], ag_now["y"]), (nearest["x"], nearest["y"]))
                los_rays.append(
                    {
                        "from": [ag_now["x"], ag_now["y"]],
                        "to": [nearest["x"], nearest["y"]],
                        "clear": bool(clear),
                        "agent_id": "policy_agent_0",
                        "npc_id": nearest["id"],
                    }
                )

            top_actions = sorted(
                (
                    {"action": VEC_ACTION_NAMES[i], "prob": round(probs[i], 4)}
                    for i in range(ACT_COUNT)
                ),
                key=lambda item: item["prob"],
                reverse=True,
            )[:3]

            gained_xp_now = round(max(0.0, ag_now["xp_total"] - initial_xp), 1)
            frames.append(
                {
                    "tick": tick_num,
                    "sim_time_ms": tick_num * TICK_MS,
                    "agents": [
                        {
                            "id": "policy_agent_0",
                            "x": ag_now["x"],
                            "y": ag_now["y"],
                            "kills": ag_now["kills"],
                            "xp": gained_xp_now,
                            "running": ag_now["running"],
                            "target_id": target_npc_label,
                            "path": list(trail) if len(trail) > 1 else [],
                            "action_id": act_id,
                            "action_name": act_name,
                        }
                    ],
                    "npcs": npcs_now,
                    "los_rays": los_rays,
                    "popups": popups,
                    "events": feed_events,
                    "policy": {
                        "action_id": act_id,
                        "action_name": act_name,
                        "probs": [round(p, 4) for p in probs],
                        "top_actions": top_actions,
                        "mask": mask_row,
                        "step_reward": round(step_reward, 4),
                        "cumulative_reward": round(cum_reward, 4),
                        "xp_delta": round(xp_delta, 2),
                        "kills": ag_now["kills"],
                        "done": done_flag,
                    },
                }
            )

        final_kills = prev_kills

    policy_meta["replay_summary"] = {
        "ticks": ticks,
        "cumulative_reward": round(cum_reward, 4),
        "total_kills": final_kills,
        "total_xp": round(total_xp_gained, 2),
        "action_counts": action_counts,
    }

    return {
        "schema_version": "freerunescape.viewer.v1",
        "policy_meta": policy_meta,
        "meta": {
            **map_meta,
            "seed": seed,
            "ticks": ticks,
            "tick_ms": TICK_MS,
            "agents": 1,
            "npcs": num_npcs,
            "flag_stats": _summarize_grid_flags(tmap),
            "episode_stats": {
                "total_kills": final_kills,
                "total_xp": round(total_xp_gained, 2),
                "xp_drops": total_xp_drops,
                "hitsplats": 0,
                "deaths": total_deaths,
                "respawns": 0,
                "cumulative_reward": round(cum_reward, 4),
            },
            "policy_meta": policy_meta,
        },
        "grid": {
            "width": tmap.width,
            "height": tmap.height,
            "flags": list(tmap._flags),
        },
        "frames": frames,
    }


def write_policy_replay_bundle(
    out_path: str | Path,
    policy: Any,
    *,
    ticks: int = 120,
    region: Optional[Any] = None,
    sqlite_path: Optional[str | Path] = None,
    region_key: str = "50_50",
    seed: int = 42,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """Record a trained policy rollout, write the HTML5 Canvas replay bundle, and return a ``freerunescape.twin.v1`` verdict."""
    t0 = time.perf_counter()
    target_path = Path(out_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    episode = record_policy_replay(
        policy,
        ticks=ticks,
        region=region,
        sqlite_path=sqlite_path,
        region_key=region_key,
        seed=seed,
    )
    pm = episode["policy_meta"]
    page_title = title or (
        f"freerunescape-twin Policy Replay ({pm['algo'].upper()}/{pm['backend']}) — "
        f"{episode['meta'].get('label', episode['meta'].get('region_key', 'arena'))}"
    )
    html = render_viewer_html(episode, title=page_title)
    target_path.write_text(html, encoding="utf-8")

    has_canvas = "<canvas" in html
    has_payload_tag = 'id="frs-viewer-data"' in html
    has_policy_panel = (
        'id="policy-telemetry-card"' in html
        and 'id="policy-reward-sparkline"' in html
        and '"policy_meta":' in html
    )
    ext_matches = _EXTERNAL_URL_RE.findall(html)
    zero_external_urls = len(ext_matches) == 0

    diagnostics: List[Dict[str, Any]] = []
    if not zero_external_urls:
        diagnostics.append(
            {
                "code": "EXTERNAL_URL_DETECTED",
                "severity": "error",
                "field": "html",
                "message": f"Self-contained policy viewer must contain zero external URLs; found {ext_matches[:3]}",
            }
        )
    if not (has_canvas and has_payload_tag and has_policy_panel):
        diagnostics.append(
            {
                "code": "POLICY_VIEWER_MALFORMED",
                "severity": "error",
                "field": "html",
                "message": "Generated policy replay HTML missing canvas, payload tag, or policy telemetry panel",
            }
        )

    passed = (
        has_canvas
        and has_payload_tag
        and has_policy_panel
        and zero_external_urls
        and target_path.is_file()
    )
    eval_ms = round((time.perf_counter() - t0) * 1000.0, 4)
    meta = episode["meta"]
    summary = pm["replay_summary"]

    return {
        "schema_version": "freerunescape.twin.v1",
        "domain": "replay-policy",
        "target": "osrs-twin-v04",
        "workload": f"policy-replay-{pm['algo']}-{meta['region_key']}-{ticks}t",
        "mock_mode": True,
        "pass": passed,
        "reward": 1.0 if passed else -1.0,
        "fault_reason": None if passed else "; ".join(d["message"] for d in diagnostics),
        "eval_ms": eval_ms,
        "checks": {
            "html_written": target_path.is_file(),
            "has_canvas": has_canvas,
            "has_embedded_payload": has_payload_tag,
            "has_policy_telemetry": has_policy_panel,
            "zero_external_urls": zero_external_urls,
        },
        "metrics": {
            "out_path": str(target_path),
            "bytes_written": len(html.encode("utf-8")),
            "algo": pm["algo"],
            "backend": pm["backend"],
            "arch": pm["arch"],
            "region_key": meta["region_key"],
            "source": meta["source"],
            "width": meta["width"],
            "height": meta["height"],
            "ticks": meta["ticks"],
            "cumulative_reward": summary["cumulative_reward"],
            "total_kills": summary["total_kills"],
            "total_xp": summary["total_xp"],
            "action_counts": summary["action_counts"],
            "training_history_len": len(pm["training_history"]),
        },
        "diagnostics": diagnostics,
    }
