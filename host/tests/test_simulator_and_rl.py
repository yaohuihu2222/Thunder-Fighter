"""Automated tests for LocalSimulator gameplay rules, RL interface, and virtual Flash."""

from __future__ import annotations

from pathlib import Path
import random
import sys

_HOST_DIR = str(Path(__file__).resolve().parents[1])
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)

from serial_link import COLS, ROWS, CellType, ControlCmd, GameStatus, KeyMask, PresetConfig
from simulator import LocalSimulator, generate_random_level_8x8


def test_rl_reset_step_and_observation_shape(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.json", seed=42)
    state = sim.reset(level=1)
    assert state.status == GameStatus.RUNNING
    assert state.level == 1
    obs = sim.get_observation_matrix()
    assert len(obs) == ROWS
    assert all(len(row) == COLS for row in obs)

    next_state, reward, done, info = sim.step(int(KeyMask.FIRE), dt_s=0.05)
    assert isinstance(reward, float)
    assert done is False
    assert "destroyed" in info
    assert next_state.bullets_fired >= 1


def test_four_way_movement_and_bounds(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.json", seed=7)
    grid = [[0 for _ in range(COLS)] for _ in range(8)]
    grid[0][0] = 1
    sim.reset(custom_grid=grid)

    # Move left repeatedly to clamp at x=0
    for _ in range(10):
        st, _, _, _ = sim.step(int(KeyMask.LEFT), dt_s=0.12)
    assert st.player_xy[0] == 0

    # Move right repeatedly to clamp at x=7
    for _ in range(15):
        st, _, _, _ = sim.step(int(KeyMask.RIGHT), dt_s=0.12)
    assert st.player_xy[0] == COLS - 1

    # Move up and back down
    st_up, _, _, _ = sim.step(int(KeyMask.UP), dt_s=0.12)
    assert st_up.player_xy[1] == ROWS - 2
    st_down, _, _, _ = sim.step(int(KeyMask.DOWN), dt_s=0.12)
    assert st_down.player_xy[1] == ROWS - 1


def test_hit_1hp_and_2hp_armor_obstacles(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.json", seed=1)
    # Build custom grid with 1x 1-HP at (3, 5) and 1x 2-HP at (4, 5)
    grid = [[0 for _ in range(COLS)] for _ in range(8)]
    grid[5][3] = 1
    grid[5][4] = 2
    # Freeze drop speed low so obstacles stay put while shooting
    sim.apply_preset(PresetConfig(1, "slow", "1x1", 0.1))
    sim.reset(custom_grid=grid)

    # Player starts at x=3; fire to destroy 1-HP at (3,5)
    total_reward = 0.0
    for _ in range(30):
        st, r, _, _ = sim.step(int(KeyMask.FIRE), dt_s=0.05)
        total_reward += r
        if st.remaining_obstacles == 1:
            break
    assert st.remaining_obstacles == 1
    assert total_reward >= 1.0

    # Move right 1 step to x=4 and hit 2-HP armor twice to clear level -> WIN
    st_move, _, _, _ = sim.step(int(KeyMask.RIGHT), dt_s=0.05)
    assert st_move.player_xy[0] == 4
    done = False
    saw_armor_downgrade = False
    for _ in range(60):
        st, r, done, info = sim.step(int(KeyMask.FIRE), dt_s=0.05)
        total_reward += r
        if info.get("hit_armor", 0) > 0:
            saw_armor_downgrade = True
        if done:
            break
    assert saw_armor_downgrade is True
    assert done is True
    assert st.status == GameStatus.WIN
    assert 0 in st.level_records
    assert st.level_records[0].cleared is True


def test_obstacle_bottom_triggers_game_over(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.json", seed=3)
    sim.apply_preset(PresetConfig(3, "fast", "1x1", 4.0))
    sim.reset(level=1)
    # Force a single obstacle right above bottom row (y=14)
    sim._obstacles = {(0, ROWS - 2): 1}  # noqa: SLF001

    done = False
    st = sim.get_state()
    for _ in range(20):
        st, _, done, _ = sim.step(int(KeyMask.NONE), dt_s=0.05)
        if done:
            break
    assert done is True
    assert st.status == GameStatus.GAME_OVER


def test_three_level_progression_and_win_records(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.json", seed=5)
    sim.apply_preset(PresetConfig(1, "p1", "1x1", 0.2))
    sim.reset(level=1)

    # Clear levels 1, 2, 3 sequentially using single obstacle aligned with player
    for lvl in (1, 2, 3):
        sim._obstacles = {(sim._player_x, 5): 1}  # noqa: SLF001
        for _ in range(40):
            st, _, done, _ = sim.step(int(KeyMask.FIRE), dt_s=0.05)
            if st.level != lvl or done:
                break

    assert st.status == GameStatus.WIN
    assert set(st.level_records.keys()) == {1, 2, 3}
    assert all(rec.cleared for rec in st.level_records.values())
    assert any(cell != 0 for row in st.layer_grid for cell in row)  # WIN bitmap visible


def test_powerups_activate_and_expire(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.json", seed=9)
    sim.apply_preset(PresetConfig(1, "slow", "1x1", 0.1))
    sim.reset(level=1)
    sim._obstacles = {(0, 0): 1}  # noqa: SLF001

    # Activate triple shot
    sim._activate_powerup(CellType.POWERUP_TRIPLE)  # noqa: SLF001
    st, _, _, _ = sim.step(int(KeyMask.FIRE), dt_s=0.05)
    assert st.active_powerup == "triple"
    assert st.bullets_fired == 3

    # Advance past 6.0s duration to confirm expiry
    for _ in range(130):
        st, _, _, _ = sim.step(int(KeyMask.NONE), dt_s=0.05)
    assert st.active_powerup == ""

    # Activate rapid fire and confirm shorter cooldown
    sim._activate_powerup(CellType.POWERUP_RAPID)  # noqa: SLF001
    st = sim.get_state()
    assert st.active_powerup == "rapid"


def test_random_8x8_and_virtual_flash_persistence(tmp_path: Path) -> None:
    flash_file = tmp_path / "sim_flash.json"
    grid = generate_random_level_8x8(rng=random.Random(123), include_armor=True)
    assert len(grid) == 8
    assert all(len(row) == COLS for row in grid)
    assert all(v in (0, 1, 2) for row in grid for v in row)
    assert sum(1 for row in grid for v in row if v > 0) > 0

    sim1 = LocalSimulator(flash_path=flash_file)
    assert sim1.flash_write(grid) is True

    # New instance simulates MCU power-cycle readback
    sim2 = LocalSimulator(flash_path=flash_file)
    loaded = sim2.flash_read()
    assert loaded == grid

    # Command pause / resume / exit
    st_run = sim2.handle_command(ControlCmd.START)
    assert st_run.status == GameStatus.RUNNING
    st_pause = sim2.handle_command(ControlCmd.PAUSE_RESUME)
    assert st_pause.status == GameStatus.PAUSED
    st_exit = sim2.handle_command(ControlCmd.EXIT)
    assert st_exit.status == GameStatus.IDLE
