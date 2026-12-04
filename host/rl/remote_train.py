"""Sync RL + C99 sources to robocon_intel, train on RTX 4090, and pull back weights."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

_RL_DIR = Path(__file__).resolve().parent
_HOST_DIR = _RL_DIR.parent
_REPO_ROOT = _HOST_DIR.parent

REMOTE_HOST = "robocon_intel"
REMOTE_DIR = "~/Thunder-Fighter-rl"
REMOTE_PYTHON = "/home/robocon/miniconda3/envs/hyh/bin/python"


def _run(cmd: list, **kwargs) -> None:
    print(f"$ {' '.join(str(x) for x in cmd)}", flush=True)
    res = subprocess.run(cmd, **kwargs)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed with exit code {res.returncode}: {' '.join(str(x) for x in cmd)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Thunder-Fighter RL training on robocon_intel")
    parser.add_argument("--steps", type=int, default=12000000, help="Total RL steps")
    parser.add_argument("--num-envs", type=int, default=128, help="Parallel C99 envs")
    parser.add_argument("--seed", type=int, default=42, help="Training seed")
    parser.add_argument("--host", type=str, default=REMOTE_HOST, help="SSH host alias")
    args = parser.parse_args()

    # 1. Pack mcu/app, host/c_sim, host/rl (excluding build/artifacts/__pycache__) and stream to remote
    tar_proc = subprocess.Popen(
        [
            "tar",
            "--exclude=build",
            "--exclude=artifacts",
            "--exclude=__pycache__",
            "-cf",
            "-",
            "mcu/app",
            "host/c_sim",
            "host/rl",
        ],
        cwd=str(_REPO_ROOT),
        stdout=subprocess.PIPE,
    )
    assert tar_proc.stdout is not None
    ssh_unpack = subprocess.run(
        ["ssh", args.host, f"mkdir -p {REMOTE_DIR} && tar -xf - -C {REMOTE_DIR}"],
        stdin=tar_proc.stdout,
    )
    tar_proc.stdout.close()
    tar_rc = tar_proc.wait()
    if tar_rc != 0 or ssh_unpack.returncode != 0:
        raise RuntimeError(f"Remote sync failed (tar={tar_rc}, ssh={ssh_unpack.returncode})")
    print(f"[Sync] Uploaded mcu/app, host/c_sim, host/rl -> {args.host}:{REMOTE_DIR}", flush=True)

    # 2. Run training + export + C99 parity check remotely
    remote_cmd = (
        f"cd {REMOTE_DIR} && "
        f"rm -f host/c_sim/build/libthunder_sim.so && "
        f"{REMOTE_PYTHON} host/rl/train_ppo.py "
        f"--steps {int(args.steps)} --num-envs {int(args.num_envs)} --seed {int(args.seed)}"
    )
    _run(["ssh", args.host, remote_cmd])

    # 3. Pull back exported mcu/app/rl_weights.h & artifacts
    local_weights = _REPO_ROOT / "mcu" / "app" / "rl_weights.h"
    local_artifacts = _RL_DIR / "artifacts"
    local_artifacts.mkdir(parents=True, exist_ok=True)

    _run(["scp", f"{args.host}:{REMOTE_DIR}/mcu/app/rl_weights.h", str(local_weights)])
    _run(["scp", f"{args.host}:{REMOTE_DIR}/host/rl/artifacts/eval_summary.json", str(local_artifacts / "eval_summary.json")])
    _run(["scp", f"{args.host}:{REMOTE_DIR}/host/rl/artifacts/best_model.pt", str(local_artifacts / "best_model.pt")])

    print(f"[Done] Pulled trained weights -> {local_weights}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
