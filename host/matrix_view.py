"""16x8 LED matrix simulation widget supporting monochrome and 8-layer color views."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from serial_link import COLS, ROWS, CellType, GameState


class MatrixCanvas(QWidget):
    """QPainter canvas drawing a 16x8 LED dot matrix with X/Y axis labels."""

    _MONO_COLORS = {
        0: QColor("#20232A"),
        1: QColor("#6E2020"),
        2: QColor("#C93434"),
        3: QColor("#FF3B3B"),
    }

    _LAYER_COLORS = {
        int(CellType.EMPTY): QColor("#1B2028"),
        int(CellType.PLAYER): QColor("#22D3EE"),
        int(CellType.BULLET): QColor("#FACC15"),
        int(CellType.OBSTACLE_NORMAL): QColor("#F97316"),
        int(CellType.OBSTACLE_ARMOR_FULL): QColor("#E879F9"),
        int(CellType.OBSTACLE_ARMOR_DAMAGED): QColor("#7E22CE"),
        int(CellType.POWERUP): QColor("#4ADE80"),
        int(CellType.TEXT): QColor("#38BDF8"),
    }

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._state = GameState()
        self._view_mode = "color"  # "mono" | "color"
        self.setMinimumSize(240, 440)

    def set_state(self, state: GameState) -> None:
        self._state = state
        self.update()

    def set_view_mode(self, mode: str) -> None:
        if mode not in ("mono", "color"):
            raise ValueError(f"Unsupported view mode: {mode}")
        self._view_mode = mode
        self.update()

    @property
    def view_mode(self) -> str:
        return self._view_mode

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            w, h = self.width(), self.height()
            painter.fillRect(0, 0, w, h, QColor("#10141A"))

            margin_left = 26
            margin_top = 22
            margin_right = 10
            margin_bottom = 10

            avail_w = max(80, w - margin_left - margin_right)
            avail_h = max(160, h - margin_top - margin_bottom)
            cell = min(avail_w / COLS, avail_h / ROWS)

            grid_w = cell * COLS
            grid_h = cell * ROWS
            origin_x = margin_left + (avail_w - grid_w) / 2.0
            origin_y = margin_top + (avail_h - grid_h) / 2.0

            font = QFont()
            font.setPointSize(8)
            painter.setFont(font)
            painter.setPen(QColor("#94A3B8"))

            for x in range(COLS):
                rect = QRectF(origin_x + x * cell, origin_y - 18, cell, 16)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(x))

            for y in range(ROWS):
                rect = QRectF(origin_x - 24, origin_y + y * cell, 20, cell)
                painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, str(y))

            grid = self._state.gray_grid if self._view_mode == "mono" else self._state.layer_grid
            palette = self._MONO_COLORS if self._view_mode == "mono" else self._LAYER_COLORS
            painter.setPen(QPen(QColor("#0B0F14"), 1.0))

            radius = cell * 0.38
            for y in range(min(ROWS, len(grid))):
                row = grid[y]
                for x in range(min(COLS, len(row))):
                    val = int(row[x])
                    color = palette.get(val, palette[0])
                    cx = origin_x + (x + 0.5) * cell
                    cy = origin_y + (y + 0.5) * cell
                    painter.setBrush(color)
                    painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))
        finally:
            if painter.isActive():
                painter.end()


class MatrixView(QWidget):
    """Composite 16x8 LED matrix display with a concise single-row legend."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.canvas = MatrixCanvas(self)
        layout.addWidget(self.canvas, 1)

        self._legend_row = QWidget(self)
        legend_layout = QHBoxLayout(self._legend_row)
        legend_layout.setContentsMargins(4, 2, 4, 2)
        legend_layout.setSpacing(8)
        self._legend_label = QLabel(self._legend_text("color"), self)
        self._legend_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._legend_label.setWordWrap(True)
        self._legend_label.setStyleSheet("color: #CBD5E1; font-size: 11px;")
        legend_layout.addWidget(self._legend_label)
        layout.addWidget(self._legend_row)

    def set_state(self, state: GameState) -> None:
        self.canvas.set_state(state)

    def set_view_mode(self, mode: str) -> None:
        self.canvas.set_view_mode(mode)
        self._legend_label.setText(self._legend_text(mode))

    @property
    def view_mode(self) -> str:
        return self.canvas.view_mode

    @staticmethod
    def _legend_text(mode: str) -> str:
        if mode == "mono":
            return "物理单色伪灰度：暗灭=空 | 暗闪=受损装甲 | 中亮=障碍 | 高亮=飞机/子弹/道具(快闪)"
        return "分层图例：青=飞机 | 黄=子弹 | 橙=1×1障碍 | 粉=满血2×2 | 紫=受损2×2 | 绿=道具 | 蓝=字符"
