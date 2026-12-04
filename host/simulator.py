"""Headless simulator and RL environment backed by the real C99 MCU firmware.

Zero Qt dependency. Automatically compiles ``mcu/app/game.c`` + ``protocol.c`` +
``host/c_sim/sim_bridge.c`` via ``gcc`` so local simulation, RL training, and
STM32 hardware behave identically. Falls back to a pure-Python engine if ``gcc``
or ``mcu/app/`` is unavailable.
"""

from __future__ import annotations

from copy import deepcopy
import ctypes
from dataclasses import dataclass
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import time
from typing import Any, Optional

from serial_link import (
    COLS,
    FLASH_MAGIC,
    FLASH_VERSION,
    LEVEL_ENDLESS,
    LEVEL_RAM_PRESET,
    PROTO_FLASH_PAYLOAD_LEN,
    ROWS,
    CellType,
    ControlCmd,
    GameState,
    GameStatus,
    KeyMask,
    LevelStats,
    ObsType,
    PresetConfig,
    ThunderProtocolCodec,
    crc32_ieee,
    decode_flash_payload,
    decode_result_payload,
    decode_state_payload,
    encode_grid_8x8,
    layer_to_gray,
)

_HOST_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _HOST_DIR.parent
_APP_DIR = _REPO_ROOT / "mcu" / "app"
_C_SIM_DIR = _HOST_DIR / "c_sim"
_BUILD_DIR = _C_SIM_DIR / "build"
_DLL_NAME = "thunder_sim.dll" if sys.platform == "win32" else "libthunder_sim.so"
_DLL_PATH = _BUILD_DIR / _DLL_NAME

_C_LIB_CACHE: Optional[ctypes.CDLL] = None


def generate_random_level_8x8(
    rng: Optional[random.Random] = None,
    include_armor: bool = True,
) -> list[list[int]]:
    """Generate a playable 8x8 obstacle pattern with 0=empty, 1=1HP, 2=2HP armor."""
    r = rng or random.Random()
    grid = [[0 for _ in range(COLS)] for _ in range(8)]

    num_blocks = r.randint(1, 2)
    for _ in range(num_blocks):
        bx = r.randint(0, COLS - 2)
        by = r.randint(0, 3)
        hp = 2 if (include_armor and r.random() < 0.45) else 1
        for dy in range(2):
            for dx in range(2):
                grid[by + dy][bx + dx] = hp

    target_singles = r.randint(6, 12)
    for _ in range(target_singles):
        x = r.randint(0, COLS - 1)
        y = r.randint(0, 6)
        if grid[y][x] == 0:
            grid[y][x] = 2 if (include_armor and r.random() < 0.30) else 1

    if sum(1 for row in grid for v in row if v > 0) == 0:
        grid[1][3] = 1
        grid[1][4] = 2 if include_armor else 1
    return grid


def _load_c_sim_library() -> Optional[ctypes.CDLL]:
    """Incrementally compile and load ``thunder_sim.dll`` if gcc & mcu/app exist."""
    global _C_LIB_CACHE
    if _C_LIB_CACHE is not None:
        return _C_LIB_CACHE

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
    if not all(p.exists() for p in sources + headers):
        return None

    gcc_exe = shutil.which("gcc")
    if gcc_exe is None and not _DLL_PATH.exists():
        return None

    try:
        if gcc_exe is not None:
            _BUILD_DIR.mkdir(parents=True, exist_ok=True)
            newest_src = max(p.stat().st_mtime for p in sources + headers)
            if not _DLL_PATH.exists() or _DLL_PATH.stat().st_mtime < newest_src:
                cmd = [
                    gcc_exe,
                    "-shared",
                    "-O2",
                    *([] if sys.platform == "win32" else ["-fPIC"]),
                    "-std=c99",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    f"-I{_APP_DIR}",
                    *[str(s) for s in sources],
                    "-o",
                    str(_DLL_PATH),
                ]
                subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if not _DLL_PATH.exists():
            return None

        lib = ctypes.CDLL(str(_DLL_PATH))
        lib.sim_init.argtypes = [ctypes.c_uint32]
        lib.sim_load_flash.argtypes = [ctypes.c_char_p]
        lib.sim_poll_save_flash.argtypes = [ctypes.c_char_p]
        lib.sim_poll_save_flash.restype = ctypes.c_int
        lib.sim_get_flash_data.argtypes = [ctypes.c_char_p]
        lib.sim_get_player_xy.argtypes = [ctypes.c_char_p]
        lib.sim_tick.argtypes = [ctypes.c_uint32, ctypes.c_uint16, ctypes.c_uint8]
        lib.sim_cmd.argtypes = [ctypes.c_uint8, ctypes.c_uint8]
        lib.sim_feed_proto.argtypes = [ctypes.c_char_p, ctypes.c_uint16, ctypes.c_uint32]
        lib.sim_get_gray.argtypes = [ctypes.c_char_p]
        lib.sim_get_state_payload.argtypes = [ctypes.c_char_p]
        lib.sim_pop_result.argtypes = [ctypes.c_char_p]
        lib.sim_pop_result.restype = ctypes.c_int
        lib.sim_extract_rl_features.argtypes = [ctypes.POINTER(ctypes.c_int8)]
        lib.sim_rl_forward_logits.argtypes = [ctypes.POINTER(ctypes.c_int8), ctypes.POINTER(ctypes.c_int32)]
        _C_LIB_CACHE = lib
        return lib
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Pure-Python Fallback Backend (used only when gcc/mcu/app is absent)
# ---------------------------------------------------------------------------

@dataclass
class _PyObs:
    x: int
    y: int
    w: int
    h: int
    hp: int
    max_hp: int


@dataclass
class _PyBullet:
    x: int
    y: int


class _PythonFallbackBackend:
    """Lightweight pure-Python mirror of Dai Haoyu's game rules for non-gcc hosts."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed)
        self._status = GameStatus.IDLE
        self._selected_level = 1
        self._level = 1
        self._speed_x10 = 10
        self._px, self._py = 3, ROWS - 1
        self._obstacles: list[_PyObs] = []
        self._bullets: list[_PyBullet] = []
        self._elapsed_ms = 0
        self._bullets_fired = 0
        self._hits = 0
        self._drop_acc_ms = 0
        self._bullet_acc_ms = 0
        self._move_cd_ms = 0
        self._fire_cd_ms = 0
        self._prev_mask = 0
        self._active_cfg = PresetConfig(1, "预设1", ObsType.MIX, 1.0, 15)
        self._slots: list[dict[str, Any]] = [
            {"valid": 0, "obs_type": 3, "speed_x10": 15, "total_obs": 0, "pattern": bytes(8), "armor": bytes(8)}
            for _ in range(3)
        ]
        self._records: list[dict[str, int]] = [
            {"best_ms": 0, "best_bullets": 0, "valid": 0} for _ in range(3)
        ]
        self._flash_dirty = False
        self._pending_result: Optional[bytes] = None
        self._empty_notice_ms = 0
        self._rl_mode = False

    def load_flash(self, raw96: bytes) -> None:
        if len(raw96) != PROTO_FLASH_PAYLOAD_LEN:
            return
        parsed = decode_flash_payload(raw96)
        if not parsed["valid"]:
            return
        for idx in range(3):
            sl = parsed["slots"][idx]
            p, a, cnt = encode_grid_8x8(sl.grid_8x8)
            self._slots[idx] = {
                "valid": 1 if sl.valid else 0,
                "obs_type": int(sl.obs_type),
                "speed_x10": max(5, min(50, int(round(sl.drop_speed_rps * 10)))),
                "total_obs": cnt,
                "pattern": p,
                "armor": a,
            }
        for idx in range(3):
            rec = parsed["records"].get(idx + 1)
            if rec is not None:
                self._records[idx] = {
                    "best_ms": int(rec.elapsed_s * 1000),
                    "best_bullets": rec.bullets_fired,
                    "valid": 1,
                }

    def export_flash(self) -> bytes:
        buf = bytearray(PROTO_FLASH_PAYLOAD_LEN)
        struct.pack_into("<IHH", buf, 0, FLASH_MAGIC, FLASH_VERSION, 0)
        for idx, sl in enumerate(self._slots):
            base = 8 + idx * 20
            buf[base : base + 4] = bytes([sl["valid"], sl["obs_type"], sl["speed_x10"], sl["total_obs"]])
            buf[base + 4 : base + 12] = sl["pattern"]
            buf[base + 12 : base + 20] = sl["armor"]
        for idx, rec in enumerate(self._records):
            struct.pack_into("<IHBB", buf, 68 + idx * 8, rec["best_ms"], rec["best_bullets"], rec["valid"], 0)
        struct.pack_into("<I", buf, 92, crc32_ieee(bytes(buf[:92])))
        return bytes(buf)

    def poll_save_flash(self) -> Optional[bytes]:
        if not self._flash_dirty:
            return None
        self._flash_dirty = False
        return self.export_flash()

    def apply_cmd(self, cmd: int, arg: int) -> None:
        if cmd == ControlCmd.START:
            if self._status == GameStatus.PAUSED:
                self._status = GameStatus.RUNNING
            elif self._status == GameStatus.IDLE:
                self._start_level(self._selected_level)
            else:
                self._status = GameStatus.IDLE
        elif cmd == ControlCmd.PAUSE_RESUME:
            if self._status == GameStatus.RUNNING:
                self._status = GameStatus.PAUSED
            elif self._status == GameStatus.PAUSED:
                self._status = GameStatus.RUNNING
        elif cmd == ControlCmd.RESTART:
            self._start_level(self._level)
        elif cmd == ControlCmd.EXIT:
            self._status = GameStatus.IDLE
            self._obstacles.clear()
            self._bullets.clear()
        elif cmd == ControlCmd.LOAD_LEVEL:
            self._start_level(arg)
        elif cmd == ControlCmd.SET_RL_MODE:
            if arg == 0:
                self._rl_mode = False
            elif arg == 1:
                self._rl_mode = True
            else:
                self._rl_mode = not self._rl_mode

    def apply_level_cfg(self, payload: bytes) -> None:
        slot_action, valid, obs_type, spd_x10, total_obs = payload[:5]
        pattern, armor = payload[5:13], payload[13:21]
        slot = slot_action & 0x7F
        start_now = bool(slot_action & 0x80)
        if slot < 3:
            self._slots[slot] = {
                "valid": valid,
                "obs_type": obs_type,
                "speed_x10": spd_x10,
                "total_obs": total_obs,
                "pattern": pattern,
                "armor": armor,
            }
            self._flash_dirty = True
            if start_now and valid:
                self._start_level(4 + slot)
        elif slot == 0x7F and valid:
            self._active_cfg = PresetConfig(0, "RAM预设", ObsType(obs_type), spd_x10 / 10.0, total_obs)
            self._speed_x10 = spd_x10
            if start_now:
                self._start_level(LEVEL_RAM_PRESET)

    def _start_level(self, lv: int) -> None:
        self._obstacles.clear()
        self._bullets.clear()
        self._px, self._py = 3, ROWS - 1
        self._elapsed_ms = 0
        self._bullets_fired = 0
        self._hits = 0
        self._drop_acc_ms = 0
        self._level = lv
        if lv in (1, 2, 3):
            self._speed_x10 = 10 + (lv - 1) * 5
            self._spawn_random(12 + lv * 3, ObsType.MIX)
        elif lv == LEVEL_ENDLESS:
            self._speed_x10 = 10
            self._spawn_random(10, ObsType.MIX)
        elif lv in (4, 5, 6):
            sl = self._slots[lv - 4]
            if not sl["valid"]:
                self._empty_notice_ms = 1000
                self._status = GameStatus.IDLE
                return
            self._speed_x10 = sl["speed_x10"]
            for y in range(8):
                for x in range(COLS):
                    if sl["pattern"][y] & (1 << x):
                        hp = 2 if (sl["armor"][y] & (1 << x)) else 1
                        self._obstacles.append(_PyObs(x, y, 1, 1, hp, hp))
        elif lv == LEVEL_RAM_PRESET:
            self._speed_x10 = max(5, min(50, int(round(self._active_cfg.drop_speed_rps * 10))))
            self._spawn_random(self._active_cfg.total_obs, self._active_cfg.obs_type)
        self._status = GameStatus.RUNNING

    def _spawn_random(self, count: int, obs_type: ObsType) -> None:
        for _ in range(min(count, 12)):
            is_2x2 = obs_type == ObsType.ONLY_2X2 or (obs_type == ObsType.MIX and self._rng.random() < 0.3)
            if is_2x2:
                self._obstacles.append(_PyObs(self._rng.randint(0, COLS - 2), self._rng.randint(0, 3), 2, 2, 2, 2))
            else:
                self._obstacles.append(_PyObs(self._rng.randint(0, COLS - 1), self._rng.randint(0, 5), 1, 1, 1, 1))

    def tick(self, dt_ms: int, pc_mask: int) -> None:
        self._empty_notice_ms = max(0, self._empty_notice_ms - dt_ms)
        if self._status == GameStatus.IDLE:
            rising = pc_mask & ~self._prev_mask
            self._prev_mask = pc_mask
            order = [1, 2, 3, LEVEL_ENDLESS, 4, 5, 6]
            idx = order.index(self._selected_level) if self._selected_level in order else 0
            if rising & int(KeyMask.LEFT):
                self._selected_level = order[(idx - 1) % len(order)]
            elif rising & int(KeyMask.RIGHT):
                self._selected_level = order[(idx + 1) % len(order)]
            elif rising & int(KeyMask.FIRE):
                self._start_level(self._selected_level)
            return

        self._prev_mask = pc_mask
        if self._status != GameStatus.RUNNING:
            return

        if self._rl_mode:
            pc_mask = 0
        self._elapsed_ms += dt_ms
        self._move_cd_ms = max(0, self._move_cd_ms - dt_ms)
        self._fire_cd_ms = max(0, self._fire_cd_ms - dt_ms)

        if self._move_cd_ms == 0:
            dx = (-1 if (pc_mask & KeyMask.LEFT) else 0) + (1 if (pc_mask & KeyMask.RIGHT) else 0)
            dy = (-1 if (pc_mask & KeyMask.UP) else 0) + (1 if (pc_mask & KeyMask.DOWN) else 0)
            if dx or dy:
                self._px = max(0, min(COLS - 1, self._px + dx))
                self._py = max(3, min(ROWS - 1, self._py + dy))
                self._move_cd_ms = 140

        if (pc_mask & KeyMask.FIRE) and self._fire_cd_ms == 0:
            if self._py >= 2:
                self._bullets.append(_PyBullet(self._px, self._py - 2))
                self._bullets_fired += 1
            self._fire_cd_ms = 320

        self._bullet_acc_ms += dt_ms
        while self._bullet_acc_ms >= 60:
            self._bullet_acc_ms -= 60
            kept: list[_PyBullet] = []
            for b in self._bullets:
                b.y -= 1
                if b.y < 0:
                    continue
                hit_obs = next((o for o in self._obstacles if o.x <= b.x < o.x + o.w and o.y <= b.y < o.y + o.h), None)
                if hit_obs is not None:
                    hit_obs.hp -= 1
                    if hit_obs.hp <= 0:
                        self._obstacles.remove(hit_obs)
                        self._hits += 1
                else:
                    kept.append(b)
            self._bullets = kept

        if not self._obstacles:
            if self._level == LEVEL_ENDLESS:
                self._spawn_random(8, ObsType.MIX)
            else:
                self._status = GameStatus.WIN
                self._pending_result = struct.pack(
                    "<BBBBIHH", self._level, 2 if self._level == 3 else 1, self._speed_x10, 0, self._elapsed_ms, self._bullets_fired, self._hits
                )
                return

        self._drop_acc_ms += dt_ms
        interval_ms = max(100, int(10000 / max(5, self._speed_x10)))
        while self._drop_acc_ms >= interval_ms:
            self._drop_acc_ms -= interval_ms
            for o in self._obstacles:
                o.y += 1
                if o.y + o.h - 1 >= ROWS - 1:
                    self._status = GameStatus.GAME_OVER
                    self._pending_result = struct.pack(
                        "<BBBBIHH", self._level, 0, self._speed_x10, 0, self._elapsed_ms, self._bullets_fired, self._hits
                    )
                    return

    def build_state_payload(self) -> bytes:
        buf = bytearray(96)
        disp_lv = self._selected_level if self._status == GameStatus.IDLE else self._level
        flags = (0x01 if self._flash_dirty else 0) | (0x02 if self._empty_notice_ms > 0 else 0) | (0x04 if self._rl_mode else 0)
        struct.pack_into(
            "<BBBBBH I H H B",
            buf,
            0,
            int(self._status.value),
            disp_lv,
            self._speed_x10,
            min(255, len(self._obstacles)),
            0,
            0,
            self._elapsed_ms,
            self._bullets_fired,
            self._hits,
            flags,
        )
        layer = [[0 for _ in range(COLS)] for _ in range(ROWS)]
        for o in self._obstacles:
            ct = int(CellType.OBSTACLE_NORMAL) if o.max_hp == 1 else (
                int(CellType.OBSTACLE_ARMOR_FULL) if o.hp == o.max_hp else int(CellType.OBSTACLE_ARMOR_DAMAGED)
            )
            for dy in range(o.h):
                for dx in range(o.w):
                    if 0 <= o.y + dy < ROWS and 0 <= o.x + dx < COLS:
                        layer[o.y + dy][o.x + dx] = ct
        for b in self._bullets:
            if 0 <= b.y < ROWS and 0 <= b.x < COLS:
                layer[b.y][b.x] = int(CellType.BULLET)
        for wx in (self._px - 1, self._px, self._px + 1):
            if 0 <= wx < COLS:
                layer[self._py][wx] = int(CellType.PLAYER)
        if self._py - 1 >= 0:
            layer[self._py - 1][self._px] = int(CellType.PLAYER)
        for y in range(ROWS):
            row_bits = 0
            for x in range(COLS):
                if layer[y][x] > 0:
                    row_bits |= 1 << x
            buf[16 + y] = row_bits
            for k in range(4):
                buf[32 + y * 4 + k] = (layer[y][2 * k] & 0x0F) | ((layer[y][2 * k + 1] & 0x0F) << 4)
        return bytes(buf)

    def pop_result(self) -> Optional[bytes]:
        r = self._pending_result
        self._pending_result = None
        return r


# ---------------------------------------------------------------------------
# Unified LocalSimulator & RL Environment
# ---------------------------------------------------------------------------

class LocalSimulator:
    """RL-friendly simulator backed by ``mcu/app/`` C99 firmware (or Python fallback)."""

    def __init__(
        self,
        flash_path: Optional[str | Path] = None,
        seed: Optional[int] = None,
        use_c_backend: bool = True,
    ) -> None:
        self._seed = int(seed if seed is not None else (int(time.time()) & 0xFFFFFFFF) or 42)
        self._flash_path = (
            Path(flash_path)
            if flash_path is not None
            else _BUILD_DIR / "sim_flash.bin"
        )
        self._codec = ThunderProtocolCodec()
        self._proto_clock_ms = 100
        self._level_records: dict[int, LevelStats] = {}
        self._last_event = "主界面待机中（A/D 选关，Space/点击开始）"

        self._lib = _load_c_sim_library() if use_c_backend else None
        self._py: Optional[_PythonFallbackBackend] = None

        if self._lib is not None:
            self._lib.sim_init(self._seed)
            if self._flash_path.exists() and self._flash_path.stat().st_size == PROTO_FLASH_PAYLOAD_LEN:
                self._lib.sim_load_flash(self._flash_path.read_bytes())
        else:
            self._py = _PythonFallbackBackend(self._seed)
            if self._flash_path.exists() and self._flash_path.stat().st_size == PROTO_FLASH_PAYLOAD_LEN:
                self._py.load_flash(self._flash_path.read_bytes())

    @property
    def using_c_backend(self) -> bool:
        return self._lib is not None

    # ------------------------------------------------------------------
    # RL & Inspection Interface
    # ------------------------------------------------------------------

    def reset(
        self,
        level: int = 1,
        preset: Optional[PresetConfig] = None,
        custom_grid: Optional[list[list[int]]] = None,
    ) -> GameState:
        """Reset into an active RUNNING session and return initial GameState."""
        self._level_records.clear()
        if custom_grid is not None:
            return self.load_custom_level(custom_grid, slot=0x7F, speed_rps=1.5, start_now=True)
        if preset is not None:
            return self.apply_preset(preset, start_now=True)
        return self.handle_command(ControlCmd.LOAD_LEVEL, arg=int(level))

    def step(
        self,
        action_mask: int = 0,
        dt_s: float = 0.02,
    ) -> tuple[GameState, float, bool, dict[str, Any]]:
        """Advance simulation by ``dt_s`` seconds under ``action_mask``."""
        dt_ms = max(1, int(round(float(dt_s) * 1000.0)))
        before = self.get_state()
        prev_hits = before.hits

        if self._lib is not None:
            self._lib.sim_tick(dt_ms, 0, int(action_mask) & 0x1F)
            flash_buf = ctypes.create_string_buffer(PROTO_FLASH_PAYLOAD_LEN)
            if self._lib.sim_poll_save_flash(flash_buf):
                self._save_flash_bytes(flash_buf.raw)
            res = self._poll_c_result()
        else:
            assert self._py is not None
            self._py.tick(dt_ms, int(action_mask) & 0x1F)
            raw_flash = self._py.poll_save_flash()
            if raw_flash is not None:
                self._save_flash_bytes(raw_flash)
            raw_res = self._py.pop_result()
            res = decode_result_payload(raw_res) if raw_res is not None else None

        state = self.get_state()
        delta_hits = max(0, state.hits - prev_hits)
        reward = float(delta_hits)
        done = state.status in (GameStatus.WIN, GameStatus.GAME_OVER)
        info: dict[str, Any] = {"event": "", "delta_hits": delta_hits, "result": res}

        if res is not None:
            lv = int(res["level"])
            rec = LevelStats(
                level=lv,
                elapsed_s=float(res["elapsed_s"]),
                bullets_fired=int(res["bullets_fired"]),
                hits=int(res["hits"]),
                cleared=bool(res["cleared"]),
                is_new_record=bool(res["is_new_record"]),
            )
            self._level_records[lv] = rec
            state.level_records = {k: deepcopy(v) for k, v in self._level_records.items()}
            reward += 10.0 if res["cleared"] else -10.0
            tag = "全通" if res["all_win"] else ("过关" if res["cleared"] else "失败")
            rec_note = " [新纪录]" if res["is_new_record"] else ""
            msg = f"结算: 关卡 {lv} {tag}{rec_note} | {rec.elapsed_s:.2f}s | {rec.bullets_fired}发 | 击破{rec.hits}个"
            self._last_event = msg
            state.last_event = msg
            info["event"] = msg
            done = True

        return state, reward, done, info

    def get_observation_matrix(self) -> list[list[int]]:
        """Return a 16x8 integer matrix of ``CellType`` values for RL."""
        return self.get_state().layer_grid

    def get_state(self) -> GameState:
        """Read current snapshot directly from C99 firmware (or Python fallback)."""
        if self._lib is not None:
            state_buf = ctypes.create_string_buffer(96)
            gray_buf = ctypes.create_string_buffer(ROWS * COLS)
            xy_buf = ctypes.create_string_buffer(2)
            self._lib.sim_get_state_payload(state_buf)
            self._lib.sim_get_gray(gray_buf)
            self._lib.sim_get_player_xy(xy_buf)
            parsed = decode_state_payload(state_buf.raw, gray_override=gray_buf.raw)
            px, py = xy_buf.raw[0], xy_buf.raw[1]
        else:
            assert self._py is not None
            parsed = decode_state_payload(self._py.build_state_payload())
            px, py = self._py._px, self._py._py  # noqa: SLF001

        return GameState(
            layer_grid=parsed["layer_grid"],
            gray_grid=parsed["gray_grid"],
            status=parsed["status"],
            level=parsed["level"],
            drop_speed_rps=parsed["drop_speed_rps"],
            remaining_obstacles=parsed["remaining_obstacles"],
            elapsed_s=parsed["elapsed_s"],
            bullets_fired=parsed["bullets_fired"],
            hits=parsed["hits"],
            level_records={k: deepcopy(v) for k, v in self._level_records.items()},
            active_powerup=parsed["active_powerup"],
            powerup_remain_s=parsed["powerup_remain_s"],
            player_xy=(int(px), int(py)),
            flags=parsed["flags"],
            slot_empty=parsed["slot_empty"],
            rl_mode=parsed.get("rl_mode", False),
            last_event=self._last_event,
        )

    def set_rl_mode(self, enabled: bool) -> GameState:
        """Enable or disable on-device / C99 RL autonomous control."""
        return self.handle_command(ControlCmd.SET_RL_MODE, arg=1 if enabled else 0)

    # ------------------------------------------------------------------
    # Command, Preset, Custom Level & Flash Persistence
    # ------------------------------------------------------------------

    def handle_command(self, cmd: ControlCmd, arg: int = 0) -> GameState:
        if self._lib is not None:
            self._lib.sim_cmd(int(cmd), int(arg))
            res = self._poll_c_result()
            if res is not None:
                self._level_records[res["level"]] = LevelStats(
                    level=res["level"],
                    elapsed_s=res["elapsed_s"],
                    bullets_fired=res["bullets_fired"],
                    hits=res["hits"],
                    cleared=res["cleared"],
                    is_new_record=res["is_new_record"],
                )
        else:
            assert self._py is not None
            self._py.apply_cmd(int(cmd), int(arg))

        state = self.get_state()
        if cmd == ControlCmd.START:
            self._last_event = "已发送开始/继续指令"
        elif cmd == ControlCmd.PAUSE_RESUME:
            self._last_event = "已暂停" if state.status == GameStatus.PAUSED else "已继续"
        elif cmd == ControlCmd.RESTART:
            self._last_event = "已重新开始当前关卡"
        elif cmd == ControlCmd.EXIT:
            self._last_event = "已返回主界面"
        elif cmd == ControlCmd.LOAD_LEVEL:
            self._last_event = (
                "该自定义槽位未设置，请先写入 C1~C3"
                if state.slot_empty
                else f"已切换至关卡 {arg}"
            )
        elif cmd == ControlCmd.SET_RL_MODE:
            self._last_event = "已切换为强化学习 (RL) 自动模式" if state.rl_mode else "已切换为正常手动模式"
        state.last_event = self._last_event
        return state

    def apply_preset(self, preset: PresetConfig, start_now: bool = False) -> GameState:
        frame = self._codec.encode_preset(preset, start_now=start_now)
        self._feed_proto_frame(frame)
        self._last_event = f"预设已下发: {preset.name} ({preset.drop_speed_rps:.1f} 行/s)"
        return self.get_state()

    def load_custom_level(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = True,
    ) -> GameState:
        frame = self._codec.encode_custom_level(
            grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now
        )
        self._feed_proto_frame(frame)
        self._persist_flash_if_dirty()
        self._last_event = "已下发 8x8 自定义关卡"
        return self.get_state()

    def flash_write(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = False,
    ) -> bool:
        frame = self._codec.encode_flash_write(
            grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now
        )
        self._feed_proto_frame(frame)
        raw = self._export_flash_bytes()
        self._save_flash_bytes(raw)
        self._last_event = f"已烧录 8x8 图案至虚拟 Flash C{slot + 1}"
        return True

    def flash_read_all(self) -> dict[str, Any]:
        raw = self._export_flash_bytes()
        parsed = decode_flash_payload(raw)
        for lv, rec in parsed.get("records", {}).items():
            self._level_records.setdefault(lv, rec)
        return parsed

    def flash_read(self, slot: int = 0) -> list[list[int]]:
        info = self.flash_read_all()
        sl = info["slots"].get(max(0, min(2, int(slot))))
        return sl.grid_8x8 if sl is not None else [[0] * COLS for _ in range(8)]

    # ------------------------------------------------------------------
    # Internal Helpers
    # ------------------------------------------------------------------

    def _feed_proto_frame(self, frame: bytes) -> None:
        if self._lib is not None:
            self._proto_clock_ms += 20
            self._lib.sim_feed_proto(frame, len(frame), self._proto_clock_ms)
        else:
            assert self._py is not None
            pkts = self._codec_unpack_single(frame)
            if pkts is not None:
                ftype, payload = pkts
                if ftype == 0x03:
                    self._py.apply_level_cfg(payload)
                elif ftype == 0x02:
                    self._py.apply_cmd(payload[0], payload[1])

    def _codec_unpack_single(self, frame: bytes) -> Optional[tuple[int, bytes]]:
        if len(frame) < 7 or frame[0] != 0xAA or frame[1] != 0x55:
            return None
        plen = frame[4]
        return frame[2], frame[5 : 5 + plen]

    def _poll_c_result(self) -> Optional[dict[str, Any]]:
        assert self._lib is not None
        res_buf = ctypes.create_string_buffer(12)
        if self._lib.sim_pop_result(res_buf):
            return decode_result_payload(res_buf.raw)
        return None

    def _export_flash_bytes(self) -> bytes:
        if self._lib is not None:
            buf = ctypes.create_string_buffer(PROTO_FLASH_PAYLOAD_LEN)
            self._lib.sim_get_flash_data(buf)
            return buf.raw
        assert self._py is not None
        return self._py.export_flash()

    def _persist_flash_if_dirty(self) -> None:
        if self._lib is not None:
            buf = ctypes.create_string_buffer(PROTO_FLASH_PAYLOAD_LEN)
            if self._lib.sim_poll_save_flash(buf):
                self._save_flash_bytes(buf.raw)
        else:
            assert self._py is not None
            raw = self._py.poll_save_flash()
            if raw is not None:
                self._save_flash_bytes(raw)

    def _save_flash_bytes(self, raw: bytes) -> None:
        self._flash_path.parent.mkdir(parents=True, exist_ok=True)
        self._flash_path.write_bytes(raw)
