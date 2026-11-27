#!/usr/bin/env python3
"""Throughput & N-agent parallel scaling benchmark for `freerunescape` (Python & C11)."""

from __future__ import annotations

import argparse
import json
import time
from typing import Any, Dict, List

from sim._c_kernel import (
    FrsAgentState,
    FrsCoord,
    FrsNpcSpec,
    FrsWeaponSpec,
    load_c_kernel,
)
from sim.env import TICK_MS, create_fenced_arena, create_lumbridge_chicken_pen


def run_c_kernel_benchmark(num_agents: int, num_ticks: int, seed: int = 42) -> Dict[str, Any]:
    """Run deterministic 600ms tick throughput benchmark on the C11 shared kernel."""
    kernel = load_c_kernel()
    if kernel is None:
        return {"available": False, "backend": "c11", "num_agents": num_agents, "num_ticks": num_ticks}

    cfg = kernel.twin_config_default()
    cfg.seed = seed
    cfg.map_width = 24 if num_agents <= 10 else 48
    cfg.map_height = 24 if num_agents <= 10 else 48
    cfg.max_agents = max(16, num_agents)
    num_npcs = max(6, num_agents) if num_agents <= 10 else max(20, num_agents // 4)
    cfg.max_npcs = max(16, num_npcs)
    cfg.enable_npc_wander = 1

    with kernel.world(cfg) as world:
        chicken_spec = FrsNpcSpec(
            npc_type_id=1,
            combat_level=1,
            max_hp=3,
            def_level=1,
            def_bonus=-42,
            respawn_ticks=25,
            death_ticks=3,
        )
        npc_ids: List[int] = []
        for i in range(num_npcs):
            if num_agents <= 10:
                pos = (8 + (i * 2) % 9, 8 + ((i * 3) % 9))
                bounds = (6, 6, 17, 17)
            else:
                pos = (14 + (i * 3) % 20, 14 + (i * 5) % 20)
                bounds = (11, 11, 36, 36)
            npc_ids.append(world.add_npc(chicken_spec, pos, wander_bounds=bounds))

        weapon = FrsWeaponSpec(attack_bonus=4, strength_bonus=3, attack_speed_ticks=4, hitsplat_delay_ticks=1)
        for i in range(num_agents):
            if num_agents <= 10:
                pos = (7 + (i % 9), 7 + ((i // 9) % 9))
            else:
                pos = (12 + (i % 24), 12 + ((i // 24) % 24))
            ag = FrsAgentState(
                agent_id=i,
                pos=FrsCoord(pos[0], pos[1], 0),
                attack_lvl=1,
                strength_lvl=1,
                defence_lvl=1,
                hitpoints_lvl=10,
                style=1,  # FRS_STYLE_AGGRESSIVE
                weapon=weapon,
                running=0,
                target_npc_id=-1,
                attack_cooldown=0,
            )
            aid = world.add_agent(ag)
            world.agent_attack_npc(aid, npc_ids[i % len(npc_ids)])

        t0 = time.perf_counter()
        remaining = num_ticks
        while remaining > 0:
            chunk = 35 if remaining > 35 else remaining
            for i in range(num_agents):
                world.agent_attack_npc(i, npc_ids[i % len(npc_ids)])
            world.step_ticks(chunk)
            remaining -= chunk
        elapsed = max(1e-9, time.perf_counter() - t0)

        total_kills = sum(world.get_agent(i).kills for i in range(num_agents))

    ticks_per_sec = num_ticks / elapsed
    agent_ticks_per_sec = ticks_per_sec * num_agents
    realtime_ticks_per_sec = 1000.0 / TICK_MS
    realtime_speedup = ticks_per_sec / realtime_ticks_per_sec

    return {
        "available": True,
        "backend": "c11",
        "num_agents": num_agents,
        "num_ticks": num_ticks,
        "elapsed_sec": round(elapsed, 4),
        "ticks_per_sec": round(ticks_per_sec, 1),
        "agent_ticks_per_sec": round(agent_ticks_per_sec, 1),
        "realtime_speedup_x": round(realtime_speedup, 1),
        "total_kills": total_kills,
    }


def run_benchmark(
    num_agents: int,
    num_ticks: int,
    seed: int = 42,
    *,
    use_c_kernel: bool = False,
) -> Dict[str, Any]:
    """Run deterministic tick throughput benchmark (pure Python or C11 ctypes kernel)."""
    if use_c_kernel:
        c_res = run_c_kernel_benchmark(num_agents, num_ticks, seed=seed)
        if c_res.get("available"):
            return c_res

    if num_agents <= 10:
        env = create_lumbridge_chicken_pen(
            num_agents=num_agents,
            num_chickens=max(6, num_agents),
            seed=seed,
            gate_open=True,
        )
    else:
        env = create_fenced_arena(
            num_agents=num_agents,
            num_npcs=max(20, num_agents // 4),
            seed=seed,
        )

    npc_ids = list(env.npcs.keys())
    actions = {
        f"agent_{i}": {"type": "attack", "npc_id": npc_ids[i % len(npc_ids)]}
        for i in range(num_agents)
    }

    t0 = time.perf_counter()
    for _ in range(num_ticks):
        env.step(actions)
    elapsed = max(1e-9, time.perf_counter() - t0)

    ticks_per_sec = num_ticks / elapsed
    agent_ticks_per_sec = ticks_per_sec * num_agents
    realtime_ticks_per_sec = 1000.0 / TICK_MS
    realtime_speedup = ticks_per_sec / realtime_ticks_per_sec
    total_kills = sum(a.kills for a in env.agents.values())

    return {
        "available": True,
        "backend": "python",
        "num_agents": num_agents,
        "num_ticks": num_ticks,
        "elapsed_sec": round(elapsed, 4),
        "ticks_per_sec": round(ticks_per_sec, 1),
        "agent_ticks_per_sec": round(agent_ticks_per_sec, 1),
        "realtime_speedup_x": round(realtime_speedup, 1),
        "total_kills": total_kills,
    }


def run_suite(
    single_ticks: int = 2000,
    multi_ticks: int = 200,
    multi_agents: int = 100,
    seed: int = 42,
) -> Dict[str, Any]:
    """Run single-agent and N-agent benchmarks across C11 (if built) and Python backends."""
    python_single = run_benchmark(1, single_ticks, seed=seed, use_c_kernel=False)
    python_multi = run_benchmark(multi_agents, multi_ticks, seed=seed, use_c_kernel=False)
    c_single = run_c_kernel_benchmark(1, single_ticks, seed=seed)
    c_multi = run_c_kernel_benchmark(multi_agents, multi_ticks, seed=seed)
    return {
        "c_kernel_available": bool(c_single.get("available")),
        "python": {"single_agent": python_single, "multi_agent": python_multi},
        "c11": {"single_agent": c_single, "multi_agent": c_multi},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark freerunescape tick throughput.")
    parser.add_argument("--ticks", type=int, default=500, help="Ticks per scaling tier")
    parser.add_argument(
        "--agents",
        type=str,
        default="1,10,50,100",
        help="Comma-separated concurrent agent counts",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--c-kernel", action="store_true", help="Benchmark C11 shared kernel")
    parser.add_argument("--trace-out", type=str, default="", help="Optional JSONL golden trace path")
    args = parser.parse_args()

    agent_counts: List[int] = [int(x.strip()) for x in args.agents.split(",") if x.strip()]
    results = [
        run_benchmark(n, args.ticks, seed=args.seed, use_c_kernel=args.c_kernel)
        for n in agent_counts
    ]

    if args.trace_out:
        trace_env = create_lumbridge_chicken_pen(
            num_agents=2,
            num_chickens=4,
            seed=args.seed,
            gate_open=True,
            record_trace=True,
        )
        for _ in range(50):
            trace_env.step(
                {
                    "agent_0": {"type": "attack", "npc_id": "chicken_0"},
                    "agent_1": {"type": "attack", "npc_id": "chicken_1"},
                }
            )
        written = trace_env.export_trace_jsonl(args.trace_out)
        print(json.dumps({"benchmarks": results, "trace_rows_written": written}, indent=2))
    else:
        print(json.dumps({"benchmarks": results}, indent=2))


if __name__ == "__main__":
    main()
