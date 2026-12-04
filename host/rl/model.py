"""PyTorch Actor-Critic network (with QAT) and exact INT8 quantization reference.

Compatible with Python 3.8+ and STM32 C99 ``rl_policy.c``.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.distributions import Categorical

OBS_DIM = 56
HIDDEN1 = 64
HIDDEN2 = 64
ACTION_DIM = 10


class _SteRoundClamp(torch.autograd.Function):
    @staticmethod
    def forward(ctx: Any, x: torch.Tensor, qmin: float, qmax: float) -> torch.Tensor:
        return torch.clamp(torch.round(x), qmin, qmax)

    @staticmethod
    def backward(ctx: Any, grad_output: torch.Tensor) -> Tuple[torch.Tensor, None, None]:
        return grad_output, None, None


def _fake_quant_sym_i8(x: torch.Tensor) -> torch.Tensor:
    scale = x.detach().abs().amax().clamp(min=1e-6) / 127.0
    q = _SteRoundClamp.apply(x / scale, -127.0, 127.0)
    return q * scale


def _fake_quant_relu_i8(x: torch.Tensor, scale_buf: torch.Tensor, training: bool) -> torch.Tensor:
    if training:
        with torch.no_grad():
            cur_max = float(torch.quantile(x.detach().reshape(-1), 0.9995).item()) if x.numel() > 16 else float(x.detach().max().item())
            cur_max = max(cur_max, 0.25)
            scale_buf.mul_(0.95).add_(0.05 * cur_max)
    s = scale_buf.clamp(min=1e-4) / 127.0
    q = _SteRoundClamp.apply(x / s, 0.0, 127.0)
    return q * s


class ThunderActorCritic(nn.Module):
    """56 -> 64 -> 64 -> 10 Actor paired with a 56 -> 128 -> 128 -> 1 Critic."""

    def __init__(self, obs_dim: int = OBS_DIM, hidden: int = HIDDEN1, action_dim: int = ACTION_DIM) -> None:
        super().__init__()
        self.fc1 = nn.Linear(obs_dim, hidden)
        self.fc2 = nn.Linear(hidden, hidden)
        self.fc3 = nn.Linear(hidden, action_dim)

        self.critic = nn.Sequential(
            nn.Linear(obs_dim, 128),
            nn.Tanh(),
            nn.Linear(128, 128),
            nn.Tanh(),
            nn.Linear(128, 1),
        )

        self.qat_mode: bool = False
        self.register_buffer("act1_max", torch.tensor(4.0, dtype=torch.float32))
        self.register_buffer("act2_max", torch.tensor(4.0, dtype=torch.float32))

        self._init_weights()

    def _init_weights(self) -> None:
        for layer, gain in ((self.fc1, np.sqrt(2.0)), (self.fc2, np.sqrt(2.0)), (self.fc3, 0.01)):
            nn.init.orthogonal_(layer.weight, gain=gain)
            nn.init.constant_(layer.bias, 0.0)
        for m in self.critic:
            if isinstance(m, nn.Linear):
                gain = 1.0 if m.out_features == 1 else np.sqrt(2.0)
                nn.init.orthogonal_(m.weight, gain=gain)
                nn.init.constant_(m.bias, 0.0)

    def forward_actor(self, x: torch.Tensor) -> torch.Tensor:
        if not self.qat_mode:
            h1 = F.relu(self.fc1(x))
            h2 = F.relu(self.fc2(h1))
            return self.fc3(h2)

        xq = _fake_quant_sym_i8(x)
        w1 = _fake_quant_sym_i8(self.fc1.weight)
        h1 = F.relu(F.linear(xq, w1, self.fc1.bias))
        h1 = _fake_quant_relu_i8(h1, self.act1_max, self.training)

        w2 = _fake_quant_sym_i8(self.fc2.weight)
        h2 = F.relu(F.linear(h1, w2, self.fc2.bias))
        h2 = _fake_quant_relu_i8(h2, self.act2_max, self.training)

        w3 = _fake_quant_sym_i8(self.fc3.weight)
        return F.linear(h2, w3, self.fc3.bias)

    def get_value(self, x: torch.Tensor) -> torch.Tensor:
        return self.critic(x).squeeze(-1)

    def get_action_and_value(
        self,
        x: torch.Tensor,
        action: torch.Tensor = None,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        logits = self.forward_actor(x)
        dist = Categorical(logits=logits)
        if action is None:
            action = dist.sample()
        return action, dist.log_prob(action), dist.entropy(), self.get_value(x)


def _choose_mult_shift(real_ratio: float) -> Tuple[int, int]:
    """Find integer (mult, shift) such that mult / (1 << shift) ~= real_ratio cleanly in int64."""
    if real_ratio <= 0.0:
        return 1, 16
    best_shift = 20
    for shift in range(8, 25):
        cand = int(round(real_ratio * (1 << shift)))
        if 1024 <= cand <= 32767:
            best_shift = shift
            return cand, best_shift
    # Fallback clamp
    cand = int(round(real_ratio * (1 << best_shift)))
    cand = max(1, min(65535, cand))
    return cand, best_shift


@torch.no_grad()
def quantize_actor_to_int8(
    model: ThunderActorCritic,
    calib_obs_f32: np.ndarray,
) -> Dict[str, Any]:
    """Quantize the 56->64->64->10 Actor into pure integer parameters for STM32 C99."""
    device = next(model.parameters()).device
    x_cal = torch.from_numpy(calib_obs_f32.astype(np.float32)).to(device)

    w1_f = model.fc1.weight.detach().cpu().numpy()
    b1_f = model.fc1.bias.detach().cpu().numpy()
    w2_f = model.fc2.weight.detach().cpu().numpy()
    b2_f = model.fc2.bias.detach().cpu().numpy()
    w3_f = model.fc3.weight.detach().cpu().numpy()
    b3_f = model.fc3.bias.detach().cpu().numpy()

    # Collect post-ReLU activation dynamic ranges
    h1_cal = F.relu(model.fc1(x_cal))
    h2_cal = F.relu(model.fc2(h1_cal))
    h1_max = float(np.percentile(h1_cal.detach().cpu().numpy(), 99.95))
    h2_max = float(np.percentile(h2_cal.detach().cpu().numpy(), 99.95))
    h1_max = max(h1_max, 0.25)
    h2_max = max(h2_max, 0.25)

    s_in = 1.0 / 127.0
    s_w1 = max(float(np.max(np.abs(w1_f))), 1e-6) / 127.0
    s_h1 = h1_max / 127.0
    w1_q = np.clip(np.round(w1_f / s_w1), -127, 127).astype(np.int8)
    b1_q = np.round(b1_f / (s_in * s_w1)).astype(np.int32)
    mult1, shift1 = _choose_mult_shift((s_in * s_w1) / s_h1)

    s_w2 = max(float(np.max(np.abs(w2_f))), 1e-6) / 127.0
    s_h2 = h2_max / 127.0
    w2_q = np.clip(np.round(w2_f / s_w2), -127, 127).astype(np.int8)
    b2_q = np.round(b2_f / (s_h1 * s_w2)).astype(np.int32)
    mult2, shift2 = _choose_mult_shift((s_h1 * s_w2) / s_h2)

    s_w3 = max(float(np.max(np.abs(w3_f))), 1e-6) / 127.0
    w3_q = np.clip(np.round(w3_f / s_w3), -127, 127).astype(np.int8)
    b3_q = np.round(b3_f / (s_h2 * s_w3)).astype(np.int32)

    total_bytes = (
        w1_q.size + b1_q.size * 4
        + w2_q.size + b2_q.size * 4
        + w3_q.size + b3_q.size * 4
    )

    return {
        "W1": w1_q,
        "B1": b1_q,
        "mult1": int(mult1),
        "shift1": int(shift1),
        "W2": w2_q,
        "B2": b2_q,
        "mult2": int(mult2),
        "shift2": int(shift2),
        "W3": w3_q,
        "B3": b3_q,
        "total_bytes": int(total_bytes),
    }


def _requant_relu_np(acc: np.ndarray, mult: int, shift: int) -> np.ndarray:
    """Bit-exact NumPy mirror of C99 ``requant_relu_i8``."""
    out = np.zeros_like(acc, dtype=np.int8)
    pos = acc > 0
    if np.any(pos):
        round_bias = (1 << (shift - 1)) if shift > 0 else 0
        scaled = (acc[pos].astype(np.int64) * int(mult) + round_bias) >> int(shift)
        out[pos] = np.clip(scaled, 0, 127).astype(np.int8)
    return out


def forward_int8_numpy(qparams: Dict[str, Any], feat_i8: np.ndarray) -> np.ndarray:
    """Bit-exact INT8 MLP forward matching ``mcu/app/rl_policy.c :: RL_ForwardLogits``.

    Accepts ``(56,)`` or ``(N, 56)`` ``int8`` array and returns ``int32`` logits.
    """
    single = feat_i8.ndim == 1
    x = feat_i8[None, :] if single else feat_i8
    x32 = x.astype(np.int32)

    acc1 = x32 @ qparams["W1"].astype(np.int32).T + qparams["B1"].astype(np.int32)
    h1 = _requant_relu_np(acc1, qparams["mult1"], qparams["shift1"])

    acc2 = h1.astype(np.int32) @ qparams["W2"].astype(np.int32).T + qparams["B2"].astype(np.int32)
    h2 = _requant_relu_np(acc2, qparams["mult2"], qparams["shift2"])

    logits = h2.astype(np.int32) @ qparams["W3"].astype(np.int32).T + qparams["B3"].astype(np.int32)
    return logits[0] if single else logits
