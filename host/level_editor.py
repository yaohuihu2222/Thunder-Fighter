"""Preset dispatcher, 8x8 pixel level editor, virtual/MCU Flash actions, and CSV export."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from serial_link import COLS, LevelStats, PresetConfig
from simulator import generate_random_level_8x8

DEFAULT_PRESETS: list[PresetConfig] = [
    PresetConfig(preset_id=1, name="预设1: 新手 (1×1)", obstacle_type="1x1", drop_speed_rps=0.8),
    PresetConfig(preset_id=2, name="预设2: 标准 (1×1+2×2)", obstacle_type="1x1+2x2", drop_speed_rps=1.2),
    PresetConfig(preset_id=3, name="预设3: 进阶装甲 (混合+2血)", obstacle_type="mixed_armor", drop_speed_rps=1.8),
]


def export_stats_csv(
    filepath: str | Path,
    level_records: dict[int, LevelStats],
    preset_name: str,
    drop_speed_rps: float,
) -> Path:
    """Export per-level stats with explicit physical units to UTF-8-SIG CSV."""
    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    headers = [
        "记录时间",
        "关卡",
        "障碍预设",
        "下落速度(行/s)",
        "通关状态",
        "关卡耗时(s)",
        "发射子弹数(发)",
    ]

    total_time = 0.0
    total_bullets = 0

    with out_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(headers)

        for lvl in sorted(level_records.keys()):
            rec = level_records[lvl]
            lvl_name = "自定义关" if lvl == 0 else f"第{lvl}关"
            status_str = "已通关" if rec.cleared else "未通关"
            total_time += rec.elapsed_s
            total_bullets += rec.bullets_fired
            writer.writerow([
                now_str,
                lvl_name,
                preset_name,
                f"{drop_speed_rps:.2f}",
                status_str,
                f"{rec.elapsed_s:.2f}",
                rec.bullets_fired,
            ])

        writer.writerow([
            now_str,
            "总计",
            preset_name,
            f"{drop_speed_rps:.2f}",
            "-",
            f"{total_time:.2f}",
            total_bullets,
        ])

    return out_path


class PresetPanel(QWidget):
    """Preset selector and obstacle/speed parameter sender."""

    preset_applied = Signal(object)

    _OBS_TYPE_ITEMS = [
        ("仅 1×1 障碍", "1x1"),
        ("1×1 + 2×2 混合", "1x1+2x2"),
        ("混合 + 2血装甲", "mixed_armor"),
    ]

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        form = QFormLayout()
        self.preset_combo = QComboBox(self)
        for p in DEFAULT_PRESETS:
            self.preset_combo.addItem(p.name, p)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_selected)
        form.addRow("预设方案：", self.preset_combo)

        self.obs_type_combo = QComboBox(self)
        for label, key in self._OBS_TYPE_ITEMS:
            self.obs_type_combo.addItem(label, key)
        form.addRow("障碍类型：", self.obs_type_combo)

        self.speed_spin = QDoubleSpinBox(self)
        self.speed_spin.setRange(0.2, 5.0)
        self.speed_spin.setSingleStep(0.1)
        self.speed_spin.setDecimals(2)
        self.speed_spin.setSuffix(" 行/s")
        form.addRow("基础速度：", self.speed_spin)

        layout.addLayout(form)

        self.apply_btn = QPushButton("下发预设到控制器", self)
        self.apply_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.apply_btn.clicked.connect(self._emit_current_preset)
        layout.addWidget(self.apply_btn)
        layout.addStretch(1)

        self._on_preset_selected(0)

    def current_preset(self) -> PresetConfig:
        base: PresetConfig = self.preset_combo.currentData()
        return PresetConfig(
            preset_id=base.preset_id,
            name=base.name,
            obstacle_type=str(self.obs_type_combo.currentData()),
            drop_speed_rps=float(self.speed_spin.value()),
        )

    def _on_preset_selected(self, idx: int) -> None:
        preset: Optional[PresetConfig] = self.preset_combo.itemData(idx)
        if preset is None:
            return
        type_idx = self.obs_type_combo.findData(preset.obstacle_type)
        if type_idx >= 0:
            self.obs_type_combo.setCurrentIndex(type_idx)
        self.speed_spin.setValue(preset.drop_speed_rps)

    def _emit_current_preset(self) -> None:
        self.preset_applied.emit(self.current_preset())


class LevelEditorPanel(QWidget):
    """8x8 pixel obstacle editor with click editing, random generation, and Flash I/O."""

    custom_level_sent = Signal(object)
    flash_write_requested = Signal(object)
    flash_read_requested = Signal()

    _CELL_STYLES = {
        0: ("", "background-color: #1E293B; border: 1px solid #334155; color: #64748B;"),
        1: ("1", "background-color: #D97706; border: 1px solid #F59E0B; color: #FFFFFF; font-weight: bold;"),
        2: ("2", "background-color: #DC2626; border: 1px solid #F87171; color: #FFFFFF; font-weight: bold;"),
    }

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._grid: list[list[int]] = [[0 for _ in range(COLS)] for _ in range(8)]
        self._buttons: list[list[QPushButton]] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(6)

        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel("点选画笔：", self))
        self.brush_combo = QComboBox(self)
        self.brush_combo.addItem("点击循环 (空→1血→2血)", -1)
        self.brush_combo.addItem("普通障碍 (1血)", 1)
        self.brush_combo.addItem("装甲障碍 (2血)", 2)
        self.brush_combo.addItem("橡皮擦 (空)", 0)
        top_bar.addWidget(self.brush_combo, 1)
        layout.addLayout(top_bar)

        grid_widget = QWidget(self)
        grid_layout = QGridLayout(grid_widget)
        grid_layout.setSpacing(2)
        grid_layout.setContentsMargins(0, 0, 0, 0)

        for y in range(8):
            row_btns: list[QPushButton] = []
            for x in range(COLS):
                btn = QPushButton("", self)
                btn.setFixedSize(26, 26)
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                btn.clicked.connect(lambda _=False, rx=x, ry=y: self._on_cell_clicked(rx, ry))
                grid_layout.addWidget(btn, y, x)
                row_btns.append(btn)
            self._buttons.append(row_btns)
        layout.addWidget(grid_widget, alignment=Qt.AlignmentFlag.AlignCenter)

        row1 = QHBoxLayout()
        self.random_btn = QPushButton("随机生成障碍", self)
        self.clear_btn = QPushButton("清空", self)
        self.send_btn = QPushButton("下发试玩", self)
        for b in (self.random_btn, self.clear_btn, self.send_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row1.addWidget(self.random_btn)
        row1.addWidget(self.clear_btn)
        row1.addWidget(self.send_btn)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.flash_write_btn = QPushButton("烧录 Flash", self)
        self.flash_read_btn = QPushButton("回读 Flash", self)
        for b in (self.flash_write_btn, self.flash_read_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row2.addWidget(self.flash_write_btn)
        row2.addWidget(self.flash_read_btn)
        layout.addLayout(row2)

        self.random_btn.clicked.connect(self.randomize)
        self.clear_btn.clicked.connect(self.clear_grid)
        self.send_btn.clicked.connect(lambda: self.custom_level_sent.emit(self.get_grid()))
        self.flash_write_btn.clicked.connect(lambda: self.flash_write_requested.emit(self.get_grid()))
        self.flash_read_btn.clicked.connect(self.flash_read_requested.emit)

        self._refresh_buttons()

    def get_grid(self) -> list[list[int]]:
        return [row[:] for row in self._grid]

    def set_grid(self, grid_8x8: list[list[int]]) -> None:
        for y in range(8):
            for x in range(COLS):
                val = int(grid_8x8[y][x]) if y < len(grid_8x8) and x < len(grid_8x8[y]) else 0
                self._grid[y][x] = val if val in (0, 1, 2) else 1
        self._refresh_buttons()

    def randomize(self) -> None:
        self.set_grid(generate_random_level_8x8())

    def clear_grid(self) -> None:
        self.set_grid([[0 for _ in range(COLS)] for _ in range(8)])

    def _on_cell_clicked(self, x: int, y: int) -> None:
        mode = int(self.brush_combo.currentData())
        if mode == -1:
            self._grid[y][x] = (self._grid[y][x] + 1) % 3
        else:
            self._grid[y][x] = mode
        self._update_button(x, y)

    def _refresh_buttons(self) -> None:
        for y in range(8):
            for x in range(COLS):
                self._update_button(x, y)

    def _update_button(self, x: int, y: int) -> None:
        val = self._grid[y][x]
        text, style = self._CELL_STYLES[val]
        btn = self._buttons[y][x]
        btn.setText(text)
        btn.setStyleSheet(style)
