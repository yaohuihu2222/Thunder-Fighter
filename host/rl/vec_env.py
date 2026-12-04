"""Vectorized C99 simulator environment wrapper for high-throughput PPO training.

Compatible with Python 3.8+ (Linux remote & Windows local).
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import random
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

import numpy as np

RL_OBS_DIM = 56
RL_ACTION_COUNT = 10

_RL_DIR = Path(__file__).resolve().parent
_HOST_DIR = _RL_DIR.parent
_REPO_ROOT = _HOST_DIR.parent
_APP_DIR = _REPO_ROOT / "mcu" / "app"
_C_SIM_DIR = _HOST_DIR / "c_sim"
_BUILD_DIR = _C_SIM_DIR / "build"
_LIB_NAME = "thunder_sim.dll" if sys.platform == "win32" else "libthunder_sim.so"
_LIB_PATH = _BUILD_DIR / _LIB_NAME

_LIB_CACHE: Optional[ctypes.CDLL] = None


def compile_and_load_sim_lib(force_rebuild: bool = False) -> ctypes.CDLL:
    """Compile C99 MCU app + sim_bridge into a shared library and bind vec/RL symbols."""
    global _LIB_CACHE
    if _LIB_CACHE is not None and not force_rebuild:
        return _LIB_CACHE

    sources = [
        _APP_DIR / "game.c",
        _APP_DIR / "protocol.c",
        _APP_DIR / "rl_policy.c",
        _C_SIM_DIR / "sim_bridge.c",
    ]
    headers = [
        _APP_DIR / "types.h",
        _APP_DIR / "game.h",
        _APP_DIR / "protocol.h",
        _APP_DIR / "rl_policy.h",
        _APP_DIR / "rl_weights.h",
    ]
    for p in sources + headers:
        if not p.exists():
            raise FileNotFoundError(f"Missing C source/header: {p}")

    gcc_exe = shutil.which("gcc")
    if gcc_exe is not None:
        _BUILD_DIR.mkdir(parents=True, exist_ok=True)
        newest_src = max(p.stat().st_mtime for p in sources + headers)
        if force_rebuild or not _LIB_PATH.exists() or _LIB_PATH.stat().st_mtime < newest_src:
            cmd = [
                gcc_exe,
                "-shared",
                "-O3",
                "-std=c99",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-I{_APP_DIR}",
            ]
            if sys.platform != "win32":
                cmd.append("-fPIC")
            cmd.extend([str(s) for s in sources])
            cmd.extend(["-o", str(_LIB_PATH)])
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if res.returncode != 0:
                raise RuntimeError(
                    f"gcc build failed:\n{res.stderr.decode('utf-8', errors='replace')}"
                )
    elif not _LIB_PATH.exists():
        raise RuntimeError("gcc not found and prebuilt thunder_sim library is missing")

    if force_rebuild and _LIB_CACHE is not None:
        # On Linux/Windows ctypes caches CDLL by path if handle isn't closed;
        # callers needing fresh weights should run in a fresh subprocess or reload.
        pass

    lib = ctypes.CDLL(str(_LIB_PATH))
    lib.sim_init.argtypes = [ctypes.c_uint32]
    lib.sim_cmd.argtypes = [ctypes.c_uint8, ctypes.c_uint8]
    lib.sim_tick.argtypes = [ctypes.c_uint32, ctypes.c_uint16, ctypes.c_uint8]
    lib.sim_extract_rl_features.argtypes = [ctypes.POINTER(ctypes.c_int8)]
    lib.sim_rl_forward_logits.argtypes = [ctypes.POINTER(ctypes.c_int8), ctypes.POINTER(ctypes.c_int32)]

    lib.sim_vec_create.argtypes = [ctypes.c_int, ctypes.c_uint32]
    lib.sim_vec_create.restype = ctypes.c_void_p
    lib.sim_vec_destroy.argtypes = [ctypes.c_void_p]
    lib.sim_vec_reset_one.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.POINTER(ctypes.c_uint8),
        ctypes.POINTER(ctypes.c_uint8),
        ctypes.POINTER(ctypes.c_int8),
    ]
    lib.sim_vec_step.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint8),
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int8),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_uint8),
        ctypes.POINTER(ctypes.c_int32),
    ]
    _LIB_CACHE = lib
    return lib


def generate_curriculum_custom_8x8(
    rng: random.Random,
    density_scale: float = 1.0,
    armor_prob: float = 0.35,
) -> Tuple[bytes, bytes]:
    """Generate random 8x8 custom obstacle bitmasks (pattern_rows, armor_rows)."""
    pattern = bytearray(8)
    armor = bytearray(8)

    # Optional 2x2-like cluster inside custom grid
    if rng.random() < 0.65:
        bx = rng.randint(0, 6)
        by = rng.randint(0, 4)
        is_arm = rng.random() < armor_prob
        for dy in range(2):
            for dx in range(2):
                pattern[by + dy] |= 1 << (bx + dx)
                if is_arm:
                    armor[by + dy] |= 1 << (bx + dx)

    n_singles = max(4, int(round(rng.randint(6, 14) * density_scale)))
    for _ in range(n_singles):
        x = rng.randint(0, 7)
        y = rng.randint(0, 6)
        pattern[y] |= 1 << x
        if rng.random() < armor_prob:
            armor[y] |= 1 << x

    if sum(pattern) == 0:
        pattern[2] = 0x18
    return bytes(pattern), bytes(armor)


class C99VecEnv:
    """High-throughput vectorized C99 Thunder-Fighter environment."""

    def __init__(
        self,
        num_envs: int = 128,
        seed: int = 42,
        stage: int = 0,
        max_episode_steps: int = 2400,
        substeps_5ms: int = 10,
    ) -> None:
        self.num_envs = int(num_envs)
        self.stage = int(stage)
        self.max_episode_steps = int(max_episode_steps)
        self.substeps_5ms = int(substeps_5ms)
        self._rng = random.Random(seed)
        self._lib = compile_and_load_sim_lib()

        self._handle = self._lib.sim_vec_create(self.num_envs, int(seed) & 0xFFFFFFFF)
        if not self._handle:
            raise RuntimeError("sim_vec_create failed")

        self._obs_i8 = np.zeros((self.num_envs, RL_OBS_DIM), dtype=np.int8)
        self._actions_u8 = np.zeros(self.num_envs, dtype=np.uint8)
        self._rewards_f32 = np.zeros(self.num_envs, dtype=np.float32)
        self._dones_u8 = np.zeros(self.num_envs, dtype=np.uint8)
        self._metrics_i32 = np.zeros((self.num_envs, 6), dtype=np.int32)

        self._ep_steps = np.zeros(self.num_envs, dtype=np.int32)
        self._ep_returns = np.zeros(self.num_envs, dtype=np.float32)
        self._env_modes = np.ones(self.num_envs, dtype=np.int32)

        self._pat_buf = (ctypes.c_uint8 * 8)()
        self._arm_buf = (ctypes.c_uint8 * 8)()

    def close(self) -> None:
        if getattr(self, "_handle", None):
            self._lib.sim_vec_destroy(self._handle)
            self._handle = None

    def __del__(self) -> None:
        self.close()

    def set_stage(self, stage: int) -> None:
        self.stage = int(stage)

    def _sample_episode_cfg(self) -> Tuple[int, int, int, int, bytes, bytes]:
        """Sample (mode_type, speed_x10, total_obs, obs_type, pat8, arm8) for current stage."""
        r = self._rng.random()
        empty = bytes(8)

        if self.stage == 0:
            if r < 0.40:
                return 1, 10, 15, 0, empty, empty
            if r < 0.70:
                return 2, 15, 21, 0, empty, empty
            if r < 0.85:
                return 3, 20, 27, 0, empty, empty
            pat, arm = generate_curriculum_custom_8x8(self._rng, density_scale=0.8, armor_prob=0.25)
            spd = self._rng.choice([10, 12, 15])
            return 4, spd, 8, 3, pat, arm

        if self.stage == 1:
            if r < 0.15:
                return 1, 10, 15, 0, empty, empty
            if r < 0.35:
                return 2, 15, 21, 0, empty, empty
            if r < 0.60:
                return 3, 20, 27, 0, empty, empty
            if r < 0.85:
                return 8, 10, 0, 0, empty, empty
            if r < 0.93:
                pat, arm = generate_curriculum_custom_8x8(self._rng, density_scale=1.0, armor_prob=0.35)
                spd = self._rng.randint(10, 22)
                return 4, spd, 8, 3, pat, arm
            obs_type = self._rng.choice([0, 1, 2])
            spd = self._rng.randint(10, 25)
            cnt = self._rng.randint(12, 30)
            return 7, spd, cnt, obs_type, empty, empty

        # Stage 2: Full generalization + high-speed waves
        if r < 0.10:
            return 1, 10, 15, 0, empty, empty
        if r < 0.25:
            return 2, 15, 21, 0, empty, empty
        if r < 0.45:
            return 3, 20, 27, 0, empty, empty
        if r < 0.75:
            return 8, 10, 0, 0, empty, empty
        if r < 0.88:
            pat, arm = generate_curriculum_custom_8x8(self._rng, density_scale=1.15, armor_prob=0.45)
            spd = self._rng.randint(12, 26)
            return 4, spd, 8, 3, pat, arm
        obs_type = self._rng.choice([0, 1, 2])
        spd = self._rng.randint(15, 32)
        cnt = self._rng.randint(15, 36)
        return 7, spd, cnt, obs_type, empty, empty

    def _reset_one(self, idx: int) -> None:
        mode_type, spd, total_obs, obs_type, pat, arm = self._sample_episode_cfg()
        for k in range(8):
            self._pat_buf[k] = pat[k]
            self._arm_buf[k] = arm[k]
        feat_ptr = self._obs_i8[idx].ctypes.data_as(ctypes.POINTER(ctypes.c_int8))
        self._lib.sim_vec_reset_one(
            self._handle,
            idx,
            mode_type,
            spd,
            total_obs,
            obs_type,
            self._pat_buf,
            self._arm_buf,
            feat_ptr,
        )
        self._ep_steps[idx] = 0
        self._ep_returns[idx] = 0.0
        self._env_modes[idx] = mode_type

    def reset_all(self) -> np.ndarray:
        for i in range(self.num_envs):
            self._reset_one(i)
        return self._obs_i8.astype(np.float32) / 127.0

    def step(self, actions: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[Dict[str, float]]]:
        np.copyto(self._actions_u8, actions.astype(np.uint8, copy=False))
        self._lib.sim_vec_step(
            self._handle,
            self._actions_u8.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
            self.substeps_5ms,
            self._obs_i8.ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
            self._rewards_f32.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            self._dones_u8.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
            self._metrics_i32.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        )

        self._ep_steps += 1
        self._ep_returns += self._rewards_f32
        rewards_out = self._rewards_f32.copy()
        dones_out = (self._dones_u8 > 0) | (self._ep_steps >= self.max_episode_steps)

        completed: List[Dict[str, float]] = []
        done_indices = np.flatnonzero(dones_out)
        for idx_np in done_indices:
            idx = int(idx_np)
            m = self._metrics_i32[idx]
            completed.append(
                {
                    "mode": float(self._env_modes[idx]),
                    "cleared": float(m[0]),
                    "failed": float(m[1]),
                    "hits": float(m[2]),
                    "bullets": float(m[3]),
                    "elapsed_ms": float(m[4]),
                    "speed_x10": float(m[5]),
                    "return": float(self._ep_returns[idx]),
                    "steps": float(self._ep_steps[idx]),
                }
            )
            self._reset_one(idx)

        obs_f32 = self._obs_i8.astype(np.float32) / 127.0
        return obs_f32, rewards_out, dones_out.astype(np.float32), completed
