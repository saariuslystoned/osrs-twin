"""Vectorized PPO & GRPO reinforcement learning trainer over C11 `OSRSVecEnv`.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Supports three automatic compute backends:
  - ``torch``:  2-layer MLP Actor-Critic (12 -> 32 -> 10) with Adam, legal action
                masking, zero-copy ctypes -> NumPy -> PyTorch buffers, and smart
                CPU/MPS/CUDA device selection.
  - ``numpy``:  Vectorized 2-layer MLP Actor-Critic with Adam, legal action
                masking, and zero-copy ctypes -> NumPy buffers.
  - ``stdlib``: Zero-dependency pure-Python softmax linear policy with Adam,
                PPO-clip / GRPO group-relative advantages, and legal action
                masking for bare Python 3.12+ CI environments.

Every backend exports to the identical portable ``freerunescape.policy.v1`` JSON
checkpoint format (``TrainedPolicy``) which executes deterministically in pure
stdlib with zero third-party dependencies.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import random
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .region_loader import RegionData, load_region_from_sqlite
from .vec_env import (
    ACT_ATTACK_NEAREST,
    ACT_COUNT,
    ACT_NOOP,
    FRS_VEC_OBS_DIM,
    OSRSVecEnv,
)

POLICY_SCHEMA_VERSION = "freerunescape.policy.v1"
VERDICT_SCHEMA_VERSION = "freerunescape.twin.v1"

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

_MASK_NEG_INF = -1.0e9
_OSRS_TICK_SEC = 0.6


# =============================================================================
# Canonical Observation Normalization (shared across stdlib, NumPy, PyTorch)
# =============================================================================


def _clamp(v: float, lo: float, hi: float) -> float:
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def normalize_obs_row(obs: Sequence[float]) -> List[float]:
    """Scale a 12-dim C11 `frs_vec_env` observation row into `[-1, 1]`/`[0, 1]`.

    Input layout from `src/frs_vec_env.c`:
      0: ag.pos.x           1: ag.pos.y           2: attack_cooldown
      3: xp_total           4: kills              5: nearest_dx
      6: nearest_dy         7: nearest_hp         8: nearest_alive (0/1)
      9: in_los (0/1)      10: tick_frac         11: alive_count

    Output features (12 floats, strictly bounded in `[-1, 1]`):
      0: (x - 32) / 32     1: (y - 32) / 32       2: cd / 4
      3: melee_adjacent (1 iff alive and |dx|+|dy| <= 1)
      4: proximity (1 / (1 + |dx| + |dy|) iff alive else 0)
      5: dx / 16           6: dy / 16             7: hp / 10
      8: alive             9: los                10: tick_frac
     11: alive_cnt / 4
    """
    if len(obs) < FRS_VEC_OBS_DIM:
        raise ValueError(f"Expected observation of length >= {FRS_VEC_OBS_DIM}, got {len(obs)}")

    x = float(obs[0])
    y = float(obs[1])
    cd = float(obs[2])
    dx = float(obs[5])
    dy = float(obs[6])
    hp = float(obs[7])
    alive = 1.0 if float(obs[8]) > 0.5 else 0.0
    los = _clamp(float(obs[9]), 0.0, 1.0)
    tick_frac = _clamp(float(obs[10]), 0.0, 1.0)
    alive_cnt = _clamp(float(obs[11]) / 4.0, 0.0, 1.0)

    dist = abs(dx) + abs(dy)
    melee_adj = 1.0 if (alive > 0.5 and dist <= 1.0) else 0.0
    proximity = (1.0 / (1.0 + dist)) if alive > 0.5 else 0.0

    return [
        _clamp((x - 32.0) / 32.0, -1.0, 1.0),
        _clamp((y - 32.0) / 32.0, -1.0, 1.0),
        _clamp(cd / 4.0, 0.0, 1.0),
        melee_adj,
        proximity,
        _clamp(dx / 16.0, -1.0, 1.0),
        _clamp(dy / 16.0, -1.0, 1.0),
        _clamp(hp / 10.0, 0.0, 1.0),
        alive,
        los,
        tick_frac,
        alive_cnt,
    ]


def _normalize_obs_numpy(obs_2d: Any) -> Any:
    """Vectorized NumPy equivalent of `normalize_obs_row` for `[N, 12]` float32."""
    import numpy as np

    obs = np.asarray(obs_2d, dtype=np.float32)
    out = np.empty_like(obs, dtype=np.float32)

    dx = obs[:, 5]
    dy = obs[:, 6]
    alive_bool = obs[:, 8] > 0.5
    alive = alive_bool.astype(np.float32)
    dist = np.abs(dx) + np.abs(dy)

    out[:, 0] = np.clip((obs[:, 0] - 32.0) * (1.0 / 32.0), -1.0, 1.0)
    out[:, 1] = np.clip((obs[:, 1] - 32.0) * (1.0 / 32.0), -1.0, 1.0)
    out[:, 2] = np.clip(obs[:, 2] * 0.25, 0.0, 1.0)
    out[:, 3] = (alive_bool & (dist <= 1.0)).astype(np.float32)
    out[:, 4] = np.where(alive_bool, 1.0 / (1.0 + dist), 0.0).astype(np.float32)
    out[:, 5] = np.clip(dx * (1.0 / 16.0), -1.0, 1.0)
    out[:, 6] = np.clip(dy * (1.0 / 16.0), -1.0, 1.0)
    out[:, 7] = np.clip(obs[:, 7] * 0.1, 0.0, 1.0)
    out[:, 8] = alive
    out[:, 9] = np.clip(obs[:, 9], 0.0, 1.0)
    out[:, 10] = np.clip(obs[:, 10], 0.0, 1.0)
    out[:, 11] = np.clip(obs[:, 11] * 0.25, 0.0, 1.0)
    return out


# =============================================================================
# Portable Policy Checkpoint (`freerunescape.policy.v1`)
# =============================================================================


def _masked_softmax_stdlib(
    logits: Sequence[float],
    action_mask: Optional[Sequence[int]] = None,
) -> Tuple[List[float], List[bool]]:
    n = len(logits)
    if action_mask is None:
        legal = [True] * n
    else:
        if len(action_mask) < n:
            raise ValueError(f"action_mask length {len(action_mask)} < {n}")
        legal = [bool(action_mask[i]) for i in range(n)]
        if not any(legal):
            legal[ACT_NOOP] = True

    max_l = -1.0e30
    for i in range(n):
        if legal[i] and logits[i] > max_l:
            max_l = logits[i]

    exps = [0.0] * n
    total = 0.0
    for i in range(n):
        if legal[i]:
            v = math.exp(_clamp(logits[i] - max_l, -60.0, 0.0))
            exps[i] = v
            total += v

    if total <= 0.0:
        cnt = float(sum(1 for flag in legal if flag))
        probs = [(1.0 / cnt) if legal[i] else 0.0 for i in range(n)]
    else:
        inv = 1.0 / total
        probs = [exps[i] * inv if legal[i] else 0.0 for i in range(n)]
    return probs, legal


@dataclass
class TrainedPolicy:
    """Portable, zero-dependency RL policy checkpoint (`freerunescape.policy.v1`).

    Supports:
      - ``arch="linear"``: ``weights={"W": [10][12], "b": [10]}``
      - ``arch="mlp"``:    ``weights={"W1": [H][12], "b1": [H], "W2": [10][H], "b2": [10]}``
                           with ``tanh`` hidden activation.
    """

    arch: str
    weights: Dict[str, Any]
    obs_dim: int = FRS_VEC_OBS_DIM
    act_dim: int = ACT_COUNT
    hidden_dim: int = 0
    algo: str = "ppo"
    backend: str = "stdlib"
    training_history: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    schema_version: str = POLICY_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != POLICY_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported policy schema_version {self.schema_version!r}; "
                f"expected {POLICY_SCHEMA_VERSION!r}"
            )
        if self.arch not in ("linear", "mlp"):
            raise ValueError(f"Unsupported policy arch {self.arch!r}; expected 'linear' or 'mlp'")
        if self.arch == "linear":
            w = self.weights.get("W")
            b = self.weights.get("b")
            if not isinstance(w, list) or len(w) != self.act_dim:
                raise ValueError(f"linear weights['W'] must have {self.act_dim} rows")
            for row in w:
                if len(row) != self.obs_dim:
                    raise ValueError(f"linear weights['W'] rows must have {self.obs_dim} cols")
            if not isinstance(b, list) or len(b) != self.act_dim:
                raise ValueError(f"linear weights['b'] must have length {self.act_dim}")
            self.hidden_dim = 0
        else:
            w1 = self.weights.get("W1")
            b1 = self.weights.get("b1")
            w2 = self.weights.get("W2")
            b2 = self.weights.get("b2")
            if not isinstance(w1, list) or len(w1) == 0:
                raise ValueError("mlp weights['W1'] must be a non-empty 2D list")
            h = len(w1)
            for row in w1:
                if len(row) != self.obs_dim:
                    raise ValueError(f"mlp weights['W1'] rows must have {self.obs_dim} cols")
            if not isinstance(b1, list) or len(b1) != h:
                raise ValueError(f"mlp weights['b1'] must have length {h}")
            if not isinstance(w2, list) or len(w2) != self.act_dim:
                raise ValueError(f"mlp weights['W2'] must have {self.act_dim} rows")
            for row in w2:
                if len(row) != h:
                    raise ValueError(f"mlp weights['W2'] rows must have {h} cols")
            if not isinstance(b2, list) or len(b2) != self.act_dim:
                raise ValueError(f"mlp weights['b2'] must have length {self.act_dim}")
            self.hidden_dim = h

    def forward_logits(self, features: Sequence[float]) -> List[float]:
        """Evaluate raw unmasked logits on already-normalized 12-dim features."""
        if self.arch == "linear":
            W = self.weights["W"]
            b = self.weights["b"]
            d = self.obs_dim
            out: List[float] = [0.0] * self.act_dim
            for a in range(self.act_dim):
                row = W[a]
                acc = float(b[a])
                for j in range(d):
                    acc += float(row[j]) * float(features[j])
                out[a] = acc
            return out

        W1 = self.weights["W1"]
        b1 = self.weights["b1"]
        W2 = self.weights["W2"]
        b2 = self.weights["b2"]
        h_dim = self.hidden_dim
        d = self.obs_dim
        tanh = math.tanh
        hidden = [0.0] * h_dim
        for i in range(h_dim):
            row = W1[i]
            acc = float(b1[i])
            for j in range(d):
                acc += float(row[j]) * float(features[j])
            hidden[i] = tanh(acc)

        out = [0.0] * self.act_dim
        for a in range(self.act_dim):
            row = W2[a]
            acc = float(b2[a])
            for i in range(h_dim):
                acc += float(row[i]) * hidden[i]
            out[a] = acc
        return out

    def act(
        self,
        obs_row: Sequence[float],
        action_mask: Optional[Sequence[int]] = None,
        deterministic: bool = True,
        rng: Optional[random.Random] = None,
    ) -> Tuple[int, List[float]]:
        """Select a legal action and masked softmax probabilities in pure stdlib."""
        feats = normalize_obs_row(obs_row)
        logits = self.forward_logits(feats)
        probs, legal = _masked_softmax_stdlib(logits, action_mask)

        if deterministic:
            best_a = -1
            best_l = -1.0e30
            for a in range(self.act_dim):
                if legal[a] and logits[a] > best_l:
                    best_l = logits[a]
                    best_a = a
            if best_a < 0:
                best_a = ACT_NOOP
            return best_a, probs

        r = (rng.random() if rng is not None else random.random())
        cum = 0.0
        last_legal = ACT_NOOP
        for a in range(self.act_dim):
            if legal[a]:
                last_legal = a
                cum += probs[a]
                if r <= cum:
                    return a, probs
        return last_legal, probs

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "arch": self.arch,
            "obs_dim": int(self.obs_dim),
            "act_dim": int(self.act_dim),
            "hidden_dim": int(self.hidden_dim),
            "algo": self.algo,
            "backend": self.backend,
            "action_names": list(ACTION_NAMES),
            "weights": self.weights,
            "training_history": list(self.training_history),
            "metadata": dict(self.metadata),
        }

    def save(self, path: Union[str, Path]) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        return out_path

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TrainedPolicy":
        return cls(
            schema_version=str(data.get("schema_version", "")),
            arch=str(data["arch"]),
            obs_dim=int(data.get("obs_dim", FRS_VEC_OBS_DIM)),
            act_dim=int(data.get("act_dim", ACT_COUNT)),
            hidden_dim=int(data.get("hidden_dim", 0)),
            algo=str(data.get("algo", "ppo")),
            backend=str(data.get("backend", "stdlib")),
            weights=dict(data["weights"]),
            training_history=list(data.get("training_history", [])),
            metadata=dict(data.get("metadata", {})),
        )

    @classmethod
    def load(cls, path: Union[str, Path]) -> "TrainedPolicy":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)


# =============================================================================
# Backend & Device Selection
# =============================================================================


def _has_numpy() -> bool:
    try:
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


def _has_torch() -> bool:
    try:
        import numpy  # noqa: F401
        import torch  # noqa: F401
        return True
    except ImportError:
        return False


def select_backend(requested: str = "auto") -> str:
    """Resolve RL training backend: ``'torch'``, ``'numpy'``, or ``'stdlib'``."""
    req = str(requested).strip().lower()
    if req == "auto":
        if _has_torch():
            return "torch"
        if _has_numpy():
            return "numpy"
        return "stdlib"
    if req == "torch":
        if not _has_torch():
            raise ImportError("PyTorch (and NumPy) required for backend='torch'")
        return "torch"
    if req == "numpy":
        if not _has_numpy():
            raise ImportError("NumPy required for backend='numpy'")
        return "numpy"
    if req == "stdlib":
        return "stdlib"
    raise ValueError(f"Unknown backend {requested!r}; expected auto|torch|numpy|stdlib")


def select_torch_device(num_envs: int, device: Optional[str] = None) -> str:
    """Select PyTorch device: CPU for small batches (<512), MPS/CUDA for >=512."""
    import torch

    if device is not None:
        return str(device)
    if num_envs >= 512:
        if torch.cuda.is_available():
            return "cuda"
        mps = getattr(torch.backends, "mps", None)
        if mps is not None and mps.is_available():
            return "mps"
    return "cpu"


# =============================================================================
# Environment Helpers (graceful compatibility with v0.4 OSRSVecEnv extensions)
# =============================================================================


def _create_vec_env(
    num_envs: int,
    *,
    base_seed: int,
    max_ticks_per_episode: int = 250,
    num_threads: Optional[int] = None,
    region: Optional[RegionData] = None,
) -> OSRSVecEnv:
    if region is not None and hasattr(OSRSVecEnv, "from_region"):
        return OSRSVecEnv.from_region(
            region,
            num_envs=num_envs,
            base_seed=base_seed,
            max_ticks_per_episode=max_ticks_per_episode,
            num_threads=num_threads,
        )
    kwargs: Dict[str, Any] = {
        "num_envs": num_envs,
        "base_seed": base_seed,
        "max_ticks_per_episode": max_ticks_per_episode,
        "num_threads": num_threads,
    }
    if region is not None:
        kwargs["map_width"] = region.width
        kwargs["map_height"] = region.height
    return OSRSVecEnv(**kwargs)


def _get_action_masks_flat(env: OSRSVecEnv, obs_buf: Any) -> Sequence[int]:
    """Return flat `[num_envs * ACT_COUNT]` uint8 action mask buffer."""
    if hasattr(env, "action_masks"):
        return env.action_masks()
    n = env.num_envs
    masks = [1] * (n * ACT_COUNT)
    for i in range(n):
        if obs_buf[i * FRS_VEC_OBS_DIM + 8] <= 0.5:
            masks[i * ACT_COUNT + ACT_ATTACK_NEAREST] = 0
    return masks


def _get_zero_copy_numpy_views(env: OSRSVecEnv) -> Tuple[Any, Any, Any, Any]:
    """Return zero-copy `(obs, actions, rewards, dones)` NumPy views over ctypes buffers."""
    import numpy as np

    obs = (
        env.obs_numpy()
        if hasattr(env, "obs_numpy")
        else np.ctypeslib.as_array(env._obs_buf).reshape(env.num_envs, env.obs_dim)
    )
    actions = (
        env.actions_numpy()
        if hasattr(env, "actions_numpy")
        else np.ctypeslib.as_array(env._actions_buf)
    )
    rewards = (
        env.rewards_numpy()
        if hasattr(env, "rewards_numpy")
        else np.ctypeslib.as_array(env._rewards_buf)
    )
    dones = (
        env.dones_numpy()
        if hasattr(env, "dones_numpy")
        else np.ctypeslib.as_array(env._dones_buf)
    )
    return obs, actions, rewards, dones


def _get_action_masks_numpy(env: OSRSVecEnv, obs_np: Any) -> Any:
    """Return `[num_envs, ACT_COUNT]` uint8 action mask view via C11 `action_masks_numpy()`."""
    import numpy as np

    if hasattr(env, "action_masks_numpy"):
        return env.action_masks_numpy()
    if hasattr(env, "action_masks"):
        raw = env.action_masks()
        return np.ctypeslib.as_array(raw).reshape(env.num_envs, ACT_COUNT)
    masks = np.ones((env.num_envs, ACT_COUNT), dtype=np.uint8)
    masks[:, ACT_ATTACK_NEAREST] = (obs_np[:, 8] > 0.5).astype(np.uint8)
    return masks


# =============================================================================
# Deterministic Policy Evaluator (pure stdlib, verifies legal masks)
# =============================================================================


def evaluate_policy(
    policy: TrainedPolicy,
    *,
    num_envs: int = 16,
    eval_ticks: int = 64,
    seed: int = 1000,
    region: Optional[RegionData] = None,
    num_threads: Optional[int] = None,
) -> Dict[str, Any]:
    """Evaluate a `TrainedPolicy` deterministically using pure-stdlib `policy.act`."""
    env = _create_vec_env(
        num_envs=num_envs,
        base_seed=seed,
        max_ticks_per_episode=max(eval_ticks + 16, 128),
        num_threads=num_threads,
        region=region,
    )
    try:
        obs_buf = env.reset(base_seed=seed)
        total_rewards = [0.0] * num_envs
        max_kills = [0.0] * num_envs
        actions = (ctypes.c_int32 * num_envs)()
        mask_violations = 0

        for _ in range(eval_ticks):
            masks = _get_action_masks_flat(env, obs_buf)
            for i in range(num_envs):
                o_off = i * FRS_VEC_OBS_DIM
                m_off = i * ACT_COUNT
                obs_row = [obs_buf[o_off + j] for j in range(FRS_VEC_OBS_DIM)]
                mask_row = [masks[m_off + a] for a in range(ACT_COUNT)]
                act, _ = policy.act(obs_row, action_mask=mask_row, deterministic=True)
                if mask_row[act] == 0:
                    mask_violations += 1
                actions[i] = act

            obs_buf, rew_buf, _ = env.step(actions, steps=1)
            for i in range(num_envs):
                total_rewards[i] += float(rew_buf[i])
                k = float(obs_buf[i * FRS_VEC_OBS_DIM + 4])
                if k > max_kills[i]:
                    max_kills[i] = k

        mean_reward = sum(total_rewards) / float(num_envs)
        mean_kills = sum(max_kills) / float(num_envs)
        return {
            "mean_reward": mean_reward,
            "mean_kills": mean_kills,
            "mask_violations": mask_violations,
            "eval_envs": num_envs,
            "eval_ticks": eval_ticks,
        }
    finally:
        env.close()


# =============================================================================
# Backend 1: Pure-Stdlib PPO & GRPO (zero third-party dependencies, <1s CI)
# =============================================================================


def _compute_grpo_advantages_flat(
    rewards_flat: List[float],
    dones_flat: List[int],
    horizon: int,
    num_envs: int,
    gamma: float = 0.99,
) -> List[float]:
    """Group-Relative Policy Optimization (critic-free) advantages over `[H, N]` rollouts.

    Computes discounted return-to-go per rollout step and normalizes relative to
    sibling trajectories in each group of size `G = min(8, num_envs)`.
    """
    rtg = [0.0] * (horizon * num_envs)
    for i in range(num_envs):
        running = 0.0
        for t in range(horizon - 1, -1, -1):
            idx = t * num_envs + i
            if dones_flat[idx]:
                running = 0.0
            running = rewards_flat[idx] + gamma * running
            rtg[idx] = running

    # Trajectory total return at t=0 plus discounted return-to-go blended for clean
    # credit assignment across multi-tick delayed hitsplat/death rewards.
    group_size = 8 if num_envs >= 8 else num_envs
    num_groups = (num_envs + group_size - 1) // group_size
    adv = [0.0] * (horizon * num_envs)

    for t in range(horizon):
        row_off = t * num_envs
        # Batch fallback stats in case a small group has zero variance
        b_mean = sum(rtg[row_off + i] for i in range(num_envs)) / float(num_envs)
        b_var = sum((rtg[row_off + i] - b_mean) ** 2 for i in range(num_envs)) / float(num_envs)
        b_std = math.sqrt(b_var)

        for g in range(num_groups):
            start = g * group_size
            end = min(start + group_size, num_envs)
            cnt = float(end - start)
            g_mean = sum(rtg[row_off + i] for i in range(start, end)) / cnt
            g_var = sum((rtg[row_off + i] - g_mean) ** 2 for i in range(start, end)) / cnt
            g_std = math.sqrt(g_var)
            if g_std > 1e-6:
                inv = 1.0 / (g_std + 1e-8)
                for i in range(start, end):
                    adv[row_off + i] = (rtg[row_off + i] - g_mean) * inv
            elif b_std > 1e-6:
                inv = 1.0 / (b_std + 1e-8)
                for i in range(start, end):
                    adv[row_off + i] = (rtg[row_off + i] - b_mean) * inv
            else:
                for i in range(start, end):
                    adv[row_off + i] = 0.0

    # Global standardization across the rollout batch
    n_tot = float(horizon * num_envs)
    mean_a = sum(adv) / n_tot
    var_a = sum((a - mean_a) ** 2 for a in adv) / n_tot
    std_a = math.sqrt(var_a) + 1e-8
    return [(a - mean_a) / std_a for a in adv]


def _train_stdlib(
    env: OSRSVecEnv,
    *,
    algo: str,
    updates: int,
    horizon: int,
    lr: float,
    seed: int,
) -> Tuple[TrainedPolicy, List[Dict[str, Any]], int]:
    """Fast pure-Python PPO / GRPO over `OSRSVecEnv` with Adam + legal masking."""
    rng = random.Random(seed)
    n_envs = env.num_envs
    d = FRS_VEC_OBS_DIM
    k = ACT_COUNT

    # Linear actor: zero init -> exact uniform initial policy (deterministic eval = NOOP)
    W = [[0.0] * d for _ in range(k)]
    b = [0.0] * k
    # Adam moments for actor
    mW = [[0.0] * d for _ in range(k)]
    vW = [[0.0] * d for _ in range(k)]
    mb = [0.0] * k
    vb = [0.0] * k

    # Linear critic for PPO GAE
    Vw = [0.0] * d
    Vb = 0.0
    mVw = [0.0] * d
    vVw = [0.0] * d
    mVb = 0.0
    vVb = 0.0

    gamma = 0.99
    gae_lam = 0.95
    clip_eps = 0.2
    ent_coef = 0.01
    beta1 = 0.9
    beta2 = 0.999
    adam_eps = 1e-8
    adam_step = 0
    epochs = 2
    eff_lr = float(lr)

    obs_buf = env.reset(base_seed=seed)
    actions_buf = (ctypes.c_int32 * n_envs)()
    history: List[Dict[str, Any]] = []
    total_steps = 0

    exp = math.exp
    log = math.log
    sqrt = math.sqrt

    def _norm_inline(buf: Any, off: int) -> List[float]:
        x = buf[off]
        y = buf[off + 1]
        cd = buf[off + 2]
        dx = buf[off + 5]
        dy = buf[off + 6]
        hp = buf[off + 7]
        alive = 1.0 if buf[off + 8] > 0.5 else 0.0
        los = buf[off + 9]
        tf = buf[off + 10]
        ac = buf[off + 11]
        dist = (dx if dx >= 0.0 else -dx) + (dy if dy >= 0.0 else -dy)
        f0 = (x - 32.0) * 0.03125
        f0 = -1.0 if f0 < -1.0 else (1.0 if f0 > 1.0 else f0)
        f1 = (y - 32.0) * 0.03125
        f1 = -1.0 if f1 < -1.0 else (1.0 if f1 > 1.0 else f1)
        f2 = cd * 0.25
        f2 = 0.0 if f2 < 0.0 else (1.0 if f2 > 1.0 else f2)
        f3 = 1.0 if (alive > 0.5 and dist <= 1.0) else 0.0
        f4 = (1.0 / (1.0 + dist)) if alive > 0.5 else 0.0
        f5 = dx * 0.0625
        f5 = -1.0 if f5 < -1.0 else (1.0 if f5 > 1.0 else f5)
        f6 = dy * 0.0625
        f6 = -1.0 if f6 < -1.0 else (1.0 if f6 > 1.0 else f6)
        f7 = hp * 0.1
        f7 = 0.0 if f7 < 0.0 else (1.0 if f7 > 1.0 else f7)
        f9 = 0.0 if los < 0.0 else (1.0 if los > 1.0 else los)
        f10 = 0.0 if tf < 0.0 else (1.0 if tf > 1.0 else tf)
        f11 = ac * 0.25
        f11 = 0.0 if f11 < 0.0 else (1.0 if f11 > 1.0 else f11)
        return [f0, f1, f2, f3, f4, f5, f6, f7, alive, f9, f10, f11]

    for upd in range(updates):
        batch_n = horizon * n_envs
        feat_traj: List[List[float]] = [None] * batch_n  # type: ignore[list-item]
        mask_traj: List[List[int]] = [None] * batch_n  # type: ignore[list-item]
        act_traj = [0] * batch_n
        old_logp_traj = [0.0] * batch_n
        rew_traj = [0.0] * batch_n
        done_traj = [0] * batch_n
        val_traj = [0.0] * batch_n

        rollout_rew_sum = 0.0
        for t in range(horizon):
            masks = _get_action_masks_flat(env, obs_buf)
            t_off = t * n_envs
            for i in range(n_envs):
                f = _norm_inline(obs_buf, i * d)
                m_off = i * k
                m_row = [1 if masks[m_off + a] else 0 for a in range(k)]
                if not any(m_row):
                    m_row[ACT_NOOP] = 1

                # Forward logits
                logits = [0.0] * k
                max_l = -1.0e30
                for a in range(k):
                    if m_row[a]:
                        wa = W[a]
                        s = (
                            b[a]
                            + wa[0] * f[0] + wa[1] * f[1] + wa[2] * f[2] + wa[3] * f[3]
                            + wa[4] * f[4] + wa[5] * f[5] + wa[6] * f[6] + wa[7] * f[7]
                            + wa[8] * f[8] + wa[9] * f[9] + wa[10] * f[10] + wa[11] * f[11]
                        )
                        logits[a] = s
                        if s > max_l:
                            max_l = s

                exps = [0.0] * k
                z = 0.0
                for a in range(k):
                    if m_row[a]:
                        dl = logits[a] - max_l
                        e = exp(-60.0 if dl < -60.0 else dl)
                        exps[a] = e
                        z += e
                inv_z = 1.0 / z
                r = rng.random()
                cum = 0.0
                chosen = ACT_NOOP
                for a in range(k):
                    if m_row[a]:
                        chosen = a
                        cum += exps[a] * inv_z
                        if r <= cum:
                            break
                chosen_p = exps[chosen] * inv_z

                idx = t_off + i
                feat_traj[idx] = f
                mask_traj[idx] = m_row
                act_traj[idx] = chosen
                old_logp_traj[idx] = log(chosen_p if chosen_p > 1e-12 else 1e-12)
                if algo == "ppo":
                    val_traj[idx] = (
                        Vb
                        + Vw[0] * f[0] + Vw[1] * f[1] + Vw[2] * f[2] + Vw[3] * f[3]
                        + Vw[4] * f[4] + Vw[5] * f[5] + Vw[6] * f[6] + Vw[7] * f[7]
                        + Vw[8] * f[8] + Vw[9] * f[9] + Vw[10] * f[10] + Vw[11] * f[11]
                    )
                actions_buf[i] = chosen

            obs_buf, rew_buf, done_buf = env.step(actions_buf, steps=1)
            for i in range(n_envs):
                rw = float(rew_buf[i])
                rew_traj[t_off + i] = rw
                done_traj[t_off + i] = 1 if done_buf[i] else 0
                rollout_rew_sum += rw

        total_steps += batch_n

        # Advantages (GAE for PPO, group-relative returns for GRPO)
        if algo == "grpo":
            adv = _compute_grpo_advantages_flat(rew_traj, done_traj, horizon, n_envs, gamma=gamma)
            ret = [0.0] * batch_n
        else:
            next_vals = [0.0] * n_envs
            for i in range(n_envs):
                f = _norm_inline(obs_buf, i * d)
                next_vals[i] = (
                    Vb
                    + Vw[0] * f[0] + Vw[1] * f[1] + Vw[2] * f[2] + Vw[3] * f[3]
                    + Vw[4] * f[4] + Vw[5] * f[5] + Vw[6] * f[6] + Vw[7] * f[7]
                    + Vw[8] * f[8] + Vw[9] * f[9] + Vw[10] * f[10] + Vw[11] * f[11]
                )
            adv = [0.0] * batch_n
            ret = [0.0] * batch_n
            for i in range(n_envs):
                last_gae = 0.0
                nv = next_vals[i]
                for t in range(horizon - 1, -1, -1):
                    idx = t * n_envs + i
                    non_term = 0.0 if done_traj[idx] else 1.0
                    delta = rew_traj[idx] + gamma * nv * non_term - val_traj[idx]
                    last_gae = delta + gamma * gae_lam * non_term * last_gae
                    adv[idx] = last_gae
                    ret[idx] = last_gae + val_traj[idx]
                    nv = val_traj[idx]
            mean_a = sum(adv) / float(batch_n)
            var_a = sum((a - mean_a) ** 2 for a in adv) / float(batch_n)
            inv_std = 1.0 / (sqrt(var_a) + 1e-8)
            for idx in range(batch_n):
                adv[idx] = (adv[idx] - mean_a) * inv_std

        # Policy (+ critic for PPO) optimization epochs
        inv_n = 1.0 / float(batch_n)
        last_loss = 0.0
        last_ent = 0.0
        for _ in range(epochs):
            gW = [[0.0] * d for _ in range(k)]
            gb = [0.0] * k
            gVw = [0.0] * d
            gVb = 0.0
            loss_sum = 0.0
            ent_sum = 0.0

            for idx in range(batch_n):
                f = feat_traj[idx]
                m_row = mask_traj[idx]
                act = act_traj[idx]
                a_val = adv[idx]

                logits = [0.0] * k
                max_l = -1.0e30
                for a in range(k):
                    if m_row[a]:
                        wa = W[a]
                        s = (
                            b[a]
                            + wa[0] * f[0] + wa[1] * f[1] + wa[2] * f[2] + wa[3] * f[3]
                            + wa[4] * f[4] + wa[5] * f[5] + wa[6] * f[6] + wa[7] * f[7]
                            + wa[8] * f[8] + wa[9] * f[9] + wa[10] * f[10] + wa[11] * f[11]
                        )
                        logits[a] = s
                        if s > max_l:
                            max_l = s

                probs = [0.0] * k
                z = 0.0
                for a in range(k):
                    if m_row[a]:
                        dl = logits[a] - max_l
                        e = exp(-60.0 if dl < -60.0 else dl)
                        probs[a] = e
                        z += e
                inv_z = 1.0 / z
                ent = 0.0
                for a in range(k):
                    if m_row[a]:
                        p = probs[a] * inv_z
                        probs[a] = p
                        if p > 1e-12:
                            ent -= p * log(p)
                ent_sum += ent

                p_act = probs[act] if probs[act] > 1e-12 else 1e-12
                new_logp = log(p_act)
                dlogp = new_logp - old_logp_traj[idx]
                ratio = exp(-20.0 if dlogp < -20.0 else (20.0 if dlogp > 20.0 else dlogp))

                # PPO-clip objective (used by both PPO and GRPO)
                surr1 = ratio * a_val
                clipped = ratio
                if clipped > 1.0 + clip_eps:
                    clipped = 1.0 + clip_eps
                elif clipped < 1.0 - clip_eps:
                    clipped = 1.0 - clip_eps
                surr2 = clipped * a_val
                loss_sum -= surr1 if surr1 < surr2 else surr2

                # d(-min(surr1, surr2))/d(logp): active when unclipped
                active = (
                    (a_val >= 0.0 and ratio <= 1.0 + clip_eps)
                    or (a_val < 0.0 and ratio >= 1.0 - clip_eps)
                )
                coeff = (-ratio * a_val) if active else 0.0

                # Exact gradient of L = L_clip - ent_coef * H(p) w.r.t. logits
                for a in range(k):
                    if not m_row[a]:
                        continue
                    pa = probs[a]
                    d_clip = coeff * ((1.0 if a == act else 0.0) - pa)
                    lp_a = log(pa if pa > 1e-12 else 1e-12)
                    d_ent = ent_coef * pa * (lp_a + ent)
                    dl_a = (d_clip + d_ent) * inv_n
                    gb[a] += dl_a
                    gwa = gW[a]
                    for j in range(d):
                        gwa[j] += dl_a * f[j]

                if algo == "ppo":
                    v_pred = (
                        Vb
                        + Vw[0] * f[0] + Vw[1] * f[1] + Vw[2] * f[2] + Vw[3] * f[3]
                        + Vw[4] * f[4] + Vw[5] * f[5] + Vw[6] * f[6] + Vw[7] * f[7]
                        + Vw[8] * f[8] + Vw[9] * f[9] + Vw[10] * f[10] + Vw[11] * f[11]
                    )
                    dv = (v_pred - ret[idx]) * inv_n
                    gVb += dv
                    for j in range(d):
                        gVw[j] += dv * f[j]

            adam_step += 1
            bc1 = 1.0 - beta1 ** adam_step
            bc2 = 1.0 - beta2 ** adam_step
            step_lr = eff_lr * (1.0 - 0.5 * (upd / float(max(updates, 1))))

            for a in range(k):
                g = gb[a]
                mb[a] = beta1 * mb[a] + (1.0 - beta1) * g
                vb[a] = beta2 * vb[a] + (1.0 - beta2) * g * g
                b[a] -= step_lr * (mb[a] / bc1) / (sqrt(vb[a] / bc2) + adam_eps)

                wa = W[a]
                gwa = gW[a]
                mwa = mW[a]
                vwa = vW[a]
                for j in range(d):
                    gj = gwa[j]
                    mwa[j] = beta1 * mwa[j] + (1.0 - beta1) * gj
                    vwa[j] = beta2 * vwa[j] + (1.0 - beta2) * gj * gj
                    wa[j] -= step_lr * (mwa[j] / bc1) / (sqrt(vwa[j] / bc2) + adam_eps)

            if algo == "ppo":
                mVb = beta1 * mVb + (1.0 - beta1) * gVb
                vVb = beta2 * vVb + (1.0 - beta2) * gVb * gVb
                Vb -= step_lr * (mVb / bc1) / (sqrt(vVb / bc2) + adam_eps)
                for j in range(d):
                    gj = gVw[j]
                    mVw[j] = beta1 * mVw[j] + (1.0 - beta1) * gj
                    vVw[j] = beta2 * vVw[j] + (1.0 - beta2) * gj * gj
                    Vw[j] -= step_lr * (mVw[j] / bc1) / (sqrt(vVw[j] / bc2) + adam_eps)

            last_loss = loss_sum * inv_n
            last_ent = ent_sum * inv_n

        history.append(
            {
                "update": upd + 1,
                "mean_step_reward": round(rollout_rew_sum / float(batch_n), 6),
                "mean_rollout_reward": round(rollout_rew_sum / float(n_envs), 6),
                "policy_loss": round(last_loss, 6),
                "entropy": round(last_ent, 6),
                "env_steps": total_steps,
            }
        )

    policy = TrainedPolicy(
        arch="linear",
        weights={"W": W, "b": b},
        algo=algo,
        backend="stdlib",
        training_history=history,
    )
    return policy, history, total_steps


# =============================================================================
# Backend 2: Vectorized NumPy 2-Layer MLP PPO & GRPO (zero-copy ctypes views)
# =============================================================================


def _compute_grpo_advantages_np(rewards: Any, dones: Any, gamma: float = 0.99) -> Any:
    """Vectorized NumPy GRPO group-relative advantage over `[H, N]` rollouts."""
    import numpy as np

    H, N = rewards.shape
    rtg = np.zeros((H, N), dtype=np.float32)
    running = np.zeros(N, dtype=np.float32)
    for t in range(H - 1, -1, -1):
        running = rewards[t] + gamma * running * (1.0 - dones[t])
        rtg[t] = running

    group_size = 8 if N >= 8 else N
    adv = np.zeros_like(rtg)
    b_mean = rtg.mean(axis=1, keepdims=True)
    b_std = rtg.std(axis=1, keepdims=True)

    for start in range(0, N, group_size):
        end = min(start + group_size, N)
        grp = rtg[:, start:end]
        gm = grp.mean(axis=1, keepdims=True)
        gs = grp.std(axis=1, keepdims=True)
        use_g = gs > 1e-6
        use_b = (~use_g) & (b_std > 1e-6)
        normed = np.where(
            use_g,
            (grp - gm) / (gs + 1e-8),
            np.where(use_b, (grp - b_mean) / (b_std + 1e-8), 0.0),
        )
        adv[:, start:end] = normed

    adv = (adv - adv.mean()) / (adv.std() + 1e-8)
    return adv.astype(np.float32)


def _train_numpy(
    env: OSRSVecEnv,
    *,
    algo: str,
    updates: int,
    horizon: int,
    lr: float,
    seed: int,
    hidden_dim: int = 32,
) -> Tuple[TrainedPolicy, List[Dict[str, Any]], int]:
    """Vectorized NumPy 2-layer MLP PPO / GRPO over zero-copy C11 buffers."""
    import numpy as np

    rng = np.random.default_rng(seed)
    n_envs = env.num_envs
    d = FRS_VEC_OBS_DIM
    k = ACT_COUNT
    h = hidden_dim

    # Xavier hidden init + zero actor head -> uniform initial policy, instant gradient flow
    scale = math.sqrt(2.0 / float(d + h))
    W1 = rng.normal(0.0, scale, size=(h, d)).astype(np.float32)
    b1 = np.zeros(h, dtype=np.float32)
    W2 = np.zeros((k, h), dtype=np.float32)
    b2 = np.zeros(k, dtype=np.float32)
    Wv = np.zeros((1, h), dtype=np.float32)
    bv = np.zeros(1, dtype=np.float32)

    params = [W1, b1, W2, b2, Wv, bv]
    m_state = [np.zeros_like(p) for p in params]
    v_state = [np.zeros_like(p) for p in params]

    gamma = 0.99
    gae_lam = 0.95
    clip_eps = 0.2
    ent_coef = 0.01
    vf_coef = 0.5
    beta1 = 0.9
    beta2 = 0.999
    adam_eps = 1e-8
    adam_step = 0
    epochs = 3
    mlp_lr = min(float(lr), 0.02)

    obs_np, act_np, rew_np, done_np = _get_zero_copy_numpy_views(env)
    env.reset(base_seed=seed)

    history: List[Dict[str, Any]] = []
    total_steps = 0

    def _forward(feats: Any, masks: Any) -> Tuple[Any, Any, Any, Any]:
        hid = np.tanh(feats @ W1.T + b1)
        logits = hid @ W2.T + b2
        legal = masks > 0
        # Guard against all-zero masks
        any_legal = legal.any(axis=1)
        if not np.all(any_legal):
            legal = legal.copy()
            legal[~any_legal, ACT_NOOP] = True
        masked = np.where(legal, logits, np.float32(_MASK_NEG_INF))
        shifted = masked - masked.max(axis=1, keepdims=True)
        exps = np.where(legal, np.exp(np.clip(shifted, -60.0, 0.0)), np.float32(0.0))
        probs = exps / np.maximum(exps.sum(axis=1, keepdims=True), np.float32(1e-12))
        vals = (hid @ Wv.T + bv).reshape(-1)
        return hid, probs, legal, vals

    for upd in range(updates):
        feat_traj = np.empty((horizon, n_envs, d), dtype=np.float32)
        mask_traj = np.empty((horizon, n_envs, k), dtype=np.uint8)
        act_traj = np.empty((horizon, n_envs), dtype=np.int32)
        old_logp_traj = np.empty((horizon, n_envs), dtype=np.float32)
        rew_traj = np.empty((horizon, n_envs), dtype=np.float32)
        done_traj = np.empty((horizon, n_envs), dtype=np.float32)
        val_traj = np.empty((horizon, n_envs), dtype=np.float32)

        for t in range(horizon):
            feats = _normalize_obs_numpy(obs_np)
            masks = _get_action_masks_numpy(env, obs_np)
            _, probs, _, vals = _forward(feats, masks)

            # Vectorized categorical sampling
            cdf = np.cumsum(probs, axis=1)
            cdf[:, -1] = 1.0
            u = rng.random((n_envs, 1), dtype=np.float32)
            chosen = (cdf < u).sum(axis=1).astype(np.int32)
            chosen = np.clip(chosen, 0, k - 1)
            chosen_p = np.maximum(probs[np.arange(n_envs), chosen], np.float32(1e-12))

            feat_traj[t] = feats
            mask_traj[t] = masks
            act_traj[t] = chosen
            old_logp_traj[t] = np.log(chosen_p)
            val_traj[t] = vals

            act_np[:] = chosen
            env.step(None, steps=1)
            rew_traj[t] = rew_np
            done_traj[t] = done_np.astype(np.float32)

        batch_n = horizon * n_envs
        total_steps += batch_n

        if algo == "grpo":
            adv = _compute_grpo_advantages_np(rew_traj, done_traj, gamma=gamma)
            ret = np.zeros_like(adv)
        else:
            next_feats = _normalize_obs_numpy(obs_np)
            next_hid = np.tanh(next_feats @ W1.T + b1)
            next_vals = (next_hid @ Wv.T + bv).reshape(-1)
            adv = np.zeros((horizon, n_envs), dtype=np.float32)
            last_gae = np.zeros(n_envs, dtype=np.float32)
            nv = next_vals
            for t in range(horizon - 1, -1, -1):
                non_term = 1.0 - done_traj[t]
                delta = rew_traj[t] + gamma * nv * non_term - val_traj[t]
                last_gae = delta + gamma * gae_lam * non_term * last_gae
                adv[t] = last_gae
                nv = val_traj[t]
            ret = adv + val_traj
            adv = (adv - adv.mean()) / (adv.std() + 1e-8)

        F_flat = feat_traj.reshape(batch_n, d)
        M_flat = mask_traj.reshape(batch_n, k)
        A_flat = act_traj.reshape(batch_n)
        OLP_flat = old_logp_traj.reshape(batch_n)
        ADV_flat = adv.reshape(batch_n)
        RET_flat = ret.reshape(batch_n)
        row_idx = np.arange(batch_n)
        inv_n = np.float32(1.0 / float(batch_n))

        last_loss = 0.0
        last_ent = 0.0
        for _ in range(epochs):
            hid, probs, legal, vals = _forward(F_flat, M_flat)
            safe_p = np.where(legal, np.maximum(probs, np.float32(1e-12)), np.float32(1.0))
            log_p_all = np.where(legal, np.log(safe_p), np.float32(0.0))
            ent_vec = -(probs * log_p_all).sum(axis=1)
            last_ent = float(ent_vec.mean())

            new_logp = np.log(np.maximum(probs[row_idx, A_flat], np.float32(1e-12)))
            ratio = np.exp(np.clip(new_logp - OLP_flat, -20.0, 20.0))
            surr1 = ratio * ADV_flat
            surr2 = np.clip(ratio, 1.0 - clip_eps, 1.0 + clip_eps) * ADV_flat
            last_loss = float(-np.minimum(surr1, surr2).mean())

            active = (
                ((ADV_flat >= 0.0) & (ratio <= 1.0 + clip_eps))
                | ((ADV_flat < 0.0) & (ratio >= 1.0 - clip_eps))
            )
            coeff = np.where(active, -ratio * ADV_flat, np.float32(0.0))

            # dL/dlogits for clipped surrogate + entropy bonus
            one_hot = np.zeros_like(probs)
            one_hot[row_idx, A_flat] = 1.0
            dlogits = coeff[:, None] * (one_hot - probs)
            dlogits += np.float32(ent_coef) * probs * (log_p_all + ent_vec[:, None])
            dlogits = np.where(legal, dlogits, np.float32(0.0)) * inv_n

            gW2 = dlogits.T @ hid
            gb2 = dlogits.sum(axis=0)
            dhid = dlogits @ W2

            if algo == "ppo":
                dval = (np.float32(vf_coef) * (vals - RET_flat) * inv_n)[:, None]
                gWv = dval.T @ hid
                gbv = dval.sum(axis=0)
                dhid = dhid + dval @ Wv
            else:
                gWv = np.zeros_like(Wv)
                gbv = np.zeros_like(bv)

            dz1 = dhid * (1.0 - hid * hid)
            gW1 = dz1.T @ F_flat
            gb1 = dz1.sum(axis=0)

            grads = [gW1, gb1, gW2, gb2, gWv, gbv]
            # Global gradient norm clip (0.5)
            gnorm = math.sqrt(sum(float(np.sum(g * g)) for g in grads))
            if gnorm > 0.5:
                scale_g = np.float32(0.5 / gnorm)
                grads = [g * scale_g for g in grads]

            adam_step += 1
            bc1 = np.float32(1.0 - beta1 ** adam_step)
            bc2 = np.float32(1.0 - beta2 ** adam_step)
            step_lr = np.float32(mlp_lr * (1.0 - 0.5 * (upd / float(max(updates, 1)))))

            for p, g, ms, vs in zip(params, grads, m_state, v_state):
                ms[:] = beta1 * ms + (1.0 - beta1) * g
                vs[:] = beta2 * vs + (1.0 - beta2) * (g * g)
                p -= step_lr * (ms / bc1) / (np.sqrt(vs / bc2) + adam_eps)

        history.append(
            {
                "update": upd + 1,
                "mean_step_reward": round(float(rew_traj.mean()), 6),
                "mean_rollout_reward": round(float(rew_traj.sum(axis=0).mean()), 6),
                "policy_loss": round(last_loss, 6),
                "entropy": round(last_ent, 6),
                "env_steps": total_steps,
            }
        )

    policy = TrainedPolicy(
        arch="mlp",
        hidden_dim=h,
        weights={
            "W1": W1.astype(float).tolist(),
            "b1": b1.astype(float).tolist(),
            "W2": W2.astype(float).tolist(),
            "b2": b2.astype(float).tolist(),
        },
        algo=algo,
        backend="numpy",
        training_history=history,
    )
    return policy, history, total_steps


# =============================================================================
# Backend 3: Real PyTorch 2-Layer MLP Actor-Critic PPO & GRPO (MPS / CUDA / CPU)
# =============================================================================


def _train_torch(
    env: OSRSVecEnv,
    *,
    algo: str,
    updates: int,
    horizon: int,
    lr: float,
    seed: int,
    hidden_dim: int = 32,
    device: Optional[str] = None,
) -> Tuple[TrainedPolicy, List[Dict[str, Any]], int, str]:
    """PyTorch 2-layer MLP Actor-Critic PPO / GRPO with zero-copy ctypes buffers."""
    import numpy as np
    import torch
    import torch.nn as nn

    dev_str = select_torch_device(env.num_envs, device=device)
    dev = torch.device(dev_str)
    torch.manual_seed(seed)

    n_envs = env.num_envs
    d = FRS_VEC_OBS_DIM
    k = ACT_COUNT
    h = hidden_dim

    class ActorCriticMLP(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.fc1 = nn.Linear(d, h)
            self.actor = nn.Linear(h, k)
            self.critic = nn.Linear(h, 1)
            nn.init.xavier_uniform_(self.fc1.weight)
            nn.init.zeros_(self.fc1.bias)
            # Zero-init actor head -> exact uniform initial policy & zero-flakiness eval
            nn.init.zeros_(self.actor.weight)
            nn.init.zeros_(self.actor.bias)
            nn.init.zeros_(self.critic.weight)
            nn.init.zeros_(self.critic.bias)

        def forward(self, x: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
            hid = torch.tanh(self.fc1(x))
            return self.actor(hid), self.critic(hid).squeeze(-1)

    model = ActorCriticMLP().to(dev)
    mlp_lr = min(float(lr), 0.02)
    optimizer = torch.optim.Adam(model.parameters(), lr=mlp_lr)

    gamma = 0.99
    gae_lam = 0.95
    clip_eps = 0.2
    ent_coef = 0.01
    vf_coef = 0.5
    epochs = 3

    obs_np, act_np, rew_np, done_np = _get_zero_copy_numpy_views(env)
    env.reset(base_seed=seed)

    history: List[Dict[str, Any]] = []
    total_steps = 0

    for upd in range(updates):
        feat_traj = np.empty((horizon, n_envs, d), dtype=np.float32)
        mask_traj = np.empty((horizon, n_envs, k), dtype=np.uint8)
        act_traj = np.empty((horizon, n_envs), dtype=np.int64)
        old_logp_traj = np.empty((horizon, n_envs), dtype=np.float32)
        rew_traj = np.empty((horizon, n_envs), dtype=np.float32)
        done_traj = np.empty((horizon, n_envs), dtype=np.float32)
        val_traj = np.empty((horizon, n_envs), dtype=np.float32)

        with torch.no_grad():
            for t in range(horizon):
                feats_np = _normalize_obs_numpy(obs_np)
                masks_np = _get_action_masks_numpy(env, obs_np)
                feats_t = torch.from_numpy(feats_np).to(dev)
                masks_t = torch.from_numpy(masks_np.astype(np.bool_)).to(dev)
                any_legal = masks_t.any(dim=-1)
                if not bool(any_legal.all()):
                    masks_t = masks_t.clone()
                    masks_t[~any_legal, ACT_NOOP] = True

                logits, vals = model(feats_t)
                masked_logits = logits.masked_fill(~masks_t, _MASK_NEG_INF)
                dist = torch.distributions.Categorical(logits=masked_logits)
                chosen = dist.sample()
                logp = dist.log_prob(chosen)

                chosen_np = chosen.cpu().numpy()
                feat_traj[t] = feats_np
                mask_traj[t] = masks_np
                act_traj[t] = chosen_np
                old_logp_traj[t] = logp.cpu().numpy()
                val_traj[t] = vals.cpu().numpy()

                act_np[:] = chosen_np.astype(np.int32)
                env.step(None, steps=1)
                rew_traj[t] = rew_np
                done_traj[t] = done_np.astype(np.float32)

            if algo == "ppo":
                next_feats = torch.from_numpy(_normalize_obs_numpy(obs_np)).to(dev)
                _, next_vals_t = model(next_feats)
                next_vals = next_vals_t.cpu().numpy()
            else:
                next_vals = np.zeros(n_envs, dtype=np.float32)

        batch_n = horizon * n_envs
        total_steps += batch_n

        if algo == "grpo":
            adv_np = _compute_grpo_advantages_np(rew_traj, done_traj, gamma=gamma)
            ret_np = np.zeros_like(adv_np)
        else:
            adv_np = np.zeros((horizon, n_envs), dtype=np.float32)
            last_gae = np.zeros(n_envs, dtype=np.float32)
            nv = next_vals
            for t in range(horizon - 1, -1, -1):
                non_term = 1.0 - done_traj[t]
                delta = rew_traj[t] + gamma * nv * non_term - val_traj[t]
                last_gae = delta + gamma * gae_lam * non_term * last_gae
                adv_np[t] = last_gae
                nv = val_traj[t]
            ret_np = adv_np + val_traj
            adv_np = (adv_np - adv_np.mean()) / (adv_np.std() + 1e-8)

        F_t = torch.from_numpy(feat_traj.reshape(batch_n, d)).to(dev)
        M_t = torch.from_numpy(mask_traj.reshape(batch_n, k).astype(np.bool_)).to(dev)
        any_m = M_t.any(dim=-1)
        if not bool(any_m.all()):
            M_t = M_t.clone()
            M_t[~any_m, ACT_NOOP] = True
        A_t = torch.from_numpy(act_traj.reshape(batch_n)).to(dev)
        OLP_t = torch.from_numpy(old_logp_traj.reshape(batch_n)).to(dev)
        ADV_t = torch.from_numpy(adv_np.reshape(batch_n)).to(dev)
        RET_t = torch.from_numpy(ret_np.reshape(batch_n)).to(dev)

        step_lr = mlp_lr * (1.0 - 0.5 * (upd / float(max(updates, 1))))
        for pg in optimizer.param_groups:
            pg["lr"] = step_lr

        last_loss = 0.0
        last_ent = 0.0
        for _ in range(epochs):
            logits, vals = model(F_t)
            masked_logits = logits.masked_fill(~M_t, _MASK_NEG_INF)
            dist = torch.distributions.Categorical(logits=masked_logits)
            new_logp = dist.log_prob(A_t)
            entropy = dist.entropy().mean()

            ratio = torch.exp(torch.clamp(new_logp - OLP_t, -20.0, 20.0))
            surr1 = ratio * ADV_t
            surr2 = torch.clamp(ratio, 1.0 - clip_eps, 1.0 + clip_eps) * ADV_t
            policy_loss = -torch.minimum(surr1, surr2).mean()

            if algo == "ppo":
                value_loss = 0.5 * ((vals - RET_t) ** 2).mean()
                loss = policy_loss + vf_coef * value_loss - ent_coef * entropy
            else:
                loss = policy_loss - ent_coef * entropy

            optimizer.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 0.5)
            optimizer.step()

            last_loss = float(policy_loss.item())
            last_ent = float(entropy.item())

        history.append(
            {
                "update": upd + 1,
                "mean_step_reward": round(float(rew_traj.mean()), 6),
                "mean_rollout_reward": round(float(rew_traj.sum(axis=0).mean()), 6),
                "policy_loss": round(last_loss, 6),
                "entropy": round(last_ent, 6),
                "env_steps": total_steps,
            }
        )

    w1 = model.fc1.weight.detach().cpu().to(torch.float64).numpy().tolist()
    b1 = model.fc1.bias.detach().cpu().to(torch.float64).numpy().tolist()
    w2 = model.actor.weight.detach().cpu().to(torch.float64).numpy().tolist()
    b2 = model.actor.bias.detach().cpu().to(torch.float64).numpy().tolist()

    policy = TrainedPolicy(
        arch="mlp",
        hidden_dim=h,
        weights={"W1": w1, "b1": b1, "W2": w2, "b2": b2},
        algo=algo,
        backend="torch",
        training_history=history,
    )
    return policy, history, total_steps, dev_str


# =============================================================================
# Public Training Entrypoint (`train_rl_policy`) -> `freerunescape.twin.v1`
# =============================================================================


def train_rl_policy(
    *,
    algo: str = "ppo",
    backend: str = "auto",
    num_envs: int = 128,
    updates: int = 20,
    horizon: int = 32,
    lr: float = 0.05,
    seed: int = 42,
    region: Optional[RegionData] = None,
    sqlite_path: Optional[Union[str, Path]] = None,
    region_key: str = "50_50",
    save_policy_path: Optional[Union[str, Path]] = None,
    num_threads: Optional[int] = None,
    device: Optional[str] = None,
    eval_envs: Optional[int] = None,
    eval_ticks: int = 64,
) -> Dict[str, Any]:
    """Train a PPO or GRPO RL policy on C11 `OSRSVecEnv` and return a `freerunescape.twin.v1` verdict."""
    t_start = time.perf_counter()

    algo_norm = str(algo).strip().lower()
    if algo_norm not in ("ppo", "grpo"):
        raise ValueError(f"Unsupported algo {algo!r}; expected 'ppo' or 'grpo'")
    if num_envs <= 0 or updates <= 0 or horizon <= 0:
        raise ValueError("num_envs, updates, and horizon must all be positive")

    resolved_backend = select_backend(backend)
    resolved_region: Optional[RegionData] = region
    if resolved_region is None and sqlite_path is not None:
        resolved_region = load_region_from_sqlite(sqlite_path, region_key=region_key)

    eff_eval_envs = int(eval_envs) if eval_envs is not None else min(16, int(num_envs))
    eval_seed = int(seed) + 10000

    # Baseline untrained policy matching target architecture
    if resolved_backend == "stdlib":
        init_policy = TrainedPolicy(
            arch="linear",
            weights={
                "W": [[0.0] * FRS_VEC_OBS_DIM for _ in range(ACT_COUNT)],
                "b": [0.0] * ACT_COUNT,
            },
            algo=algo_norm,
            backend=resolved_backend,
        )
    else:
        h_dim = 32
        init_policy = TrainedPolicy(
            arch="mlp",
            hidden_dim=h_dim,
            weights={
                "W1": [[0.0] * FRS_VEC_OBS_DIM for _ in range(h_dim)],
                "b1": [0.0] * h_dim,
                "W2": [[0.0] * h_dim for _ in range(ACT_COUNT)],
                "b2": [0.0] * ACT_COUNT,
            },
            algo=algo_norm,
            backend=resolved_backend,
        )

    init_eval = evaluate_policy(
        init_policy,
        num_envs=eff_eval_envs,
        eval_ticks=eval_ticks,
        seed=eval_seed,
        region=resolved_region,
        num_threads=num_threads,
    )

    # Train over C11 vectorized environment
    train_env = _create_vec_env(
        num_envs=int(num_envs),
        base_seed=int(seed),
        max_ticks_per_episode=max(int(horizon) * 4, 250),
        num_threads=num_threads,
        region=resolved_region,
    )
    t_train_start = time.perf_counter()
    try:
        if resolved_backend == "torch":
            policy, history, total_steps, dev_str = _train_torch(
                train_env,
                algo=algo_norm,
                updates=int(updates),
                horizon=int(horizon),
                lr=float(lr),
                seed=int(seed),
                device=device,
            )
        elif resolved_backend == "numpy":
            policy, history, total_steps = _train_numpy(
                train_env,
                algo=algo_norm,
                updates=int(updates),
                horizon=int(horizon),
                lr=float(lr),
                seed=int(seed),
            )
            dev_str = "numpy"
        else:
            policy, history, total_steps = _train_stdlib(
                train_env,
                algo=algo_norm,
                updates=int(updates),
                horizon=int(horizon),
                lr=float(lr),
                seed=int(seed),
            )
            dev_str = "stdlib"
    finally:
        train_env.close()
    train_elapsed = max(time.perf_counter() - t_train_start, 1e-9)

    final_eval = evaluate_policy(
        policy,
        num_envs=eff_eval_envs,
        eval_ticks=eval_ticks,
        seed=eval_seed,
        region=resolved_region,
        num_threads=num_threads,
    )

    init_rew = float(init_eval["mean_reward"])
    final_rew = float(final_eval["mean_reward"])
    reward_gain = final_rew - init_rew
    init_kills = float(init_eval["mean_kills"])
    final_kills = float(final_eval["mean_kills"])
    mask_violations = int(init_eval["mask_violations"]) + int(final_eval["mask_violations"])

    env_steps_per_sec = float(total_steps) / train_elapsed
    realtime_speedup_x = env_steps_per_sec * _OSRS_TICK_SEC

    policy.metadata = {
        "seed": int(seed),
        "num_envs": int(num_envs),
        "updates": int(updates),
        "horizon": int(horizon),
        "lr": float(lr),
        "device": dev_str,
        "region_key": resolved_region.region_key if resolved_region is not None else "default_arena",
        "region_label": resolved_region.label if resolved_region is not None else "default_arena",
        "initial_eval_reward": round(init_rew, 6),
        "final_eval_reward": round(final_rew, 6),
        "reward_gain": round(reward_gain, 6),
        "initial_kills": round(init_kills, 6),
        "final_kills": round(final_kills, 6),
        "total_env_steps": int(total_steps),
        "env_steps_per_sec": round(env_steps_per_sec, 2),
        "realtime_speedup_x": round(realtime_speedup_x, 2),
    }

    saved_path_str: Optional[str] = None
    checkpoint_ok = True
    if save_policy_path is not None:
        saved = policy.save(save_policy_path)
        saved_path_str = str(saved)
        checkpoint_ok = saved.is_file()

    reward_improved = final_rew > init_rew
    legal_mask_ok = mask_violations == 0
    policy_valid = policy.schema_version == POLICY_SCHEMA_VERSION
    passed = bool(reward_improved and legal_mask_ok and policy_valid and checkpoint_ok)

    diagnostics: List[Dict[str, Any]] = []
    if not reward_improved:
        diagnostics.append(
            {
                "code": "RL_NO_REWARD_GAIN",
                "severity": "error",
                "field": "final_eval_reward",
                "message": (
                    f"Trained policy did not improve over baseline "
                    f"({final_rew:.4f} <= {init_rew:.4f})"
                ),
            }
        )
    if not legal_mask_ok:
        diagnostics.append(
            {
                "code": "RL_LEGAL_MASK_VIOLATION",
                "severity": "error",
                "field": "mask_violations",
                "message": f"Observed {mask_violations} illegal masked action selections",
            }
        )

    if passed:
        scalar_reward = round(min(1.0, max(0.1, 0.25 + 0.75 * math.tanh(reward_gain / 4.0))), 4)
        fault_reason: Optional[str] = None
    else:
        scalar_reward = -0.5
        fault_reason = "; ".join(d["message"] for d in diagnostics) or "train-rl failed"

    eval_ms = round((time.perf_counter() - t_start) * 1000.0, 4)

    return {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "domain": "train-rl",
        "target": "osrs-twin-v04",
        "workload": f"rl-{algo_norm}-{resolved_backend}-e{num_envs}-u{updates}-h{horizon}-seed{seed}",
        "mock_mode": True,
        "pass": passed,
        "reward": scalar_reward,
        "fault_reason": fault_reason,
        "eval_ms": eval_ms,
        "checks": {
            "reward_improved": reward_improved,
            "kills_improved": final_kills > init_kills,
            "legal_mask_respected": legal_mask_ok,
            "policy_valid": policy_valid,
            "checkpoint_saved": checkpoint_ok,
        },
        "metrics": {
            "initial_eval_reward": round(init_rew, 6),
            "final_eval_reward": round(final_rew, 6),
            "reward_gain": round(reward_gain, 6),
            "initial_kills": round(init_kills, 6),
            "final_kills": round(final_kills, 6),
            "total_env_steps": int(total_steps),
            "env_steps_per_sec": round(env_steps_per_sec, 2),
            "realtime_speedup_x": round(realtime_speedup_x, 2),
            "backend": resolved_backend,
            "device": dev_str,
            "algo": algo_norm,
            "arch": policy.arch,
            "num_envs": int(num_envs),
            "updates": int(updates),
            "horizon": int(horizon),
            "seed": int(seed),
            "region_key": resolved_region.region_key if resolved_region is not None else "default_arena",
            "training_history": history,
            "policy_path": saved_path_str,
        },
        "diagnostics": diagnostics,
    }


__all__ = [
    "ACTION_NAMES",
    "POLICY_SCHEMA_VERSION",
    "TrainedPolicy",
    "evaluate_policy",
    "normalize_obs_row",
    "select_backend",
    "select_torch_device",
    "train_rl_policy",
]
