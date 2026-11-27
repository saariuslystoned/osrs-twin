"""ctypes bindings to the compiled C11 core library (`build/libfreerunescape.frslib`).

Gracefully falls back to ``None`` when the compiled shared library is absent so
pure-Python workflows continue to operate cleanly.
"""

from __future__ import annotations

import array
import ctypes
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

Coord = Tuple[int, int]

_DEFAULT_SHLIB_PATH = (
    Path(__file__).resolve().parent.parent / "build" / "libfreerunescape.frslib"
)


# =========================================================================
# C11 Struct Mirror Definitions (frozen ABI: include/freerunescape.h)
# =========================================================================


class FrsCoord(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int32),
        ("y", ctypes.c_int32),
        ("plane", ctypes.c_int32),
    ]


class FrsTwinConfig(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("mock_mode", ctypes.c_int),
        ("seed", ctypes.c_uint64),
        ("tick_ms", ctypes.c_uint32),
        ("map_width", ctypes.c_uint32),
        ("map_height", ctypes.c_uint32),
        ("max_agents", ctypes.c_uint32),
        ("max_npcs", ctypes.c_uint32),
        ("max_varps", ctypes.c_uint32),
        ("max_varbits", ctypes.c_uint32),
        ("symmetric_los", ctypes.c_int),
        ("enable_npc_wander", ctypes.c_int),
    ]


class FrsWeaponSpec(ctypes.Structure):
    _fields_ = [
        ("attack_bonus", ctypes.c_int32),
        ("strength_bonus", ctypes.c_int32),
        ("attack_speed_ticks", ctypes.c_int32),
        ("hitsplat_delay_ticks", ctypes.c_int32),
    ]


class FrsNpcSpec(ctypes.Structure):
    _fields_ = [
        ("npc_type_id", ctypes.c_uint32),
        ("combat_level", ctypes.c_int32),
        ("max_hp", ctypes.c_int32),
        ("def_level", ctypes.c_int32),
        ("def_bonus", ctypes.c_int32),
        ("respawn_ticks", ctypes.c_int32),
        ("death_ticks", ctypes.c_int32),
    ]


class FrsAgentState(ctypes.Structure):
    _fields_ = [
        ("agent_id", ctypes.c_uint32),
        ("pos", FrsCoord),
        ("attack_lvl", ctypes.c_int32),
        ("strength_lvl", ctypes.c_int32),
        ("defence_lvl", ctypes.c_int32),
        ("hitpoints_lvl", ctypes.c_int32),
        ("style", ctypes.c_int),
        ("weapon", FrsWeaponSpec),
        ("running", ctypes.c_int),
        ("target_npc_id", ctypes.c_int32),
        ("attack_cooldown", ctypes.c_int32),
        ("xp_attack", ctypes.c_double),
        ("xp_strength", ctypes.c_double),
        ("xp_defence", ctypes.c_double),
        ("xp_hitpoints", ctypes.c_double),
        ("kills", ctypes.c_uint32),
        ("inventory_count", ctypes.c_uint32),
    ]


class FrsNpcState(ctypes.Structure):
    _fields_ = [
        ("npc_id", ctypes.c_uint32),
        ("spec", FrsNpcSpec),
        ("spawn_pos", FrsCoord),
        ("pos", FrsCoord),
        ("hp", ctypes.c_int32),
        ("alive", ctypes.c_int),
        ("dying_until_tick", ctypes.c_int64),
        ("respawn_tick", ctypes.c_int64),
        ("last_attacker_id", ctypes.c_int32),
        ("wander_min_x", ctypes.c_int32),
        ("wander_min_y", ctypes.c_int32),
        ("wander_max_x", ctypes.c_int32),
        ("wander_max_y", ctypes.c_int32),
        ("has_wander_bounds", ctypes.c_int),
    ]


class FrsTickEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("tick", ctypes.c_uint64),
        ("actor_id", ctypes.c_uint32),
        ("target_id", ctypes.c_uint32),
        ("x", ctypes.c_int32),
        ("y", ctypes.c_int32),
        ("value_a", ctypes.c_int32),
        ("value_b", ctypes.c_int32),
        ("xp_primary", ctypes.c_double),
        ("xp_hitpoints", ctypes.c_double),
    ]


class FrsTickState(ctypes.Structure):
    _fields_ = [
        ("tick", ctypes.c_uint64),
        ("sim_time_ms", ctypes.c_uint64),
        ("rng_state", ctypes.c_uint64),
        ("active_agents", ctypes.c_uint32),
        ("alive_npcs", ctypes.c_uint32),
        ("pending_hitsplats", ctypes.c_uint32),
        ("events_emitted_last_tick", ctypes.c_uint32),
        ("mock_mode", ctypes.c_int),
    ]


class FrsCs2VmLimits(ctypes.Structure):
    _fields_ = [
        ("int_stack_capacity", ctypes.c_uint32),
        ("obj_stack_capacity", ctypes.c_uint32),
        ("long_stack_capacity", ctypes.c_uint32),
        ("call_depth_max", ctypes.c_uint32),
        ("array_length_cap", ctypes.c_uint32),
        ("triggerop_max_depth", ctypes.c_uint32),
        ("obj_variant_bytes", ctypes.c_uint32),
        ("call_frame_bytes", ctypes.c_uint32),
        ("default_exec_budget", ctypes.c_uint32),
    ]


def _configure_prototypes(lib: ctypes.CDLL) -> None:
    c_vp = ctypes.c_void_p
    c_u32 = ctypes.c_uint32
    c_i32 = ctypes.c_int32
    c_i64 = ctypes.c_int64
    c_u64 = ctypes.c_uint64
    c_int = ctypes.c_int
    c_dbl = ctypes.c_double

    # Defaults, Utilities & HAL Verification
    lib.frs_twin_config_default.argtypes = []
    lib.frs_twin_config_default.restype = FrsTwinConfig

    lib.frs_cs2_vm_limits_default.argtypes = []
    lib.frs_cs2_vm_limits_default.restype = FrsCs2VmLimits

    lib.frs_fnv1_32.argtypes = [ctypes.c_char_p]
    lib.frs_fnv1_32.restype = c_u32

    lib.frs_lua_event_is_global_valid.argtypes = [c_int]
    lib.frs_lua_event_is_global_valid.restype = c_int

    lib.frs_lua_event_name.argtypes = [c_int]
    lib.frs_lua_event_name.restype = ctypes.c_char_p

    lib.frs_ge_tax_gp.argtypes = [c_i64]
    lib.frs_ge_tax_gp.restype = c_i64

    # CollisionMap API
    lib.frs_colmap_create.argtypes = [c_u32, c_u32]
    lib.frs_colmap_create.restype = c_vp
    lib.frs_colmap_destroy.argtypes = [c_vp]
    lib.frs_colmap_destroy.restype = None
    lib.frs_colmap_clear.argtypes = [c_vp]
    lib.frs_colmap_clear.restype = None
    lib.frs_colmap_width.argtypes = [c_vp]
    lib.frs_colmap_width.restype = c_u32
    lib.frs_colmap_height.argtypes = [c_vp]
    lib.frs_colmap_height.restype = c_u32
    lib.frs_colmap_in_bounds.argtypes = [c_vp, c_i32, c_i32]
    lib.frs_colmap_in_bounds.restype = c_int
    lib.frs_colmap_get.argtypes = [c_vp, c_i32, c_i32]
    lib.frs_colmap_get.restype = c_u32
    lib.frs_colmap_set.argtypes = [c_vp, c_i32, c_i32, c_u32]
    lib.frs_colmap_set.restype = None
    lib.frs_colmap_add.argtypes = [c_vp, c_i32, c_i32, c_u32]
    lib.frs_colmap_add.restype = None
    lib.frs_colmap_clear_mask.argtypes = [c_vp, c_i32, c_i32, c_u32]
    lib.frs_colmap_clear_mask.restype = None
    lib.frs_colmap_load_dense.argtypes = [c_vp, ctypes.POINTER(c_u32), c_u32]
    lib.frs_colmap_load_dense.restype = c_int
    lib.frs_colmap_load_sparse.argtypes = [
        c_vp,
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.POINTER(c_u32),
        c_u32,
        c_int,
    ]
    lib.frs_colmap_load_sparse.restype = c_int
    lib.frs_colmap_dump_dense.argtypes = [c_vp, ctypes.POINTER(c_u32), c_u32]
    lib.frs_colmap_dump_dense.restype = c_int
    lib.frs_colmap_count_matching.argtypes = [c_vp, c_u32]
    lib.frs_colmap_count_matching.restype = c_u32
    lib.frs_colmap_add_cardinal_wall.argtypes = [c_vp, c_i32, c_i32, ctypes.c_char, c_int]
    lib.frs_colmap_add_cardinal_wall.restype = c_int
    lib.frs_colmap_remove_cardinal_wall.argtypes = [c_vp, c_i32, c_i32, ctypes.c_char]
    lib.frs_colmap_remove_cardinal_wall.restype = c_int
    lib.frs_colmap_set_solid_object.argtypes = [c_vp, c_i32, c_i32, c_int]
    lib.frs_colmap_set_solid_object.restype = None
    lib.frs_colmap_can_step_player.argtypes = [c_vp, c_i32, c_i32, c_i32, c_i32]
    lib.frs_colmap_can_step_player.restype = c_int
    lib.frs_colmap_can_step_npc.argtypes = [c_vp, c_i32, c_i32, c_i32, c_i32]
    lib.frs_colmap_can_step_npc.restype = c_int
    lib.frs_colmap_line_of_sight.argtypes = [c_vp, c_i32, c_i32, c_i32, c_i32, c_int]
    lib.frs_colmap_line_of_sight.restype = c_int
    lib.frs_colmap_line_of_walk.argtypes = [c_vp, c_i32, c_i32, c_i32, c_i32]
    lib.frs_colmap_line_of_walk.restype = c_int
    lib.frs_colmap_bfs_path.argtypes = [
        c_vp, c_i32, c_i32, c_i32, c_i32, c_int, c_int, c_i32,
        ctypes.POINTER(c_i32), ctypes.POINTER(c_i32), c_i32,
    ]
    lib.frs_colmap_bfs_path.restype = c_i32
    lib.frs_colmap_bfs_path_to_any.argtypes = [
        c_vp, c_i32, c_i32, ctypes.POINTER(c_i32), ctypes.POINTER(c_i32), c_u32,
        c_int, c_int, c_i32, ctypes.POINTER(c_i32), ctypes.POINTER(c_i32), c_i32,
    ]
    lib.frs_colmap_bfs_path_to_any.restype = c_i32

    # Combat & PRNG API
    lib.frs_rng_next.argtypes = [ctypes.POINTER(c_u64)]
    lib.frs_rng_next.restype = c_u64
    lib.frs_rng_randint.argtypes = [ctypes.POINTER(c_u64), c_i32, c_i32]
    lib.frs_rng_randint.restype = c_i32
    lib.frs_combat_effective_level.argtypes = [c_i32, c_i32, c_dbl]
    lib.frs_combat_effective_level.restype = c_i32
    lib.frs_combat_max_hit.argtypes = [c_i32, c_i32, c_dbl]
    lib.frs_combat_max_hit.restype = c_i32
    lib.frs_combat_attack_roll.argtypes = [c_i32, c_i32, c_dbl]
    lib.frs_combat_attack_roll.restype = c_i32
    lib.frs_combat_npc_defence_roll.argtypes = [c_i32, c_i32]
    lib.frs_combat_npc_defence_roll.restype = c_i32
    lib.frs_combat_hit_chance.argtypes = [c_i32, c_i32]
    lib.frs_combat_hit_chance.restype = c_dbl
    lib.frs_combat_roll_melee.argtypes = [
        ctypes.POINTER(c_u64), c_i32, c_i32, c_i32, ctypes.POINTER(c_i32)
    ]
    lib.frs_combat_roll_melee.restype = c_int
    lib.frs_combat_xp_for_hit.argtypes = [
        c_int, c_i32,
        ctypes.POINTER(c_dbl), ctypes.POINTER(c_dbl),
        ctypes.POINTER(c_dbl), ctypes.POINTER(c_dbl),
    ]
    lib.frs_combat_xp_for_hit.restype = None

    # VarStore API
    lib.frs_varstore_create.argtypes = [c_u32, c_u32]
    lib.frs_varstore_create.restype = c_vp
    lib.frs_varstore_destroy.argtypes = [c_vp]
    lib.frs_varstore_destroy.restype = None
    lib.frs_varstore_reset.argtypes = [c_vp]
    lib.frs_varstore_reset.restype = None
    lib.frs_varstore_define_varbit.argtypes = [c_vp, c_u32, c_u32, ctypes.c_uint8, ctypes.c_uint8]
    lib.frs_varstore_define_varbit.restype = c_int
    lib.frs_varstore_get_varp.argtypes = [c_vp, c_u32, ctypes.POINTER(c_i32)]
    lib.frs_varstore_get_varp.restype = c_int
    lib.frs_varstore_set_varp.argtypes = [c_vp, c_u32, c_i32]
    lib.frs_varstore_set_varp.restype = c_int
    lib.frs_varstore_get_varbit.argtypes = [c_vp, c_u32, ctypes.POINTER(c_u32)]
    lib.frs_varstore_get_varbit.restype = c_int
    lib.frs_varstore_set_varbit.argtypes = [c_vp, c_u32, c_u32]
    lib.frs_varstore_set_varbit.restype = c_int

    # World Kernel API
    lib.frs_world_create.argtypes = [ctypes.POINTER(FrsTwinConfig)]
    lib.frs_world_create.restype = c_vp
    lib.frs_world_destroy.argtypes = [c_vp]
    lib.frs_world_destroy.restype = None
    lib.frs_world_reset.argtypes = [c_vp, c_u64]
    lib.frs_world_reset.restype = c_int
    lib.frs_world_colmap.argtypes = [c_vp]
    lib.frs_world_colmap.restype = c_vp
    lib.frs_world_varstore.argtypes = [c_vp]
    lib.frs_world_varstore.restype = c_vp
    lib.frs_world_add_agent.argtypes = [c_vp, ctypes.POINTER(FrsAgentState), ctypes.POINTER(c_u32)]
    lib.frs_world_add_agent.restype = c_int
    lib.frs_world_add_npc.argtypes = [
        c_vp, ctypes.POINTER(FrsNpcSpec), FrsCoord, c_int, c_i32, c_i32, c_i32, c_i32,
        ctypes.POINTER(c_u32),
    ]
    lib.frs_world_add_npc.restype = c_int
    lib.frs_world_agent_walk_to.argtypes = [c_vp, c_u32, c_i32, c_i32, c_int]
    lib.frs_world_agent_walk_to.restype = c_int
    lib.frs_world_agent_attack_npc.argtypes = [c_vp, c_u32, c_u32]
    lib.frs_world_agent_attack_npc.restype = c_int
    lib.frs_world_step_tick.argtypes = [c_vp]
    lib.frs_world_step_tick.restype = c_int
    lib.frs_world_get_tick_state.argtypes = [c_vp, ctypes.POINTER(FrsTickState)]
    lib.frs_world_get_tick_state.restype = c_int
    lib.frs_world_get_agent.argtypes = [c_vp, c_u32, ctypes.POINTER(FrsAgentState)]
    lib.frs_world_get_agent.restype = c_int
    lib.frs_world_get_npc.argtypes = [c_vp, c_u32, ctypes.POINTER(FrsNpcState)]
    lib.frs_world_get_npc.restype = c_int
    lib.frs_world_event_count.argtypes = [c_vp]
    lib.frs_world_event_count.restype = c_u32
    lib.frs_world_get_event.argtypes = [c_vp, c_u32, ctypes.POINTER(FrsTickEvent)]
    lib.frs_world_get_event.restype = c_int


class CCollisionMap:
    """Managed wrapper around C11 ``frs_collision_map_t*``."""

    def __init__(self, lib: ctypes.CDLL, width: int, height: int, *, _handle: Optional[int] = None, _owned: bool = True) -> None:
        self._lib = lib
        self._owned = _owned
        if _handle is not None:
            self._ptr = _handle
        else:
            ptr = lib.frs_colmap_create(width, height)
            if not ptr:
                raise MemoryError(f"frs_colmap_create({width}, {height}) failed")
            self._ptr = ptr

    def close(self) -> None:
        if self._owned and getattr(self, "_ptr", None):
            self._lib.frs_colmap_destroy(self._ptr)
            self._ptr = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> "CCollisionMap":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def clear(self) -> None:
        self._lib.frs_colmap_clear(self._ptr)

    @property
    def width(self) -> int:
        return int(self._lib.frs_colmap_width(self._ptr))

    @property
    def height(self) -> int:
        return int(self._lib.frs_colmap_height(self._ptr))

    def in_bounds(self, x: int, y: int) -> bool:
        return bool(self._lib.frs_colmap_in_bounds(self._ptr, x, y))

    def get_flags(self, x: int, y: int) -> int:
        return int(self._lib.frs_colmap_get(self._ptr, x, y))

    def set_flags(self, x: int, y: int, flags: int) -> None:
        self._lib.frs_colmap_set(self._ptr, x, y, int(flags) & 0xFFFFFFFF)

    def add_flag(self, x: int, y: int, mask: int) -> None:
        self._lib.frs_colmap_add(self._ptr, x, y, int(mask) & 0xFFFFFFFF)

    def clear_flag(self, x: int, y: int, mask: int) -> None:
        self._lib.frs_colmap_clear_mask(self._ptr, x, y, int(mask) & 0xFFFFFFFF)

    def load_dense(self, flags: Sequence[int] | ctypes.Array) -> int:
        """Bulk-load a column-major ``width * height`` array of 32-bit flags."""
        count = len(flags)
        if count == 0:
            return int(self._lib.frs_colmap_load_dense(self._ptr, None, 0))
        if isinstance(flags, ctypes.Array) and flags._type_ is ctypes.c_uint32:
            buf = flags
        elif isinstance(flags, array.array) and flags.typecode == "I" and flags.itemsize == 4:
            buf = (ctypes.c_uint32 * count).from_buffer(flags)
        else:
            try:
                arr = array.array("I", flags)
                if arr.itemsize == 4:
                    buf = (ctypes.c_uint32 * count).from_buffer(arr)
                else:
                    buf = (ctypes.c_uint32 * count)(*(int(v) & 0xFFFFFFFF for v in flags))
            except (OverflowError, TypeError):
                buf = (ctypes.c_uint32 * count)(*(int(v) & 0xFFFFFFFF for v in flags))
        return int(self._lib.frs_colmap_load_dense(self._ptr, buf, count))

    def load_sparse(
        self,
        xs: Sequence[int],
        ys: Sequence[int],
        flags: Sequence[int],
        clear_first: bool = True,
    ) -> int:
        """Bulk-load sparse ``(x, y, flags)`` tuples into the collision map."""
        count = len(xs)
        if len(ys) != count or len(flags) != count:
            raise ValueError("xs, ys, and flags must have equal lengths")
        if count == 0:
            return int(
                self._lib.frs_colmap_load_sparse(
                    self._ptr, None, None, None, 0, int(bool(clear_first))
                )
            )
        for x, y in zip(xs, ys):
            if x < 0 or x > 0xFFFF or y < 0 or y > 0xFFFF:
                return -3  # FRS_ERR_OOB
        try:
            x_arr = array.array("H", xs)
            y_arr = array.array("H", ys)
            f_arr = array.array("I", flags)
            if x_arr.itemsize == 2 and y_arr.itemsize == 2 and f_arr.itemsize == 4:
                x_buf = (ctypes.c_uint16 * count).from_buffer(x_arr)
                y_buf = (ctypes.c_uint16 * count).from_buffer(y_arr)
                f_buf = (ctypes.c_uint32 * count).from_buffer(f_arr)
            else:
                x_buf = (ctypes.c_uint16 * count)(*xs)
                y_buf = (ctypes.c_uint16 * count)(*ys)
                f_buf = (ctypes.c_uint32 * count)(*(int(v) & 0xFFFFFFFF for v in flags))
        except (OverflowError, TypeError):
            x_buf = (ctypes.c_uint16 * count)(*(int(v) for v in xs))
            y_buf = (ctypes.c_uint16 * count)(*(int(v) for v in ys))
            f_buf = (ctypes.c_uint32 * count)(*(int(v) & 0xFFFFFFFF for v in flags))
        return int(
            self._lib.frs_colmap_load_sparse(
                self._ptr, x_buf, y_buf, f_buf, count, int(bool(clear_first))
            )
        )

    def dump_dense(self) -> List[int]:
        """Dump the collision map as a column-major ``width * height`` list of 32-bit flags."""
        count = self.width * self.height
        arr = array.array("I", [0]) * count
        if arr.itemsize == 4:
            buf = (ctypes.c_uint32 * count).from_buffer(arr)
            rc = int(self._lib.frs_colmap_dump_dense(self._ptr, buf, count))
            if rc != 0:
                raise RuntimeError(f"frs_colmap_dump_dense failed with {rc}")
            return arr.tolist()
        buf = (ctypes.c_uint32 * count)()
        rc = int(self._lib.frs_colmap_dump_dense(self._ptr, buf, count))
        if rc != 0:
            raise RuntimeError(f"frs_colmap_dump_dense failed with {rc}")
        return [int(buf[i]) for i in range(count)]

    def count_matching(self, mask: int = 0) -> int:
        """Return count of tiles matching ``mask`` (or non-zero tiles when ``mask == 0``)."""
        return int(self._lib.frs_colmap_count_matching(self._ptr, int(mask) & 0xFFFFFFFF))

    def add_cardinal_wall(self, x: int, y: int, side: str, blocks_projectile: bool = True) -> int:
        return int(
            self._lib.frs_colmap_add_cardinal_wall(
                self._ptr, x, y, side.encode("ascii")[:1], int(bool(blocks_projectile))
            )
        )

    def remove_cardinal_wall(self, x: int, y: int, side: str) -> int:
        return int(self._lib.frs_colmap_remove_cardinal_wall(self._ptr, x, y, side.encode("ascii")[:1]))

    def set_solid_object(self, x: int, y: int, blocks_projectile: bool = True) -> None:
        self._lib.frs_colmap_set_solid_object(self._ptr, x, y, int(bool(blocks_projectile)))

    def can_step_player(self, x: int, y: int, dx: int, dy: int) -> bool:
        return bool(self._lib.frs_colmap_can_step_player(self._ptr, x, y, dx, dy))

    def can_step_npc(self, x: int, y: int, dx: int, dy: int) -> bool:
        return bool(self._lib.frs_colmap_can_step_npc(self._ptr, x, y, dx, dy))

    def line_of_sight(self, x0: int, y0: int, x1: int, y1: int, *, symmetric_mode: bool = False) -> bool:
        return bool(
            self._lib.frs_colmap_line_of_sight(self._ptr, x0, y0, x1, y1, int(bool(symmetric_mode)))
        )

    def line_of_walk(self, x0: int, y0: int, x1: int, y1: int) -> bool:
        return bool(self._lib.frs_colmap_line_of_walk(self._ptr, x0, y0, x1, y1))

    def bfs_path(
        self,
        start: Coord,
        goal: Coord,
        *,
        is_npc: bool = False,
        allow_partial: bool = True,
        max_nodes: int = 4096,
        max_steps: int = 1024,
    ) -> List[Coord]:
        out_xs = (ctypes.c_int32 * max_steps)()
        out_ys = (ctypes.c_int32 * max_steps)()
        n = int(
            self._lib.frs_colmap_bfs_path(
                self._ptr,
                start[0],
                start[1],
                goal[0],
                goal[1],
                int(bool(is_npc)),
                int(bool(allow_partial)),
                max_nodes,
                out_xs,
                out_ys,
                max_steps,
            )
        )
        if n <= 0:
            return []
        return [(int(out_xs[i]), int(out_ys[i])) for i in range(n)]

    def bfs_path_to_any(
        self,
        start: Coord,
        goals: Sequence[Coord],
        *,
        is_npc: bool = False,
        allow_partial: bool = False,
        max_nodes: int = 4096,
        max_steps: int = 1024,
    ) -> List[Coord]:
        if not goals:
            return []
        gcount = len(goals)
        gxs = (ctypes.c_int32 * gcount)(*(g[0] for g in goals))
        gys = (ctypes.c_int32 * gcount)(*(g[1] for g in goals))
        out_xs = (ctypes.c_int32 * max_steps)()
        out_ys = (ctypes.c_int32 * max_steps)()
        n = int(
            self._lib.frs_colmap_bfs_path_to_any(
                self._ptr,
                start[0],
                start[1],
                gxs,
                gys,
                gcount,
                int(bool(is_npc)),
                int(bool(allow_partial)),
                max_nodes,
                out_xs,
                out_ys,
                max_steps,
            )
        )
        if n <= 0:
            return []
        return [(int(out_xs[i]), int(out_ys[i])) for i in range(n)]


class CVarStore:
    """Managed wrapper around C11 ``frs_varstore_t*``."""

    def __init__(self, lib: ctypes.CDLL, max_varps: int = 4096, max_varbits: int = 16384, *, _handle: Optional[int] = None, _owned: bool = True) -> None:
        self._lib = lib
        self._owned = _owned
        if _handle is not None:
            self._ptr = _handle
        else:
            ptr = lib.frs_varstore_create(max_varps, max_varbits)
            if not ptr:
                raise MemoryError("frs_varstore_create failed")
            self._ptr = ptr

    def close(self) -> None:
        if self._owned and getattr(self, "_ptr", None):
            self._lib.frs_varstore_destroy(self._ptr)
            self._ptr = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> "CVarStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def reset(self) -> None:
        self._lib.frs_varstore_reset(self._ptr)

    def define_varbit(self, varbit_id: int, base_varp: int, lsb: int, msb: int) -> int:
        return int(self._lib.frs_varstore_define_varbit(self._ptr, varbit_id, base_varp, lsb, msb))

    def get_varp(self, varp_id: int) -> int:
        out = ctypes.c_int32(0)
        rc = int(self._lib.frs_varstore_get_varp(self._ptr, varp_id, ctypes.byref(out)))
        if rc != 0:
            raise ValueError(f"frs_varstore_get_varp({varp_id}) failed with {rc}")
        return int(out.value)

    def set_varp(self, varp_id: int, val: int) -> int:
        return int(self._lib.frs_varstore_set_varp(self._ptr, varp_id, val))

    def get_varbit(self, varbit_id: int) -> int:
        out = ctypes.c_uint32(0)
        rc = int(self._lib.frs_varstore_get_varbit(self._ptr, varbit_id, ctypes.byref(out)))
        if rc != 0:
            raise ValueError(f"frs_varstore_get_varbit({varbit_id}) failed with {rc}")
        return int(out.value)

    def set_varbit(self, varbit_id: int, val: int) -> int:
        return int(self._lib.frs_varstore_set_varbit(self._ptr, varbit_id, val))


class CWorld:
    """Managed wrapper around C11 ``frs_world_t*`` deterministic 600 ms tick kernel."""

    def __init__(self, lib: ctypes.CDLL, cfg: Optional[FrsTwinConfig] = None) -> None:
        self._lib = lib
        cfg_ptr = ctypes.byref(cfg) if cfg is not None else None
        ptr = lib.frs_world_create(cfg_ptr)
        if not ptr:
            raise MemoryError("frs_world_create failed")
        self._ptr = ptr

    def close(self) -> None:
        if getattr(self, "_ptr", None):
            self._lib.frs_world_destroy(self._ptr)
            self._ptr = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> "CWorld":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def reset(self, seed: int) -> int:
        return int(self._lib.frs_world_reset(self._ptr, seed))

    def colmap(self) -> CCollisionMap:
        return CCollisionMap(
            self._lib, 0, 0, _handle=self._lib.frs_world_colmap(self._ptr), _owned=False
        )

    def varstore(self) -> CVarStore:
        return CVarStore(
            self._lib, _handle=self._lib.frs_world_varstore(self._ptr), _owned=False
        )

    def add_agent(self, state: FrsAgentState) -> int:
        out_id = ctypes.c_uint32(0)
        rc = int(self._lib.frs_world_add_agent(self._ptr, ctypes.byref(state), ctypes.byref(out_id)))
        if rc != 0:
            raise ValueError(f"frs_world_add_agent failed with {rc}")
        return int(out_id.value)

    def add_npc(
        self,
        spec: FrsNpcSpec,
        spawn_pos: Coord,
        wander_bounds: Optional[Tuple[int, int, int, int]] = None,
        plane: int = 0,
    ) -> int:
        out_id = ctypes.c_uint32(0)
        has_bounds = 1 if wander_bounds is not None else 0
        min_x, min_y, max_x, max_y = wander_bounds if wander_bounds is not None else (0, 0, 0, 0)
        rc = int(
            self._lib.frs_world_add_npc(
                self._ptr,
                ctypes.byref(spec),
                FrsCoord(spawn_pos[0], spawn_pos[1], plane),
                has_bounds,
                min_x,
                min_y,
                max_x,
                max_y,
                ctypes.byref(out_id),
            )
        )
        if rc != 0:
            raise ValueError(f"frs_world_add_npc failed with {rc}")
        return int(out_id.value)

    def agent_walk_to(self, agent_id: int, goal_x: int, goal_y: int, running: bool = False) -> int:
        return int(
            self._lib.frs_world_agent_walk_to(self._ptr, agent_id, goal_x, goal_y, int(bool(running)))
        )

    def agent_attack_npc(self, agent_id: int, npc_id: int) -> int:
        return int(self._lib.frs_world_agent_attack_npc(self._ptr, agent_id, npc_id))

    def step_tick(self) -> int:
        return int(self._lib.frs_world_step_tick(self._ptr))

    def step_ticks(self, count: int) -> None:
        step = self._lib.frs_world_step_tick
        ptr = self._ptr
        for _ in range(count):
            step(ptr)

    def get_tick_state(self) -> FrsTickState:
        st = FrsTickState()
        rc = int(self._lib.frs_world_get_tick_state(self._ptr, ctypes.byref(st)))
        if rc != 0:
            raise ValueError(f"frs_world_get_tick_state failed with {rc}")
        return st

    def get_agent(self, agent_id: int) -> FrsAgentState:
        ag = FrsAgentState()
        rc = int(self._lib.frs_world_get_agent(self._ptr, agent_id, ctypes.byref(ag)))
        if rc != 0:
            raise ValueError(f"frs_world_get_agent({agent_id}) failed with {rc}")
        return ag

    def get_npc(self, npc_id: int) -> FrsNpcState:
        npc = FrsNpcState()
        rc = int(self._lib.frs_world_get_npc(self._ptr, npc_id, ctypes.byref(npc)))
        if rc != 0:
            raise ValueError(f"frs_world_get_npc({npc_id}) failed with {rc}")
        return npc

    def get_events(self) -> List[FrsTickEvent]:
        cnt = int(self._lib.frs_world_event_count(self._ptr))
        events: List[FrsTickEvent] = []
        for idx in range(cnt):
            ev = FrsTickEvent()
            if self._lib.frs_world_get_event(self._ptr, idx, ctypes.byref(ev)) == 0:
                events.append(ev)
        return events


class CKernel:
    """High-level entry point to the compiled ``libfreerunescape.frslib`` C11 kernel."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lib = ctypes.CDLL(str(path))
        _configure_prototypes(self.lib)

    def twin_config_default(self) -> FrsTwinConfig:
        return self.lib.frs_twin_config_default()

    def cs2_vm_limits_default(self) -> FrsCs2VmLimits:
        return self.lib.frs_cs2_vm_limits_default()

    def fnv1_32(self, text: str) -> int:
        return int(self.lib.frs_fnv1_32(text.encode("utf-8")))

    def lua_event_is_global_valid(self, event_id: int) -> bool:
        return bool(self.lib.frs_lua_event_is_global_valid(event_id))

    def lua_event_name(self, event_id: int) -> Optional[str]:
        raw = self.lib.frs_lua_event_name(event_id)
        return raw.decode("utf-8") if raw is not None else None

    def ge_tax_gp(self, unit_price_gp: int) -> int:
        return int(self.lib.frs_ge_tax_gp(unit_price_gp))

    def combat_effective_level(self, base_level: int, style_bonus: int, prayer_mult: float = 1.0) -> int:
        return int(self.lib.frs_combat_effective_level(base_level, style_bonus, prayer_mult))

    def combat_max_hit(self, eff_str: int, str_bonus: int, gear_mult: float = 1.0) -> int:
        return int(self.lib.frs_combat_max_hit(eff_str, str_bonus, gear_mult))

    def combat_attack_roll(self, eff_atk: int, atk_bonus: int, gear_mult: float = 1.0) -> int:
        return int(self.lib.frs_combat_attack_roll(eff_atk, atk_bonus, gear_mult))

    def combat_npc_defence_roll(self, def_lvl: int, def_bonus: int) -> int:
        return int(self.lib.frs_combat_npc_defence_roll(def_lvl, def_bonus))

    def combat_hit_chance(self, atk_roll: int, def_roll: int) -> float:
        return float(self.lib.frs_combat_hit_chance(atk_roll, def_roll))

    def combat_xp_for_hit(self, style_id: int, damage: int) -> Tuple[float, float, float, float]:
        atk = ctypes.c_double(0.0)
        str_ = ctypes.c_double(0.0)
        dfn = ctypes.c_double(0.0)
        hp = ctypes.c_double(0.0)
        self.lib.frs_combat_xp_for_hit(
            style_id, damage, ctypes.byref(atk), ctypes.byref(str_), ctypes.byref(dfn), ctypes.byref(hp)
        )
        return (float(atk.value), float(str_.value), float(dfn.value), float(hp.value))

    def colmap(self, width: int, height: int) -> CCollisionMap:
        return CCollisionMap(self.lib, width, height)

    def varstore(self, max_varps: int = 4096, max_varbits: int = 16384) -> CVarStore:
        return CVarStore(self.lib, max_varps=max_varps, max_varbits=max_varbits)

    def world(self, cfg: Optional[FrsTwinConfig] = None) -> CWorld:
        return CWorld(self.lib, cfg=cfg)


_CACHED_KERNEL: Optional[CKernel] = None
_LOAD_ATTEMPTED: bool = False


def load_c_kernel(path: Optional[str | Path] = None) -> Optional[CKernel]:
    """Load and cache the C11 shared kernel if present; return ``None`` on graceful fallback."""
    global _CACHED_KERNEL, _LOAD_ATTEMPTED
    if path is not None:
        p = Path(path)
        if not p.is_file():
            return None
        try:
            return CKernel(p)
        except OSError:
            return None

    if not _LOAD_ATTEMPTED:
        _LOAD_ATTEMPTED = True
        if _DEFAULT_SHLIB_PATH.is_file():
            try:
                _CACHED_KERNEL = CKernel(_DEFAULT_SHLIB_PATH)
            except OSError:
                _CACHED_KERNEL = None
    return _CACHED_KERNEL


def c_kernel_available() -> bool:
    """Return True iff the compiled C11 ``libfreerunescape.frslib`` kernel loaded cleanly."""
    return load_c_kernel() is not None
