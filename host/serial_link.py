"""Serial transport, pure-Python game data models, and protocol codec abstraction.

Core models, ``ProtocolCodec``, and ``SerialLink`` do not depend on Qt so that
headless RL training/evaluation scripts can import them directly. ``LinkController``
wraps both ``LocalSimulator`` and ``SerialLink`` for the PySide6 GUI.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum, IntEnum, IntFlag
import queue
import threading
from typing import Any, Callable, Optional

import serial
import serial.tools.list_ports

ROWS = 16
COLS = 8


class KeyMask(IntFlag):
    """Bitmask representing player movement and fire inputs."""

    NONE = 0
    LEFT = 1 << 0
    RIGHT = 1 << 1
    UP = 1 << 2
    DOWN = 1 << 3
    FIRE = 1 << 4

    def describe(self) -> str:
        """Return a concise human-readable label for active keys."""
        if self == KeyMask.NONE:
            return "无"
        labels: list[str] = []
        if KeyMask.UP in self:
            labels.append("上")
        if KeyMask.DOWN in self:
            labels.append("下")
        if KeyMask.LEFT in self:
            labels.append("左")
        if KeyMask.RIGHT in self:
            labels.append("右")
        if KeyMask.FIRE in self:
            labels.append("发射")
        return "+".join(labels)


class ControlCmd(Enum):
    """High-level game control commands sent to MCU or simulator."""

    START = "start"
    PAUSE_RESUME = "pause_resume"
    RESTART = "restart"
    EXIT = "exit"


class CellType(IntEnum):
    """Semantic entity types for each cell in the 16x8 matrix."""

    EMPTY = 0
    OBSTACLE_1HP = 1
    OBSTACLE_2HP = 2
    BULLET = 3
    PLAYER = 4
    POWERUP_TRIPLE = 5
    POWERUP_RAPID = 6


class GameStatus(Enum):
    """Lifecycle states of a Thunder-Fighter session."""

    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    WIN = "win"
    GAME_OVER = "game_over"


@dataclass
class LevelStats:
    """Per-level telemetry statistics with explicit physical units."""

    level: int
    elapsed_s: float = 0.0
    bullets_fired: int = 0
    cleared: bool = False


@dataclass
class PresetConfig:
    """Obstacle generation & drop speed preset sent to MCU/simulator."""

    preset_id: int
    name: str
    obstacle_type: str  # "1x1", "1x1+2x2", "mixed_armor"
    drop_speed_rps: float


@dataclass
class SerialConfig:
    """5-parameter serial port configuration (defaults to 115200 8N1)."""

    port: str = ""
    baudrate: int = 115200
    bytesize: int = 8
    stopbits: float = 1.0
    parity: str = "N"

    VALID_BYTESIZES = (5, 6, 7, 8)
    VALID_STOPBITS = (1.0, 1.5, 2.0)
    VALID_PARITIES = ("N", "E", "O", "M", "S")

    def validate(self, require_port: bool = True) -> None:
        """Validate all 5 serial parameters and raise ValueError if invalid."""
        if require_port and not self.port.strip():
            raise ValueError("串口端口不能为空")
        if not isinstance(self.baudrate, int) or self.baudrate <= 0:
            raise ValueError(f"非法波特率: {self.baudrate}")
        if self.bytesize not in self.VALID_BYTESIZES:
            raise ValueError(f"非法数据位: {self.bytesize}，支持 {self.VALID_BYTESIZES}")
        if float(self.stopbits) not in self.VALID_STOPBITS:
            raise ValueError(f"非法停止位: {self.stopbits}，支持 {self.VALID_STOPBITS}")
        if self.parity not in self.VALID_PARITIES:
            raise ValueError(f"非法校验位: {self.parity}，支持 {self.VALID_PARITIES}")

    def to_pyserial_kwargs(self) -> dict[str, Any]:
        """Convert validated config to kwargs accepted by ``serial.Serial``."""
        self.validate(require_port=True)
        stop_map = {
            1.0: serial.STOPBITS_ONE,
            1.5: serial.STOPBITS_ONE_POINT_FIVE,
            2.0: serial.STOPBITS_TWO,
        }
        parity_map = {
            "N": serial.PARITY_NONE,
            "E": serial.PARITY_EVEN,
            "O": serial.PARITY_ODD,
            "M": serial.PARITY_MARK,
            "S": serial.PARITY_SPACE,
        }
        return {
            "port": self.port.strip(),
            "baudrate": int(self.baudrate),
            "bytesize": int(self.bytesize),
            "stopbits": stop_map[float(self.stopbits)],
            "parity": parity_map[self.parity],
            "timeout": 0.05,
            "write_timeout": 0.5,
        }


def _empty_grid(rows: int = ROWS, cols: int = COLS) -> list[list[int]]:
    return [[0 for _ in range(cols)] for _ in range(rows)]


@dataclass
class GameState:
    """Complete snapshot of the 16x8 matrix, telemetry, and per-level stats."""

    layer_grid: list[list[int]] = field(default_factory=_empty_grid)
    gray_grid: list[list[int]] = field(default_factory=_empty_grid)
    status: GameStatus = GameStatus.IDLE
    level: int = 1
    drop_speed_rps: float = 0.8
    remaining_obstacles: int = 0
    elapsed_s: float = 0.0
    bullets_fired: int = 0
    level_records: dict[int, LevelStats] = field(default_factory=dict)
    active_powerup: str = ""
    powerup_remain_s: float = 0.0
    player_xy: tuple[int, int] = (3, 15)
    last_event: str = ""


class ProtocolNotBoundError(RuntimeError):
    """Raised when attempting to encode frames before docs/protocol.md is finalized."""


class ProtocolCodec(ABC):
    """Abstract binary frame codec interface between host and STM32."""

    @abstractmethod
    def encode_key_mask(self, mask: KeyMask) -> bytes:
        """Encode directional + fire bitmask frame."""

    @abstractmethod
    def encode_command(self, cmd: ControlCmd) -> bytes:
        """Encode start/pause/restart/exit control frame."""

    @abstractmethod
    def encode_preset(self, preset: PresetConfig) -> bytes:
        """Encode obstacle type and drop speed preset frame."""

    @abstractmethod
    def encode_custom_level(self, grid_8x8: list[list[int]]) -> bytes:
        """Encode 8x8 custom obstacle grid frame."""

    @abstractmethod
    def encode_flash_write(self, grid_8x8: list[list[int]]) -> bytes:
        """Encode Flash write request for 8x8 custom level."""

    @abstractmethod
    def encode_flash_read(self) -> bytes:
        """Encode Flash readback request."""

    @abstractmethod
    def feed_rx(self, data: bytes) -> list[dict[str, Any]]:
        """Consume incoming serial bytes and return decoded message dicts."""


class UnboundProtocolCodec(ProtocolCodec):
    """Placeholder codec used until ``docs/protocol.md`` is finalized."""

    NOT_BOUND_MSG = "串口协议尚未定稿（待 docs/protocol.md 确认），当前请使用本地模拟模式"

    def __init__(self) -> None:
        self.rx_bytes_total: int = 0
        self.rx_buffer: bytearray = bytearray()

    # TODO: Implement frame header, command IDs, payload layout, and CRC16 once docs/protocol.md is finalized.
    def encode_key_mask(self, mask: KeyMask) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_command(self, cmd: ControlCmd) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_preset(self, preset: PresetConfig) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_custom_level(self, grid_8x8: list[list[int]]) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_flash_write(self, grid_8x8: list[list[int]]) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_flash_read(self) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def feed_rx(self, data: bytes) -> list[dict[str, Any]]:
        # TODO: Parse binary frames once docs/protocol.md is finalized.
        self.rx_bytes_total += len(data)
        self.rx_buffer.extend(data)
        if len(self.rx_buffer) > 4096:
            del self.rx_buffer[: len(self.rx_buffer) - 4096]
        return []


def list_available_ports() -> list[tuple[str, str]]:
    """Return a list of ``(device, description)`` for available serial ports."""
    ports = sorted(serial.tools.list_ports.comports(), key=lambda p: p.device)
    return [(p.device, p.description or p.device) for p in ports]


class SerialLink:
    """Thread-safe serial transport decoupled from specific binary frame format."""

    def __init__(
        self,
        codec: Optional[ProtocolCodec] = None,
        on_packet: Optional[Callable[[dict[str, Any]], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.codec: ProtocolCodec = codec or UnboundProtocolCodec()
        self.on_packet = on_packet
        self.on_error = on_error
        self.on_log = on_log

        self._ser: Optional[serial.Serial] = None
        self._stop_event = threading.Event()
        self._rx_thread: Optional[threading.Thread] = None
        self._tx_thread: Optional[threading.Thread] = None
        self._tx_queue: queue.Queue[bytes] = queue.Queue()
        self._lock = threading.Lock()
        self._warned_unbound = False

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._ser is not None and self._ser.is_open

    def open(self, config: SerialConfig) -> None:
        """Open the serial port with validated 5-parameter configuration."""
        kwargs = config.to_pyserial_kwargs()
        self.close()
        ser = serial.Serial(**kwargs)
        with self._lock:
            self._ser = ser
            self._stop_event.clear()
            self._warned_unbound = False
            while not self._tx_queue.empty():
                try:
                    self._tx_queue.get_nowait()
                except queue.Empty:
                    break
        self._rx_thread = threading.Thread(target=self._rx_loop, name="SerialRX", daemon=True)
        self._tx_thread = threading.Thread(target=self._tx_loop, name="SerialTX", daemon=True)
        self._rx_thread.start()
        self._tx_thread.start()
        self._emit_log(
            f"串口已打开: {config.port} ({config.baudrate} {config.bytesize}{config.parity}{config.stopbits:g})"
        )

    def close(self) -> None:
        """Close the serial port and stop background worker threads cleanly."""
        self._stop_event.set()
        with self._lock:
            ser = self._ser
            self._ser = None
        if ser is not None:
            try:
                if ser.is_open:
                    ser.close()
            except Exception:
                pass
        for t in (self._rx_thread, self._tx_thread):
            if t is not None and t.is_alive() and t is not threading.current_thread():
                t.join(timeout=0.4)
        self._rx_thread = None
        self._tx_thread = None

    def send_raw(self, payload: bytes) -> bool:
        """Enqueue raw bytes for asynchronous transmission."""
        if not self.is_open:
            return False
        self._tx_queue.put(payload)
        return True

    def _send_encoded(self, encode_fn: Callable[[], bytes], action_desc: str) -> bool:
        if not self.is_open:
            self._emit_log(f"未连接串口，无法发送{action_desc}")
            return False
        try:
            frame = encode_fn()
        except ProtocolNotBoundError as exc:
            if not self._warned_unbound:
                self._emit_log(str(exc))
                self._warned_unbound = True
            return False
        return self.send_raw(frame)

    def send_key_mask(self, mask: KeyMask) -> bool:
        return self._send_encoded(lambda: self.codec.encode_key_mask(mask), "按键掩码")

    def send_command(self, cmd: ControlCmd) -> bool:
        return self._send_encoded(lambda: self.codec.encode_command(cmd), f"控制指令({cmd.value})")

    def send_preset(self, preset: PresetConfig) -> bool:
        return self._send_encoded(lambda: self.codec.encode_preset(preset), "预设参数")

    def send_custom_level(self, grid_8x8: list[list[int]]) -> bool:
        return self._send_encoded(lambda: self.codec.encode_custom_level(grid_8x8), "自定义关卡")

    def send_flash_write(self, grid_8x8: list[list[int]]) -> bool:
        return self._send_encoded(lambda: self.codec.encode_flash_write(grid_8x8), "Flash烧录请求")

    def send_flash_read(self) -> bool:
        return self._send_encoded(self.codec.encode_flash_read, "Flash回读请求")

    def _rx_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                ser = self._ser
            if ser is None or not ser.is_open:
                break
            try:
                waiting = ser.in_waiting
                chunk = ser.read(waiting if waiting > 0 else 1)
                if chunk:
                    packets = self.codec.feed_rx(chunk)
                    if self.on_packet is not None:
                        for pkt in packets:
                            self.on_packet(pkt)
            except (serial.SerialException, OSError) as exc:
                if not self._stop_event.is_set():
                    self._handle_disconnect(f"串口读取中断: {exc}")
                break

    def _tx_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                payload = self._tx_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            with self._lock:
                ser = self._ser
            if ser is None or not ser.is_open:
                continue
            try:
                ser.write(payload)
            except (serial.SerialException, OSError) as exc:
                if not self._stop_event.is_set():
                    self._handle_disconnect(f"串口写入失败: {exc}")
                break

    def _handle_disconnect(self, reason: str) -> None:
        self._stop_event.set()
        with self._lock:
            ser = self._ser
            self._ser = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        if self.on_error is not None:
            self.on_error(reason)

    def _emit_log(self, msg: str) -> None:
        if self.on_log is not None:
            self.on_log(msg)


# ---------------------------------------------------------------------------
# Qt Controller Adapter (gracefully skipped if PySide6 is absent in headless RL)
# ---------------------------------------------------------------------------
try:
    from PySide6.QtCore import QObject, QTimer, Signal
except ImportError:  # pragma: no cover
    QObject = object  # type: ignore[misc, assignment]
    QTimer = None  # type: ignore[assignment]
    Signal = None  # type: ignore[assignment]


if Signal is not None:

    class LinkController(QObject):
        """Unified Qt facade switching seamlessly between LocalSimulator and SerialLink."""

        state_updated = Signal(object)
        flash_loaded = Signal(object)
        connection_changed = Signal(bool, str)
        log_message = Signal(str)
        _serial_error_signal = Signal(str)
        _serial_packet_signal = Signal(object)
        _serial_log_signal = Signal(str)

        def __init__(
            self,
            flash_path: Optional[str] = None,
            codec: Optional[ProtocolCodec] = None,
            parent: Optional[QObject] = None,
        ) -> None:
            super().__init__(parent)
            from simulator import LocalSimulator

            self._sim = LocalSimulator(flash_path=flash_path)
            self._serial = SerialLink(
                codec=codec,
                on_packet=lambda pkt: self._serial_packet_signal.emit(pkt),
                on_error=lambda err: self._serial_error_signal.emit(err),
                on_log=lambda msg: self._serial_log_signal.emit(msg),
            )
            self._mode: str = "sim"
            self._current_key_mask: KeyMask = KeyMask.NONE
            self._latched_key_mask: KeyMask = KeyMask.NONE
            self._last_serial_state = GameState()

            self._sim_timer = QTimer(self)
            self._sim_timer.setInterval(50)  # 20 Hz simulation tick
            self._sim_timer.timeout.connect(self._on_sim_tick)

            self._serial_error_signal.connect(self._on_serial_error)
            self._serial_packet_signal.connect(self._on_serial_packet)
            self._serial_log_signal.connect(self.log_message.emit)

        @property
        def mode(self) -> str:
            return self._mode

        @property
        def sim(self):
            return self._sim

        def start_loop(self) -> None:
            """Start simulation timer and emit initial state."""
            if self._mode == "sim" and not self._sim_timer.isActive():
                self._sim_timer.start()
            self.state_updated.emit(self.current_state())

        def stop_loop(self) -> None:
            self._sim_timer.stop()
            self._serial.close()

        def current_state(self) -> GameState:
            if self._mode == "sim":
                return self._sim.get_state()
            return self._last_serial_state

        def set_mode(self, mode: str) -> None:
            if mode not in ("sim", "serial"):
                raise ValueError(f"Unsupported mode: {mode}")
            if mode == self._mode:
                return
            self._mode = mode
            self._current_key_mask = KeyMask.NONE
            self._latched_key_mask = KeyMask.NONE
            if mode == "sim":
                self._serial.close()
                if not self._sim_timer.isActive():
                    self._sim_timer.start()
                self.connection_changed.emit(True, "本地模拟模式已就绪")
                self.state_updated.emit(self._sim.get_state())
            else:
                self._sim_timer.stop()
                self.connection_changed.emit(self._serial.is_open, "串口模式（等待连接）" if not self._serial.is_open else "串口已连接")

        def connect_serial(self, config: SerialConfig) -> bool:
            try:
                self._serial.open(config)
            except Exception as exc:
                self.connection_changed.emit(False, f"连接失败: {exc}")
                self.log_message.emit(f"串口连接失败: {exc}")
                return False
            self.connection_changed.emit(
                True,
                f"已连接 {config.port} ({config.baudrate} {config.bytesize}{config.parity}{config.stopbits:g}) - 待绑定协议",
            )
            return True

        def disconnect_serial(self) -> None:
            self._serial.close()
            self.connection_changed.emit(False, "串口已断开")
            self.log_message.emit("串口已断开")

        def set_key_mask(self, mask: KeyMask) -> None:
            self._current_key_mask = mask
            self._latched_key_mask |= mask
            if self._mode == "serial" and self._serial.is_open:
                self._serial.send_key_mask(mask)

        def send_key_heartbeat(self) -> None:
            """Re-send active key mask periodically for MCU 250ms watchdog compatibility."""
            if self._mode == "serial" and self._serial.is_open and self._current_key_mask != KeyMask.NONE:
                self._serial.send_key_mask(self._current_key_mask)

        def send_command(self, cmd: ControlCmd) -> None:
            if self._mode == "sim":
                state = self._sim.handle_command(cmd)
                self.state_updated.emit(state)
                if state.last_event:
                    self.log_message.emit(state.last_event)
            else:
                self._serial.send_command(cmd)

        def send_preset(self, preset: PresetConfig) -> None:
            if self._mode == "sim":
                self._sim.apply_preset(preset)
                state = self._sim.get_state()
                self.state_updated.emit(state)
                self.log_message.emit(
                    f"已应用预设: {preset.name} ({preset.obstacle_type}, {preset.drop_speed_rps:.1f} 行/s)"
                )
            else:
                self._serial.send_preset(preset)

        def send_custom_level(self, grid_8x8: list[list[int]]) -> None:
            if self._mode == "sim":
                state = self._sim.load_custom_level(grid_8x8)
                self.state_updated.emit(state)
                self.log_message.emit("已下发 8x8 自定义关卡并进入试玩")
            else:
                self._serial.send_custom_level(grid_8x8)

        def flash_write(self, grid_8x8: list[list[int]]) -> None:
            if self._mode == "sim":
                ok = self._sim.flash_write(grid_8x8)
                self.log_message.emit("虚拟 Flash 烧录成功" if ok else "虚拟 Flash 烧录失败")
            else:
                self._serial.send_flash_write(grid_8x8)

        def flash_read(self) -> None:
            if self._mode == "sim":
                grid = self._sim.flash_read()
                self.flash_loaded.emit(grid)
                self.log_message.emit("已从虚拟 Flash 回读 8x8 关卡图案")
            else:
                self._serial.send_flash_read()

        def _on_sim_tick(self) -> None:
            if self._mode != "sim":
                return
            cur_status = self._sim.get_state().status
            if cur_status not in (GameStatus.RUNNING, GameStatus.WIN):
                self._latched_key_mask = KeyMask.NONE
                return
            effective_mask = self._current_key_mask | self._latched_key_mask
            self._latched_key_mask = KeyMask.NONE
            state, _reward, _done, info = self._sim.step(int(effective_mask), dt_s=0.05)
            self.state_updated.emit(state)
            if info.get("event") and state.status != cur_status:
                self.log_message.emit(str(info["event"]))

        def _on_serial_error(self, err: str) -> None:
            self.connection_changed.emit(False, err)
            self.log_message.emit(err)

        def _on_serial_packet(self, pkt: dict[str, Any]) -> None:
            # Reserved for future docs/protocol.md decoded state/flash frames.
            if pkt.get("type") == "state" and isinstance(pkt.get("state"), GameState):
                self._last_serial_state = pkt["state"]
                self.state_updated.emit(self._last_serial_state)
            elif pkt.get("type") == "flash" and "grid" in pkt:
                self.flash_loaded.emit(pkt["grid"])
