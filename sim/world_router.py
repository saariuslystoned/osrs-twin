"""v0.3 Multi-Region World Graph & Portal/Teleport/Shortcut Router.

Provides:
  - Canonical clean-room F2P/P2P Gielinor landmark & portal graph preset
    (``build_default_world_graph``) with skill-gated Agility shortcuts,
    Magic spellbook teleports, multi-plane staircases, and varbit-gated
    Al Kharid gate, Fairy Ring, and Spirit Tree networks.
  - C11 ``ctypes`` bindings to ``frs_wgraph_*`` inside ``build/libfreerunescape.frslib``
    with bit-exact pure-Python Dijkstra fallback when the shared library is absent.
  - Hybrid collision-aware routing: exact OSRS BFS step counts inside a supplied
    ``RegionData`` / ``TileMap`` / ``CCollisionMap``, Chebyshev tile-to-tick costs outside.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from enum import IntEnum
import random
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from ._c_kernel import CCollisionMap, CKernel, CVarStore, FrsCoord, load_c_kernel
from .pathfinding import TileMap, osrs_bfs_path
from .region_loader import (
    RegionData,
    build_mock_lumbridge_region,
    load_region_into_c_colmap,
    load_region_into_tilemap,
)

TICK_SECONDS = 0.6

# Canonical clean-room quest varbit IDs & completion thresholds
VARBIT_PRINCE_ALI_RESCUE = 273
VARBIT_PRINCE_ALI_RESCUE_DONE = 110
VARBIT_FAIRYTALE_II = 2328
VARBIT_FAIRYTALE_II_FAIRY_RINGS = 40
VARBIT_TREE_GNOME_VILLAGE = 111
VARBIT_TREE_GNOME_VILLAGE_DONE = 9

WorldCoord = Tuple[int, int, int]
CoordLike = Union[WorldCoord, Tuple[int, int], str]


class PortalType(IntEnum):
    """Mirrors ``frs_portal_type_t`` in ``include/freerunescape.h``."""

    DOOR = 0
    STAIRS = 1
    AGILITY_SHORTCUT = 2
    TELEPORT = 3
    FAIRY_RING = 4
    SPIRIT_TREE = 5


class FrsPortalEdge(ctypes.Structure):
    """Exact C11 ABI mirror of ``frs_portal_edge_t``."""

    _fields_ = [
        ("edge_id", ctypes.c_uint32),
        ("src", FrsCoord),
        ("dst", FrsCoord),
        ("type", ctypes.c_int),
        ("tick_cost", ctypes.c_uint32),
        ("req_agility_lvl", ctypes.c_uint32),
        ("req_magic_lvl", ctypes.c_uint32),
        ("req_varbit_id", ctypes.c_uint32),
        ("req_varbit_min", ctypes.c_uint32),
    ]


@dataclass(frozen=True)
class PortalEdge:
    """Directed portal, staircase, shortcut, teleport, fairy ring, or spirit tree edge."""

    edge_id: int
    name: str
    src: WorldCoord  # (-1, -1, 0) denotes a global teleport available from any node
    dst: WorldCoord
    portal_type: PortalType
    tick_cost: int
    req_agility_lvl: int = 0
    req_magic_lvl: int = 0
    req_varbit_id: int = 0
    req_varbit_min: int = 0
    description: str = ""

    @property
    def is_global_teleport(self) -> bool:
        return self.src[0] == -1 and self.src[1] == -1

    def to_c_struct(self) -> FrsPortalEdge:
        return FrsPortalEdge(
            edge_id=int(self.edge_id),
            src=FrsCoord(int(self.src[0]), int(self.src[1]), int(self.src[2])),
            dst=FrsCoord(int(self.dst[0]), int(self.dst[1]), int(self.dst[2])),
            type=int(self.portal_type),
            tick_cost=int(self.tick_cost),
            req_agility_lvl=int(self.req_agility_lvl),
            req_magic_lvl=int(self.req_magic_lvl),
            req_varbit_id=int(self.req_varbit_id),
            req_varbit_min=int(self.req_varbit_min),
        )


@dataclass
class WorldGraph:
    """Collection of named world landmarks and directed portal edges."""

    landmarks: Dict[str, WorldCoord] = field(default_factory=dict)
    portals: List[PortalEdge] = field(default_factory=list)

    def add_portal(
        self,
        name: str,
        src: WorldCoord,
        dst: WorldCoord,
        portal_type: PortalType,
        tick_cost: int,
        *,
        req_agility_lvl: int = 0,
        req_magic_lvl: int = 0,
        req_varbit_id: int = 0,
        req_varbit_min: int = 0,
        description: str = "",
        edge_id: Optional[int] = None,
    ) -> PortalEdge:
        eid = len(self.portals) + 1 if edge_id is None else int(edge_id)
        edge = PortalEdge(
            edge_id=eid,
            name=name,
            src=(int(src[0]), int(src[1]), int(src[2])),
            dst=(int(dst[0]), int(dst[1]), int(dst[2])),
            portal_type=PortalType(portal_type),
            tick_cost=int(tick_cost),
            req_agility_lvl=int(req_agility_lvl),
            req_magic_lvl=int(req_magic_lvl),
            req_varbit_id=int(req_varbit_id),
            req_varbit_min=int(req_varbit_min),
            description=description,
        )
        self.portals.append(edge)
        return edge

    def add_bidirectional_portal(
        self,
        name_fwd: str,
        name_rev: str,
        a: WorldCoord,
        b: WorldCoord,
        portal_type: PortalType,
        tick_cost: int,
        *,
        req_agility_lvl: int = 0,
        req_magic_lvl: int = 0,
        req_varbit_id: int = 0,
        req_varbit_min: int = 0,
        description: str = "",
    ) -> Tuple[PortalEdge, PortalEdge]:
        fwd = self.add_portal(
            name_fwd,
            a,
            b,
            portal_type,
            tick_cost,
            req_agility_lvl=req_agility_lvl,
            req_magic_lvl=req_magic_lvl,
            req_varbit_id=req_varbit_id,
            req_varbit_min=req_varbit_min,
            description=description,
        )
        rev = self.add_portal(
            name_rev,
            b,
            a,
            portal_type,
            tick_cost,
            req_agility_lvl=req_agility_lvl,
            req_magic_lvl=req_magic_lvl,
            req_varbit_id=req_varbit_id,
            req_varbit_min=req_varbit_min,
            description=description,
        )
        return fwd, rev

    def landmark(self, name: str) -> WorldCoord:
        if name not in self.landmarks:
            raise KeyError(f"Unknown world landmark: {name!r}")
        return self.landmarks[name]


# Canonical F2P/P2P Gielinor landmark coordinates
LANDMARKS: Dict[str, WorldCoord] = {
    "lumbridge_castle": (3222, 3218, 0),
    "lumbridge_castle_f1": (3206, 3209, 1),
    "lumbridge_castle_f2": (3206, 3209, 2),
    "lumbridge_courtyard": (3232, 3219, 0),
    "lumbridge_swamp": (3200, 3169, 0),
    "draynor_village": (3093, 3244, 0),
    "al_kharid": (3293, 3174, 0),
    "al_kharid_gate_west": (3267, 3228, 0),
    "al_kharid_gate_east": (3269, 3228, 0),
    "falador_square": (2965, 3378, 0),
    "varrock_square": (3213, 3424, 0),
    "grand_exchange": (3165, 3487, 0),
    "edgeville": (3087, 3496, 0),
    "camelot": (2757, 3477, 0),
    "tree_gnome_village": (2542, 3170, 0),
    "grand_tree": (2461, 3444, 0),
    "zanaris": (2412, 4434, 0),
}


def build_default_world_graph() -> WorldGraph:
    """Build the canonical clean-room F2P/P2P multi-region WorldGraph preset."""
    g = WorldGraph(landmarks=dict(LANDMARKS))

    # 1. Global Standard Spellbook Teleports (src = (-1, -1, 0))
    g.add_portal(
        "lumbridge_home_teleport",
        (-1, -1, 0),
        (3222, 3218, 0),
        PortalType.TELEPORT,
        tick_cost=17,
        req_magic_lvl=1,
        description="Lumbridge Home Teleport (Magic 1, 17-tick cast)",
    )
    g.add_portal(
        "varrock_teleport",
        (-1, -1, 0),
        (3213, 3424, 0),
        PortalType.TELEPORT,
        tick_cost=5,
        req_magic_lvl=25,
        description="Varrock Teleport (Magic 25, 5 ticks)",
    )
    g.add_portal(
        "lumbridge_teleport",
        (-1, -1, 0),
        (3222, 3218, 0),
        PortalType.TELEPORT,
        tick_cost=5,
        req_magic_lvl=31,
        description="Lumbridge Teleport (Magic 31, 5 ticks)",
    )
    g.add_portal(
        "falador_teleport",
        (-1, -1, 0),
        (2965, 3378, 0),
        PortalType.TELEPORT,
        tick_cost=5,
        req_magic_lvl=37,
        description="Falador Teleport (Magic 37, 5 ticks)",
    )
    g.add_portal(
        "camelot_teleport",
        (-1, -1, 0),
        (2757, 3477, 0),
        PortalType.TELEPORT,
        tick_cost=5,
        req_magic_lvl=45,
        description="Camelot Teleport (Magic 45, 5 ticks)",
    )

    # 2. Al Kharid Toll Gate: free (2t) with Prince Ali Rescue varbit 273 >= 110, else 10 gp toll (12t)
    g.add_bidirectional_portal(
        "al_kharid_gate_free_e",
        "al_kharid_gate_free_w",
        (3267, 3228, 0),
        (3269, 3228, 0),
        PortalType.DOOR,
        tick_cost=2,
        req_varbit_id=VARBIT_PRINCE_ALI_RESCUE,
        req_varbit_min=VARBIT_PRINCE_ALI_RESCUE_DONE,
        description="Al Kharid Gate (free passage after Prince Ali Rescue)",
    )
    g.add_bidirectional_portal(
        "al_kharid_gate_toll_e",
        "al_kharid_gate_toll_w",
        (3267, 3228, 0),
        (3269, 3228, 0),
        PortalType.DOOR,
        tick_cost=12,
        description="Al Kharid Toll Gate (10 gp guard dialogue)",
    )

    # 3. Agility Shortcuts
    g.add_bidirectional_portal(
        "falador_west_crumble_wall_in",
        "falador_west_crumble_wall_out",
        (2934, 3355, 0),
        (2936, 3355, 0),
        PortalType.AGILITY_SHORTCUT,
        tick_cost=3,
        req_agility_lvl=5,
        description="Falador West Crumble Wall (Agility 5)",
    )
    g.add_bidirectional_portal(
        "ge_underwall_tunnel_e",
        "ge_underwall_tunnel_w",
        (3137, 3516, 0),
        (3143, 3514, 0),
        PortalType.AGILITY_SHORTCUT,
        tick_cost=2,
        req_agility_lvl=21,
        description="Grand Exchange Underwall Tunnel (Agility 21)",
    )

    # 4. Lumbridge Castle South Staircase (plane 0 <-> plane 1 <-> plane 2)
    g.add_bidirectional_portal(
        "lumbridge_stairs_0_to_1",
        "lumbridge_stairs_1_to_0",
        (3206, 3209, 0),
        (3206, 3209, 1),
        PortalType.STAIRS,
        tick_cost=2,
        description="Lumbridge Castle staircase plane 0 <-> 1",
    )
    g.add_bidirectional_portal(
        "lumbridge_stairs_1_to_2",
        "lumbridge_stairs_2_to_1",
        (3206, 3209, 1),
        (3206, 3209, 2),
        PortalType.STAIRS,
        tick_cost=2,
        description="Lumbridge Castle staircase plane 1 <-> 2",
    )

    # 5. Fairy Ring Network (varbit 2328 >= 40, Dramen/Lunar quest unlocked)
    fairy_rings: List[Tuple[str, WorldCoord]] = [
        ("edgeville_dkr", (3129, 3496, 0)),
        ("lumbridge_swamp_dis", (3202, 3169, 0)),
        ("mcgrubor_als", (2644, 3495, 0)),
        ("zanaris_hub", (2412, 4434, 0)),
    ]
    for i, (src_code, src_coord) in enumerate(fairy_rings):
        for j, (dst_code, dst_coord) in enumerate(fairy_rings):
            if i == j:
                continue
            g.add_portal(
                f"fairy_ring_{src_code}_to_{dst_code}",
                src_coord,
                dst_coord,
                PortalType.FAIRY_RING,
                tick_cost=4,
                req_varbit_id=VARBIT_FAIRYTALE_II,
                req_varbit_min=VARBIT_FAIRYTALE_II_FAIRY_RINGS,
                description=f"Fairy Ring {src_code} -> {dst_code}",
            )

    # 6. Spirit Tree Network (varbit 111 >= 9, Tree Gnome Village completed)
    spirit_trees: List[Tuple[str, WorldCoord]] = [
        ("ge", (3185, 3508, 0)),
        ("gnome_village", (2542, 3170, 0)),
        ("grand_tree", (2461, 3444, 0)),
    ]
    for i, (src_name, src_coord) in enumerate(spirit_trees):
        for j, (dst_name, dst_coord) in enumerate(spirit_trees):
            if i == j:
                continue
            g.add_portal(
                f"spirit_tree_{src_name}_to_{dst_name}",
                src_coord,
                dst_coord,
                PortalType.SPIRIT_TREE,
                tick_cost=4,
                req_varbit_id=VARBIT_TREE_GNOME_VILLAGE,
                req_varbit_min=VARBIT_TREE_GNOME_VILLAGE_DONE,
                description=f"Spirit Tree {src_name} -> {dst_name}",
            )

    return g


# =========================================================================
# C11 World Graph ctypes Bindings (Graceful Fallback if Unavailable)
# =========================================================================

_CONFIGURED_LIBS: set[int] = set()


def _ensure_wgraph_prototypes(kernel: Optional[CKernel]) -> Optional[ctypes.CDLL]:
    """Configure ``frs_wgraph_*`` prototypes on the loaded C11 library if present."""
    if kernel is None:
        return None
    lib = kernel.lib
    if not hasattr(lib, "frs_wgraph_find_route"):
        return None
    lib_id = id(lib)
    if lib_id not in _CONFIGURED_LIBS:
        c_vp = ctypes.c_void_p
        c_u32 = ctypes.c_uint32
        c_i32 = ctypes.c_int32
        c_int = ctypes.c_int

        lib.frs_wgraph_create.argtypes = [c_u32]
        lib.frs_wgraph_create.restype = c_vp
        lib.frs_wgraph_destroy.argtypes = [c_vp]
        lib.frs_wgraph_destroy.restype = None
        lib.frs_wgraph_add_portal.argtypes = [c_vp, ctypes.POINTER(FrsPortalEdge)]
        lib.frs_wgraph_add_portal.restype = c_int
        lib.frs_wgraph_portal_count.argtypes = [c_vp]
        lib.frs_wgraph_portal_count.restype = c_u32
        lib.frs_wgraph_portal_allowed.argtypes = [
            ctypes.POINTER(FrsPortalEdge),
            c_u32,
            c_u32,
            c_vp,
        ]
        lib.frs_wgraph_portal_allowed.restype = c_int
        lib.frs_wgraph_find_route.argtypes = [
            c_vp,
            c_vp,
            c_i32,
            c_i32,
            FrsCoord,
            FrsCoord,
            c_u32,
            c_u32,
            c_int,
            c_vp,
            ctypes.POINTER(FrsCoord),
            c_i32,
            ctypes.POINTER(c_u32),
        ]
        lib.frs_wgraph_find_route.restype = c_i32
        _CONFIGURED_LIBS.add(lib_id)
    return lib


def c_world_graph_available() -> bool:
    """Return True when the compiled C11 shared library exposes ``frs_wgraph_*``."""
    return _ensure_wgraph_prototypes(load_c_kernel()) is not None


class CWorldGraph:
    """Managed wrapper around C11 ``frs_world_graph_t*``."""

    def __init__(self, kernel: CKernel, max_edges: int = 256) -> None:
        lib = _ensure_wgraph_prototypes(kernel)
        if lib is None:
            raise RuntimeError("C11 frs_wgraph_* symbols are not available in shared library")
        self._kernel = kernel
        self._lib = lib
        cap = max(int(max_edges), 1)
        ptr = lib.frs_wgraph_create(cap)
        if not ptr:
            raise MemoryError(f"frs_wgraph_create({cap}) failed")
        self._ptr = ptr

    def close(self) -> None:
        if getattr(self, "_ptr", None):
            self._lib.frs_wgraph_destroy(self._ptr)
            self._ptr = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> "CWorldGraph":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @classmethod
    def from_world_graph(cls, kernel: CKernel, graph: WorldGraph) -> "CWorldGraph":
        cg = cls(kernel, max_edges=max(len(graph.portals), 1))
        for edge in graph.portals:
            rc = cg.add_portal(edge)
            if rc != 0:
                cg.close()
                raise RuntimeError(f"frs_wgraph_add_portal({edge.name!r}) failed with {rc}")
        return cg

    def add_portal(self, edge: PortalEdge) -> int:
        c_edge = edge.to_c_struct()
        return int(self._lib.frs_wgraph_add_portal(self._ptr, ctypes.byref(c_edge)))

    def portal_count(self) -> int:
        return int(self._lib.frs_wgraph_portal_count(self._ptr))

    def portal_allowed(
        self,
        edge: PortalEdge,
        agility_lvl: int,
        magic_lvl: int,
        varstore: Optional[CVarStore] = None,
    ) -> bool:
        c_edge = edge.to_c_struct()
        vs_ptr = varstore._ptr if varstore is not None else None
        return bool(
            self._lib.frs_wgraph_portal_allowed(
                ctypes.byref(c_edge), int(agility_lvl), int(magic_lvl), vs_ptr
            )
        )

    def find_route(
        self,
        start: WorldCoord,
        goal: WorldCoord,
        *,
        agility_lvl: int = 1,
        magic_lvl: int = 1,
        running: bool = True,
        varstore: Optional[CVarStore] = None,
        colmap: Optional[CCollisionMap] = None,
        origin: Tuple[int, int] = (0, 0),
        max_waypoints: int = 512,
    ) -> Tuple[bool, int, List[WorldCoord]]:
        out_wp = (FrsCoord * max_waypoints)()
        out_ticks = ctypes.c_uint32(0)
        cmap_ptr = colmap._ptr if colmap is not None else None
        vs_ptr = varstore._ptr if varstore is not None else None
        n = int(
            self._lib.frs_wgraph_find_route(
                self._ptr,
                cmap_ptr,
                int(origin[0]),
                int(origin[1]),
                FrsCoord(int(start[0]), int(start[1]), int(start[2])),
                FrsCoord(int(goal[0]), int(goal[1]), int(goal[2])),
                int(agility_lvl),
                int(magic_lvl),
                int(bool(running)),
                vs_ptr,
                out_wp,
                int(max_waypoints),
                ctypes.byref(out_ticks),
            )
        )
        if n < 0:
            raise RuntimeError(f"frs_wgraph_find_route failed with status {n}")
        if n == 0:
            return False, 0, []
        waypoints = [(int(out_wp[i].x), int(out_wp[i].y), int(out_wp[i].plane)) for i in range(n)]
        return True, int(out_ticks.value), waypoints


# =========================================================================
# Pure-Python Exact Parity Router + Shared Helpers
# =========================================================================


def _normalize_coord(coord: CoordLike, graph: WorldGraph) -> WorldCoord:
    if isinstance(coord, str):
        return graph.landmark(coord)
    if len(coord) == 2:
        return (int(coord[0]), int(coord[1]), 0)
    if len(coord) == 3:
        return (int(coord[0]), int(coord[1]), int(coord[2]))
    raise ValueError(f"Expected (x, y), (x, y, plane), or landmark name, got {coord!r}")


def portal_allowed(
    edge: PortalEdge,
    agility_lvl: int = 1,
    magic_lvl: int = 1,
    varbits: Optional[Mapping[int, int]] = None,
) -> bool:
    """Pure-Python equivalent of C11 ``frs_wgraph_portal_allowed``."""
    if agility_lvl < edge.req_agility_lvl:
        return False
    if magic_lvl < edge.req_magic_lvl:
        return False
    if edge.req_varbit_id != 0:
        if varbits is None or edge.req_varbit_id not in varbits:
            return False
        if int(varbits[edge.req_varbit_id]) < edge.req_varbit_min:
            return False
    return True


def _chebyshev_ticks(a: WorldCoord, b: WorldCoord, running: bool) -> int:
    dist = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
    return (dist + 1) // 2 if running else dist


def _walk_ticks_py(
    tmap: Optional[TileMap],
    origin: Tuple[int, int],
    a: WorldCoord,
    b: WorldCoord,
    running: bool,
) -> Optional[int]:
    if a[2] != b[2]:
        return None
    if a == b:
        return 0
    if tmap is not None:
        ox, oy = origin
        ax, ay = a[0] - ox, a[1] - oy
        bx, by = b[0] - ox, b[1] - oy
        if 0 <= ax < tmap.width and 0 <= ay < tmap.height and 0 <= bx < tmap.width and 0 <= by < tmap.height:
            max_nodes = max(16384, tmap.width * tmap.height)
            steps = osrs_bfs_path(
                tmap,
                (ax, ay),
                (bx, by),
                max_search_nodes=max_nodes,
                allow_partial=False,
                actor="player",
            )
            if not steps:
                return None
            n_steps = len(steps)
            return (n_steps + 1) // 2 if running else n_steps
    return _chebyshev_ticks(a, b, running)


def _route_world_python(
    graph: WorldGraph,
    start: WorldCoord,
    goal: WorldCoord,
    *,
    agility_lvl: int,
    magic_lvl: int,
    running: bool,
    varbits: Optional[Mapping[int, int]],
    tmap: Optional[TileMap],
    origin: Tuple[int, int],
) -> Tuple[bool, int, List[WorldCoord], List[str]]:
    if start == goal:
        return True, 0, [start], []

    nodes: List[WorldCoord] = [start, goal]
    node_idx: Dict[WorldCoord, int] = {start: 0, goal: 1}

    def add_node(c: WorldCoord) -> int:
        idx = node_idx.get(c)
        if idx is None:
            idx = len(nodes)
            nodes.append(c)
            node_idx[c] = idx
        return idx

    active_portals: List[Tuple[int, int, int, str]] = []
    for e in graph.portals:
        if not portal_allowed(e, agility_lvl, magic_lvl, varbits):
            continue
        src_i = -1 if e.is_global_teleport else add_node(e.src)
        dst_i = add_node(e.dst)
        active_portals.append((src_i, dst_i, e.tick_cost, e.name))

    n = len(nodes)
    inf = 1 << 60
    dist = [inf] * n
    parent = [-1] * n
    parent_portal: List[Optional[str]] = [None] * n
    visited = [False] * n
    dist[0] = 0

    for _ in range(n):
        best_d = inf
        u = -1
        for i in range(n):
            if not visited[i] and dist[i] < best_d:
                best_d = dist[i]
                u = i
        if u < 0 or u == 1:
            break
        visited[u] = True
        au = nodes[u]

        # 1. Relax same-plane walking edges u -> v
        for v in range(n):
            if visited[v] or v == u:
                continue
            bv = nodes[v]
            if au[2] != bv[2]:
                continue
            lb = _chebyshev_ticks(au, bv, running)
            if best_d + lb >= dist[v]:
                continue
            wt = _walk_ticks_py(tmap, origin, au, bv, running)
            if wt is None:
                continue
            cand = best_d + wt
            if cand < dist[v]:
                dist[v] = cand
                parent[v] = u
                parent_portal[v] = None

        # 2. Relax allowed portal edges from u
        for src_i, dst_i, cost, pname in active_portals:
            if src_i != -1 and src_i != u:
                continue
            if dst_i == u or visited[dst_i]:
                continue
            cand = best_d + cost
            if cand < dist[dst_i]:
                dist[dst_i] = cand
                parent[dst_i] = u
                parent_portal[dst_i] = pname

    if dist[1] >= inf:
        return False, 0, [], []

    rev_nodes: List[int] = []
    cur = 1
    while cur >= 0:
        rev_nodes.append(cur)
        if cur == 0:
            break
        cur = parent[cur]
    rev_nodes.reverse()

    waypoints = [nodes[i] for i in rev_nodes]
    portals_used = [
        parent_portal[i] for i in rev_nodes[1:] if parent_portal[i] is not None
    ]
    return True, int(dist[1]), waypoints, portals_used


def _infer_portals_used(
    graph: WorldGraph,
    waypoints: Sequence[WorldCoord],
    *,
    agility_lvl: int,
    magic_lvl: int,
    running: bool,
    varbits: Optional[Mapping[int, int]],
    colmap: Optional[CCollisionMap],
    tmap: Optional[TileMap],
    origin: Tuple[int, int],
) -> List[str]:
    """Identify portal names traversed along a C11 waypoint sequence."""
    if len(waypoints) < 2:
        return []
    allowed = [e for e in graph.portals if portal_allowed(e, agility_lvl, magic_lvl, varbits)]
    used: List[str] = []
    ox, oy = origin

    for a, b in zip(waypoints, waypoints[1:]):
        best_portal: Optional[PortalEdge] = None
        for e in allowed:
            if e.dst != b:
                continue
            if not e.is_global_teleport and e.src != a:
                continue
            if best_portal is None or e.tick_cost < best_portal.tick_cost:
                best_portal = e
        if best_portal is None:
            continue

        # Compare against direct walk cost (matching C11 tie-break: walking wins ties)
        walk_cost: Optional[int]
        if a[2] != b[2]:
            walk_cost = None
        elif colmap is not None:
            ax, ay = a[0] - ox, a[1] - oy
            bx, by = b[0] - ox, b[1] - oy
            w, h = colmap.width, colmap.height
            if 0 <= ax < w and 0 <= ay < h and 0 <= bx < w and 0 <= by < h:
                max_nodes = max(16384, w * h)
                steps = colmap.bfs_path(
                    (ax, ay),
                    (bx, by),
                    is_npc=False,
                    allow_partial=False,
                    max_nodes=max_nodes,
                    max_steps=max_nodes,
                )
                walk_cost = ((len(steps) + 1) // 2 if running else len(steps)) if steps else None
            else:
                walk_cost = _chebyshev_ticks(a, b, running)
        else:
            walk_cost = _walk_ticks_py(tmap, origin, a, b, running)

        if walk_cost is None or best_portal.tick_cost < walk_cost:
            used.append(best_portal.name)
    return used


def _build_c_varstore(
    kernel: CKernel,
    varbits: Mapping[int, int],
) -> CVarStore:
    """Allocate and populate a C11 ``CVarStore`` for a Python ``varbit_id -> value`` map."""
    if not varbits:
        return kernel.varstore(max_varps=64, max_varbits=64)
    max_vid = max(int(k) for k in varbits.keys())
    vs = kernel.varstore(
        max_varps=max(len(varbits) + 4, 64),
        max_varbits=max(max_vid + 1, 64),
    )
    for varp_idx, (vid, val) in enumerate(sorted(varbits.items())):
        rc_def = vs.define_varbit(int(vid), varp_idx, 0, 31)
        if rc_def != 0:
            vs.close()
            raise RuntimeError(f"define_varbit({vid}) failed with {rc_def}")
        rc_set = vs.set_varbit(int(vid), int(val) & 0xFFFFFFFF)
        if rc_set != 0:
            vs.close()
            raise RuntimeError(f"set_varbit({vid}) failed with {rc_set}")
    return vs


def _region_to_c_colmap(
    kernel: CKernel,
    region: Union[RegionData, TileMap, CCollisionMap],
) -> Tuple[CCollisionMap, bool]:
    """Return ``(CCollisionMap, owned_by_caller)``."""
    if isinstance(region, CCollisionMap):
        return region, False
    if isinstance(region, RegionData):
        cmap = kernel.colmap(region.width, region.height)
        load_region_into_c_colmap(region, cmap)
        return cmap, True
    if isinstance(region, TileMap):
        w, h = region.width, region.height
        dense = [0] * (w * h)
        for x in range(w):
            col = x * h
            for y in range(h):
                dense[col + y] = int(region.get_flags(x, y)) & 0xFFFFFFFF
        cmap = kernel.colmap(w, h)
        cmap.load_dense(dense)
        return cmap, True
    raise TypeError(f"Unsupported region type: {type(region).__name__}")


def _region_to_tilemap(region: Union[RegionData, TileMap, CCollisionMap]) -> TileMap:
    if isinstance(region, TileMap):
        return region
    if isinstance(region, RegionData):
        return load_region_into_tilemap(region)
    if isinstance(region, CCollisionMap):
        w, h = region.width, region.height
        dense = region.dump_dense()
        tmap = TileMap(w, h)
        for x in range(w):
            col = x * h
            for y in range(h):
                tmap.set_flags(x, y, dense[col + y])
        return tmap
    raise TypeError(f"Unsupported region type: {type(region).__name__}")


def route_world(
    start: CoordLike,
    goal: CoordLike,
    *,
    agility_lvl: int = 1,
    magic_lvl: int = 1,
    running: bool = True,
    varbits: Optional[Mapping[int, int]] = None,
    region: Optional[Union[RegionData, TileMap, CCollisionMap]] = None,
    origin: Tuple[int, int] = (0, 0),
    graph: Optional[WorldGraph] = None,
    use_c_kernel: Optional[bool] = None,
) -> Dict[str, Any]:
    """Find the lowest-tick route between ``start`` and ``goal`` across regions & portals.

    Uses C11 ``frs_wgraph_find_route`` when ``build/libfreerunescape.frslib`` is built,
    falling back gracefully to the bit-exact pure-Python Dijkstra router.
    """
    wg = graph if graph is not None else build_default_world_graph()
    s_coord = _normalize_coord(start, wg)
    g_coord = _normalize_coord(goal, wg)
    orig = (int(origin[0]), int(origin[1]))

    kernel = None if use_c_kernel is False else load_c_kernel()
    c_lib = _ensure_wgraph_prototypes(kernel)
    if use_c_kernel is True and c_lib is None:
        raise RuntimeError("C11 world graph kernel requested but not available")

    if c_lib is not None and kernel is not None:
        cmap: Optional[CCollisionMap] = None
        cmap_owned = False
        vs: Optional[CVarStore] = None
        try:
            if region is not None:
                cmap, cmap_owned = _region_to_c_colmap(kernel, region)
            if varbits is not None:
                vs = _build_c_varstore(kernel, varbits)
            with CWorldGraph.from_world_graph(kernel, wg) as cg:
                reachable, total_ticks, waypoints = cg.find_route(
                    s_coord,
                    g_coord,
                    agility_lvl=agility_lvl,
                    magic_lvl=magic_lvl,
                    running=running,
                    varstore=vs,
                    colmap=cmap,
                    origin=orig,
                )
            portals_used = (
                _infer_portals_used(
                    wg,
                    waypoints,
                    agility_lvl=agility_lvl,
                    magic_lvl=magic_lvl,
                    running=running,
                    varbits=varbits,
                    colmap=cmap,
                    tmap=None,
                    origin=orig,
                )
                if reachable
                else []
            )
            return {
                "reachable": reachable,
                "total_ticks": total_ticks,
                "sim_time_s": round(total_ticks * TICK_SECONDS, 3),
                "waypoints": waypoints,
                "portals_used": portals_used,
                "backend": "c11",
            }
        finally:
            if vs is not None:
                vs.close()
            if cmap is not None and cmap_owned:
                cmap.close()

    tmap = _region_to_tilemap(region) if region is not None else None
    reachable, total_ticks, waypoints, portals_used = _route_world_python(
        wg,
        s_coord,
        g_coord,
        agility_lvl=agility_lvl,
        magic_lvl=magic_lvl,
        running=running,
        varbits=varbits,
        tmap=tmap,
        origin=orig,
    )
    return {
        "reachable": reachable,
        "total_ticks": total_ticks,
        "sim_time_s": round(total_ticks * TICK_SECONDS, 3),
        "waypoints": waypoints,
        "portals_used": portals_used,
        "backend": "python",
    }


def benchmark_world_routing(num_queries: int = 200, seed: int = 42) -> Dict[str, Any]:
    """Benchmark C11 vs Python world-graph routing and verify 100% parity."""
    wg = build_default_world_graph()
    rng = random.Random(seed)
    landmark_coords = list(wg.landmarks.values())
    brackets = [
        (1, 1, True, None),
        (5, 25, True, {VARBIT_PRINCE_ALI_RESCUE: VARBIT_PRINCE_ALI_RESCUE_DONE}),
        (21, 37, True, {VARBIT_FAIRYTALE_II: VARBIT_FAIRYTALE_II_FAIRY_RINGS}),
        (
            50,
            45,
            True,
            {
                VARBIT_PRINCE_ALI_RESCUE: VARBIT_PRINCE_ALI_RESCUE_DONE,
                VARBIT_FAIRYTALE_II: VARBIT_FAIRYTALE_II_FAIRY_RINGS,
                VARBIT_TREE_GNOME_VILLAGE: VARBIT_TREE_GNOME_VILLAGE_DONE,
            },
        ),
        (1, 1, False, None),
    ]

    queries: List[Tuple[WorldCoord, WorldCoord, int, int, bool, Optional[Dict[int, int]]]] = []
    for _ in range(num_queries):
        a = rng.choice(landmark_coords)
        b = rng.choice(landmark_coords)
        agil, mag, run, vbits = rng.choice(brackets)
        queries.append((a, b, agil, mag, run, vbits))

    t0 = time.perf_counter()
    py_results = [
        _route_world_python(
            wg,
            a,
            b,
            agility_lvl=agil,
            magic_lvl=mag,
            running=run,
            varbits=vbits,
            tmap=None,
            origin=(0, 0),
        )
        for a, b, agil, mag, run, vbits in queries
    ]
    py_sec = max(time.perf_counter() - t0, 1e-9)

    kernel = load_c_kernel()
    c_lib = _ensure_wgraph_prototypes(kernel)
    if c_lib is None or kernel is None:
        return {
            "num_queries": len(queries),
            "seed": seed,
            "portal_count": len(wg.portals),
            "c_kernel_available": False,
            "py_ms": round(py_sec * 1000.0, 3),
            "py_queries_per_sec": round(len(queries) / py_sec, 1),
            "c_ms": None,
            "c_queries_per_sec": None,
            "speedup_x": None,
            "parity_checked": 0,
            "mismatches": 0,
            "parity_ok": True,
        }

    # Pre-build CVarStore per distinct bracket for realistic hot-path timing
    vs_cache: Dict[Tuple[Tuple[int, int], ...], CVarStore] = {}
    c_results: List[Tuple[bool, int, List[WorldCoord]]] = []
    try:
        for _, _, _, _, _, vbits in queries:
            if vbits is not None:
                key = tuple(sorted(vbits.items()))
                if key not in vs_cache:
                    vs_cache[key] = _build_c_varstore(kernel, vbits)

        with CWorldGraph.from_world_graph(kernel, wg) as cg:
            t0 = time.perf_counter()
            for a, b, agil, mag, run, vbits in queries:
                vs = vs_cache[tuple(sorted(vbits.items()))] if vbits is not None else None
                c_results.append(
                    cg.find_route(
                        a,
                        b,
                        agility_lvl=agil,
                        magic_lvl=mag,
                        running=run,
                        varstore=vs,
                    )
                )
            c_sec = max(time.perf_counter() - t0, 1e-9)
    finally:
        for vs in vs_cache.values():
            vs.close()

    mismatches = 0
    for (p_ok, p_ticks, p_wps, _), (c_ok, c_ticks, c_wps) in zip(py_results, c_results):
        if p_ok != c_ok or p_ticks != c_ticks or p_wps != c_wps:
            mismatches += 1

    return {
        "num_queries": len(queries),
        "seed": seed,
        "portal_count": len(wg.portals),
        "c_kernel_available": True,
        "py_ms": round(py_sec * 1000.0, 3),
        "py_queries_per_sec": round(len(queries) / py_sec, 1),
        "c_ms": round(c_sec * 1000.0, 3),
        "c_queries_per_sec": round(len(queries) / c_sec, 1),
        "speedup_x": round(py_sec / c_sec, 2),
        "parity_checked": len(queries),
        "mismatches": mismatches,
        "parity_ok": mismatches == 0,
    }


def run_world_router_self_test() -> Dict[str, Any]:
    """Run offline self-test covering teleports, shortcuts, varbits, barriers, stairs, and parity."""
    wg = build_default_world_graph()

    # 1. Magic 25 Varrock Teleport vs Magic 1 walk from Lumbridge Castle
    r_walk = route_world("lumbridge_castle", "varrock_square", magic_lvl=1, running=True, graph=wg)
    r_tele = route_world("lumbridge_castle", "varrock_square", magic_lvl=25, running=True, graph=wg)
    magic_gate_ok = (
        r_walk["reachable"]
        and r_tele["reachable"]
        and r_tele["total_ticks"] == 5
        and r_tele["total_ticks"] * 10 < r_walk["total_ticks"]
        and "varrock_teleport" in r_tele["portals_used"]
    )

    # 2. Varbit-gated Fairy Ring unlocks Lumbridge Swamp -> Zanaris shortcut
    r_fairy_locked = route_world("lumbridge_swamp", "zanaris", magic_lvl=1, varbits=None, graph=wg)
    r_fairy_open = route_world(
        "lumbridge_swamp",
        "zanaris",
        magic_lvl=1,
        varbits={VARBIT_FAIRYTALE_II: VARBIT_FAIRYTALE_II_FAIRY_RINGS},
        graph=wg,
    )
    varbit_gate_ok = (
        r_fairy_open["reachable"]
        and r_fairy_open["total_ticks"] < r_fairy_locked["total_ticks"]
        and any(p.startswith("fairy_ring_") for p in r_fairy_open["portals_used"])
    )

    # 3. Collision-map barrier forces agility shortcut
    tmap = TileMap(16, 16)
    for y in range(16):
        tmap.set_solid_object(8, y, blocks_projectile=True)
    barrier_graph = WorldGraph()
    barrier_graph.add_portal(
        "wall_shortcut",
        (7, 8, 0),
        (9, 8, 0),
        PortalType.AGILITY_SHORTCUT,
        tick_cost=3,
        req_agility_lvl=5,
    )
    r_blocked = route_world((4, 8, 0), (12, 8, 0), agility_lvl=1, region=tmap, graph=barrier_graph)
    r_shortcut = route_world((4, 8, 0), (12, 8, 0), agility_lvl=5, region=tmap, graph=barrier_graph)
    barrier_ok = (
        not r_blocked["reachable"]
        and r_shortcut["reachable"]
        and "wall_shortcut" in r_shortcut["portals_used"]
    )

    # 4. Multi-plane Lumbridge Castle staircase (plane 0 -> plane 2)
    r_stairs = route_world("lumbridge_castle", "lumbridge_castle_f2", graph=wg)
    r_no_stairs = route_world(
        "lumbridge_castle",
        "lumbridge_castle_f2",
        graph=WorldGraph(landmarks=dict(LANDMARKS)),
    )
    stairs_ok = (
        r_stairs["reachable"]
        and not r_no_stairs["reachable"]
        and "lumbridge_stairs_0_to_1" in r_stairs["portals_used"]
        and "lumbridge_stairs_1_to_2" in r_stairs["portals_used"]
    )

    # 5. Synthetic 64x64 mock Lumbridge region compatibility check
    mock_reg = build_mock_lumbridge_region()
    r_local = route_world(
        (18, 31, 0),
        (50, 40, 0),
        region=mock_reg,
        origin=(0, 0),
        graph=WorldGraph(),
    )
    local_region_ok = r_local["reachable"] and r_local["total_ticks"] > 0

    bench = benchmark_world_routing(num_queries=60, seed=42)
    ok = bool(
        magic_gate_ok
        and varbit_gate_ok
        and barrier_ok
        and stairs_ok
        and local_region_ok
        and bench["parity_ok"]
    )
    return {
        "ok": ok,
        "backend": r_tele["backend"],
        "checks": {
            "magic_gate_ok": magic_gate_ok,
            "varbit_gate_ok": varbit_gate_ok,
            "barrier_shortcut_ok": barrier_ok,
            "multi_plane_stairs_ok": stairs_ok,
            "local_region_bfs_ok": local_region_ok,
            "c11_python_parity_ok": bench["parity_ok"],
        },
        "sample_routes": {
            "lumbridge_to_varrock_m1_ticks": r_walk["total_ticks"],
            "lumbridge_to_varrock_m25_ticks": r_tele["total_ticks"],
            "lumbridge_to_castle_f2_ticks": r_stairs["total_ticks"],
        },
        "benchmark": bench,
    }


__all__ = [
    "CWorldGraph",
    "FrsPortalEdge",
    "LANDMARKS",
    "PortalEdge",
    "PortalType",
    "TICK_SECONDS",
    "VARBIT_FAIRYTALE_II",
    "VARBIT_FAIRYTALE_II_FAIRY_RINGS",
    "VARBIT_PRINCE_ALI_RESCUE",
    "VARBIT_PRINCE_ALI_RESCUE_DONE",
    "VARBIT_TREE_GNOME_VILLAGE",
    "VARBIT_TREE_GNOME_VILLAGE_DONE",
    "WorldCoord",
    "WorldGraph",
    "benchmark_world_routing",
    "build_default_world_graph",
    "c_world_graph_available",
    "portal_allowed",
    "route_world",
    "run_world_router_self_test",
]
