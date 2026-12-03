"""Preset dispatcher, 8x8 3-slot pixel editor, Flash I/O, and unit-labeled CSV export."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from serial_link import (
    COLS,
    LEVEL_ENDLESS,
    LEVEL_RAM_PRESET,
    CustomSlotData,
    LevelStats,
    ObsType,
    PresetConfig,
)
from simulator import generate_random_level_8x8

DEFAULT_PRESETS: list[PresetConfig] = [
    PresetConfig(preset_id=1, name="预设1: 新手 (仅1×1)", obs_type=ObsType.ONLY_1X1, drop_speed_rps=0.8, total_obs=12),
    PresetConfig(preset_id=2, name="预设2: 标准 (1×1+2×2)", obs_type=ObsType.MIX, drop_speed_rps=1.2, total_obs=18),
    PresetConfig(preset_id=3, name="预设3: 装甲挑战 (仅2×2)", obs_type=ObsType.ONLY_2X2, drop_speed_rps=1.8, total_obs=22),
]


def format_level_name(level: int) -> str:
    if level in (1, 2, 3):
        return f"第 {level} 关"
    if level in (4, 5, 6):
        return f"自定义 C{level - 3}"
    if level == LEVEL_RAM_PRESET:
        return "临时预设"
    if level == LEVEL_ENDLESS:
        return "无尽模式 ∞"
    return f"关卡 {level}"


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
        "击破障碍数(个)",
    ]

    total_time = 0.0
    total_bullets = 0
    total_hits = 0

    with out_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(headers)

        for lvl in sorted(level_records.keys()):
            rec = level_records[lvl]
            lvl_name = format_level_name(lvl)
            status_str = "已通关" if rec.cleared else "未通关"
            total_time += rec.elapsed_s
            total_bullets += rec.bullets_fired
            total_hits += rec.hits
            writer.writerow([
                now_str,
                lvl_name,
                preset_name,
                f"{drop_speed_rps:.2f}",
                status_str,
                f"{rec.elapsed_s:.2f}",
                rec.bullets_fired,
                rec.hits,
            ])

        writer.writerow([
            now_str,
            "总计",
            preset_name,
            f"{drop_speed_rps:.2f}",
            "-",
            f"{total_time:.2f}",
            total_bullets,
            total_hits,
        ])

    return out_path


class PresetPanel(QWidget):
    """Preset selector and obstacle/speed/count parameter sender."""

    preset_applied = Signal(object, bool)

    _OBS_TYPE_ITEMS = [
        ("1×1 + 2×2 混合", ObsType.MIX),
        ("仅 1×1 障碍", ObsType.ONLY_1X1),
        ("仅 2×2 装甲", ObsType.ONLY_2X2),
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

        self.total_obs_spin = QSpinBox(self)
        self.total_obs_spin.setRange(1, 50)
        self.total_obs_spin.setSuffix(" 个")
        form.addRow("障碍总数：", self.total_obs_spin)

        self.speed_spin = QDoubleSpinBox(self)
        self.speed_spin.setRange(0.5, 5.0)
        self.speed_spin.setSingleStep(0.1)
        self.speed_spin.setDecimals(1)
        self.speed_spin.setSuffix(" 行/s")
        form.addRow("下落速度：", self.speed_spin)

        layout.addLayout(form)

        btn_row = QHBoxLayout()
        self.apply_btn = QPushButton("仅下发预设", self)
        self.apply_start_btn = QPushButton("下发并立即试玩", self)
        for b in (self.apply_btn, self.apply_start_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_row.addWidget(self.apply_btn)
        btn_row.addWidget(self.apply_start_btn)
        layout.addLayout(btn_row)
        layout.addStretch(1)

        self.apply_btn.clicked.connect(lambda: self.preset_applied.emit(self.current_preset(), False))
        self.apply_start_btn.clicked.connect(lambda: self.preset_applied.emit(self.current_preset(), True))

        self._on_preset_selected(0)

    def current_preset(self) -> PresetConfig:
        base: PresetConfig = self.preset_combo.currentData()
        return PresetConfig(
            preset_id=base.preset_id,
            name=base.name,
            obs_type=ObsType(int(self.obs_type_combo.currentData())),
            drop_speed_rps=float(self.speed_spin.value()),
            total_obs=int(self.total_obs_spin.value()),
        )

    def _on_preset_selected(self, idx: int) -> None:
        preset: Optional[PresetConfig] = self.preset_combo.itemData(idx)
        if preset is None:
            return
        type_idx = self.obs_type_combo.findData(preset.obs_type)
        if type_idx >= 0:
            self.obs_type_combo.setCurrentIndex(type_idx)
        self.total_obs_spin.setValue(preset.total_obs)
        self.speed_spin.setValue(preset.drop_speed_rps)


class LevelEditorPanel(QWidget):
    """8x8 pixel obstacle editor with C1~C3 Flash slots, click edit, and random gen."""

    custom_level_sent = Signal(object, int, float, bool)
    flash_write_requested = Signal(object, int, float)
    flash_read_requested = Signal()

    _CELL_STYLES = {
        0: ("", "background-color: #1E293B; border: 1px solid #334155; color: #64748B;"),
        1: ("1", "background-color: #D97706; border: 1px solid #F59E0B; color: #FFFFFF; font-weight: bold;"),
        2: ("2", "background-color: #C026D3; border: 1px solid #E879F9; color: #FFFFFF; font-weight: bold;"),
    }

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._grid: list[list[int]] = [[0 for _ in range(COLS)] for _ in range(8)]
        self._buttons: list[list[QPushButton]] = []
        self._slots_cache: dict[int, CustomSlotData] = {}

        layout = QVBoxLayout(self)
        layout.setSpacing(6)

        slot_bar = QHBoxLayout()
        slot_bar.addWidget(QLabel("槽位：", self))
        self.slot_combo = QComboBox(self)
        self.slot_combo.addItem("C1 (槽位 1)", 0)
        self.slot_combo.addItem("C2 (槽位 2)", 1)
        self.slot_combo.addItem("C3 (槽位 3)", 2)
        self.slot_combo.currentIndexChanged.connect(self._on_slot_changed)
        slot_bar.addWidget(self.slot_combo, 1)

        slot_bar.addWidget(QLabel("速度：", self))
        self.speed_spin = QDoubleSpinBox(self)
        self.speed_spin.setRange(0.5, 5.0)
        self.speed_spin.setSingleStep(0.1)
        self.speed_spin.setDecimals(1)
        self.speed_spin.setValue(1.5)
        self.speed_spin.setSuffix(" 行/s")
        slot_bar.addWidget(self.speed_spin)
        layout.addLayout(slot_bar)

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
                btn.setFixedSize(25, 25)
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                btn.clicked.connect(lambda _=False, rx=x, ry=y: self._on_cell_clicked(rx, ry))
                grid_layout.addWidget(btn, y, x)
                row_btns.append(btn)
            self._buttons.append(row_btns)
        layout.addWidget(grid_widget, alignment=Qt.AlignmentFlag.AlignCenter)

        row1 = QHBoxLayout()
        self.random_btn = QPushButton("随机生成障碍", self)
        self.clear_btn = QPushButton("清空", self)
        self.send_btn = QPushButton("写入并试玩", self)
        for b in (self.random_btn, self.clear_btn, self.send_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row1.addWidget(self.random_btn)
        row1.addWidget(self.clear_btn)
        row1.addWidget(self.send_btn)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.flash_write_btn = QPushButton("烧录到所选槽位", self)
        self.flash_read_btn = QPushButton("回读全部槽位", self)
        for b in (self.flash_write_btn, self.flash_read_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row2.addWidget(self.flash_write_btn)
        row2.addWidget(self.flash_read_btn)
        layout.addLayout(row2)

        self.random_btn.clicked.connect(self.randomize)
        self.clear_btn.clicked.connect(self.clear_grid)
        self.send_btn.clicked.connect(
            lambda: self.custom_level_sent.emit(
                self.get_grid(),
                self.current_slot(),
                float(self.speed_spin.value()),
                True,
            )
        )
        self.flash_write_btn.clicked.connect(
            lambda: self.flash_write_requested.emit(
                self.get_grid(),
                self.current_slot(),
                float(self.speed_spin.value()),
            )
        )
        self.flash_read_btn.clicked.connect(self.flash_read_requested.emit)

        self._refresh_buttons()

    def current_slot(self) -> int:
        return int(self.slot_combo.currentData())

    def get_grid(self) -> list[list[int]]:
        return [row[:] for row in self._grid]

    def set_grid(self, grid_8x8: list[list[int]]) -> None:
        for y in range(8):
            for x in range(COLS):
                val = int(grid_8x8[y][x]) if y < len(grid_8x8) and x < len(grid_8x8[y]) else 0
                self._grid[y][x] = val if val in (0, 1, 2) else 1
        self._refresh_buttons()

    def set_flash_data(self, payload: Any) -> None:
        if isinstance(payload, list):
            self.set_grid(payload)
            return
        if isinstance(payload, dict) and "slots" in payload:
            self._slots_cache = dict(payload["slots"])
            self._apply_slot_from_cache(self.current_slot())

    def randomize(self) -> None:
        self.set_grid(generate_random_level_8x8())

    def clear_grid(self) -> None:
        self.set_grid([[0 for _ in range(COLS)] for _ in range(8)])

    def _on_slot_changed(self, _idx: int) -> None:
        self._apply_slot_from_cache(self.current_slot())

    def _apply_slot_from_cache(self, slot: int) -> None:
        info = self._slots_cache.get(slot)
        if info is None:
            return
        self.set_grid(info.grid_8x8)
        if info.valid:
            self.speed_spin.setValue(max(0.5, min(5.0, info.drop_speed_rps)))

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
