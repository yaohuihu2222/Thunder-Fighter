"""Playable PC simulator driven directly by the real C99 firmware (mcu/app/).

Zero game logic is rewritten in Python: this script auto-compiles mcu/app/game.c
and mcu/app/protocol.c into a shared library and renders its framebuffers live.
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import struct
import subprocess
import sys
import time
import tkinter as tk

TESTS_DIR = Path(__file__).resolve().parent
APP_DIR = TESTS_DIR.parent / "app"
BUILD_DIR = TESTS_DIR / "build"
DLL_PATH = BUILD_DIR / ("thunder_sim.dll" if sys.platform == "win32" else "libthunder_sim.so")
FLASH_BIN = BUILD_DIR / "sim_flash.bin"

SOURCES = [
    APP_DIR / "game.c",
    APP_DIR / "protocol.c",
    TESTS_DIR / "sim_bridge.c",
]
HEADERS = [
    APP_DIR / "types.h",
    APP_DIR / "game.h",
    APP_DIR / "protocol.h",
]

STATE_NAMES = {0: "主界面", 1: "游戏中", 2: "暂停", 3: "通关 WIN", 4: "失败"}
BUFF_NAMES = {0: "无", 1: "三列齐射", 2: "快速发射"}
LEVEL_NAMES = {1: "第 1 关", 2: "第 2 关", 3: "第 3 关", 4: "自定义 C1", 5: "自定义 C2", 6: "自定义 C3", 7: "临时预设", 8: "无尽模式 ∞"}

KEY_BIT_UP = 1 << 0
KEY_BIT_DOWN = 1 << 1
KEY_BIT_LEFT = 1 << 2
KEY_BIT_RIGHT = 1 << 3
KEY_BIT_FIRE = 1 << 4

LAYER_COLORS = {
    0: "#20232a",
    1: "#22d3ee",  # PLAYER
    2: "#facc15",  # BULLET
    3: "#f97316",  # OBS_NORMAL (1x1)
    4: "#e879f9",  # OBS_ARMOR_FULL (2x2)
    5: "#7e22ce",  # OBS_ARMOR_DAMAGED
    6: "#4ade80",  # POWERUP
    7: "#38bdf8",  # TEXT
}
MONO_COLORS = {0: "#20232a", 1: "#6e2020", 2: "#c93434", 3: "#ff3b3b"}


def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def pack_frame(ftype: int, seq: int, payload: bytes) -> bytes:
    body = bytes([ftype, seq & 0xFF, len(payload)]) + payload
    return b"\xAA\x55" + body + struct.pack("<H", crc16_ccitt(body))


def build_dll_if_needed() -> Path:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    newest_src = max(p.stat().st_mtime for p in SOURCES + HEADERS)
    if not DLL_PATH.exists() or DLL_PATH.stat().st_mtime < newest_src:
        cmd = [
            "gcc", "-shared", "-O2", "-std=c99", "-Wall", "-Wextra", "-Werror",
            f"-I{APP_DIR}",
            *[str(s) for s in SOURCES],
            "-o", str(DLL_PATH),
        ]
        subprocess.run(cmd, check=True)
    return DLL_PATH


def load_sim_lib() -> ctypes.CDLL:
    lib = ctypes.CDLL(str(build_dll_if_needed()))
    lib.sim_init.argtypes = [ctypes.c_uint32]
    lib.sim_load_flash.argtypes = [ctypes.c_char_p]
    lib.sim_poll_save_flash.argtypes = [ctypes.c_char_p]
    lib.sim_poll_save_flash.restype = ctypes.c_int
    lib.sim_tick.argtypes = [ctypes.c_uint32, ctypes.c_uint16, ctypes.c_uint8]
    lib.sim_cmd.argtypes = [ctypes.c_uint8, ctypes.c_uint8]
    lib.sim_feed_proto.argtypes = [ctypes.c_char_p, ctypes.c_uint16, ctypes.c_uint32]
    lib.sim_get_gray.argtypes = [ctypes.c_char_p]
    lib.sim_get_state_payload.argtypes = [ctypes.c_char_p]
    lib.sim_pop_result.argtypes = [ctypes.c_char_p]
    lib.sim_pop_result.restype = ctypes.c_int
    return lib


class SimApp:
    def __init__(self, root: tk.Tk, lib: ctypes.CDLL) -> None:
        self.root = root
        self.lib = lib
        self.root.title("Thunder-Fighter 实时仿真试玩 (直接运行 C 固件)")
        self.root.configure(bg="#111318")
        self.root.resizable(False, False)

        self.held_keys: set[str] = set()
        self.color_view = False
        self.seq = 1
        self.start_t = time.monotonic()

        self.lib.sim_init(int(time.time()) & 0xFFFFFFFF)
        if FLASH_BIN.exists() and FLASH_BIN.stat().st_size == 96:
            self.lib.sim_load_flash(FLASH_BIN.read_bytes())

        self._build_ui()
        self._bind_keys()
        self._loop()

    def _build_ui(self) -> None:
        main = tk.Frame(self.root, bg="#111318", padx=14, pady=14)
        main.pack()

        # Left: 16x8 LED canvas
        self.cell = 28
        self.pad = 10
        w = self.cell * 8 + self.pad * 2
        h = self.cell * 16 + self.pad * 2 + 4
        self.canvas = tk.Canvas(main, width=w, height=h, bg="#161920", highlightthickness=1, highlightbackground="#2e3440")
        self.canvas.grid(row=0, column=0, rowspan=2, sticky="n")

        self.leds: list[list[int]] = []
        for y in range(16):
            row_ids: list[int] = []
            y_off = 4 if y >= 8 else 0
            if y == 8:
                sep_y = self.pad + 8 * self.cell + 2
                self.canvas.create_line(6, sep_y, w - 6, sep_y, fill="#3b4252")
            for x in range(8):
                cx = self.pad + x * self.cell + self.cell // 2
                cy = self.pad + y * self.cell + self.cell // 2 + y_off
                r = 10
                oid = self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#20232a", outline="#282d37")
                row_ids.append(oid)
            self.leds.append(row_ids)

        # Right: Telemetry & controls
        right = tk.Frame(main, bg="#111318", padx=16)
        right.grid(row=0, column=1, sticky="n")

        self.info_var = tk.StringVar()
        tk.Label(
            right, textvariable=self.info_var, justify="left", anchor="nw",
            font=("Consolas", 10), fg="#e5e9f0", bg="#1b1f27",
            padx=12, pady=10, width=28, relief="flat"
        ).pack(fill="x", pady=(0, 8))

        self.notice_var = tk.StringVar(value="")
        tk.Label(
            right, textvariable=self.notice_var, justify="left", anchor="w",
            font=("Microsoft YaHei UI", 9, "bold"), fg="#f87171", bg="#111318", wraplength=240
        ).pack(fill="x", pady=(0, 8))

        btn_row1 = tk.Frame(right, bg="#111318")
        btn_row1.pack(fill="x", pady=2)
        for label, cmd in [("开始(Enter)", 1), ("暂停(P)", 2), ("重开(R)", 3), ("退出(Esc)", 4)]:
            tk.Button(
                btn_row1, text=label, command=lambda c=cmd: self.lib.sim_cmd(c, 0),
                bg="#252b36", fg="#eceff4", relief="flat", padx=6, pady=4, font=("Microsoft YaHei UI", 9)
            ).pack(side="left", expand=True, fill="x", padx=2)

        self.view_btn = tk.Button(
            right, text="切换视图：当前【物理单色伪灰度】", command=self._toggle_view,
            bg="#1f2937", fg="#93c5fd", relief="flat", pady=5, font=("Microsoft YaHei UI", 9)
        )
        self.view_btn.pack(fill="x", pady=(8, 4))

        tk.Button(
            right, text="写入示例自定义关到 Flash C1", command=self._write_sample_c1,
            bg="#1f2937", fg="#86efac", relief="flat", pady=5, font=("Microsoft YaHei UI", 9)
        ).pack(fill="x", pady=4)

        help_txt = (
            "操作说明：\n"
            "• 主界面：A/D 或 ←/→ 选关，Space/Enter 进入\n"
            "• 战斗中：WASD/方向键四向移动，Space/J 射击\n"
            "• Flash 模拟保存在 mcu/tests/build/sim_flash.bin\n"
            "  关闭重开后 C1 与最佳记录仍会保留"
        )
        tk.Label(
            right, text=help_txt, justify="left", anchor="w",
            font=("Microsoft YaHei UI", 8), fg="#9ca3af", bg="#111318", pady=8
        ).pack(fill="x")

        self.log_var = tk.StringVar(value="结算日志：暂无")
        tk.Label(
            right, textvariable=self.log_var, justify="left", anchor="w",
            font=("Consolas", 9), fg="#a3be8c", bg="#1b1f27", padx=10, pady=6, width=28
        ).pack(fill="x", pady=(4, 0))

    def _bind_keys(self) -> None:
        self.root.bind("<KeyPress>", self._on_key_down)
        self.root.bind("<KeyRelease>", self._on_key_up)

    def _on_key_down(self, ev: tk.Event) -> None:
        k = ev.keysym.lower()
        if k == "return":
            self.lib.sim_cmd(1, 0)
        elif k == "p":
            self.lib.sim_cmd(2, 0)
        elif k == "r":
            self.lib.sim_cmd(3, 0)
        elif k == "escape":
            self.lib.sim_cmd(4, 0)
        else:
            self.held_keys.add(k)

    def _on_key_up(self, ev: tk.Event) -> None:
        self.held_keys.discard(ev.keysym.lower())

    def _toggle_view(self) -> None:
        self.color_view = not self.color_view
        mode = "上位机彩色分层" if self.color_view else "物理单色伪灰度"
        self.view_btn.config(text=f"切换视图：当前【{mode}】")

    def _write_sample_c1(self) -> None:
        # Send real 0x03 binary protocol frame to save an 8x8 pattern into Flash slot 0 (C1)
        pattern = bytes([0x00, 0x3C, 0x42, 0x99, 0xA5, 0x81, 0x42, 0x3C])  # smiley/shield
        armor = bytes([0x00, 0x18, 0x00, 0x18, 0x00, 0x00, 0x00, 0x18])
        payload = bytes([0x00, 1, 3, 14, 0]) + pattern + armor  # slot 0 (no immediate start), valid, custom, 1.4 row/s
        frame = pack_frame(0x03, self.seq, payload)
        self.seq = (self.seq + 1) & 0xFF
        now_ms = int((time.monotonic() - self.start_t) * 1000)
        self.lib.sim_feed_proto(frame, len(frame), now_ms)
        self.log_var.set("已通过 0x03 帧写入 C1 并同步 Flash！")

    def _current_pc_mask(self) -> int:
        mask = 0
        if "w" in self.held_keys or "up" in self.held_keys:
            mask |= KEY_BIT_UP
        if "s" in self.held_keys or "down" in self.held_keys:
            mask |= KEY_BIT_DOWN
        if "a" in self.held_keys or "left" in self.held_keys:
            mask |= KEY_BIT_LEFT
        if "d" in self.held_keys or "right" in self.held_keys:
            mask |= KEY_BIT_RIGHT
        if "space" in self.held_keys or "j" in self.held_keys:
            mask |= KEY_BIT_FIRE
        return mask

    def _loop(self) -> None:
        self.lib.sim_tick(20, 0, self._current_pc_mask())

        flash_buf = ctypes.create_string_buffer(96)
        if self.lib.sim_poll_save_flash(flash_buf):
            FLASH_BIN.write_bytes(flash_buf.raw)

        res_buf = ctypes.create_string_buffer(12)
        if self.lib.sim_pop_result(res_buf):
            lv, rcode, spd, new_rec, t_ms, bullets, hits = struct.unpack("<BBBBIHH", res_buf.raw)
            tag = {0: "失败", 1: "过关", 2: "全通"}.get(rcode, "?")
            rec = " [新纪录]" if new_rec else ""
            self.log_var.set(f"结算: {LEVEL_NAMES.get(lv, lv)} {tag}{rec}\n耗时 {t_ms/1000:.2f}s | 子弹 {bullets}发 | 击破 {hits}个")

        gray_buf = ctypes.create_string_buffer(128)
        state_buf = ctypes.create_string_buffer(96)
        self.lib.sim_get_gray(gray_buf)
        self.lib.sim_get_state_payload(state_buf)

        st, lv, spd_x10, rem, buff, buff_ms, elapsed_ms, bullets, hits, flags = struct.unpack("<BBBBBH I H H B", state_buf.raw[:16])

        gray = gray_buf.raw
        layer_packed = state_buf.raw[32:96]

        for y in range(16):
            for x in range(8):
                g = gray[y * 8 + x]
                if not self.color_view:
                    col = MONO_COLORS.get(g, "#ff3b3b")
                else:
                    byte = layer_packed[y * 4 + (x // 2)]
                    lyr = (byte & 0x0F) if (x % 2 == 0) else ((byte >> 4) & 0x0F)
                    col = "#20232a" if g == 0 else LAYER_COLORS.get(lyr, "#ff3b3b")
                self.canvas.itemconfig(self.leds[y][x], fill=col)

        if st == 0 and lv == 8:
            spd_txt = f"{spd_x10 / 10.0:.1f} 行/s (随击破加速)"
            rem_txt = "无限"
        elif st == 0 and spd_x10 == 0:
            spd_txt = "未设置"
            rem_txt = "未设置"
        else:
            spd_txt = f"{spd_x10 / 10.0:.1f} 行/s"
            rem_txt = f"{rem} 个"

        self.info_var.set(
            f"状态:     {STATE_NAMES.get(st, st)}\n"
            f"当前项:   {LEVEL_NAMES.get(lv, f'关卡 {lv}')}\n"
            f"下落速度: {spd_txt}\n"
            f"障碍数量: {rem_txt}\n"
            f"本关耗时: {elapsed_ms / 1000.0:.2f} s\n"
            f"发射子弹: {bullets} 发\n"
            f"击破数量: {hits} 个\n"
            f"当前道具: {BUFF_NAMES.get(buff, '?')} ({buff_ms / 1000.0:.1f}s)"
        )
        self.notice_var.set("提示：该自定义槽位尚未设置，请先写入 C1！" if (flags & 0x02) else "")

        self.root.after(20, self._loop)


def main() -> None:
    lib = load_sim_lib()
    root = tk.Tk()
    SimApp(root, lib)
    root.mainloop()


if __name__ == "__main__":
    main()
