"""Evaluate the real compiled C99 firmware (``rl_mode=True``) end-to-end."""

from __future__ import annotations

import argparse
from pathlib import Path
import random
import sys
import tempfile
from typing import Any, Dict, List, Optional

_RL_DIR = Path(__file__).resolve().parent
_HOST_DIR = _RL_DIR.parent
if str(_HOST_DIR) not in sys.path:
    sys.path.insert(0, str(_HOST_DIR))

from serial_link import LEVEL_ENDLESS, GameStatus, ObsType, PresetConfig
from simulator import LocalSimulator, generate_random_level_8x8


def eval_scenario(
    name: str,
    episodes: int,
    level: Optional[int] = None,
    preset: Optional[PresetConfig] = None,
    custom_seed_base: Optional[int] = None,
    max_sim_s: float = 90.0,
    dt_s: float = 0.005,
) -> Dict[str, Any]:
    cleared = 0
    hits_list: List[int] = []
    bullets_list: List[int] = []
    elapsed_list: List[float] = []
    speed_list: List[float] = []
    max_steps = int(round(max_sim_s / dt_s))

    with tempfile.TemporaryDirectory() as td:
        flash_path = Path(td) / "eval_flash.bin"
        for ep in range(episodes):
            sim = LocalSimulator(flash_path=flash_path, seed=10000 + ep * 37)
            assert sim.using_c_backend, "C99 backend is required for firmware evaluation"
            sim.set_rl_mode(True)
            if custom_seed_base is not None:
                grid = generate_random_level_8x8(rng=random.Random(custom_seed_base + ep), include_armor=True)
                sim.reset(custom_grid=grid)
            elif preset is not None:
                sim.reset(preset=preset)
            else:
                assert level is not None
                sim.reset(level=level)

            last_info: Dict[str, Any] = {}
            peak_speed = 0.0
            last_running_hits = 0
            last_running_bullets = 0
            last_running_elapsed = 0.0

            for _ in range(max_steps):
                st, _, done, info = sim.step(0, dt_s=dt_s)
                if st.drop_speed_rps > peak_speed:
                    peak_speed = st.drop_speed_rps
                if st.status == GameStatus.RUNNING:
                    last_running_hits = st.hits
                    last_running_bullets = st.bullets_fired
                    last_running_elapsed = st.elapsed_s
                if done:
                    last_info = info
                    break

            res = last_info.get("result")
            if res is not None:
                if res["cleared"]:
                    cleared += 1
                hits_list.append(int(res["hits"]))
                bullets_list.append(int(res["bullets_fired"]))
                elapsed_list.append(float(res["elapsed_s"]))
                speed_list.append(max(peak_speed, float(res["speed_rps"])))
            else:
                hits_list.append(last_running_hits)
                bullets_list.append(last_running_bullets)
                elapsed_list.append(last_running_elapsed)
                speed_list.append(peak_speed)

    n = max(1, len(hits_list))
    return {
        "name": name,
        "episodes": episodes,
        "clear_rate": cleared / float(episodes),
        "mean_hits": sum(hits_list) / float(n),
        "max_hits": max(hits_list) if hits_list else 0,
        "mean_bullets": sum(bullets_list) / float(n),
        "mean_elapsed_s": sum(elapsed_list) / float(n),
        "mean_peak_speed": sum(speed_list) / float(n),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate real C99 STM32 RL firmware via LocalSimulator")
    parser.add_argument("--episodes", type=int, default=50, help="Episodes per standard level")
    parser.add_argument("--endless-episodes", type=int, default=30, help="Episodes for Endless mode")
    parser.add_argument("--dt", type=float, default=0.005, help="Simulation step (0.005 matches STM32 5ms loop)")
    args = parser.parse_args()

    scenarios = [
        eval_scenario("Level 1 (1.0 rps, 15 obs)", args.episodes, level=1, dt_s=args.dt),
        eval_scenario("Level 2 (1.5 rps, 21 obs)", args.episodes, level=2, dt_s=args.dt),
        eval_scenario("Level 3 (2.0 rps, 27 obs)", args.episodes, level=3, dt_s=args.dt),
        eval_scenario("Custom 8x8 (1.5 rps)", args.episodes, custom_seed_base=5000, dt_s=args.dt),
        eval_scenario(
            "Preset 2x2 Armor (1.2 rps)",
            min(30, args.episodes),
            preset=PresetConfig(3, "armor", ObsType.ONLY_2X2, 1.2, 12),
            dt_s=args.dt,
        ),
        eval_scenario(
            "Endless (1.0->4.0 rps, 120s cap)",
            args.endless_episodes,
            level=LEVEL_ENDLESS,
            max_sim_s=120.0,
            dt_s=args.dt,
        ),
    ]

    print("\n=== C99 Firmware RL Evaluation (rl_mode=True) ===")
    print(f"{'Scenario':<32} | {'Clear%':>7} | {'Hits':>7} | {'MaxHit':>6} | {'Bullets':>7} | {'Time(s)':>7} | {'PeakSpd':>7}")
    print("-" * 88)
    for sc in scenarios:
        print(
            f"{sc['name']:<32} | "
            f"{sc['clear_rate']*100:6.1f}% | "
            f"{sc['mean_hits']:7.1f} | "
            f"{sc['max_hits']:6d} | "
            f"{sc['mean_bullets']:7.1f} | "
            f"{sc['mean_elapsed_s']:7.2f} | "
            f"{sc['mean_peak_speed']:7.2f}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
