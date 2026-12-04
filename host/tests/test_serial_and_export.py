"""Tests for ThunderProtocolCodec (byte-level MCU parity), CSV export, and PySide6 UI."""

from __future__ import annotations

import csv
import ctypes
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

_HOST_DIR = str(Path(__file__).resolve().parents[1])
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)

from level_editor import DEFAULT_PRESETS, export_stats_csv
from main import MainWindow
from serial_link import (
    LEVEL_ENDLESS,
    ControlCmd,
    GameStatus,
    KeyMask,
    LevelStats,
    ObsType,
    PresetConfig,
    ProtocolNotBoundError,
    SerialConfig,
    SerialLink,
    ThunderProtocolCodec,
    UnboundProtocolCodec,
    crc16_ccitt,
    decode_state_payload,
)
from simulator import LocalSimulator


def test_serial_config_defaults_and_validation() -> None:
    cfg = SerialConfig(port="COM3")
    assert (cfg.baudrate, cfg.bytesize, cfg.stopbits, cfg.parity) == (115200, 8, 1.0, "N")
    kwargs = cfg.to_pyserial_kwargs()
    assert kwargs["port"] == "COM3"
    assert kwargs["baudrate"] == 115200

    with pytest.raises(ValueError):
        SerialConfig(port="").validate(require_port=True)
    with pytest.raises(ValueError):
        SerialConfig(port="COM3", bytesize=9).validate()
    with pytest.raises(ValueError):
        SerialConfig(port="COM3", parity="X").validate()


def test_key_mask_alignment_and_protocol_codec_roundtrip(tmp_path: Path) -> None:
    # Verify KeyMask matches KEY_BIT_* in mcu/app/types.h
    assert int(KeyMask.UP) == (1 << 0)
    assert int(KeyMask.DOWN) == (1 << 1)
    assert int(KeyMask.LEFT) == (1 << 2)
    assert int(KeyMask.RIGHT) == (1 << 3)
    assert int(KeyMask.FIRE) == (1 << 4)

    # Verify CRC16-CCITT test vector matching test_app.c
    assert crc16_ccitt(b"123456789") == 0x29B1

    codec = ThunderProtocolCodec()
    sim = LocalSimulator(flash_path=tmp_path / "proto.bin", seed=12)
    assert sim.using_c_backend is True

    # Feed 0x03 LEVEL_CFG frame directly to C firmware via sim_feed_proto
    grid = [[0 for _ in range(8)] for _ in range(8)]
    grid[7][2] = 1
    grid[7][3] = 2
    frame_cfg = codec.encode_custom_level(grid, slot=0, speed_rps=1.6, start_now=True)
    sim._feed_proto_frame(frame_cfg)  # noqa: SLF001

    st = sim.get_state()
    assert st.status == GameStatus.RUNNING
    assert st.level == 4  # C1
    assert st.drop_speed_rps == 1.6
    assert st.remaining_obstacles == 2

    # Pack a 0x10 STATE frame using real C payload and decode via ThunderProtocolCodec
    state_buf = ctypes.create_string_buffer(96)
    sim._lib.sim_get_state_payload(state_buf)  # noqa: SLF001
    state_frame = codec.pack_frame(0x10, state_buf.raw)
    pkts = codec.feed_rx(b"\x00\x99" + state_frame[:20])
    assert pkts == []
    pkts = codec.feed_rx(state_frame[20:])
    assert len(pkts) == 1
    assert pkts[0]["type"] == "state"
    assert pkts[0]["level"] == 4
    assert pkts[0]["remaining_obstacles"] == 2
    assert decode_state_payload(state_buf.raw)["drop_speed_rps"] == 1.6

    # Legacy unbound codec remains safely testable
    unbound = UnboundProtocolCodec()
    with pytest.raises(ProtocolNotBoundError):
        unbound.encode_key_mask(KeyMask.FIRE)
    assert SerialLink(codec=codec).send_key_mask(KeyMask.FIRE) is False


def test_export_stats_csv_with_units(tmp_path: Path) -> None:
    csv_path = tmp_path / "stats.csv"
    records = {
        1: LevelStats(level=1, elapsed_s=12.5, bullets_fired=20, hits=15, cleared=True),
        LEVEL_ENDLESS: LevelStats(level=LEVEL_ENDLESS, elapsed_s=30.0, bullets_fired=42, hits=24, cleared=False),
    }
    out = export_stats_csv(
        filepath=csv_path,
        level_records=records,
        preset_name=DEFAULT_PRESETS[0].name,
        drop_speed_rps=1.0,
    )
    assert out.exists()

    with out.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))

    assert rows[0] == [
        "记录时间",
        "关卡",
        "障碍预设",
        "下落速度(行/s)",
        "通关状态",
        "关卡耗时(s)",
        "发射子弹数(发)",
        "击破障碍数(个)",
    ]
    assert rows[1][1] == "第 1 关"
    assert rows[2][1] == "无尽模式 ∞"
    assert rows[3][1] == "总计"
    assert rows[3][5] == "42.50"
    assert rows[3][6] == "62"
    assert rows[3][7] == "39"


def test_main_window_offscreen_smoke(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    flash_file = tmp_path / "ui_flash.bin"
    win = MainWindow(flash_path=str(flash_file))

    # Start simulation
    win.start_btn.click()
    assert win.controller.current_state().status == GameStatus.RUNNING

    # Toggle matrix view mode
    win.view_mode_combo.setCurrentIndex(1)
    assert win.matrix_view.view_mode == "mono"
    win.view_mode_combo.setCurrentIndex(0)
    assert win.matrix_view.view_mode == "color"

    # Pause & restart
    win.pause_btn.click()
    assert win.controller.current_state().status == GameStatus.PAUSED
    win.restart_btn.click()
    assert win.controller.current_state().status == GameStatus.RUNNING

    # Quick level select to Endless mode
    endless_idx = win.level_select_combo.findData(LEVEL_ENDLESS)
    assert endless_idx >= 0
    win.level_select_combo.setCurrentIndex(endless_idx)
    win.load_level_btn.click()
    assert win.controller.current_state().level == LEVEL_ENDLESS

    # Apply preset & start immediately
    win.preset_panel.preset_combo.setCurrentIndex(2)
    win.preset_panel.apply_start_btn.click()
    assert win.controller.current_state().drop_speed_rps == DEFAULT_PRESETS[2].drop_speed_rps

    # Randomize 8x8 grid in C2 slot (index 1), burn & readback Flash
    win.level_editor.slot_combo.setCurrentIndex(1)
    win.level_editor.random_btn.click()
    generated = win.level_editor.get_grid()
    assert sum(1 for row in generated for v in row if v > 0) > 0
    win.level_editor.flash_write_btn.click()
    win.level_editor.clear_btn.click()
    assert sum(1 for row in win.level_editor.get_grid() for v in row if v > 0) == 0
    win.level_editor.flash_read_btn.click()
    assert win.level_editor.get_grid() == generated

    win.close()
    app.processEvents()


def test_keyboard_controls_and_quick_tap(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    flash_file = tmp_path / "kbd_flash.bin"
    win = MainWindow(flash_path=str(flash_file))
    win.start_btn.click()
    assert win.controller.current_state().status == GameStatus.RUNNING

    # Even if a closed QComboBox holds focus, WASD & Space control the C99 fighter
    win.mode_combo.setFocus()
    press_a = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier)
    release_a = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win.mode_combo, press_a)
    QApplication.sendEvent(win.mode_combo, release_a)

    win.controller._on_sim_tick()  # noqa: SLF001
    assert win.controller.current_state().player_xy[0] == 2

    press_space = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    release_space = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win, press_space)
    win.controller._on_sim_tick()  # noqa: SLF001
    QApplication.sendEvent(win, release_space)
    assert win.controller.current_state().bullets_fired >= 1

    # Toggle RL mode via UI button & R shortcut
    assert win.rl_mode_btn.isChecked() is False
    win.rl_mode_btn.click()
    assert win.controller.current_state().rl_mode is True
    assert win.rl_mode_btn.isChecked() is True

    press_r = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_R, Qt.KeyboardModifier.NoModifier)
    release_r = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_R, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win, press_r)
    QApplication.sendEvent(win, release_r)
    assert win.controller.current_state().rl_mode is False
    assert win.rl_mode_btn.isChecked() is False

    # Verify ControlCmd.SET_RL_MODE codec frame
    codec = ThunderProtocolCodec()
    rl_frame = codec.encode_command(ControlCmd.SET_RL_MODE, arg=1)
    assert rl_frame[2] == 0x02 and rl_frame[5] == 7 and rl_frame[6] == 1

    win.close()
    app.processEvents()
