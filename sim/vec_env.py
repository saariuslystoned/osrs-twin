"""Batched GIL-free C11 vectorized OSRS environment (`OSRSVecEnv`).

Wraps `frs_vec_env_*` from `build/libfreerunescape.frslib` via `ctypes` so RL loops
(PyTorch / JAX / NumPy / pure stdlib) can step 1,000–100,000+ concurrent worlds in
a single POSIX pthreads C11 call sharing one read-only 32-bit `CollisionMap`.
"""

from __future__ import annotations

import array
import ctypes
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ._c_kernel import FrsAgentState, FrsNpcState

FRS_VEC_OBS_DIM = 12

ACT_NOOP = 0
ACT_WALK_W = 1
ACT_WALK_E = 2
ACT_WALK_S = 3
ACT_WALK_N = 4
ACT_WALK_SW = 5
ACT_WALK_SE = 6
ACT_WALK_NW = 7
ACT_WALK_NE = 8
ACT_ATTACK_NEAREST = 9
ACT_COUNT = 10

ACTION_NAMES: Tuple[str, ...] = (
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

_DEFAULT_SHLIB_PATH = (
    Path(__file__).resolve().parent.parent / "build" / "libfreerunescape.frslib"
)


def _require_numpy() -> Any:
    try:
        import numpy as np  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "NumPy is required for zero-copy *_numpy() views on OSRSVecEnv; "
            "install numpy or use the zero-dependency ctypes buffers directly."
        ) from exc
    return np


class FrsVecConfig(ctypes.Structure):
    _fields_ = [
        ("num_envs", ctypes.c_uint32),
        ("num_threads", ctypes.c_uint32),
        ("max_ticks_per_episode", ctypes.c_uint32),
        ("base_seed", ctypes.c_uint64),
        ("share_colmap", ctypes.c_int),
        ("enable_npc_wander", ctypes.c_int),
        ("map_width", ctypes.c_uint32),
        ("map_height", ctypes.c_uint32),
        ("npcs_per_env", ctypes.c_uint32),
    ]


def _load_vec_lib(shlib_path: Optional[Path] = None) -> ctypes.CDLL:
    path = shlib_path or _DEFAULT_SHLIB_PATH
    if not path.is_file():
        raise RuntimeError(
            f"Compiled C11 shared library not found at {path}; run `make build` first."
        )
    lib = ctypes.CDLL(str(path))
    c_vp = ctypes.c_void_p
    c_u32 = ctypes.c_uint32
    c_u32_p = ctypes.POINTER(ctypes.c_uint32)
    c_u64 = ctypes.c_uint64
    c_i32_p = ctypes.POINTER(ctypes.c_int32)
    c_f32_p = ctypes.POINTER(ctypes.c_float)
    c_u8_p = ctypes.POINTER(ctypes.c_uint8)
    c_int = ctypes.c_int

    lib.frs_colmap_create.argtypes = [c_u32, c_u32]
    lib.frs_colmap_create.restype = c_vp

    lib.frs_colmap_destroy.argtypes = [c_vp]
    lib.frs_colmap_destroy.restype = None

    lib.frs_colmap_load_dense.argtypes = [c_vp, c_u32_p, c_u32]
    lib.frs_colmap_load_dense.restype = c_int

    lib.frs_vec_config_default.argtypes = [c_u32]
    lib.frs_vec_config_default.restype = FrsVecConfig

    lib.frs_vec_env_create.argtypes = [ctypes.POINTER(FrsVecConfig), c_vp]
    lib.frs_vec_env_create.restype = c_vp

    lib.frs_vec_env_destroy.argtypes = [c_vp]
    lib.frs_vec_env_destroy.restype = None

    lib.frs_vec_env_num_envs.argtypes = [c_vp]
    lib.frs_vec_env_num_envs.restype = c_u32

    lib.frs_vec_env_obs_dim.argtypes = [c_vp]
    lib.frs_vec_env_obs_dim.restype = c_u32

    lib.frs_vec_env_uses_shared_colmap.argtypes = [c_vp]
    lib.frs_vec_env_uses_shared_colmap.restype = c_int

    lib.frs_vec_env_memory_bytes.argtypes = [c_vp]
    lib.frs_vec_env_memory_bytes.restype = ctypes.c_size_t

    lib.frs_vec_env_reset.argtypes = [c_vp, c_u64, c_f32_p]
    lib.frs_vec_env_reset.restype = c_int

    lib.frs_vec_env_step.argtypes = [c_vp, c_i32_p, c_f32_p, c_f32_p, c_u8_p, c_u32]
    lib.frs_vec_env_step.restype = c_int

    lib.frs_vec_env_step_n.argtypes = [c_vp, c_i32_p, c_u32, c_f32_p, c_f32_p, c_u8_p, c_u32]
    lib.frs_vec_env_step_n.restype = c_int

    lib.frs_vec_env_get_action_masks.argtypes = [c_vp, c_u8_p]
    lib.frs_vec_env_get_action_masks.restype = c_int

    lib.frs_vec_env_rollout_linear_policy.argtypes = [
        c_vp,
        c_f32_p,
        c_f32_p,
        c_u32,
        c_f32_p,
        c_i32_p,
        c_f32_p,
        c_u8_p,
        c_u32,
    ]
    lib.frs_vec_env_rollout_linear_policy.restype = c_int

    lib.frs_vec_env_snapshot_world.argtypes = [
        c_vp,
        c_u32,
        ctypes.POINTER(FrsAgentState),
        ctypes.POINTER(FrsNpcState),
        c_u32,
        c_u32_p,
    ]
    lib.frs_vec_env_snapshot_world.restype = c_int

    return lib


def _extract_region_dense(region: Any) -> Tuple[int, int, Sequence[int]]:
    if not hasattr(region, "width") or not hasattr(region, "height"):
        raise TypeError("external_region must expose .width and .height")
    width = int(region.width)
    height = int(region.height)
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid external_region dimensions {width}x{height}")
    if hasattr(region, "flags"):
        flags = region.flags
        if len(flags) != width * height:
            raise ValueError(
                f"external_region.flags length {len(flags)} != width*height ({width * height})"
            )
        return width, height, flags
    if hasattr(region, "get_flags"):
        dense = [0] * (width * height)
        for x in range(width):
            base = x * height
            for y in range(height):
                dense[base + y] = int(region.get_flags(x, y)) & 0xFFFFFFFF
        return width, height, dense
    raise TypeError("external_region must expose .flags or .get_flags(x, y)")


def _pack_float32_flat(values: Any, expected_len: int, label: str) -> ctypes.Array:
    if isinstance(values, ctypes.Array) and values._type_ is ctypes.c_float:
        if len(values) != expected_len:
            raise ValueError(f"Expected {expected_len} floats for {label}, got {len(values)}")
        return values

    flat: List[float] = []
    if hasattr(values, "reshape") and hasattr(values, "tolist"):
        flat = [float(v) for v in values.reshape(-1).tolist()]
    else:
        for item in values:
            if isinstance(item, (list, tuple)):
                for sub in item:
                    flat.append(float(sub))
            else:
                flat.append(float(item))
    if len(flat) != expected_len:
        raise ValueError(f"Expected {expected_len} floats for {label}, got {len(flat)}")
    return (ctypes.c_float * expected_len)(*flat)


class OSRSVecEnv:
    """GIL-free pthreads vectorized OSRS environment backed by C11 `frs_vec_env_t`.

    Allocates reusable contiguous ctypes buffers (`float32` obs/rewards, `uint8` dones/masks,
    `int32` actions) that interoperate zero-copy with NumPy (`np.ctypeslib.as_array`)
    and PyTorch (`torch.from_numpy`) when installed, while requiring zero third-party deps.
    """

    def __init__(
        self,
        num_envs: int,
        *,
        num_threads: Optional[int] = None,
        share_colmap: bool = True,
        max_ticks_per_episode: int = 250,
        base_seed: int = 42,
        enable_npc_wander: bool = True,
        map_width: int = 64,
        map_height: int = 64,
        npcs_per_env: int = 4,
        external_region: Optional[Any] = None,
        shlib_path: Optional[Path] = None,
    ) -> None:
        self._handle: Any = None
        self._owned_ext_colmap: Any = None
        self._lib: Any = None
        if num_envs <= 0:
            raise ValueError("num_envs must be positive")
        self._lib = _load_vec_lib(shlib_path)
        self.num_envs = int(num_envs)
        self.num_threads = int(num_threads or os.cpu_count() or 1)
        self.obs_dim = FRS_VEC_OBS_DIM
        self.npcs_per_env = max(1, int(npcs_per_env))

        cfg = self._lib.frs_vec_config_default(self.num_envs)
        cfg.num_threads = self.num_threads
        cfg.max_ticks_per_episode = int(max_ticks_per_episode)
        cfg.base_seed = int(base_seed)
        cfg.share_colmap = 1 if share_colmap else 0
        cfg.enable_npc_wander = 1 if enable_npc_wander else 0
        cfg.map_width = int(map_width)
        cfg.map_height = int(map_height)
        cfg.npcs_per_env = self.npcs_per_env

        ext_colmap_ptr: Any = None
        if external_region is not None:
            rw, rh, flags = _extract_region_dense(external_region)
            colmap_ptr = self._lib.frs_colmap_create(rw, rh)
            if not colmap_ptr:
                raise MemoryError(f"frs_colmap_create({rw}, {rh}) failed")
            try:
                packed = array.array("I", (int(f) & 0xFFFFFFFF for f in flags))
                if packed.itemsize == 4:
                    c_flags = (ctypes.c_uint32 * len(packed)).from_buffer(packed)
                else:
                    c_flags = (ctypes.c_uint32 * len(flags))(
                        *(int(f) & 0xFFFFFFFF for f in flags)
                    )
                rc = self._lib.frs_colmap_load_dense(colmap_ptr, c_flags, len(flags))
                if rc != 0:
                    raise RuntimeError(f"frs_colmap_load_dense failed with status {rc}")
            except Exception:
                self._lib.frs_colmap_destroy(colmap_ptr)
                raise
            self._owned_ext_colmap = colmap_ptr
            ext_colmap_ptr = colmap_ptr
            cfg.map_width = rw
            cfg.map_height = rh
            cfg.share_colmap = 1

        self.map_width = int(cfg.map_width)
        self.map_height = int(cfg.map_height)

        self._handle = self._lib.frs_vec_env_create(ctypes.byref(cfg), ext_colmap_ptr)
        if not self._handle:
            if self._owned_ext_colmap:
                self._lib.frs_colmap_destroy(self._owned_ext_colmap)
                self._owned_ext_colmap = None
            raise MemoryError(f"frs_vec_env_create failed for num_envs={num_envs}")

        self._actions_buf = (ctypes.c_int32 * self.num_envs)()
        self._obs_buf = (ctypes.c_float * (self.num_envs * self.obs_dim))()
        self._rewards_buf = (ctypes.c_float * self.num_envs)()
        self._dones_buf = (ctypes.c_uint8 * self.num_envs)()
        self._masks_buf = (ctypes.c_uint8 * (self.num_envs * ACT_COUNT))()

    @classmethod
    def from_region(
        cls,
        region: Any,
        num_envs: int = 1,
        **kwargs: Any,
    ) -> "OSRSVecEnv":
        """Create a shared-map vectorized environment over a 2D RegionData / TileMap."""
        kwargs.pop("external_region", None)
        kwargs.setdefault("share_colmap", True)
        return cls(num_envs, external_region=region, **kwargs)

    @property
    def uses_shared_colmap(self) -> bool:
        return bool(self._lib.frs_vec_env_uses_shared_colmap(self._handle))

    @property
    def memory_bytes(self) -> int:
        return int(self._lib.frs_vec_env_memory_bytes(self._handle))

    def reset(self, base_seed: int = 42) -> ctypes.Array:
        rc = self._lib.frs_vec_env_reset(self._handle, int(base_seed), self._obs_buf)
        if rc != 0:
            raise RuntimeError(f"frs_vec_env_reset failed with status {rc}")
        return self._obs_buf

    def step(
        self,
        actions: Optional[Sequence[int]] = None,
        *,
        steps: int = 1,
        num_threads: Optional[int] = None,
    ) -> Tuple[ctypes.Array, ctypes.Array, ctypes.Array]:
        if actions is not None:
            if isinstance(actions, ctypes.Array) and len(actions) == self.num_envs:
                act_ptr: Any = actions
            elif (
                hasattr(actions, "ctypes")
                and hasattr(actions, "dtype")
                and hasattr(actions, "flags")
                and getattr(actions, "ndim", 0) == 1
                and len(actions) == self.num_envs
                and str(actions.dtype) == "int32"
                and getattr(actions.flags, "c_contiguous", False)
            ):
                act_ptr = actions.ctypes.data_as(ctypes.POINTER(ctypes.c_int32))
            else:
                if len(actions) != self.num_envs:
                    raise ValueError(f"Expected {self.num_envs} actions, got {len(actions)}")
                for i, a in enumerate(actions):
                    self._actions_buf[i] = int(a)
                act_ptr = self._actions_buf
        else:
            act_ptr = self._actions_buf

        threads = int(num_threads if num_threads is not None else self.num_threads)
        if steps == 1:
            rc = self._lib.frs_vec_env_step(
                self._handle,
                act_ptr,
                self._obs_buf,
                self._rewards_buf,
                self._dones_buf,
                threads,
            )
        else:
            rc = self._lib.frs_vec_env_step_n(
                self._handle,
                act_ptr,
                int(steps),
                self._obs_buf,
                self._rewards_buf,
                self._dones_buf,
                threads,
            )
        if rc != 0:
            raise RuntimeError(f"frs_vec_env_step failed with status {rc}")
        return self._obs_buf, self._rewards_buf, self._dones_buf

    def action_masks(self) -> ctypes.Array:
        """Populate and return reusable contiguous `uint8[num_envs * ACT_COUNT]` action masks."""
        rc = self._lib.frs_vec_env_get_action_masks(self._handle, self._masks_buf)
        if rc != 0:
            raise RuntimeError(f"frs_vec_env_get_action_masks failed with status {rc}")
        return self._masks_buf

    def obs_numpy(self) -> Any:
        """Zero-copy NumPy `float32[num_envs, FRS_VEC_OBS_DIM]` view over `_obs_buf`."""
        np = _require_numpy()
        return np.ctypeslib.as_array(self._obs_buf).reshape(self.num_envs, self.obs_dim)

    def actions_numpy(self) -> Any:
        """Zero-copy NumPy `int32[num_envs]` view over `_actions_buf`."""
        np = _require_numpy()
        return np.ctypeslib.as_array(self._actions_buf)

    def rewards_numpy(self) -> Any:
        """Zero-copy NumPy `float32[num_envs]` view over `_rewards_buf`."""
        np = _require_numpy()
        return np.ctypeslib.as_array(self._rewards_buf)

    def dones_numpy(self) -> Any:
        """Zero-copy NumPy `uint8[num_envs]` view over `_dones_buf`."""
        np = _require_numpy()
        return np.ctypeslib.as_array(self._dones_buf)

    def action_masks_numpy(self, *, refresh: bool = True) -> Any:
        """Zero-copy NumPy `uint8[num_envs, ACT_COUNT]` view over `_masks_buf`."""
        np = _require_numpy()
        if refresh:
            self.action_masks()
        return np.ctypeslib.as_array(self._masks_buf).reshape(self.num_envs, ACT_COUNT)

    def rollout_linear_policy(
        self,
        weights: Any,
        bias: Any,
        horizon: int,
        num_threads: Optional[int] = None,
        *,
        record_obs: bool = True,
        record_actions: bool = True,
        record_rewards: bool = True,
        record_dones: bool = True,
    ) -> Dict[str, Any]:
        """Run a full `[horizon, num_envs]` masked linear-policy rollout inside C11 pthreads."""
        h = int(horizon)
        if h <= 0:
            raise ValueError("horizon must be positive")
        c_weights = _pack_float32_flat(weights, ACT_COUNT * self.obs_dim, "weights")
        c_bias = _pack_float32_flat(bias, ACT_COUNT, "bias")

        total = h * self.num_envs
        obs_buf = (ctypes.c_float * (total * self.obs_dim))() if record_obs else None
        act_buf = (ctypes.c_int32 * total)() if record_actions else None
        rew_buf = (ctypes.c_float * total)() if record_rewards else None
        done_buf = (ctypes.c_uint8 * total)() if record_dones else None

        threads = int(num_threads if num_threads is not None else self.num_threads)
        rc = self._lib.frs_vec_env_rollout_linear_policy(
            self._handle,
            c_weights,
            c_bias,
            h,
            obs_buf,
            act_buf,
            rew_buf,
            done_buf,
            threads,
        )
        if rc != 0:
            raise RuntimeError(f"frs_vec_env_rollout_linear_policy failed with status {rc}")

        return {
            "obs": obs_buf,
            "actions": act_buf,
            "rewards": rew_buf,
            "dones": done_buf,
            "horizon": h,
            "num_envs": self.num_envs,
            "obs_dim": self.obs_dim,
        }

    def snapshot_world(self, env_idx: int = 0) -> Dict[str, Any]:
        """Capture structured agent and NPC state for `env_idx` (for replay viewers)."""
        idx = int(env_idx)
        if idx < 0 or idx >= self.num_envs:
            raise IndexError(f"env_idx {idx} out of range [0, {self.num_envs})")

        agent = FrsAgentState()
        max_npcs = max(self.npcs_per_env, 1)
        npcs_arr = (FrsNpcState * max_npcs)()
        npc_count = ctypes.c_uint32(0)

        rc = self._lib.frs_vec_env_snapshot_world(
            self._handle,
            idx,
            ctypes.byref(agent),
            npcs_arr,
            max_npcs,
            ctypes.byref(npc_count),
        )
        if rc != 0:
            raise RuntimeError(f"frs_vec_env_snapshot_world failed with status {rc}")

        xp_total = (
            float(agent.xp_attack)
            + float(agent.xp_strength)
            + float(agent.xp_defence)
            + float(agent.xp_hitpoints)
        )
        agent_dict: Dict[str, Any] = {
            "agent_id": int(agent.agent_id),
            "x": int(agent.pos.x),
            "y": int(agent.pos.y),
            "plane": int(agent.pos.plane),
            "pos": [int(agent.pos.x), int(agent.pos.y), int(agent.pos.plane)],
            "attack_lvl": int(agent.attack_lvl),
            "strength_lvl": int(agent.strength_lvl),
            "defence_lvl": int(agent.defence_lvl),
            "hitpoints_lvl": int(agent.hitpoints_lvl),
            "style": int(agent.style),
            "running": bool(agent.running),
            "target_npc_id": int(agent.target_npc_id),
            "attack_cooldown": int(agent.attack_cooldown),
            "xp_attack": float(agent.xp_attack),
            "xp_strength": float(agent.xp_strength),
            "xp_defence": float(agent.xp_defence),
            "xp_hitpoints": float(agent.xp_hitpoints),
            "xp_total": xp_total,
            "kills": int(agent.kills),
            "inventory_count": int(agent.inventory_count),
        }

        npcs_list: List[Dict[str, Any]] = []
        for k in range(int(npc_count.value)):
            n = npcs_arr[k]
            npcs_list.append(
                {
                    "npc_id": int(n.npc_id),
                    "npc_type_id": int(n.spec.npc_type_id),
                    "combat_level": int(n.spec.combat_level),
                    "x": int(n.pos.x),
                    "y": int(n.pos.y),
                    "plane": int(n.pos.plane),
                    "pos": [int(n.pos.x), int(n.pos.y), int(n.pos.plane)],
                    "spawn_x": int(n.spawn_pos.x),
                    "spawn_y": int(n.spawn_pos.y),
                    "hp": int(n.hp),
                    "max_hp": int(n.spec.max_hp),
                    "alive": bool(n.alive),
                    "dying_until_tick": int(n.dying_until_tick),
                    "respawn_tick": int(n.respawn_tick),
                    "last_attacker_id": int(n.last_attacker_id),
                }
            )

        return {
            "env_idx": idx,
            "agent": agent_dict,
            "npcs": npcs_list,
        }

    def set_constant_action(self, action: int) -> None:
        a = int(action)
        for i in range(self.num_envs):
            self._actions_buf[i] = a

    def close(self) -> None:
        lib = getattr(self, "_lib", None)
        if getattr(self, "_handle", None) and lib is not None:
            lib.frs_vec_env_destroy(self._handle)
            self._handle = None
        if getattr(self, "_owned_ext_colmap", None) and lib is not None:
            lib.frs_colmap_destroy(self._owned_ext_colmap)
            self._owned_ext_colmap = None

    def __enter__(self) -> "OSRSVecEnv":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()
