"""Clean-room deterministic 600ms-tick headless OSRS simulator (`freerunescape-sim`)."""

from ._c_kernel import (
    CCollisionMap,
    CKernel,
    CVarStore,
    CWorld,
    c_kernel_available,
    load_c_kernel,
)
from .combat import (
    CHICKEN_SPEC,
    GE_TAX_CAP_GP,
    GE_TAX_EXEMPT_THRESHOLD,
    CombatStyle,
    DropEntry,
    NpcSpec,
    WeaponSpec,
    compute_attack_roll,
    compute_combat_xp,
    compute_effective_level,
    compute_ge_tax_gp,
    compute_hit_chance,
    compute_max_hit,
    compute_npc_defence_roll,
    roll_drops,
    roll_melee_hit,
)
from .env import (
    TICK_MS,
    AgentState,
    NpcState,
    OSRSGymEnv,
    OSRSMultiAgentEnv,
    OSRSSingleAgentGymEnv,
    create_fenced_arena,
    create_lumbridge_chicken_pen,
    make_lumbridge_chicken_env,
)
from .vec_env import (
    ACT_ATTACK_NEAREST,
    ACT_NOOP,
    FRS_VEC_OBS_DIM,
    OSRSVecEnv,
)
from .pathfinding import (
    LOS_INTERMEDIATE_E,
    LOS_INTERMEDIATE_N,
    LOS_INTERMEDIATE_S,
    LOS_INTERMEDIATE_W,
    LOS_START_BLOCKED,
    NPC_SQ_BLOCKED,
    OSRS_BFS_DIRS,
    SQ_BLOCKED,
    VIS_E_NON_PC,
    VIS_N_NON_PC,
    VIS_S_NON_PC,
    VIS_W_NON_PC,
    CollisionFlag,
    TileMap,
    has_line_of_sight,
    has_line_of_walk,
    osrs_bfs_path,
    osrs_bfs_path_to_any,
)

from . import region_loader
from .region_loader import (
    REGION_SIZE,
    RegionData,
    benchmark_region_pathfinding,
    build_mock_lumbridge_region,
    compute_region_stats,
    list_sqlite_regions,
    load_cluster_from_sqlite,
    load_region_from_decoder,
    load_region_from_sqlite,
    load_region_into_c_colmap,
    load_region_into_tilemap,
    run_region_loader_self_test,
)
from . import world_router
from .world_router import (
    LANDMARKS,
    CWorldGraph,
    FrsPortalEdge,
    PortalEdge,
    PortalType,
    WorldGraph,
    benchmark_world_routing,
    build_default_world_graph,
    c_world_graph_available,
    portal_allowed,
    route_world,
    run_world_router_self_test,
)

try:
    from . import pvm_scenarios
except ImportError:
    pass

__all__ = [
    "REGION_SIZE",
    "RegionData",
    "TICK_MS",
    "AgentState",
    "CCollisionMap",
    "CHICKEN_SPEC",
    "CKernel",
    "CVarStore",
    "CWorld",
    "CollisionFlag",
    "CombatStyle",
    "DropEntry",
    "GE_TAX_CAP_GP",
    "GE_TAX_EXEMPT_THRESHOLD",
    "LOS_INTERMEDIATE_E",
    "LOS_INTERMEDIATE_N",
    "LOS_INTERMEDIATE_S",
    "LOS_INTERMEDIATE_W",
    "LOS_START_BLOCKED",
    "NPC_SQ_BLOCKED",
    "NpcSpec",
    "NpcState",
    "OSRS_BFS_DIRS",
    "OSRSGymEnv",
    "OSRSMultiAgentEnv",
    "OSRSSingleAgentGymEnv",
    "SQ_BLOCKED",
    "TileMap",
    "VIS_E_NON_PC",
    "VIS_N_NON_PC",
    "VIS_S_NON_PC",
    "VIS_W_NON_PC",
    "WeaponSpec",
    "c_kernel_available",
    "compute_attack_roll",
    "compute_combat_xp",
    "compute_effective_level",
    "compute_ge_tax_gp",
    "compute_hit_chance",
    "compute_max_hit",
    "compute_npc_defence_roll",
    "create_fenced_arena",
    "create_lumbridge_chicken_pen",
    "has_line_of_sight",
    "has_line_of_walk",
    "load_c_kernel",
    "make_lumbridge_chicken_env",
    "osrs_bfs_path",
    "osrs_bfs_path_to_any",
    "region_loader",
    "benchmark_region_pathfinding",
    "build_mock_lumbridge_region",
    "compute_region_stats",
    "list_sqlite_regions",
    "load_cluster_from_sqlite",
    "load_region_from_decoder",
    "load_region_from_sqlite",
    "load_region_into_c_colmap",
    "load_region_into_tilemap",
    "run_region_loader_self_test",
    "roll_drops",
    "roll_melee_hit",
    "run_benchmark",
    "run_c_kernel_benchmark",
    "run_suite",
    "world_router",
    "LANDMARKS",
    "CWorldGraph",
    "FrsPortalEdge",
    "PortalEdge",
    "PortalType",
    "WorldGraph",
    "benchmark_world_routing",
    "build_default_world_graph",
    "c_world_graph_available",
    "portal_allowed",
    "route_world",
    "run_world_router_self_test",
]

if "pvm_scenarios" in globals():
    __all__.append("pvm_scenarios")


def __getattr__(name: str):
    if name in ("run_benchmark", "run_c_kernel_benchmark", "run_suite"):
        from . import benchmark as _benchmark

        return getattr(_benchmark, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
