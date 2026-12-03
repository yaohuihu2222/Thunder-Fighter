"""Tests for SerialConfig, UnboundProtocolCodec, CSV export, and offscreen PySide6 GUI."""

from __future__ import annotations

import csv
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
    ControlCmd,
    GameStatus,
    KeyMask,
    LevelStats,
    ProtocolNotBoundError,
    SerialConfig,
    SerialLink,
    UnboundProtocolCodec,
)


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


def test_key_mask_and_unbound_codec() -> None:
    combo = KeyMask.LEFT | KeyMask.FIRE
    assert int(combo) == ((1 << 0) | (1 << 4))
    assert "左" in combo.describe() and "发射" in combo.describe()

    codec = UnboundProtocolCodec()
    with pytest.raises(ProtocolNotBoundError):
        codec.encode_key_mask(combo)
    with pytest.raises(ProtocolNotBoundError):
        codec.encode_command(ControlCmd.START)

    assert codec.feed_rx(b"\xAA\x55\x01") == []
    assert codec.rx_bytes_total == 3

    # SerialLink handles closed port safely without raising
    link = SerialLink(codec=codec)
    assert link.send_key_mask(combo) is False


def test_export_stats_csv_with_units(tmp_path: Path) -> None:
    csv_path = tmp_path / "stats.csv"
    records = {
        1: LevelStats(level=1, elapsed_s=12.5, bullets_fired=20, cleared=True),
        2: LevelStats(level=2, elapsed_s=18.0, bullets_fired=31, cleared=True),
    }
    out = export_stats_csv(
        filepath=csv_path,
        level_records=records,
        preset_name=DEFAULT_PRESETS[0].name,
        drop_speed_rps=0.8,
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
    ]
    assert rows[1][1] == "第1关"
    assert rows[2][1] == "第2关"
    assert rows[3][1] == "总计"
    assert rows[3][5] == "30.50"
    assert rows[3][6] == "51"


def test_main_window_offscreen_smoke(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    flash_file = tmp_path / "ui_flash.json"
    win = MainWindow(flash_path=str(flash_file))

    # Start simulation & step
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

    # Apply preset
    win.preset_panel.preset_combo.setCurrentIndex(2)
    win.preset_panel.apply_btn.click()
    assert win.controller.current_state().drop_speed_rps == DEFAULT_PRESETS[2].drop_speed_rps

    # Randomize 8x8 grid, write & readback Flash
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
    flash_file = tmp_path / "kbd_flash.json"
    win = MainWindow(flash_path=str(flash_file))
    win.start_btn.click()
    assert win.controller.current_state().status == GameStatus.RUNNING

    # Ensure even if a closed QComboBox holds focus, WASD & Space still control the game
    win.mode_combo.setFocus()
    press_a = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier)
    release_a = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win.mode_combo, press_a)
    QApplication.sendEvent(win.mode_combo, release_a)

    # Tick once after quick tap: latched KeyMask.LEFT should move player from x=3 to x=2
    win.controller._on_sim_tick()  # noqa: SLF001
    assert win.controller.current_state().player_xy[0] == 2

    # Fire via Spacebar
    press_space = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    release_space = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win, press_space)
    win.controller._on_sim_tick()  # noqa: SLF001
    QApplication.sendEvent(win, release_space)
    assert win.controller.current_state().bullets_fired >= 1

    win.close()
    app.processEvents()
