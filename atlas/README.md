# FreeRuneScape Complete World & Cache Atlas (`atlas/`)

Clean-room, offline-first OSRS entity encyclopedia, full world map collision/safespot atlas, spatial POI finder, and read-only live RuneLite companion.

## Capabilities

- **Full OpenRS2 Cache Indexer (`atlas/builder.py`):**
  - Decodes all 13 supported Archive 2 config groups (`underlay`, `overlay`, `loc`, `enum`, `npc`, `item`, `param`, `varbit`, `varp`, `struct`, `area`, `dbrow`, `dbtable`) plus all DBTable 0 Quests with start coords, NPCs, skill requirements, prerequisites, and XP rewards.
  - Decodes Archive 5 world map regions across planes `0..3` into compressed 64×64 real RGB terrain rasters, exact 32-bit OSRS tile collision flags, C11-computed `1×1` and `2×2` safespot heatmaps (`frs_colmap_compute_safespots`), and walkable island components (`frs_colmap_walkable_components`).
  - Indexes every functional placed world object (`bank`, `altar`, `anvil`, `furnace`, `range`, `spinning_wheel`, `fairy_ring`, `spirit_tree`, `teleport`, `dungeon`, `stairs_ladder`, `shortcut`, `door_gate`, `tree`, `rock`, `shop_stall`, `farming`, `crafting`) with spatial indexes for `<5 ms` global nearest-POI queries.
  - Optionally imports Archive 12 CS2 cross-references (`cs2_index.sqlite`) so every varbit/varp links directly to the CS2 scripts and UI widgets touching it.
- **Zero-CDN Interactive Local Web Atlas (`atlas/server.py`, `atlas/ui.py`):**
  - Loopback-only (`127.0.0.1`) `ThreadingHTTPServer` with smooth full-world pan/zoom HTML5 Canvas, toggleable terrain/wall/safespot/POI/quest/route layers, `Cmd+K` FTS5 omnisearch, Tile & Entity Inspector, C11 World Router, Melee/Ranged/Magic DPS calculator, live GE flip scanner, and auto-refreshing read-only Live RuneLite Companion tab.
- **CLI & MCP JSON-RPC 2.0 Server (`atlas/cli.py`):**
  - `python3 -m atlas build --disk-dir <openrs2-disk-dir> --output /tmp/freerunescape-atlas/atlas.sqlite`
  - `python3 -m atlas build --mock --output /tmp/freerunescape-atlas/mock.sqlite`
  - `python3 -m atlas serve --db /tmp/freerunescape-atlas/atlas.sqlite --port 8765`
  - `python3 -m atlas search "Abyssal whip"`
  - `python3 -m atlas tile 3222 3218 --plane 0`
  - `python3 -m atlas nearest --x 3222 --y 3218 --category bank`
  - `python3 -m atlas route lumbridge_castle grand_exchange --magic 25`
  - `python3 -m atlas now --runs-dir /tmp/freerunescape-runs`
  - `python3 -m atlas mcp --db /tmp/freerunescape-atlas/atlas.sqlite`
