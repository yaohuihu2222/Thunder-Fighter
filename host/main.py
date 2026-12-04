"""Thunder-Fighter Python (PySide6) host application entry point."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import sys
from typing import Optional

_HOST_DIR = str(Path(__file__).resolve().parent)
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from level_editor import LevelEditorPanel, PresetPanel, export_stats_csv, format_level_name
from matrix_view import MatrixView
from serial_link import (
    LEVEL_ENDLESS,
    ControlCmd,
    GameState,
    GameStatus,
    KeyMask,
    LevelStats,
    LinkController,
    SerialConfig,
    list_available_ports,
)


class MainWindow(QMainWindow):
    """Compact, RL-decoupled PySide6 host UI backed by C99 firmware & 0xAA55 protocol."""

    _STATUS_TEXT = {
        GameStatus.IDLE: "主界面",
        GameStatus.RUNNING: "运行中",
        GameStatus.PAUSED: "已暂停",
        GameStatus.WIN: "通关 (WIN)",
        GameStatus.GAME_OVER: "失败 (X)",
    }

    _KEY_MAP = {
        Qt.Key.Key_A: KeyMask.LEFT,
        Qt.Key.Key_Left: KeyMask.LEFT,
        Qt.Key.Key_D: KeyMask.RIGHT,
        Qt.Key.Key_Right: KeyMask.RIGHT,
        Qt.Key.Key_W: KeyMask.UP,
        Qt.Key.Key_Up: KeyMask.UP,
        Qt.Key.Key_S: KeyMask.DOWN,
        Qt.Key.Key_Down: KeyMask.DOWN,
        Qt.Key.Key_Space: KeyMask.FIRE,
        Qt.Key.Key_J: KeyMask.FIRE,
    }

    _VK_MAP = {
        0x41: KeyMask.LEFT,   # 'A'
        0x25: KeyMask.LEFT,   # VK_LEFT
        0x44: KeyMask.RIGHT,  # 'D'
        0x27: KeyMask.RIGHT,  # VK_RIGHT
        0x57: KeyMask.UP,     # 'W'
        0x26: KeyMask.UP,     # VK_UP
        0x53: KeyMask.DOWN,   # 'S'
        0x28: KeyMask.DOWN,   # VK_DOWN
        0x20: KeyMask.FIRE,   # VK_SPACE
        0x4A: KeyMask.FIRE,   # 'J'
    }

    def __init__(self, flash_path: Optional[str] = None) -> None:
        super().__init__()
        self.setWindowTitle("Thunder-Fighter 上位机 (胡耀辉)")
        self.resize(1160, 700)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)

        self.controller = LinkController(flash_path=flash_path, parent=self)
        self._latest_state = GameState()
        self._keyboard_mask = KeyMask.NONE
        self._button_mask = KeyMask.NONE
        self._last_stats_rows: Optional[list[tuple[str, str, str, str, str]]] = None

        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.setInterval(60)
        self._heartbeat_timer.timeout.connect(self.controller.send_key_heartbeat)
        self._heartbeat_timer.start()

        self._build_ui()
        self._connect_signals()
        self._refresh_ports()
        self._apply_theme()

        backend_tag = "C99 固件引擎" if self.controller.sim.using_c_backend else "Python 兜底引擎"
        self.link_status_label.setText(f"当前：本地模拟模式 ({backend_tag})")

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self.controller.start_loop()
        self.setFocus()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        root.addWidget(self._build_left_column(), 3)
        root.addWidget(self._build_center_column(), 4)
        root.addWidget(self._build_right_column(), 5)

    def _build_left_column(self) -> QWidget:
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # 1. Link & Serial 5-parameter configuration
        serial_box = QGroupBox("通信与串口设置", panel)
        serial_form = QFormLayout(serial_box)
        serial_form.setSpacing(6)

        self.mode_combo = QComboBox(serial_box)
        self.mode_combo.addItem("本地模拟 (C99 固件 / RL)", "sim")
        self.mode_combo.addItem("真实串口 (STM32 0xAA55)", "serial")
        serial_form.addRow("运行模式：", self.mode_combo)

        port_row = QHBoxLayout()
        self.port_combo = QComboBox(serial_box)
        self.refresh_ports_btn = QPushButton("刷新", serial_box)
        self.refresh_ports_btn.setFixedWidth(54)
        self.refresh_ports_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        port_row.addWidget(self.port_combo, 1)
        port_row.addWidget(self.refresh_ports_btn)
        serial_form.addRow("端口：", port_row)

        self.baud_combo = QComboBox(serial_box)
        for b in (9600, 38400, 57600, 115200, 230400, 460800):
            self.baud_combo.addItem(str(b), b)
        self.baud_combo.setCurrentText("115200")
        serial_form.addRow("波特率：", self.baud_combo)

        self.bytesize_combo = QComboBox(serial_box)
        for bs in (5, 6, 7, 8):
            self.bytesize_combo.addItem(f"{bs} bit", bs)
        self.bytesize_combo.setCurrentIndex(3)
        serial_form.addRow("数据位：", self.bytesize_combo)

        self.stopbits_combo = QComboBox(serial_box)
        for label, val in (("1", 1.0), ("1.5", 1.5), ("2", 2.0)):
            self.stopbits_combo.addItem(label, val)
        serial_form.addRow("停止位：", self.stopbits_combo)

        self.parity_combo = QComboBox(serial_box)
        for label, code in (("N (无校验)", "N"), ("E (偶校验)", "E"), ("O (奇校验)", "O"), ("M (标志)", "M"), ("S (空格)", "S")):
            self.parity_combo.addItem(label, code)
        serial_form.addRow("校验位：", self.parity_combo)

        self.connect_btn = QPushButton("连接串口", serial_box)
        self.connect_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.connect_btn.setEnabled(False)
        serial_form.addRow(self.connect_btn)

        self.link_status_label = QLabel("当前：本地模拟模式就绪", serial_box)
        self.link_status_label.setWordWrap(True)
        self.link_status_label.setStyleSheet("color: #38BDF8; font-size: 11px;")
        serial_form.addRow(self.link_status_label)

        layout.addWidget(serial_box)

        # 2. Run control & Quick level select
        ctrl_box = QGroupBox("运行与选关控制", panel)
        ctrl_vbox = QVBoxLayout(ctrl_box)
        ctrl_vbox.setSpacing(6)

        ctrl_grid = QGridLayout()
        ctrl_grid.setSpacing(6)
        self.start_btn = QPushButton("开始", ctrl_box)
        self.pause_btn = QPushButton("暂停/继续", ctrl_box)
        self.restart_btn = QPushButton("重新开始", ctrl_box)
        self.exit_btn = QPushButton("退出", ctrl_box)
        for btn in (self.start_btn, self.pause_btn, self.restart_btn, self.exit_btn):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        ctrl_grid.addWidget(self.start_btn, 0, 0)
        ctrl_grid.addWidget(self.pause_btn, 0, 1)
        ctrl_grid.addWidget(self.restart_btn, 1, 0)
        ctrl_grid.addWidget(self.exit_btn, 1, 1)
        ctrl_vbox.addLayout(ctrl_grid)

        lvl_row = QHBoxLayout()
        self.level_select_combo = QComboBox(ctrl_box)
        for label, lv_id in (
            ("第 1 关 (1.0 行/s)", 1),
            ("第 2 关 (1.5 行/s)", 2),
            ("第 3 关 (2.0 行/s)", 3),
            ("无尽模式 (∞)", LEVEL_ENDLESS),
            ("自定义 C1", 4),
            ("自定义 C2", 5),
            ("自定义 C3", 6),
        ):
            self.level_select_combo.addItem(label, lv_id)
        self.load_level_btn = QPushButton("直达开局", ctrl_box)
        self.load_level_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lvl_row.addWidget(self.level_select_combo, 1)
        lvl_row.addWidget(self.load_level_btn)
        ctrl_vbox.addLayout(lvl_row)

        self.rl_mode_btn = QPushButton("操作模式：正常手动 (按 R 切换 RL)", ctrl_box)
        self.rl_mode_btn.setCheckable(True)
        self.rl_mode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        ctrl_vbox.addWidget(self.rl_mode_btn)

        layout.addWidget(ctrl_box)

        # 3. Directional & Fire UI buttons + active bitmask readout
        pad_box = QGroupBox("方向与射击控制", panel)
        pad_layout = QVBoxLayout(pad_box)
        pad_grid = QGridLayout()
        pad_grid.setSpacing(6)

        self.up_btn = QPushButton("上 (W)", pad_box)
        self.left_btn = QPushButton("左 (A)", pad_box)
        self.down_btn = QPushButton("下 (S)", pad_box)
        self.right_btn = QPushButton("右 (D)", pad_box)
        self.fire_btn = QPushButton("发射 / 确认 (Space)", pad_box)

        self._btn_mask_map = {
            self.up_btn: KeyMask.UP,
            self.left_btn: KeyMask.LEFT,
            self.down_btn: KeyMask.DOWN,
            self.right_btn: KeyMask.RIGHT,
            self.fire_btn: KeyMask.FIRE,
        }
        for btn, bit in self._btn_mask_map.items():
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.pressed.connect(lambda b=bit: self._on_ui_btn_pressed(b))
            btn.released.connect(lambda b=bit: self._on_ui_btn_released(b))

        pad_grid.addWidget(self.up_btn, 0, 1)
        pad_grid.addWidget(self.left_btn, 1, 0)
        pad_grid.addWidget(self.down_btn, 1, 1)
        pad_grid.addWidget(self.right_btn, 1, 2)
        pad_grid.addWidget(self.fire_btn, 2, 0, 1, 3)
        pad_layout.addLayout(pad_grid)

        self.mask_label = QLabel("按键掩码: 0x00 (无)", pad_box)
        self.mask_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mask_label.setStyleSheet("color: #CBD5E1; font-size: 11px;")
        pad_layout.addWidget(self.mask_label)

        hint = QLabel("待机 A/D 选关 · 战斗 WASD + Space/J 同步操作", pad_box)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet("color: #94A3B8; font-size: 11px;")
        pad_layout.addWidget(hint)

        layout.addWidget(pad_box)
        layout.addStretch(1)
        return panel

    def _build_center_column(self) -> QWidget:
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        title = QLabel("16×8 LED 点阵实时状态", panel)
        title.setStyleSheet("font-weight: bold; font-size: 13px;")
        header.addWidget(title)
        header.addStretch(1)

        self.view_mode_combo = QComboBox(panel)
        self.view_mode_combo.addItem("彩色分层视图", "color")
        self.view_mode_combo.addItem("物理单色视图 (伪灰度)", "mono")
        self.view_mode_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header.addWidget(self.view_mode_combo)
        layout.addLayout(header)

        self.matrix_view = MatrixView(panel)
        layout.addWidget(self.matrix_view, 1)

        self.game_banner_label = QLabel("状态: 主界面 | 选中: 第 1 关 | 道具: 无", panel)
        self.game_banner_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.game_banner_label.setStyleSheet(
            "background-color: #1E293B; border: 1px solid #334155; padding: 6px; border-radius: 4px;"
        )
        layout.addWidget(self.game_banner_label)
        return panel

    def _build_right_column(self) -> QWidget:
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # 1. Telemetry readout with explicit units
        tele_box = QGroupBox("实时遥测参数", panel)
        tele_grid = QGridLayout(tele_box)
        tele_grid.setSpacing(6)

        self.speed_value_label = self._make_metric_card(tele_box, "下落速度", "1.0 行/s")
        self.obs_value_label = self._make_metric_card(tele_box, "剩余障碍", "15 个")
        self.hits_value_label = self._make_metric_card(tele_box, "击破障碍", "0 个")
        self.time_value_label = self._make_metric_card(tele_box, "本关耗时", "0.00 s")
        self.bullets_value_label = self._make_metric_card(tele_box, "发射子弹", "0 发")
        self.level_value_label = self._make_metric_card(tele_box, "当前模式", "第 1 关")

        tele_grid.addWidget(self.speed_value_label[0], 0, 0)
        tele_grid.addWidget(self.obs_value_label[0], 0, 1)
        tele_grid.addWidget(self.hits_value_label[0], 0, 2)
        tele_grid.addWidget(self.time_value_label[0], 1, 0)
        tele_grid.addWidget(self.bullets_value_label[0], 1, 1)
        tele_grid.addWidget(self.level_value_label[0], 1, 2)
        layout.addWidget(tele_box)

        # 2. Per-level stats table + CSV export
        stats_box = QGroupBox("分关统计记录", panel)
        stats_layout = QVBoxLayout(stats_box)
        stats_layout.setSpacing(6)

        self.stats_table = QTableWidget(3, 5, stats_box)
        self.stats_table.setHorizontalHeaderLabels(["关卡", "耗时 (s)", "子弹 (发)", "击破 (个)", "状态"])
        self.stats_table.verticalHeader().setVisible(False)
        self.stats_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.stats_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.stats_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stats_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.stats_table.setFixedHeight(132)
        stats_layout.addWidget(self.stats_table)

        export_row = QHBoxLayout()
        self.event_label = QLabel("就绪", stats_box)
        self.event_label.setStyleSheet("color: #94A3B8; font-size: 11px;")
        self.export_csv_btn = QPushButton("导出统计 CSV", stats_box)
        self.export_csv_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        export_row.addWidget(self.event_label, 1)
        export_row.addWidget(self.export_csv_btn)
        stats_layout.addLayout(export_row)
        layout.addWidget(stats_box)

        # 3. Preset & 8x8 level editor tabs
        self.tabs = QTabWidget(panel)
        self.preset_panel = PresetPanel(self.tabs)
        self.level_editor = LevelEditorPanel(self.tabs)
        self.tabs.addTab(self.preset_panel, "预设下发")
        self.tabs.addTab(self.level_editor, "8×8 关卡与 Flash (C1~C3)")
        layout.addWidget(self.tabs, 1)

        return panel

    def _make_metric_card(self, parent: QWidget, title: str, initial: str) -> tuple[QWidget, QLabel]:
        card = QWidget(parent)
        card.setStyleSheet("background-color: #1E293B; border: 1px solid #334155; border-radius: 4px;")
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(8, 5, 8, 5)
        vbox.setSpacing(2)
        t_lbl = QLabel(title, card)
        t_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; border: none;")
        v_lbl = QLabel(initial, card)
        v_lbl.setStyleSheet("color: #F8FAFC; font-size: 14px; font-weight: bold; border: none;")
        vbox.addWidget(t_lbl)
        vbox.addWidget(v_lbl)
        return card, v_lbl

    # ------------------------------------------------------------------
    # Signal Wiring & Event Handlers
    # ------------------------------------------------------------------

    def _connect_signals(self) -> None:
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.refresh_ports_btn.clicked.connect(self._refresh_ports)
        self.connect_btn.clicked.connect(self._on_connect_clicked)

        self.start_btn.clicked.connect(lambda: (self.controller.send_command(ControlCmd.START), self.setFocus()))
        self.pause_btn.clicked.connect(lambda: (self.controller.send_command(ControlCmd.PAUSE_RESUME), self.setFocus()))
        self.restart_btn.clicked.connect(lambda: (self.controller.send_command(ControlCmd.RESTART), self.setFocus()))
        self.exit_btn.clicked.connect(lambda: (self._on_exit_clicked(), self.setFocus()))
        self.load_level_btn.clicked.connect(self._on_load_level_clicked)
        self.rl_mode_btn.clicked.connect(self._on_rl_mode_toggled)

        self.view_mode_combo.currentIndexChanged.connect(
            lambda: self.matrix_view.set_view_mode(str(self.view_mode_combo.currentData()))
        )

        for combo in (
            self.mode_combo,
            self.port_combo,
            self.baud_combo,
            self.bytesize_combo,
            self.stopbits_combo,
            self.parity_combo,
            self.level_select_combo,
            self.view_mode_combo,
            self.preset_panel.preset_combo,
            self.preset_panel.obs_type_combo,
            self.level_editor.slot_combo,
            self.level_editor.brush_combo,
        ):
            combo.activated.connect(lambda *_: self.setFocus())

        self.preset_panel.preset_applied.connect(
            lambda preset, start_now: (self.controller.send_preset(preset, start_now=start_now), self.setFocus())
        )
        self.level_editor.custom_level_sent.connect(
            lambda grid, slot, spd, start_now: (
                self.controller.send_custom_level(grid, slot=slot, speed_rps=spd, start_now=start_now),
                self.setFocus(),
            )
        )
        self.level_editor.flash_write_requested.connect(
            lambda grid, slot, spd: (self.controller.flash_write(grid, slot=slot, speed_rps=spd), self.setFocus())
        )
        self.level_editor.flash_read_requested.connect(lambda: (self.controller.flash_read(), self.setFocus()))
        self.export_csv_btn.clicked.connect(self._on_export_csv)

        self.controller.state_updated.connect(self._on_state_updated)
        self.controller.flash_loaded.connect(self.level_editor.set_flash_data)
        self.controller.connection_changed.connect(self._on_connection_changed)
        self.controller.log_message.connect(self._on_log_message)

    def _refresh_ports(self) -> None:
        current = self.port_combo.currentData()
        self.port_combo.clear()
        ports = list_available_ports()
        if not ports:
            self.port_combo.addItem("未检测到串口", "")
        else:
            for dev, desc in ports:
                self.port_combo.addItem(f"{dev} - {desc}", dev)
            if current:
                idx = self.port_combo.findData(current)
                if idx >= 0:
                    self.port_combo.setCurrentIndex(idx)

    def _on_mode_changed(self) -> None:
        mode = str(self.mode_combo.currentData())
        self.controller.set_mode(mode)
        is_serial = mode == "serial"
        self.connect_btn.setEnabled(is_serial)
        self.connect_btn.setText("连接串口")

    def _on_connect_clicked(self) -> None:
        if self.connect_btn.text() == "断开串口":
            self.controller.disconnect_serial()
            return
        cfg = SerialConfig(
            port=str(self.port_combo.currentData() or ""),
            baudrate=int(self.baud_combo.currentData()),
            bytesize=int(self.bytesize_combo.currentData()),
            stopbits=float(self.stopbits_combo.currentData()),
            parity=str(self.parity_combo.currentData()),
        )
        ok = self.controller.connect_serial(cfg)
        if ok:
            self.connect_btn.setText("断开串口")

    def _on_connection_changed(self, connected: bool, message: str) -> None:
        self.link_status_label.setText(f"当前：{message}")
        color = "#22C55E" if connected else "#F59E0B"
        self.link_status_label.setStyleSheet(f"color: {color}; font-size: 11px;")
        if self.controller.mode == "serial" and not connected:
            self.connect_btn.setText("连接串口")

    def _on_log_message(self, msg: str) -> None:
        self.event_label.setText(msg)

    def _on_exit_clicked(self) -> None:
        self.controller.send_command(ControlCmd.EXIT)

    def _on_load_level_clicked(self) -> None:
        lv_id = int(self.level_select_combo.currentData())
        self.controller.load_level(lv_id)
        self.setFocus()

    def _on_rl_mode_toggled(self, checked: bool) -> None:
        self.controller.set_rl_mode(checked)
        self.setFocus()

    def _on_ui_btn_pressed(self, bit: KeyMask) -> None:
        self._button_mask |= bit
        self._sync_key_mask()

    def _on_ui_btn_released(self, bit: KeyMask) -> None:
        self._button_mask &= ~bit
        self._sync_key_mask()

    def _sync_key_mask(self) -> None:
        combined = self._keyboard_mask | self._button_mask
        if not (self._latest_state.rl_mode and self._latest_state.status == GameStatus.RUNNING):
            self.mask_label.setText(f"按键掩码: 0x{int(combined):02X} ({combined.describe()})")
        self.controller.set_key_mask(combined)

    def _on_state_updated(self, state: GameState) -> None:
        self._latest_state = state
        self.matrix_view.set_state(state)

        status_str = self._STATUS_TEXT.get(state.status, str(state.status.value))
        lvl_str = format_level_name(state.level)
        if state.active_powerup == "triple":
            pwr_str = f"三列齐射 ({state.powerup_remain_s:.1f} s)"
        elif state.active_powerup == "rapid":
            pwr_str = f"快速发射 ({state.powerup_remain_s:.1f} s)"
        else:
            pwr_str = "无"

        self._sync_rl_mode_ui(state)

        if state.slot_empty:
            self.game_banner_label.setText(f"提示：{lvl_str} 尚未设置，请先烧录 C1~C3！")
        else:
            op_tag = "[RL 自动]" if state.rl_mode else "[手动]"
            self.game_banner_label.setText(f"{op_tag} 状态: {status_str} | 关卡: {lvl_str} | 道具: {pwr_str}")

        if state.status == GameStatus.IDLE and state.level == LEVEL_ENDLESS:
            self.speed_value_label[1].setText(f"{state.drop_speed_rps:.1f}+ 行/s")
            self.obs_value_label[1].setText("无限")
        elif state.status == GameStatus.IDLE and state.drop_speed_rps <= 0.0:
            self.speed_value_label[1].setText("未设置")
            self.obs_value_label[1].setText("未设置")
        else:
            self.speed_value_label[1].setText(f"{state.drop_speed_rps:.1f} 行/s")
            self.obs_value_label[1].setText("无限" if state.level == LEVEL_ENDLESS else f"{state.remaining_obstacles} 个")

        self.hits_value_label[1].setText(f"{state.hits} 个")
        self.time_value_label[1].setText(f"{state.elapsed_s:.2f} s")
        self.bullets_value_label[1].setText(f"{state.bullets_fired} 发")
        self.level_value_label[1].setText(lvl_str)

        self._update_stats_table(state)

    def _sync_rl_mode_ui(self, state: GameState) -> None:
        was_blocked = self.rl_mode_btn.blockSignals(True)
        self.rl_mode_btn.setChecked(state.rl_mode)
        self.rl_mode_btn.blockSignals(was_blocked)
        if state.rl_mode:
            self.rl_mode_btn.setText("操作模式：强化学习 RL 自动作战 (R 切回手动)")
            self.rl_mode_btn.setStyleSheet(
                "background-color: #15803D; border: 1px solid #22C55E; color: #FFFFFF; font-weight: bold;"
            )
            if state.status == GameStatus.RUNNING:
                self.mask_label.setText("RL 自动接管中（方向/射击屏蔽，控制键可用）")
        else:
            self.rl_mode_btn.setText("操作模式：正常手动 (按 R 切换 RL)")
            self.rl_mode_btn.setStyleSheet("")
            combined = self._keyboard_mask | self._button_mask
            self.mask_label.setText(f"按键掩码: 0x{int(combined):02X} ({combined.describe()})")

    def _update_stats_table(self, state: GameState) -> None:
        levels = [1, 2, 3]
        for extra_lv in sorted(state.level_records.keys()):
            if extra_lv not in levels:
                levels.append(extra_lv)
        if state.level not in levels and state.status in (GameStatus.RUNNING, GameStatus.PAUSED):
            levels.append(state.level)

        rows_data: list[tuple[str, str, str, str, str]] = []
        for lvl in levels:
            lvl_name = format_level_name(lvl)
            if state.level == lvl and state.status in (GameStatus.RUNNING, GameStatus.PAUSED):
                elapsed_txt = f"{state.elapsed_s:.2f}"
                bullet_txt = str(state.bullets_fired)
                hits_txt = str(state.hits)
                st_txt = "进行中" if state.status == GameStatus.RUNNING else "已暂停"
            elif lvl in state.level_records:
                rec = state.level_records[lvl]
                elapsed_txt = f"{rec.elapsed_s:.2f}"
                bullet_txt = str(rec.bullets_fired)
                hits_txt = str(rec.hits)
                st_txt = ("已通关★" if rec.is_new_record else "已通关") if rec.cleared else "未通关"
            else:
                elapsed_txt = "-"
                bullet_txt = "-"
                hits_txt = "-"
                st_txt = "未开始"
            rows_data.append((lvl_name, elapsed_txt, bullet_txt, hits_txt, st_txt))

        if rows_data == self._last_stats_rows:
            return
        self._last_stats_rows = rows_data
        self.stats_table.setRowCount(len(rows_data))

        for row_idx, row_vals in enumerate(rows_data):
            for col_idx, val in enumerate(row_vals):
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.stats_table.setItem(row_idx, col_idx, item)

    def _build_export_records(self) -> dict[int, LevelStats]:
        records = dict(self._latest_state.level_records)
        st = self._latest_state
        if st.level not in records and (st.elapsed_s > 0.0 or st.bullets_fired > 0 or st.hits > 0):
            records[st.level] = LevelStats(
                level=st.level,
                elapsed_s=st.elapsed_s,
                bullets_fired=st.bullets_fired,
                hits=st.hits,
                cleared=False,
            )
        return records

    def _on_export_csv(self) -> None:
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "导出统计结果 CSV",
            str(Path.cwd() / "thunder_fighter_stats.csv"),
            "CSV Files (*.csv)",
        )
        if not filepath:
            return
        preset = self.preset_panel.current_preset()
        records = self._build_export_records()
        out_path = export_stats_csv(
            filepath=filepath,
            level_records=records,
            preset_name=preset.name,
            drop_speed_rps=self._latest_state.drop_speed_rps,
        )
        self.event_label.setText(f"已导出 CSV: {out_path.name}")
        QMessageBox.information(self, "导出成功", f"统计数据已保存至：\n{out_path}")

    # ------------------------------------------------------------------
    # Global Keyboard Handling (WASD / Arrow Keys + Space / J / Enter)
    # ------------------------------------------------------------------

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype == QEvent.Type.WindowDeactivate:
            if self._keyboard_mask != KeyMask.NONE or self._button_mask != KeyMask.NONE:
                self._keyboard_mask = KeyMask.NONE
                self._button_mask = KeyMask.NONE
                self._sync_key_mask()
            return False

        if etype in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and isinstance(event, QKeyEvent):
            focus_w = QApplication.focusWidget()
            if isinstance(focus_w, (QAbstractSpinBox, QLineEdit)) or (
                isinstance(focus_w, QComboBox) and focus_w.view().isVisible()
            ):
                return False

            key = Qt.Key(event.key())
            if etype == QEvent.Type.KeyPress and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
                    self.controller.send_command(ControlCmd.START)
                return True

            if etype == QEvent.Type.KeyPress and (key == Qt.Key.Key_R or int(event.nativeVirtualKey()) == 0x52):
                if not event.isAutoRepeat():
                    self.controller.toggle_rl_mode()
                return True

            bit = self._KEY_MAP.get(key)
            if bit is None:
                bit = self._VK_MAP.get(int(event.nativeVirtualKey()))
            if bit is not None:
                if event.isAutoRepeat():
                    return True
                if etype == QEvent.Type.KeyPress:
                    self._keyboard_mask |= bit
                else:
                    self._keyboard_mask &= ~bit
                self._sync_key_mask()
                return True

        return super().eventFilter(watched, event)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.controller.stop_loop()
        super().closeEvent(event)

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #0F172A;
                color: #E2E8F0;
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
                font-size: 12px;
            }
            QGroupBox {
                border: 1px solid #334155;
                border-radius: 6px;
                margin-top: 8px;
                padding-top: 8px;
                font-weight: bold;
                color: #93C5FD;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 4px;
            }
            QPushButton {
                background-color: #1E293B;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 5px 10px;
                color: #F8FAFC;
            }
            QPushButton:hover {
                background-color: #334155;
            }
            QPushButton:pressed {
                background-color: #0284C7;
            }
            QPushButton:disabled {
                color: #64748B;
                background-color: #0F172A;
            }
            QComboBox, QDoubleSpinBox, QSpinBox, QTableWidget {
                background-color: #1E293B;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 3px 6px;
            }
            QHeaderView::section {
                background-color: #1E293B;
                color: #93C5FD;
                border: 1px solid #334155;
                padding: 3px;
            }
            QTabWidget::pane {
                border: 1px solid #334155;
                border-radius: 4px;
            }
            QTabBar::tab {
                background-color: #1E293B;
                border: 1px solid #334155;
                padding: 5px 12px;
                border-top-left-radius: 4px;
                border-top-right-radius: 4px;
            }
            QTabBar::tab:selected {
                background-color: #0284C7;
                color: #FFFFFF;
            }
            """
        )


def main() -> int:
    if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen" and "--offscreen" not in sys.argv:
        os.environ.pop("QT_QPA_PLATFORM", None)
        print("[提示] 检测到环境变量 QT_QPA_PLATFORM=offscreen，已自动切换为正常桌面窗口模式。", flush=True)

    app = QApplication(sys.argv)
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    sig_pump = QTimer(app)
    sig_pump.setInterval(200)
    sig_pump.timeout.connect(lambda: None)
    sig_pump.start()

    window = MainWindow()
    window.show()
    window.raise_()
    window.activateWindow()
    print("Thunder-Fighter 上位机已启动，请查看桌面窗口（关闭窗口可退出）。", flush=True)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
