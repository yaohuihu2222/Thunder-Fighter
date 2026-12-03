"""Headless local game simulator and RL-friendly environment for Thunder-Fighter.

Zero Qt dependency. Provides:
- ``LocalSimulator.reset()`` / ``LocalSimulator.step(action_mask, dt_s)`` for RL
- Full game state machine (3 levels + WIN bitmap + custom 8x8 level + virtual Flash)
- 4-way movement, 1-HP / 2-HP armored obstacles, powerups (Triple / Rapid)
- ``generate_random_level_8x8()`` for one-click random obstacle pattern generation
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import random
from typing import Any, Optional

from serial_link import (
    COLS,
    ROWS,
    CellType,
    ControlCmd,
    GameState,
    GameStatus,
    KeyMask,
    LevelStats,
    PresetConfig,
)

# 16 rows x 8 cols pixel bitmap displaying "WIN" across top/middle/bottom bands.
_WIN_BITMAP: list[str] = [
    "........",
    ".X...X..",
    ".X...X..",
    ".X.X.X..",
    ".XX.XX..",
    ".X...X..",
    "........",
    "...X....",
    "...X....",
    "...X....",
    "........",
    ".X...X..",
    ".XX..X..",
    ".X.X.X..",
    ".X..XX..",
    ".X...X..",
]


@dataclass
class _Bullet:
    x: int
    y: int


@dataclass
class _Powerup:
    x: int
    y: int
    kind: CellType  # POWERUP_TRIPLE or POWERUP_RAPID


def generate_random_level_8x8(
    rng: Optional[random.Random] = None,
    include_armor: bool = True,
) -> list[list[int]]:
    """Generate a playable 8x8 obstacle pattern with 0=empty, 1=1HP, 2=2HP armor."""
    r = rng or random.Random()
    grid = [[0 for _ in range(COLS)] for _ in range(8)]

    # Place 1 or 2 blocks of 2x2 obstacles in upper rows (rows 0..4).
    num_blocks = r.randint(1, 2)
    for _ in range(num_blocks):
        bx = r.randint(0, COLS - 2)
        by = r.randint(0, 3)
        hp = 2 if (include_armor and r.random() < 0.45) else 1
        for dy in range(2):
            for dx in range(2):
                grid[by + dy][bx + dx] = hp

    # Scatter 1x1 obstacles in rows 0..6 (leave row 7 light for safe initial clearance).
    target_singles = r.randint(6, 12)
    for _ in range(target_singles):
        x = r.randint(0, COLS - 1)
        y = r.randint(0, 6)
        if grid[y][x] == 0:
            grid[y][x] = 2 if (include_armor and r.random() < 0.30) else 1

    # Guarantee at least one obstacle exists.
    if sum(1 for row in grid for v in row if v > 0) == 0:
        grid[1][3] = 1
        grid[1][4] = 2 if include_armor else 1
    return grid


class LocalSimulator:
    """Deterministic/seeded Thunder-Fighter simulator & RL environment prototype."""

    MOVE_COOLDOWN_S = 0.10
    FIRE_COOLDOWN_NORMAL_S = 0.28
    FIRE_COOLDOWN_RAPID_S = 0.12
    BULLET_STEP_S = 0.08
    POWERUP_DROP_STEP_S = 0.45
    POWERUP_DURATION_S = 6.0
    WIN_DISPLAY_S = 2.5

    def __init__(
        self,
        flash_path: Optional[str | Path] = None,
        seed: Optional[int] = None,
    ) -> None:
        self._rng = random.Random(seed)
        self._flash_path = (
            Path(flash_path)
            if flash_path is not None
            else Path(__file__).resolve().parent / ".sim_flash.json"
        )
        self._preset = PresetConfig(
            preset_id=1,
            name="预设1: 新手 (1×1)",
            obstacle_type="1x1",
            drop_speed_rps=0.8,
        )
        self._status = GameStatus.IDLE
        self._level = 1
        self._is_custom_level = False
        self._custom_grid_8x8: Optional[list[list[int]]] = None

        self._obstacles: dict[tuple[int, int], int] = {}
        self._bullets: list[_Bullet] = []
        self._powerups: list[_Powerup] = []
        self._player_x = 3
        self._player_y = ROWS - 1

        self._elapsed_s = 0.0
        self._bullets_fired = 0
        self._level_records: dict[int, LevelStats] = {}

        self._active_powerup = ""
        self._powerup_remain_s = 0.0

        self._drop_accum_s = 0.0
        self._move_cd_s = 0.0
        self._fire_cd_s = 0.0
        self._bullet_accum_s = 0.0
        self._powerup_accum_s = 0.0
        self._win_timer_s = 0.0
        self._last_event = "待机中（点击开始或调用 reset()）"

    # ------------------------------------------------------------------
    # RL & Public Inspection Interface
    # ------------------------------------------------------------------

    def reset(
        self,
        level: int = 1,
        preset: Optional[PresetConfig] = None,
        custom_grid: Optional[list[list[int]]] = None,
    ) -> GameState:
        """Reset simulation into active RUNNING state and return initial GameState."""
        if preset is not None:
            self._preset = deepcopy(preset)
        self._level_records = {}
        self._active_powerup = ""
        self._powerup_remain_s = 0.0
        self._win_timer_s = 0.0

        if custom_grid is not None:
            self._is_custom_level = True
            self._custom_grid_8x8 = self._normalize_8x8(custom_grid)
            self._level = 0
            self._setup_level(0, self._custom_grid_8x8)
            self._last_event = "已加载 8x8 自定义关卡，游戏开始"
        else:
            self._is_custom_level = False
            self._custom_grid_8x8 = None
            clamped_level = max(1, min(3, int(level)))
            self._level = clamped_level
            self._setup_level(clamped_level)
            self._last_event = f"第 {clamped_level} 关开始"

        self._status = GameStatus.RUNNING
        return self.get_state()

    def step(
        self,
        action_mask: int = 0,
        dt_s: float = 0.05,
    ) -> tuple[GameState, float, bool, dict[str, Any]]:
        """Advance simulation by ``dt_s`` seconds under ``action_mask``.

        Returns ``(state, reward, done, info)`` suitable for RL loops.
        """
        dt = max(0.0, float(dt_s))
        mask = KeyMask(int(action_mask))
        reward = 0.0
        info: dict[str, Any] = {"event": "", "destroyed": 0, "hit_armor": 0}

        if self._status == GameStatus.WIN:
            self._win_timer_s += dt
            if self._win_timer_s >= self.WIN_DISPLAY_S:
                self._to_idle("通关展示完成，已返回待机")
            state = self.get_state()
            return state, 0.0, True, {"event": self._last_event}

        if self._status != GameStatus.RUNNING:
            state = self.get_state()
            done = self._status in (GameStatus.WIN, GameStatus.GAME_OVER)
            return state, 0.0, done, {"event": self._last_event}

        self._elapsed_s += dt
        self._move_cd_s = max(0.0, self._move_cd_s - dt)
        self._fire_cd_s = max(0.0, self._fire_cd_s - dt)
        if self._active_powerup:
            self._powerup_remain_s = max(0.0, self._powerup_remain_s - dt)
            if self._powerup_remain_s <= 0.0:
                self._active_powerup = ""
                self._last_event = "道具效果已结束"

        # 1. Process player movement (4-way)
        self._apply_movement(mask)
        self._collect_powerups_at_player()

        # 2. Process firing
        if KeyMask.FIRE in mask and self._fire_cd_s <= 0.0:
            self._fire_bullets()

        # 3. Advance bullets & handle hits
        self._bullet_accum_s += dt
        while self._bullet_accum_s >= self.BULLET_STEP_S:
            self._bullet_accum_s -= self.BULLET_STEP_S
            r_hit, d_cnt, a_cnt = self._advance_bullets()
            reward += r_hit
            info["destroyed"] += d_cnt
            info["hit_armor"] += a_cnt

        # 4. Advance falling powerups
        self._powerup_accum_s += dt
        while self._powerup_accum_s >= self.POWERUP_DROP_STEP_S:
            self._powerup_accum_s -= self.POWERUP_DROP_STEP_S
            self._advance_powerups()

        # 5. Check level clear before obstacle drop
        if not self._obstacles:
            done_clear, r_clear, ev = self._on_level_cleared()
            reward += r_clear
            info["event"] = ev
            return self.get_state(), reward, done_clear, info

        # 6. Drop obstacles according to current drop speed (rows/s)
        drop_interval = 1.0 / max(0.1, self.current_drop_speed_rps())
        self._drop_accum_s += dt
        while self._drop_accum_s >= drop_interval:
            self._drop_accum_s -= drop_interval
            if self._drop_obstacles_one_row():
                self._status = GameStatus.GAME_OVER
                self._record_current_level(cleared=False)
                self._last_event = f"第 {self._level_label()} 障碍触底，游戏失败"
                info["event"] = self._last_event
                reward -= 10.0
                return self.get_state(), reward, True, info

        state = self.get_state()
        return state, reward, False, info

    def get_observation_matrix(self) -> list[list[int]]:
        """Return a fresh 16x8 integer grid of ``CellType`` values for RL."""
        layer, _ = self._render_grids()
        return layer

    def get_state(self) -> GameState:
        """Return a snapshot ``GameState`` safe to pass across threads/signals."""
        layer, gray = self._render_grids()
        return GameState(
            layer_grid=layer,
            gray_grid=gray,
            status=self._status,
            level=self._level,
            drop_speed_rps=round(self.current_drop_speed_rps(), 2),
            remaining_obstacles=len(self._obstacles),
            elapsed_s=round(self._elapsed_s, 2),
            bullets_fired=self._bullets_fired,
            level_records={k: deepcopy(v) for k, v in self._level_records.items()},
            active_powerup=self._active_powerup,
            powerup_remain_s=round(self._powerup_remain_s, 1),
            player_xy=(self._player_x, self._player_y),
            last_event=self._last_event,
        )

    # ------------------------------------------------------------------
    # Control, Preset, Custom Level & Virtual Flash Commands
    # ------------------------------------------------------------------

    def handle_command(self, cmd: ControlCmd) -> GameState:
        if cmd == ControlCmd.START:
            if self._status == GameStatus.PAUSED:
                self._status = GameStatus.RUNNING
                self._last_event = "游戏继续"
            elif self._status in (GameStatus.IDLE, GameStatus.WIN, GameStatus.GAME_OVER):
                return self.reset(level=1)
        elif cmd == ControlCmd.PAUSE_RESUME:
            if self._status == GameStatus.RUNNING:
                self._status = GameStatus.PAUSED
                self._last_event = "游戏已暂停"
            elif self._status == GameStatus.PAUSED:
                self._status = GameStatus.RUNNING
                self._last_event = "游戏继续"
        elif cmd == ControlCmd.RESTART:
            if self._is_custom_level and self._custom_grid_8x8 is not None:
                return self.reset(custom_grid=self._custom_grid_8x8)
            return self.reset(level=1)
        elif cmd == ControlCmd.EXIT:
            self._to_idle("已退出当前对局，返回待机")
        return self.get_state()

    def apply_preset(self, preset: PresetConfig) -> None:
        self._preset = deepcopy(preset)
        self._last_event = f"预设已更新: {preset.name} ({preset.drop_speed_rps:.1f} 行/s)"
        # If idling, refresh sample preview obstacles? Keep idle clean; if running, new speed applies immediately.

    def load_custom_level(self, grid_8x8: list[list[int]]) -> GameState:
        return self.reset(custom_grid=grid_8x8)

    def flash_write(self, grid_8x8: list[list[int]]) -> bool:
        normalized = self._normalize_8x8(grid_8x8)
        self._flash_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"grid_8x8": normalized}
        self._flash_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self._last_event = "已烧录 8x8 图案至虚拟 Flash"
        return True

    def flash_read(self) -> list[list[int]]:
        if not self._flash_path.exists():
            return [[0 for _ in range(COLS)] for _ in range(8)]
        try:
            data = json.loads(self._flash_path.read_text(encoding="utf-8"))
            return self._normalize_8x8(data.get("grid_8x8", []))
        except Exception:
            return [[0 for _ in range(COLS)] for _ in range(8)]

    def current_drop_speed_rps(self) -> float:
        base = float(self._preset.drop_speed_rps)
        if self._is_custom_level or self._level <= 1:
            return base
        return base + 0.25 * (self._level - 1)

    # ------------------------------------------------------------------
    # Internal Simulation Helpers
    # ------------------------------------------------------------------

    def _to_idle(self, reason: str) -> None:
        self._status = GameStatus.IDLE
        self._obstacles.clear()
        self._bullets.clear()
        self._powerups.clear()
        self._active_powerup = ""
        self._powerup_remain_s = 0.0
        self._player_x = 3
        self._player_y = ROWS - 1
        self._elapsed_s = 0.0
        self._bullets_fired = 0
        self._win_timer_s = 0.0
        self._last_event = reason

    def _setup_level(
        self,
        level: int,
        custom_grid: Optional[list[list[int]]] = None,
    ) -> None:
        self._obstacles.clear()
        self._bullets.clear()
        self._powerups.clear()
        self._player_x = 3
        self._player_y = ROWS - 1
        self._elapsed_s = 0.0
        self._bullets_fired = 0
        self._drop_accum_s = 0.0
        self._move_cd_s = 0.0
        self._fire_cd_s = 0.0
        self._bullet_accum_s = 0.0
        self._powerup_accum_s = 0.0

        if custom_grid is not None:
            for y in range(8):
                for x in range(COLS):
                    hp = custom_grid[y][x]
                    if hp in (1, 2):
                        self._obstacles[(x, y)] = hp
            return

        self._spawn_obstacles_for_level(level)

    def _spawn_obstacles_for_level(self, level: int) -> None:
        obs_type = self._preset.obstacle_type
        # Spawn 1x1 and/or 2x2 obstacles in upper half (rows 0..6)
        if obs_type in ("1x1+2x2", "mixed_armor"):
            num_2x2 = 1 + (1 if level >= 2 else 0)
            for _ in range(num_2x2):
                bx = self._rng.randint(0, COLS - 2)
                by = self._rng.randint(0, 4)
                hp = 2 if (obs_type == "mixed_armor" and self._rng.random() < 0.5) else 1
                for dy in range(2):
                    for dx in range(2):
                        self._obstacles[(bx + dx, by + dy)] = hp

        target_singles = 5 + level * 3
        for _ in range(target_singles * 2):
            if len(self._obstacles) >= target_singles + (4 if obs_type != "1x1" else 0):
                break
            x = self._rng.randint(0, COLS - 1)
            y = self._rng.randint(0, 6)
            if (x, y) not in self._obstacles:
                hp = 2 if (obs_type == "mixed_armor" and self._rng.random() < 0.35) else 1
                self._obstacles[(x, y)] = hp

        if not self._obstacles:
            self._obstacles[(3, 1)] = 1

    def _apply_movement(self, mask: KeyMask) -> None:
        if self._move_cd_s > 0.0:
            return
        dx = (-1 if KeyMask.LEFT in mask else 0) + (1 if KeyMask.RIGHT in mask else 0)
        dy = (-1 if KeyMask.UP in mask else 0) + (1 if KeyMask.DOWN in mask else 0)
        if dx == 0 and dy == 0:
            return

        nx = max(0, min(COLS - 1, self._player_x + dx))
        ny = max(0, min(ROWS - 1, self._player_y + dy))
        if (nx, ny) not in self._obstacles and (nx, ny) != (self._player_x, self._player_y):
            self._player_x, self._player_y = nx, ny
            self._move_cd_s = self.MOVE_COOLDOWN_S

    def _fire_bullets(self) -> None:
        cols = [self._player_x]
        if self._active_powerup == "triple":
            cols = [c for c in (self._player_x - 1, self._player_x, self._player_x + 1) if 0 <= c < COLS]

        spawn_y = self._player_y - 1
        if spawn_y >= 0:
            for cx in cols:
                self._bullets.append(_Bullet(x=cx, y=spawn_y))
            self._bullets_fired += len(cols)
        self._fire_cd_s = (
            self.FIRE_COOLDOWN_RAPID_S
            if self._active_powerup == "rapid"
            else self.FIRE_COOLDOWN_NORMAL_S
        )

    def _advance_bullets(self) -> tuple[float, int, int]:
        reward = 0.0
        destroyed = 0
        hit_armor = 0
        surviving: list[_Bullet] = []

        for b in self._bullets:
            # Check collision at current cell first (for newly spawned bullets adjacent to obstacle)
            hit_pos: Optional[tuple[int, int]] = None
            if (b.x, b.y) in self._obstacles:
                hit_pos = (b.x, b.y)
            else:
                ny = b.y - 1
                if ny < 0:
                    continue
                b.y = ny
                if (b.x, b.y) in self._obstacles:
                    hit_pos = (b.x, b.y)

            if hit_pos is not None:
                hp = self._obstacles[hit_pos]
                if hp > 1:
                    self._obstacles[hit_pos] = hp - 1
                    reward += 0.5
                    hit_armor += 1
                else:
                    del self._obstacles[hit_pos]
                    reward += 1.0
                    destroyed += 1
                    self._maybe_spawn_powerup(hit_pos[0], hit_pos[1])
            else:
                surviving.append(b)

        self._bullets = surviving
        return reward, destroyed, hit_armor

    def _maybe_spawn_powerup(self, x: int, y: int) -> None:
        if len(self._powerups) >= 2:
            return
        if self._rng.random() < 0.14:
            kind = (
                CellType.POWERUP_TRIPLE
                if self._rng.random() < 0.5
                else CellType.POWERUP_RAPID
            )
            self._powerups.append(_Powerup(x=x, y=y, kind=kind))

    def _advance_powerups(self) -> None:
        remaining: list[_Powerup] = []
        for p in self._powerups:
            p.y += 1
            if p.y >= ROWS:
                continue
            if (p.x, p.y) == (self._player_x, self._player_y):
                self._activate_powerup(p.kind)
            else:
                remaining.append(p)
        self._powerups = remaining

    def _collect_powerups_at_player(self) -> None:
        remaining: list[_Powerup] = []
        for p in self._powerups:
            if (p.x, p.y) == (self._player_x, self._player_y):
                self._activate_powerup(p.kind)
            else:
                remaining.append(p)
        self._powerups = remaining

    def _activate_powerup(self, kind: CellType) -> None:
        if kind == CellType.POWERUP_TRIPLE:
            self._active_powerup = "triple"
            self._last_event = "拾取道具: 三列齐射 (6.0 s)"
        else:
            self._active_powerup = "rapid"
            self._last_event = "拾取道具: 快速发射 (6.0 s)"
        self._powerup_remain_s = self.POWERUP_DURATION_S

    def _drop_obstacles_one_row(self) -> bool:
        new_obs: dict[tuple[int, int], int] = {}
        hit_bottom = False
        for (x, y), hp in self._obstacles.items():
            ny = y + 1
            if ny >= ROWS - 1:
                # Reached bottom row (y == 15) -> game over per task sheet
                hit_bottom = True
            new_obs[(x, min(ROWS - 1, ny))] = hp
        self._obstacles = new_obs
        return hit_bottom

    def _on_level_cleared(self) -> tuple[bool, float, str]:
        self._record_current_level(cleared=True)
        if not self._is_custom_level and self._level < 3:
            cleared_lvl = self._level
            self._level += 1
            self._setup_level(self._level)
            self._last_event = f"第 {cleared_lvl} 关通关！进入第 {self._level} 关"
            return False, 5.0, self._last_event

        self._status = GameStatus.WIN
        self._win_timer_s = 0.0
        self._bullets.clear()
        self._powerups.clear()
        self._last_event = "恭喜通关！屏幕显示 WIN"
        return True, 10.0, self._last_event

    def _record_current_level(self, cleared: bool) -> None:
        self._level_records[self._level] = LevelStats(
            level=self._level,
            elapsed_s=round(self._elapsed_s, 2),
            bullets_fired=self._bullets_fired,
            cleared=cleared,
        )

    def _level_label(self) -> str:
        return "自定义关" if self._is_custom_level else f"{self._level} 关"

    def _render_grids(self) -> tuple[list[list[int]], list[list[int]]]:
        layer = [[int(CellType.EMPTY) for _ in range(COLS)] for _ in range(ROWS)]
        gray = [[0 for _ in range(COLS)] for _ in range(ROWS)]

        if self._status == GameStatus.WIN:
            for y, row_str in enumerate(_WIN_BITMAP):
                for x, ch in enumerate(row_str):
                    if ch == "X":
                        layer[y][x] = int(CellType.PLAYER)
                        gray[y][x] = 3
            return layer, gray

        for (x, y), hp in self._obstacles.items():
            if 0 <= y < ROWS and 0 <= x < COLS:
                if hp >= 2:
                    layer[y][x] = int(CellType.OBSTACLE_2HP)
                    gray[y][x] = 3
                else:
                    layer[y][x] = int(CellType.OBSTACLE_1HP)
                    gray[y][x] = 2

        for p in self._powerups:
            if 0 <= p.y < ROWS and 0 <= p.x < COLS:
                layer[p.y][p.x] = int(p.kind)
                gray[p.y][p.x] = 3

        for b in self._bullets:
            if 0 <= b.y < ROWS and 0 <= b.x < COLS:
                layer[b.y][b.x] = int(CellType.BULLET)
                gray[b.y][b.x] = 1

        if self._status != GameStatus.IDLE:
            layer[self._player_y][self._player_x] = int(CellType.PLAYER)
            gray[self._player_y][self._player_x] = 3
        else:
            # Show standby player indicator at bottom center
            layer[ROWS - 1][3] = int(CellType.PLAYER)
            gray[ROWS - 1][3] = 2

        return layer, gray

    @staticmethod
    def _normalize_8x8(grid: list[list[int]]) -> list[list[int]]:
        out = [[0 for _ in range(COLS)] for _ in range(8)]
        for y in range(min(8, len(grid))):
            row = grid[y]
            for x in range(min(COLS, len(row))):
                v = int(row[x])
                out[y][x] = v if v in (0, 1, 2) else 1
        return out
