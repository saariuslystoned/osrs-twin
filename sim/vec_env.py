"""Batched GIL-free C11 vectorized OSRS environment (`OSRSVecEnv`).

Wraps `frs_vec_env_*` from `build/libfreerunescape.frslib` via `ctypes` so RL loops
(PyTorch / JAX / NumPy / pure stdlib) can step 1,000–100,000+ concurrent worlds in
a single POSIX pthreads C11 call sharing one read-only 32-bit `CollisionMap`.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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

_DEFAULT_SHLIB_PATH = (
    Path(__file__).resolve().parent.parent / "build" / "libfreerunescape.frslib"
)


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
    c_u64 = ctypes.c_uint64
    c_i32_p = ctypes.POINTER(ctypes.c_int32)
    c_f32_p = ctypes.POINTER(ctypes.c_float)
    c_u8_p = ctypes.POINTER(ctypes.c_uint8)
    c_int = ctypes.c_int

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

    return lib


class OSRSVecEnv:
    """GIL-free pthreads vectorized OSRS environment backed by C11 `frs_vec_env_t`.

    Allocates reusable contiguous ctypes buffers (`float32` obs/rewards, `uint8` dones,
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
        shlib_path: Optional[Path] = None,
    ) -> None:
        if num_envs <= 0:
            raise ValueError("num_envs must be positive")
        self._lib = _load_vec_lib(shlib_path)
        self.num_envs = int(num_envs)
        self.num_threads = int(num_threads or os.cpu_count() or 1)
        self.obs_dim = FRS_VEC_OBS_DIM

        cfg = self._lib.frs_vec_config_default(self.num_envs)
        cfg.num_threads = self.num_threads
        cfg.max_ticks_per_episode = int(max_ticks_per_episode)
        cfg.base_seed = int(base_seed)
        cfg.share_colmap = 1 if share_colmap else 0
        cfg.enable_npc_wander = 1 if enable_npc_wander else 0
        cfg.map_width = int(map_width)
        cfg.map_height = int(map_height)
        cfg.npcs_per_env = int(npcs_per_env)

        self._handle = self._lib.frs_vec_env_create(ctypes.byref(cfg), None)
        if not self._handle:
            raise MemoryError(f"frs_vec_env_create failed for num_envs={num_envs}")

        self._actions_buf = (ctypes.c_int32 * self.num_envs)()
        self._obs_buf = (ctypes.c_float * (self.num_envs * self.obs_dim))()
        self._rewards_buf = (ctypes.c_float * self.num_envs)()
        self._dones_buf = (ctypes.c_uint8 * self.num_envs)()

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
                act_ptr = actions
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

    def set_constant_action(self, action: int) -> None:
        a = int(action)
        for i in range(self.num_envs):
            self._actions_buf[i] = a

    def close(self) -> None:
        if getattr(self, "_handle", None):
            self._lib.frs_vec_env_destroy(self._handle)
            self._handle = None

    def __enter__(self) -> "OSRSVecEnv":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()
