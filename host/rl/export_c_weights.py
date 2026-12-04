"""Export quantized INT8 Actor weights to ``mcu/app/rl_weights.h`` and verify C99 parity."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Dict, Optional

import numpy as np

_RL_DIR = Path(__file__).resolve().parent
_HOST_DIR = _RL_DIR.parent
_REPO_ROOT = _HOST_DIR.parent
DEFAULT_WEIGHTS_H = _REPO_ROOT / "mcu" / "app" / "rl_weights.h"


def _format_i8_matrix(arr: np.ndarray, name: str) -> str:
    rows, cols = arr.shape
    lines = [f"static const int8_t {name}[{rows}][{cols}] = {{"]
    for r in range(rows):
        vals = ", ".join(f"{int(v):4d}" for v in arr[r])
        comma = "," if r + 1 < rows else ""
        lines.append(f"    {{ {vals} }}{comma}")
    lines.append("};")
    return "\n".join(lines)


def _format_i32_vector(arr: np.ndarray, name: str) -> str:
    n = arr.shape[0]
    vals = ", ".join(str(int(v)) for v in arr)
    return f"static const int32_t {name}[{n}] = {{ {vals} }};"


def write_weights_header(
    qparams: Dict[str, Any],
    out_path: Path = DEFAULT_WEIGHTS_H,
    meta: Optional[Dict[str, Any]] = None,
) -> Path:
    """Write ``mcu/app/rl_weights.h`` from quantized Actor parameters."""
    meta_lines = []
    if meta:
        for k, v in meta.items():
            meta_lines.append(f" *   {k}: {v}")
    meta_block = "\n".join(meta_lines) if meta_lines else " *   (exported by export_c_weights.py)"

    content = "\n".join(
        [
            "#ifndef APP_RL_WEIGHTS_H",
            "#define APP_RL_WEIGHTS_H",
            "",
            "#include <stdint.h>",
            "",
            "/*",
            " * Auto-generated INT8 quantized RL policy weights for STM32F103C8T6.",
            f" * Total Flash weight size: {qparams['total_bytes']} bytes.",
            meta_block,
            " */",
            "",
            "#define RL_WEIGHTS_VERSION 1u",
            f"#define RL_REQ1_MULT       {int(qparams['mult1'])}",
            f"#define RL_REQ1_SHIFT      {int(qparams['shift1'])}u",
            f"#define RL_REQ2_MULT       {int(qparams['mult2'])}",
            f"#define RL_REQ2_SHIFT      {int(qparams['shift2'])}u",
            "",
            _format_i8_matrix(qparams["W1"], "RL_W1"),
            "",
            _format_i32_vector(qparams["B1"], "RL_B1"),
            "",
            _format_i8_matrix(qparams["W2"], "RL_W2"),
            "",
            _format_i32_vector(qparams["B2"], "RL_B2"),
            "",
            _format_i8_matrix(qparams["W3"], "RL_W3"),
            "",
            _format_i32_vector(qparams["B3"], "RL_B3"),
            "",
            "#endif /* APP_RL_WEIGHTS_H */",
            "",
        ]
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    return out_path


def verify_c_parity(
    qparams: Dict[str, Any],
    calib_obs_i8: Optional[np.ndarray] = None,
    num_random: int = 512,
) -> Dict[str, Any]:
    """Compile fresh C99 shared library in a subprocess and verify bit-exact INT8 logits."""
    from model import forward_int8_numpy

    rng = np.random.default_rng(2026)
    rand_obs = rng.integers(-127, 128, size=(num_random, 56), dtype=np.int8)
    if calib_obs_i8 is not None and len(calib_obs_i8) > 0:
        sample_cal = calib_obs_i8[: min(512, len(calib_obs_i8))].astype(np.int8)
        test_obs = np.concatenate([rand_obs, sample_cal], axis=0)
    else:
        test_obs = rand_obs

    py_logits = forward_int8_numpy(qparams, test_obs)

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        obs_npy = td_path / "obs.npy"
        c_out_npy = td_path / "c_logits.npy"
        np.save(obs_npy, test_obs)

        script = (
            "import ctypes, numpy as np\n"
            "import sys\n"
            f"sys.path.insert(0, {repr(str(_RL_DIR))})\n"
            "from vec_env import compile_and_load_sim_lib\n"
            "lib = compile_and_load_sim_lib(force_rebuild=True)\n"
            f"obs = np.load({repr(str(obs_npy))})\n"
            "out = np.zeros((obs.shape[0], 10), dtype=np.int32)\n"
            "for i in range(obs.shape[0]):\n"
            "    lib.sim_rl_forward_logits(\n"
            "        obs[i].ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),\n"
            "        out[i].ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),\n"
            "    )\n"
            f"np.save({repr(str(c_out_npy))}, out)\n"
        )
        res = subprocess.run([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if res.returncode != 0:
            raise RuntimeError(
                "C parity subprocess failed:\n"
                + res.stderr.decode("utf-8", errors="replace")
            )
        c_logits = np.load(c_out_npy)

    max_diff = int(np.max(np.abs(py_logits - c_logits)))
    action_match = float(np.mean(np.argmax(py_logits, axis=1) == np.argmax(c_logits, axis=1)))
    return {
        "num_samples": int(test_obs.shape[0]),
        "max_logit_diff": max_diff,
        "action_match_rate": action_match,
        "flash_bytes": int(qparams["total_bytes"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Export checkpoint to mcu/app/rl_weights.h")
    parser.add_argument("--checkpoint", type=Path, required=True, help="Path to best_model.pt")
    parser.add_argument("--out", type=Path, default=DEFAULT_WEIGHTS_H, help="Output C header path")
    args = parser.parse_args()

    if str(_RL_DIR) not in sys.path:
        sys.path.insert(0, str(_RL_DIR))

    import torch
    from model import ThunderActorCritic, quantize_actor_to_int8
    from vec_env import C99VecEnv

    ckpt = torch.load(args.checkpoint, map_location="cpu")
    model = ThunderActorCritic()
    model.load_state_dict(ckpt["model_state"])
    model.eval()

    # Collect fresh calibration observations from real C99 rollouts
    env = C99VecEnv(num_envs=16, seed=999, stage=2)
    obs = env.reset_all()
    calib = [obs]
    with torch.no_grad():
        for _ in range(64):
            logits = model.forward_actor(torch.from_numpy(obs))
            acts = torch.argmax(logits, dim=-1).numpy()
            obs, _, _, _ = env.step(acts)
            calib.append(obs)
    env.close()
    calib_f32 = np.concatenate(calib, axis=0)

    qparams = quantize_actor_to_int8(model, calib_f32)
    meta = ckpt.get("meta", {})
    out_path = write_weights_header(qparams, out_path=args.out, meta=meta)
    parity = verify_c_parity(qparams, calib_obs_i8=np.round(calib_f32 * 127.0).astype(np.int8))
    print(f"Exported {out_path} ({parity['flash_bytes']} B)")
    print("C99 parity:", json.dumps(parity))
    if parity["max_logit_diff"] != 0:
        raise RuntimeError(f"Bit-exact parity failed: max_logit_diff={parity['max_logit_diff']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
