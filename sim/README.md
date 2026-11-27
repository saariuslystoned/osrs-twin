# `sim/` — Clean-Room 600ms-Tick Headless Simulator & C11 Kernel Bindings

Zero-dependency Python 3 clean-room simulator paired with optional `ctypes` bindings (`sim/_c_kernel.py`) to the compiled C11 core library (`build/libfreerunescape.frslib`).

## Clean-Room & Safety Guarantees

- **Zero proprietary assets**: No proprietary binaries, caches, JARs, or client code.
- **100% offline / headless (`mock_mode=1`)**: Never connects to any live server; steps deterministically with seeded PRNGs.
- **Bit-exact 32-bit OSRS mechanics parity**:
  - **Canonical 32-bit `CollisionFlag`** (`sim/pathfinding.py` & `src/frs_collision.c`): Matches `include/freerunescape.h` bits 0..31 (`W_NW..W_W`, `LOC`, `V_NW..V_W`, `VIS_LOC`, `WR_GROUND_DECOR`, `BLOCK_NPC_AND_PLAYERS` bit 19, `ROOF`, `WR_GRND` bit 21 player-only, `BLOCK_ALL` bit 24 OOB sentinel, `NPCS_OR_PLAYERS` bit 25).
  - **Player vs NPC movement**: `PL_WALK_*` includes `WR_GRND` (bit 21); `NPC_WALK_*` omits `WR_GRND`. Diagonal steps enforce corner pillars (`W_NW/W_NE/W_SE/W_SW`) and orthogonal intermediates.
  - **16.16 fixed-point DDA `has_line_of_sight` & `has_line_of_walk`**: Exact `acc=0x8000`, `slope=(minor<<16)//major`, X-major iff `ady < adx`, peeled start step (`VIS_*_NON_PC` omitting bit 19), intermediate steps including bit 19, destination tile exempted for LoS, and final `SQ_BLOCKED` check for LoW.
  - **Exact OSRS BFS**: `W -> E -> S -> N -> SW -> SE -> NW -> NE` expansion with post-BFS `+/-10` (`cost < 100`) SW-most `(dist_sq, cost, x, y)` tie-breaking.
  - **Exact melee combat, XP-before-hitsplat & GE 2% tax**: XP emitted on swing tick `T` before hitsplat applies on `T + hitsplat_delay_ticks`; GE tax is 2% floor, exempt `< 50 gp`, capped at `5,000,000 gp`.
  - **Multi-agent & Gymnasium API**: `OSRSMultiAgentEnv`, `OSRSGymEnv`, `make_lumbridge_chicken_env`, and deterministic JSONL trace export.

## Quickstart

```bash
# Build C11 static + shared library
make lib shlib

# Run Python + C11 parity tests
python3 -m unittest discover -s sim/tests -p 'test_*.py' -v

# Run Python and C11 throughput benchmarks
python3 -m sim.benchmark --ticks 500 --agents 1,10,100
python3 -m sim.benchmark --c-kernel --ticks 2000 --agents 1,100
```
