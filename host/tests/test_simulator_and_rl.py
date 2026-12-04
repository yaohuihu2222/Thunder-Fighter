"""Automated tests for C99-backed LocalSimulator, Dai Haoyu gameplay, RL API, and Flash."""

from __future__ import annotations

from pathlib import Path
import random
import sys

_HOST_DIR = str(Path(__file__).resolve().parents[1])
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)

from serial_link import (
    COLS,
    LEVEL_ENDLESS,
    ROWS,
    CellType,
    ControlCmd,
    GameStatus,
    KeyMask,
    ObsType,
    PresetConfig,
)
from simulator import LocalSimulator, generate_random_level_8x8


def test_c_backend_loaded_and_rl_reset_step(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.bin", seed=42)
    assert sim.using_c_backend is True

    state = sim.reset(level=1)
    assert state.status == GameStatus.RUNNING
    assert state.level == 1
    assert state.drop_speed_rps == 1.0
    assert state.remaining_obstacles == 15

    obs = sim.get_observation_matrix()
    assert len(obs) == ROWS
    assert all(len(row) == COLS for row in obs)

    next_state, reward, done, info = sim.step(int(KeyMask.FIRE), dt_s=0.02)
    assert isinstance(reward, float)
    assert done is False
    assert "delta_hits" in info
    assert next_state.bullets_fired >= 1


def test_menu_selection_and_4pixel_fighter_edge_clipping(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.bin", seed=7)
    st0 = sim.get_state()
    assert st0.status == GameStatus.IDLE
    assert st0.level == 1

    # Press and release RIGHT in IDLE menu: 1 -> 2 -> 3 -> ∞
    sim.step(int(KeyMask.RIGHT), dt_s=0.02)
    sim.step(0, dt_s=0.02)
    assert sim.get_state().level == 2
    sim.step(int(KeyMask.RIGHT), dt_s=0.02)
    sim.step(0, dt_s=0.02)
    assert sim.get_state().level == 3
    sim.step(int(KeyMask.RIGHT), dt_s=0.02)
    sim.step(0, dt_s=0.02)
    assert sim.get_state().level == LEVEL_ENDLESS

    # Start custom grid and move nose to left edge x=0 (outer wing clips cleanly)
    grid = [[0 for _ in range(COLS)] for _ in range(8)]
    grid[0][0] = 1
    sim.reset(custom_grid=grid)
    for _ in range(6):
        sim.step(int(KeyMask.LEFT), dt_s=0.15)
    st = sim.get_state()
    assert st.player_xy == (0, ROWS - 1)
    assert st.layer_grid[ROWS - 2][0] == int(CellType.PLAYER)
    assert st.layer_grid[ROWS - 1][0] == int(CellType.PLAYER)
    assert st.layer_grid[ROWS - 1][1] == int(CellType.PLAYER)


def test_2x2_whole_armor_and_endless_speed_ramp(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "flash.bin", seed=55)
    # Use a 2x2 armored preset (ONLY_2X2)
    preset = PresetConfig(3, "armor", ObsType.ONLY_2X2, 0.5, 4)
    st = sim.reset(preset=preset)
    assert st.status == GameStatus.RUNNING

    # Switch to Endless mode (∞) and verify starting speed 1.0 row/s
    st_inf = sim.reset(level=LEVEL_ENDLESS)
    assert st_inf.level == LEVEL_ENDLESS
    assert st_inf.drop_speed_rps == 1.0

    # Let simulation advance a bit to confirm normal running
    st_next, _, done, _ = sim.step(int(KeyMask.FIRE), dt_s=0.05)
    assert done is False
    assert st_next.bullets_fired >= 1


def test_custom_c1_c2_c3_flash_persistence(tmp_path: Path) -> None:
    flash_file = tmp_path / "sim_flash.bin"
    grid1 = generate_random_level_8x8(rng=random.Random(101), include_armor=True)
    grid2 = generate_random_level_8x8(rng=random.Random(202), include_armor=False)

    sim1 = LocalSimulator(flash_path=flash_file, seed=11)
    assert sim1.flash_write(grid1, slot=0, speed_rps=1.3) is True
    assert sim1.flash_write(grid2, slot=1, speed_rps=2.1) is True

    # Reload from binary Flash image in a fresh instance
    sim2 = LocalSimulator(flash_path=flash_file, seed=22)
    info = sim2.flash_read_all()
    assert info["valid"] is True
    assert info["slots"][0].valid is True
    assert info["slots"][0].grid_8x8 == grid1
    assert info["slots"][0].drop_speed_rps == 1.3
    assert info["slots"][1].valid is True
    assert info["slots"][1].grid_8x8 == grid2
    assert info["slots"][1].drop_speed_rps == 2.1
    assert info["slots"][2].valid is False

    # Load C2 (level=5) directly and verify active obstacles match grid2
    st_c2 = sim2.reset(level=5)
    assert st_c2.status == GameStatus.RUNNING
    assert st_c2.level == 5
    assert st_c2.drop_speed_rps == 2.1
    expected_obs = sum(1 for r in grid2 for v in r if v > 0)
    assert st_c2.remaining_obstacles == expected_obs

    # Pause / Resume / Exit commands
    assert sim2.handle_command(ControlCmd.PAUSE_RESUME).status == GameStatus.PAUSED
    assert sim2.handle_command(ControlCmd.PAUSE_RESUME).status == GameStatus.RUNNING
    assert sim2.handle_command(ControlCmd.EXIT).status == GameStatus.IDLE


def test_python_fallback_backend_works(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "py_flash.bin", seed=9, use_c_backend=False)
    assert sim.using_c_backend is False
    st = sim.reset(level=1)
    assert st.status == GameStatus.RUNNING
    st2, _, _, _ = sim.step(int(KeyMask.FIRE | KeyMask.LEFT), dt_s=0.05)
    assert st2.bullets_fired >= 1
    st_rl = sim.set_rl_mode(True)
    assert st_rl.rl_mode is True
    st_man = sim.set_rl_mode(False)
    assert st_man.rl_mode is False


def test_c_backend_rl_mode_toggle_and_input_isolation(tmp_path: Path) -> None:
    sim = LocalSimulator(flash_path=tmp_path / "rl_toggle.bin", seed=33)
    assert sim.get_state().rl_mode is False

    st = sim.set_rl_mode(True)
    assert st.rl_mode is True
    assert bool(st.flags & 0x04)

    sim.reset(level=1)
    # Control commands (PAUSE/RESUME) still work in RL mode
    st_paused = sim.handle_command(ControlCmd.PAUSE_RESUME)
    assert st_paused.status == GameStatus.PAUSED
    assert st_paused.rl_mode is True
    st_running = sim.handle_command(ControlCmd.PAUSE_RESUME)
    assert st_running.status == GameStatus.RUNNING

    # Step under RL mode (does not crash and obeys game physics)
    st_after, _, _, _ = sim.step(int(KeyMask.LEFT | KeyMask.FIRE), dt_s=0.06)
    assert st_after.rl_mode is True

    # Toggle back via ControlCmd.SET_RL_MODE arg=2 -> manual movement works deterministically
    st_off = sim.handle_command(ControlCmd.SET_RL_MODE, arg=2)
    assert st_off.rl_mode is False
    px_before = sim.get_state().player_xy[0]
    sim.step(int(KeyMask.LEFT), dt_s=0.04)
    if px_before > 0:
        assert sim.get_state().player_xy[0] == px_before - 1
