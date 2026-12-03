# Thunder-Fighter

2026 单片机课程设计项目（题目 11：射击障碍物游戏）。

- **成员**：戴浩宇、莫卓涵、胡耀辉
- **下位机**：STM32F103C8T6（STM32CubeMX + Keil MDK，C99）
- **上位机**：Python（PySide6 / pyserial），默认串口参数 `115200 8N1`

---

## 功能说明

1. **主界面与关卡模式**
   - 开机进入 `16×8` 点阵主界面，左右键循环选择：`1` / `2` / `3`（内置三关）→ `∞`（无尽模式）→ `C1` / `C2` / `C3`（片内 Flash 自定义槽位）。
   - 选关时实时上报当前选中关卡的下落速度与障碍数量；尝试进入未设置的 `C1~C3` 时点阵闪烁 `NO` 提示。
   - 内置三关参数：第 1 关 `1.0 行/s`（15 个）、第 2 关 `1.5 行/s`（21 个）、第 3 关 `2.0 行/s`（27 个）。
   - 无尽模式起始速度 `1.0 行/s`，每击破 3 个障碍加速 `0.2 行/s`（上限 `4.0 行/s`）。
   - 单关清空后上下循环滚动显示 `WIN`（3.6 秒，按开始键可提前返回），回到主界面并按 `1 → 2 → 3 → ∞` 指向下一项；无尽与自定义关结束后保持当前项。

2. **操控、障碍与道具**
   - 飞机为 4 像素结构（`*/***`），支持全宽四向移动（`x: 0..7`，`y: 3..15`，贴边时外侧单翼自动裁切），支持物理键盘与上位机 `WASD + Space` 合并输入。
   - 障碍物为整体实体：`1×1` 为 1 血（命中 1 次消除），`2×2` 为 2 血（命中任意位置 1 次整体受损，再命中 1 次整体消除）；支持上位机下发预设及 `8×8` 自定义图案。
   - 道具定期从顶部随机列刷新并以 `180 ms/行` 下落，拾取后随机获得 6 秒「三列齐射」或「快速发射」增益。
   - 障碍触及底行或与飞机碰撞判负，闪烁 `X` 2 秒后返回主界面。

3. **点阵分层与上位机交互**
   - 物理点阵按 `0..3` 级伪灰度区分：飞机与子弹高亮常亮，`1×1` 与满血 `2×2` 中亮常亮，`2×2` 受损暗亮慢闪，道具高频快闪。
   - 上位机提供串口 5 参数配置（端口、波特率、数据位、停止位、校验位）、物理单色与彩色分层双视图、预设与自定义下发、Flash 烧录与回读、带量纲统计显示及 CSV 导出。

---

## 硬件接线

| 模块 | 模块引脚 | STM32 引脚 | 说明 |
| :--- | :--- | :--- | :--- |
| 2×MAX7219 点阵 | VCC / GND | 外部稳压 5 V / GND | 5 V 独立供电并与 STM32 共地 |
| 2×MAX7219 点阵 | DIN / CLK / CS | PA7 / PA5 / PA4 | SPI1_MOSI / SPI1_SCK / 软件片选 |
| 4×4 矩阵键盘 | R1–R4 | PB0, PB1, PB10, PB11 | 行线（开漏输出） |
| 4×4 矩阵键盘 | C1–C4 | PB12, PB13, PB14, PB15 | 列线（上拉输入） |
| USB 转 TTL | RXD / TXD / GND | PA9(TX) / PA10(RX) / GND | USART1，默认 `115200 8N1` |

---

## 目录结构

```text
Thunder-Fighter/
├── README.md
├── docs/
│   └── division.md          # 架构与分工说明
├── hardware/                # 原理图与硬件资料（待补充）
├── mcu/
│   ├── ThunderFighter.ioc   # STM32CubeMX 配置
│   ├── Core/                # HAL 初始化与 main.c
│   ├── Drivers/             # CMSIS 与 STM32F1 HAL 库
│   ├── MDK-ARM/             # Keil 工程
│   ├── bsp/                 # 硬件驱动（matrix / keypad / uart / flash）
│   ├── app/                 # 游戏逻辑与通信协议（types.h / game.[ch] / protocol.[ch]）
│   └── tests/               # 本机 C99 单元测试（test_app.c）
└── host/                    # Python (PySide6) 上位机工程（含 C 仿真桥接与 RL 接口）
```

---

## 本机测试与桌面仿真

`mcu/app/` 不依赖硬件外设，可在本机直接编译测试并与上位机联动仿真（C99 单元测试需安装 `gcc`）。

### 1. 运行上位机与实时仿真试玩

直接由上位机增量编译并驱动真实 `mcu/app/game.c` 与 `protocol.c` 源码（支持 `1/2/3/∞/C1~C3` 选关、串口 `115200 8N1`、双视图、预设与 `8×8` 三槽位画板、CSV 导出与 RL 接口）：

```powershell
python host/main.py
```

按键说明：`A/D` 或 `←/→` 在主界面选关，`Space`/`Enter` 进入游戏，`WASD`/方向键四向移动，`Space` 发射；也支持界面按钮操作。

### 2. 运行单元测试与 ARM 编译检查

```powershell
gcc -std=c99 -Wall -Wextra -Werror -Imcu/app mcu/app/game.c mcu/app/protocol.c mcu/tests/test_app.c -o mcu/tests/build/test_app.exe
./mcu/tests/build/test_app.exe
arm-none-eabi-gcc -mcpu=cortex-m3 -mthumb -std=c99 -Wall -Wextra -Werror -Os -Imcu/app -c mcu/app/game.c -o mcu/tests/build/game.o
arm-none-eabi-gcc -mcpu=cortex-m3 -mthumb -std=c99 -Wall -Wextra -Werror -Os -Imcu/app -c mcu/app/protocol.c -o mcu/tests/build/protocol.o
```

---

## 成员分工

详细分工与检查项见 [docs/division.md](./docs/division.md)。

| 成员 | 负责目录 | 主要工作 |
| :--- | :--- | :--- |
| 莫卓涵 | `hardware/`、`mcu/Core/`、`mcu/MDK-ARM/`、`mcu/bsp/` | 硬件搭接、Proteus 原理图、底层驱动与 `main.c` 调度 |
| 戴浩宇 | `mcu/app/`、`mcu/tests/` | 游戏逻辑、串口二进制协议与本机测试仿真 |
| 胡耀辉 | `host/` | Python 上位机界面、串口通信、关卡下发与 CSV 导出 |
