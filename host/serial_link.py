"""Serial transport, protocol codec matching ``mcu/app/protocol.c``, and data contracts.

Core models, ``ThunderProtocolCodec``, and ``SerialLink`` do not depend on Qt so
that headless RL training/evaluation scripts can import them directly.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum, IntEnum, IntFlag
import queue
import struct
import threading
from typing import Any, Callable, Optional

import serial
import serial.tools.list_ports

ROWS = 16
COLS = 8

PROTO_SOF0 = 0xAA
PROTO_SOF1 = 0x55
PROTO_MAX_PAYLOAD = 128
PROTO_STATE_PAYLOAD_LEN = 96
PROTO_RESULT_PAYLOAD_LEN = 12
PROTO_FLASH_PAYLOAD_LEN = 96
PROTO_ACK_PAYLOAD_LEN = 3
PROTO_LEVEL_PAYLOAD_LEN = 21

FLASH_MAGIC = 0x54463031  # "TF01"
FLASH_VERSION = 1

LEVEL_RAM_PRESET = 7
LEVEL_ENDLESS = 8


class KeyMask(IntFlag):
    """Bitmask aligned with ``KEY_BIT_*`` in ``mcu/app/types.h``."""

    NONE = 0
    UP = 1 << 0
    DOWN = 1 << 1
    LEFT = 1 << 2
    RIGHT = 1 << 3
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


class ControlCmd(IntEnum):
    """Game control commands aligned with ``GameCmd_t`` in ``mcu/app/types.h``."""

    START = 1
    PAUSE_RESUME = 2
    RESTART = 3
    EXIT = 4
    LOAD_LEVEL = 5
    SYNC_STATE = 6
    SET_RL_MODE = 7


class CellType(IntEnum):
    """Semantic entity layers aligned with ``EntityLayer_t`` in ``mcu/app/types.h``."""

    EMPTY = 0
    PLAYER = 1
    BULLET = 2
    OBSTACLE_NORMAL = 3
    OBSTACLE_ARMOR_FULL = 4
    OBSTACLE_ARMOR_DAMAGED = 5
    POWERUP = 6
    TEXT = 7


class ObsType(IntEnum):
    """Obstacle generation modes aligned with ``ObsType_t`` in ``mcu/app/types.h``."""

    MIX = 0
    ONLY_1X1 = 1
    ONLY_2X2 = 2
    CUSTOM = 3


class GameStatus(Enum):
    """Lifecycle states aligned with ``GameState_t`` in ``mcu/app/types.h``."""

    IDLE = 0
    RUNNING = 1
    PAUSED = 2
    WIN = 3
    GAME_OVER = 4


class ProtoFrameType(IntEnum):
    """Frame types aligned with ``ProtoFrameType_t`` in ``mcu/app/types.h``."""

    KEY_MASK = 0x01
    CMD = 0x02
    LEVEL_CFG = 0x03
    FLASH_READ = 0x04
    STATE = 0x10
    RESULT = 0x11
    FLASH_DATA = 0x12
    ACK = 0x80


@dataclass
class LevelStats:
    """Per-level telemetry statistics with explicit physical units."""

    level: int
    elapsed_s: float = 0.0
    bullets_fired: int = 0
    hits: int = 0
    cleared: bool = False
    is_new_record: bool = False


@dataclass
class PresetConfig:
    """Obstacle generation & drop speed preset sent via ``0x03 LEVEL_CFG``."""

    preset_id: int
    name: str
    obs_type: ObsType = ObsType.MIX
    drop_speed_rps: float = 1.0
    total_obs: int = 18


@dataclass
class CustomSlotData:
    """Decoded 8x8 custom level slot from STM32 Flash (C1~C3)."""

    slot: int
    valid: bool
    obs_type: ObsType
    drop_speed_rps: float
    total_obs: int
    grid_8x8: list[list[int]]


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
    drop_speed_rps: float = 1.0
    remaining_obstacles: int = 15
    elapsed_s: float = 0.0
    bullets_fired: int = 0
    hits: int = 0
    level_records: dict[int, LevelStats] = field(default_factory=dict)
    active_powerup: str = ""
    powerup_remain_s: float = 0.0
    player_xy: tuple[int, int] = (3, 15)
    flags: int = 0
    slot_empty: bool = False
    rl_mode: bool = False
    last_event: str = ""


def crc16_ccitt(data: bytes) -> int:
    """CRC16-CCITT (poly 0x1021, init 0xFFFF) matching ``Proto_Crc16``."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def crc32_ieee(data: bytes) -> int:
    """CRC32 (poly 0xEDB88320) matching ``Proto_Crc32``."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xEDB88320
            else:
                crc >>= 1
    return (~crc) & 0xFFFFFFFF


def encode_grid_8x8(grid_8x8: list[list[int]]) -> tuple[bytes, bytes, int]:
    """Pack an 8x8 grid (0=empty, 1=1HP, 2=2HP) into pattern_rows[8] & armor_rows[8]."""
    pattern = bytearray(8)
    armor = bytearray(8)
    count = 0
    for y in range(min(8, len(grid_8x8))):
        row = grid_8x8[y]
        p_byte = 0
        a_byte = 0
        for x in range(min(COLS, len(row))):
            val = int(row[x])
            if val >= 1:
                p_byte |= 1 << x
                count += 1
            if val >= 2:
                a_byte |= 1 << x
        pattern[y] = p_byte
        armor[y] = a_byte
    return bytes(pattern), bytes(armor), count


def decode_grid_8x8(pattern_rows: bytes, armor_rows: bytes) -> list[list[int]]:
    """Reconstruct an 8x8 grid (0/1/2) from pattern_rows[8] & armor_rows[8]."""
    grid = [[0 for _ in range(COLS)] for _ in range(8)]
    for y in range(8):
        p = pattern_rows[y]
        a = armor_rows[y] & p
        for x in range(COLS):
            if a & (1 << x):
                grid[y][x] = 2
            elif p & (1 << x):
                grid[y][x] = 1
    return grid


def layer_to_gray(layer_grid: list[list[int]]) -> list[list[int]]:
    """Derive 0..3 pseudo-grayscale levels from a 16x8 ``CellType`` layer grid."""
    map_val = {
        int(CellType.EMPTY): 0,
        int(CellType.PLAYER): 3,
        int(CellType.BULLET): 3,
        int(CellType.OBSTACLE_NORMAL): 2,
        int(CellType.OBSTACLE_ARMOR_FULL): 2,
        int(CellType.OBSTACLE_ARMOR_DAMAGED): 1,
        int(CellType.POWERUP): 3,
        int(CellType.TEXT): 3,
    }
    return [[map_val.get(int(v), 2) for v in row] for row in layer_grid]


def decode_state_payload(
    payload: bytes,
    gray_override: Optional[bytes] = None,
) -> dict[str, Any]:
    """Decode a 96-byte ``PROTO_TYPE_STATE`` payload from ``Game_BuildStatePayload``."""
    if len(payload) != PROTO_STATE_PAYLOAD_LEN:
        raise ValueError(f"Expected {PROTO_STATE_PAYLOAD_LEN}B state payload, got {len(payload)}B")

    st_val, disp_level, spd_x10, rem, buff_id, buff_ms, elapsed_ms, bullets, hits, flags = struct.unpack(
        "<BBBBBH I H H B", payload[:16]
    )

    layer_packed = payload[32:96]
    layer_grid = [[0 for _ in range(COLS)] for _ in range(ROWS)]
    for y in range(ROWS):
        for k in range(COLS // 2):
            b = layer_packed[y * 4 + k]
            layer_grid[y][2 * k] = b & 0x0F
            layer_grid[y][2 * k + 1] = (b >> 4) & 0x0F

    if gray_override is not None and len(gray_override) == ROWS * COLS:
        gray_grid = [
            [int(gray_override[y * COLS + x]) for x in range(COLS)]
            for y in range(ROWS)
        ]
    else:
        mono_bits = payload[16:32]
        gray_grid = layer_to_gray(layer_grid)
        for y in range(ROWS):
            for x in range(COLS):
                if (mono_bits[y] & (1 << x)) == 0:
                    gray_grid[y][x] = 0

    try:
        status = GameStatus(st_val)
    except ValueError:
        status = GameStatus.IDLE

    player_xy = (3, ROWS - 1)
    for y in range(ROWS - 1):
        for x in range(COLS):
            if layer_grid[y][x] == int(CellType.PLAYER) and layer_grid[y + 1][x] == int(CellType.PLAYER):
                player_xy = (x, y + 1)
                break
        else:
            continue
        break

    buff_map = {0: "", 1: "triple", 2: "rapid"}
    return {
        "type": "state",
        "status": status,
        "level": int(disp_level),
        "drop_speed_rps": round(spd_x10 / 10.0, 2),
        "remaining_obstacles": int(rem),
        "active_powerup": buff_map.get(buff_id, ""),
        "powerup_remain_s": round(buff_ms / 1000.0, 2),
        "elapsed_s": round(elapsed_ms / 1000.0, 2),
        "bullets_fired": int(bullets),
        "hits": int(hits),
        "flags": int(flags),
        "slot_empty": bool(flags & 0x02),
        "flash_dirty": bool(flags & 0x01),
        "rl_mode": bool(flags & 0x04),
        "player_xy": player_xy,
        "layer_grid": layer_grid,
        "gray_grid": gray_grid,
    }


def decode_result_payload(payload: bytes) -> dict[str, Any]:
    """Decode a 12-byte ``PROTO_TYPE_RESULT`` payload."""
    if len(payload) != PROTO_RESULT_PAYLOAD_LEN:
        raise ValueError(f"Expected {PROTO_RESULT_PAYLOAD_LEN}B result payload, got {len(payload)}B")
    lv, rcode, spd_x10, new_rec, elapsed_ms, bullets, hits = struct.unpack("<BBBBIHH", payload)
    return {
        "type": "result",
        "level": int(lv),
        "result_code": int(rcode),
        "cleared": rcode in (1, 2),
        "all_win": rcode == 2,
        "speed_rps": round(spd_x10 / 10.0, 2),
        "is_new_record": bool(new_rec),
        "elapsed_s": round(elapsed_ms / 1000.0, 2),
        "bullets_fired": int(bullets),
        "hits": int(hits),
    }


def decode_flash_payload(payload: bytes) -> dict[str, Any]:
    """Decode a 96-byte ``FlashData_t`` payload (3 custom slots + 3 best records)."""
    if len(payload) != PROTO_FLASH_PAYLOAD_LEN:
        raise ValueError(f"Expected {PROTO_FLASH_PAYLOAD_LEN}B flash payload, got {len(payload)}B")
    magic, version = struct.unpack("<IH", payload[:6])
    stored_crc = struct.unpack("<I", payload[92:96])[0]
    calc_crc = crc32_ieee(payload[:92])
    valid_image = (magic == FLASH_MAGIC and version == FLASH_VERSION and stored_crc == calc_crc)

    slots: dict[int, CustomSlotData] = {}
    for idx in range(3):
        base = 8 + idx * 20
        valid_b, obs_b, spd_x10, total_obs = payload[base : base + 4]
        pattern = payload[base + 4 : base + 12]
        armor = payload[base + 12 : base + 20]
        try:
            obs_type = ObsType(obs_b)
        except ValueError:
            obs_type = ObsType.CUSTOM
        slots[idx] = CustomSlotData(
            slot=idx,
            valid=bool(valid_image and valid_b),
            obs_type=obs_type,
            drop_speed_rps=round(max(5, spd_x10) / 10.0, 2),
            total_obs=int(total_obs),
            grid_8x8=decode_grid_8x8(pattern, armor) if (valid_image and valid_b) else [[0] * COLS for _ in range(8)],
        )

    records: dict[int, LevelStats] = {}
    for idx in range(3):
        base = 68 + idx * 8
        best_ms, best_bullets, rec_valid, _ = struct.unpack("<IHBB", payload[base : base + 8])
        if valid_image and rec_valid:
            records[idx + 1] = LevelStats(
                level=idx + 1,
                elapsed_s=round(best_ms / 1000.0, 2),
                bullets_fired=int(best_bullets),
                cleared=True,
            )

    return {
        "type": "flash",
        "valid": valid_image,
        "slots": slots,
        "records": records,
    }


class ProtocolNotBoundError(RuntimeError):
    """Raised only when an unbound placeholder codec is explicitly used."""


class ProtocolCodec(ABC):
    """Abstract binary frame codec interface between host and STM32."""

    @abstractmethod
    def encode_key_mask(self, mask: KeyMask) -> bytes:
        """Encode directional + fire bitmask frame."""

    @abstractmethod
    def encode_command(self, cmd: ControlCmd, arg: int = 0) -> bytes:
        """Encode start/pause/restart/exit/load_level control frame."""

    @abstractmethod
    def encode_preset(self, preset: PresetConfig, start_now: bool = False) -> bytes:
        """Encode obstacle type, count and drop speed RAM preset frame."""

    @abstractmethod
    def encode_custom_level(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = True,
    ) -> bytes:
        """Encode 8x8 custom obstacle grid frame for slot C1..C3 (0..2) or RAM (0x7F)."""

    @abstractmethod
    def encode_flash_write(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = False,
    ) -> bytes:
        """Encode Flash write request for 8x8 custom level slot C1..C3."""

    @abstractmethod
    def encode_flash_read(self) -> bytes:
        """Encode Flash readback request."""

    @abstractmethod
    def feed_rx(self, data: bytes) -> list[dict[str, Any]]:
        """Consume incoming serial bytes and return decoded message dicts."""


class UnboundProtocolCodec(ProtocolCodec):
    """Legacy placeholder codec kept for explicit testing."""

    NOT_BOUND_MSG = "串口协议未绑定"

    def encode_key_mask(self, mask: KeyMask) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_command(self, cmd: ControlCmd, arg: int = 0) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_preset(self, preset: PresetConfig, start_now: bool = False) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_custom_level(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = True,
    ) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_flash_write(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = False,
    ) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def encode_flash_read(self) -> bytes:
        raise ProtocolNotBoundError(self.NOT_BOUND_MSG)

    def feed_rx(self, data: bytes) -> list[dict[str, Any]]:
        return []


class ThunderProtocolCodec(ProtocolCodec):
    """Binary ``0xAA 0x55`` frame codec matching ``mcu/app/protocol.c`` byte-for-byte."""

    def __init__(self) -> None:
        self._tx_seq = 0
        self._rx_buf = bytearray()

    def _next_seq(self) -> int:
        seq = self._tx_seq
        self._tx_seq = (self._tx_seq + 1) & 0xFF
        return seq

    def pack_frame(self, frame_type: int, payload: bytes = b"") -> bytes:
        if len(payload) > PROTO_MAX_PAYLOAD:
            raise ValueError(f"Payload too large: {len(payload)} > {PROTO_MAX_PAYLOAD}")
        body = bytes([frame_type & 0xFF, self._next_seq(), len(payload)]) + payload
        crc = crc16_ccitt(body)
        return bytes([PROTO_SOF0, PROTO_SOF1]) + body + struct.pack("<H", crc)

    def encode_key_mask(self, mask: KeyMask) -> bytes:
        return self.pack_frame(ProtoFrameType.KEY_MASK, bytes([int(mask) & 0x1F]))

    def encode_command(self, cmd: ControlCmd, arg: int = 0) -> bytes:
        return self.pack_frame(ProtoFrameType.CMD, bytes([int(cmd) & 0xFF, int(arg) & 0xFF]))

    def encode_preset(self, preset: PresetConfig, start_now: bool = False) -> bytes:
        slot_action = (0x80 if start_now else 0x00) | 0x7F
        speed_x10 = max(5, min(50, int(round(preset.drop_speed_rps * 10))))
        total_obs = max(1, min(50, int(preset.total_obs)))
        payload = bytes([slot_action, 1, int(preset.obs_type), speed_x10, total_obs]) + bytes(16)
        return self.pack_frame(ProtoFrameType.LEVEL_CFG, payload)

    def encode_custom_level(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = True,
    ) -> bytes:
        return self._encode_level_cfg(grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now)

    def encode_flash_write(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = False,
    ) -> bytes:
        clamped_slot = max(0, min(2, int(slot)))
        return self._encode_level_cfg(grid_8x8, slot=clamped_slot, speed_rps=speed_rps, start_now=start_now)

    def _encode_level_cfg(
        self,
        grid_8x8: list[list[int]],
        slot: int,
        speed_rps: float,
        start_now: bool,
    ) -> bytes:
        slot_idx = 0x7F if slot == 0x7F else max(0, min(2, int(slot)))
        slot_action = (0x80 if start_now else 0x00) | slot_idx
        speed_x10 = max(5, min(50, int(round(speed_rps * 10))))
        pattern, armor, count = encode_grid_8x8(grid_8x8)
        valid = 1 if count > 0 else 0
        payload = bytes([slot_action, valid, int(ObsType.CUSTOM), speed_x10, min(64, count)]) + pattern + armor
        return self.pack_frame(ProtoFrameType.LEVEL_CFG, payload)

    def encode_flash_read(self) -> bytes:
        return self.pack_frame(ProtoFrameType.FLASH_READ, b"")

    def feed_rx(self, data: bytes) -> list[dict[str, Any]]:
        self._rx_buf.extend(data)
        packets: list[dict[str, Any]] = []

        while len(self._rx_buf) >= 7:
            if self._rx_buf[0] != PROTO_SOF0 or self._rx_buf[1] != PROTO_SOF1:
                idx = self._rx_buf.find(bytes([PROTO_SOF0, PROTO_SOF1]), 1)
                if idx == -1:
                    keep_last = self._rx_buf[-1:] if self._rx_buf[-1] == PROTO_SOF0 else bytearray()
                    self._rx_buf = bytearray(keep_last)
                    break
                del self._rx_buf[:idx]
                if len(self._rx_buf) < 7:
                    break

            ftype = self._rx_buf[2]
            seq = self._rx_buf[3]
            plen = self._rx_buf[4]
            if plen > PROTO_MAX_PAYLOAD:
                del self._rx_buf[:2]
                continue

            total_len = 5 + plen + 2
            if len(self._rx_buf) < total_len:
                break

            body = bytes(self._rx_buf[2 : 5 + plen])
            rx_crc = struct.unpack("<H", self._rx_buf[5 + plen : total_len])[0]
            del self._rx_buf[:total_len]

            if rx_crc != crc16_ccitt(body):
                continue

            payload = body[3:]
            pkt = self._decode_packet(ftype, seq, payload)
            if pkt is not None:
                packets.append(pkt)

        return packets

    @staticmethod
    def _decode_packet(ftype: int, seq: int, payload: bytes) -> Optional[dict[str, Any]]:
        if ftype == ProtoFrameType.STATE and len(payload) == PROTO_STATE_PAYLOAD_LEN:
            return decode_state_payload(payload)
        if ftype == ProtoFrameType.RESULT and len(payload) == PROTO_RESULT_PAYLOAD_LEN:
            return decode_result_payload(payload)
        if ftype == ProtoFrameType.FLASH_DATA and len(payload) == PROTO_FLASH_PAYLOAD_LEN:
            return decode_flash_payload(payload)
        if ftype == ProtoFrameType.ACK and len(payload) == PROTO_ACK_PAYLOAD_LEN:
            ack_type, ack_seq, status = payload
            return {
                "type": "ack",
                "ack_type": int(ack_type),
                "ack_seq": int(ack_seq),
                "status": int(status),
                "seq": int(seq),
            }
        return None


def list_available_ports() -> list[tuple[str, str]]:
    """Return a list of ``(device, description)`` for available serial ports."""
    ports = sorted(serial.tools.list_ports.comports(), key=lambda p: p.device)
    return [(p.device, p.description or p.device) for p in ports]


class SerialLink:
    """Thread-safe serial transport paired with ``ThunderProtocolCodec``."""

    def __init__(
        self,
        codec: Optional[ProtocolCodec] = None,
        on_packet: Optional[Callable[[dict[str, Any]], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.codec: ProtocolCodec = codec or ThunderProtocolCodec()
        self.on_packet = on_packet
        self.on_error = on_error
        self.on_log = on_log

        self._ser: Optional[serial.Serial] = None
        self._stop_event = threading.Event()
        self._rx_thread: Optional[threading.Thread] = None
        self._tx_thread: Optional[threading.Thread] = None
        self._tx_queue: queue.Queue[bytes] = queue.Queue()
        self._lock = threading.Lock()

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
            self._emit_log(str(exc))
            return False
        return self.send_raw(frame)

    def send_key_mask(self, mask: KeyMask) -> bool:
        return self._send_encoded(lambda: self.codec.encode_key_mask(mask), "按键掩码")

    def send_command(self, cmd: ControlCmd, arg: int = 0) -> bool:
        return self._send_encoded(lambda: self.codec.encode_command(cmd, arg), f"控制指令({cmd.name})")

    def send_preset(self, preset: PresetConfig, start_now: bool = False) -> bool:
        return self._send_encoded(lambda: self.codec.encode_preset(preset, start_now=start_now), "预设参数")

    def send_custom_level(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = True,
    ) -> bool:
        return self._send_encoded(
            lambda: self.codec.encode_custom_level(grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now),
            "自定义关卡",
        )

    def send_flash_write(
        self,
        grid_8x8: list[list[int]],
        slot: int = 0,
        speed_rps: float = 1.5,
        start_now: bool = False,
    ) -> bool:
        return self._send_encoded(
            lambda: self.codec.encode_flash_write(grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now),
            "Flash烧录请求",
        )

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
            self._sim_timer.setInterval(20)  # 50 Hz tick matching C firmware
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
                backend_tag = "C99 固件引擎" if self._sim.using_c_backend else "Python 兜底引擎"
                self.connection_changed.emit(True, f"本地模拟模式 ({backend_tag})")
                self.state_updated.emit(self._sim.get_state())
            else:
                self._sim_timer.stop()
                self.connection_changed.emit(
                    self._serial.is_open,
                    "串口模式（协议 0xAA55 已就绪，等待连接）" if not self._serial.is_open else "串口已连接",
                )

        def connect_serial(self, config: SerialConfig) -> bool:
            try:
                self._serial.open(config)
            except Exception as exc:
                self.connection_changed.emit(False, f"连接失败: {exc}")
                self.log_message.emit(f"串口连接失败: {exc}")
                return False
            self.connection_changed.emit(
                True,
                f"已连接 {config.port} ({config.baudrate} {config.bytesize}{config.parity}{config.stopbits:g}) [0xAA55 协议]",
            )
            self._serial.send_command(ControlCmd.SYNC_STATE)
            self._serial.send_flash_read()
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

        def send_command(self, cmd: ControlCmd, arg: int = 0) -> None:
            if self._mode == "sim":
                state = self._sim.handle_command(cmd, arg=arg)
                self.state_updated.emit(state)
                if state.last_event:
                    self.log_message.emit(state.last_event)
            else:
                self._serial.send_command(cmd, arg=arg)

        def load_level(self, level_id: int) -> None:
            self.send_command(ControlCmd.LOAD_LEVEL, arg=level_id)

        def set_rl_mode(self, enabled: bool) -> None:
            self.send_command(ControlCmd.SET_RL_MODE, arg=1 if enabled else 0)

        def toggle_rl_mode(self) -> None:
            self.send_command(ControlCmd.SET_RL_MODE, arg=2)

        def send_preset(self, preset: PresetConfig, start_now: bool = False) -> None:
            if self._mode == "sim":
                self._sim.apply_preset(preset, start_now=start_now)
                state = self._sim.get_state()
                self.state_updated.emit(state)
                self.log_message.emit(
                    f"已下发预设: {preset.name} ({preset.total_obs} 个, {preset.drop_speed_rps:.1f} 行/s)"
                )
            else:
                self._serial.send_preset(preset, start_now=start_now)

        def send_custom_level(
            self,
            grid_8x8: list[list[int]],
            slot: int = 0,
            speed_rps: float = 1.5,
            start_now: bool = True,
        ) -> None:
            if self._mode == "sim":
                state = self._sim.load_custom_level(grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now)
                self.state_updated.emit(state)
                self.log_message.emit(f"已写入 C{slot + 1} 并进入试玩 ({speed_rps:.1f} 行/s)")
            else:
                self._serial.send_custom_level(grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now)

        def flash_write(
            self,
            grid_8x8: list[list[int]],
            slot: int = 0,
            speed_rps: float = 1.5,
            start_now: bool = False,
        ) -> None:
            if self._mode == "sim":
                ok = self._sim.flash_write(grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now)
                self.state_updated.emit(self._sim.get_state())
                self.log_message.emit(f"虚拟 Flash 槽位 C{slot + 1} 烧录成功" if ok else "虚拟 Flash 烧录失败")
            else:
                self._serial.send_flash_write(grid_8x8, slot=slot, speed_rps=speed_rps, start_now=start_now)

        def flash_read(self) -> None:
            if self._mode == "sim":
                flash_info = self._sim.flash_read_all()
                self.flash_loaded.emit(flash_info)
                self.log_message.emit("已从虚拟 Flash 回读 C1~C3 与最佳记录")
            else:
                self._serial.send_flash_read()

        def _on_sim_tick(self) -> None:
            if self._mode != "sim":
                return
            effective_mask = self._current_key_mask | self._latched_key_mask
            self._latched_key_mask = KeyMask.NONE
            cur = self._sim.get_state()
            if (
                cur.status in (GameStatus.IDLE, GameStatus.PAUSED)
                and effective_mask == KeyMask.NONE
                and not cur.slot_empty
            ):
                return
            prev_status = cur.status
            state, _reward, _done, info = self._sim.step(int(effective_mask), dt_s=0.02)
            self.state_updated.emit(state)
            if info.get("event") and (state.status != prev_status or info.get("result") is not None):
                self.log_message.emit(str(info["event"]))

        def _on_serial_error(self, err: str) -> None:
            self.connection_changed.emit(False, err)
            self.log_message.emit(err)

        def _on_serial_packet(self, pkt: dict[str, Any]) -> None:
            ptype = pkt.get("type")
            if ptype == "state":
                prev_records = dict(self._last_serial_state.level_records)
                st = GameState(
                    layer_grid=pkt["layer_grid"],
                    gray_grid=pkt["gray_grid"],
                    status=pkt["status"],
                    level=pkt["level"],
                    drop_speed_rps=pkt["drop_speed_rps"],
                    remaining_obstacles=pkt["remaining_obstacles"],
                    elapsed_s=pkt["elapsed_s"],
                    bullets_fired=pkt["bullets_fired"],
                    hits=pkt["hits"],
                    level_records=prev_records,
                    active_powerup=pkt["active_powerup"],
                    powerup_remain_s=pkt["powerup_remain_s"],
                    player_xy=pkt.get("player_xy", (3, ROWS - 1)),
                    flags=pkt["flags"],
                    slot_empty=pkt["slot_empty"],
                    rl_mode=pkt.get("rl_mode", False),
                )
                self._last_serial_state = st
                self.state_updated.emit(st)
            elif ptype == "result":
                lv = int(pkt["level"])
                rec = LevelStats(
                    level=lv,
                    elapsed_s=float(pkt["elapsed_s"]),
                    bullets_fired=int(pkt["bullets_fired"]),
                    hits=int(pkt["hits"]),
                    cleared=bool(pkt["cleared"]),
                    is_new_record=bool(pkt["is_new_record"]),
                )
                self._last_serial_state.level_records[lv] = rec
                self.state_updated.emit(self._last_serial_state)
                tag = "全通" if pkt["all_win"] else ("过关" if pkt["cleared"] else "失败")
                rec_note = " [新纪录]" if pkt["is_new_record"] else ""
                self.log_message.emit(
                    f"结算: 关卡 {lv} {tag}{rec_note} | {rec.elapsed_s:.2f}s | {rec.bullets_fired}发 | 击破{rec.hits}个"
                )
            elif ptype == "flash":
                for lv, rec in pkt.get("records", {}).items():
                    self._last_serial_state.level_records.setdefault(lv, rec)
                self.flash_loaded.emit(pkt)
                self.log_message.emit("已从 STM32 Flash 回读 C1~C3 关卡与最佳记录")
            elif ptype == "ack":
                status_names = {0: "OK", 1: "长度错误", 2: "参数错误", 3: "Flash错误"}
                st_txt = status_names.get(pkt["status"], str(pkt["status"]))
                if pkt["status"] != 0:
                    self.log_message.emit(f"下位机 ACK(0x{pkt['ack_type']:02X}): {st_txt}")
