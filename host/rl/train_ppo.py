"""Curriculum + QAT PPO trainer on C99 vectorized Thunder-Fighter environments.

Designed to run on robocon_intel (32 CPU + RTX 4090, Python 3.8.20 / PyTorch 2.4).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
from pathlib import Path
import random
import sys
import time
from typing import Any, Dict, List

import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim

_RL_DIR = Path(__file__).resolve().parent
if str(_RL_DIR) not in sys.path:
    sys.path.insert(0, str(_RL_DIR))

from export_c_weights import DEFAULT_WEIGHTS_H, verify_c_parity, write_weights_header
from model import ThunderActorCritic, forward_int8_numpy, quantize_actor_to_int8
from vec_env import (
    RL_OBS_DIM,
    C99VecEnv,
    compile_and_load_sim_lib,
    generate_curriculum_custom_8x8,
)


def evaluate_int8_vec(
    qparams: Dict[str, Any],
    mode_type: int,
    episodes: int = 20,
    max_steps: int = 1800,
    speed_x10: int = 15,
    seed: int = 1000,
) -> Dict[str, float]:
    """Deterministically evaluate INT8 quantized policy across fixed seeds."""
    lib = compile_and_load_sim_lib()
    handle = lib.sim_vec_create(episodes, int(seed) & 0xFFFFFFFF)
    if not handle:
        raise RuntimeError("sim_vec_create failed in eval")

    try:
        obs_i8 = np.zeros((episodes, RL_OBS_DIM), dtype=np.int8)
        acts_u8 = np.zeros(episodes, dtype=np.uint8)
        rewards_f32 = np.zeros(episodes, dtype=np.float32)
        dones_u8 = np.zeros(episodes, dtype=np.uint8)
        metrics_i32 = np.zeros((episodes, 6), dtype=np.int32)

        pat_buf = (ctypes.c_uint8 * 8)()
        arm_buf = (ctypes.c_uint8 * 8)()
        rng = random.Random(seed + 77)

        for i in range(episodes):
            if mode_type == 4:
                pat, arm = generate_curriculum_custom_8x8(rng, density_scale=1.0, armor_prob=0.35)
                for k in range(8):
                    pat_buf[k] = pat[k]
                    arm_buf[k] = arm[k]
                spd = speed_x10
                obs_t = 3
            else:
                for k in range(8):
                    pat_buf[k] = 0
                    arm_buf[k] = 0
                spd = speed_x10
                obs_t = 0
            lib.sim_vec_reset_one(
                handle,
                i,
                mode_type,
                spd,
                15,
                obs_t,
                pat_buf,
                arm_buf,
                obs_i8[i].ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
            )

        finished = np.zeros(episodes, dtype=bool)
        final_metrics = np.zeros((episodes, 6), dtype=np.int32)

        for _ in range(max_steps):
            logits = forward_int8_numpy(qparams, obs_i8)
            acts = np.argmax(logits, axis=1).astype(np.uint8)
            np.copyto(acts_u8, acts)
            lib.sim_vec_step(
                handle,
                acts_u8.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                10,
                obs_i8.ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
                rewards_f32.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                dones_u8.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                metrics_i32.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
            )
            newly_done = (dones_u8 > 0) & (~finished)
            if np.any(newly_done):
                final_metrics[newly_done] = metrics_i32[newly_done]
                finished |= newly_done
            if np.all(finished):
                break

        still_running = ~finished
        if np.any(still_running):
            final_metrics[still_running] = metrics_i32[still_running]

        clear_rate = float(np.mean(final_metrics[:, 0] > 0))
        mean_hits = float(np.mean(final_metrics[:, 2]))
        mean_bullets = float(np.mean(final_metrics[:, 3]))
        mean_time_s = float(np.mean(final_metrics[:, 4])) / 1000.0
        max_hits = float(np.max(final_metrics[:, 2]))
        return {
            "clear_rate": clear_rate,
            "mean_hits": mean_hits,
            "max_hits": max_hits,
            "mean_bullets": mean_bullets,
            "mean_time_s": mean_time_s,
        }
    finally:
        lib.sim_vec_destroy(handle)


def run_full_int8_eval(
    model: ThunderActorCritic,
    calib_obs_f32: np.ndarray,
) -> Dict[str, Any]:
    qparams = quantize_actor_to_int8(model, calib_obs_f32)
    l1 = evaluate_int8_vec(qparams, mode_type=1, episodes=24, max_steps=1600, seed=2001)
    l2 = evaluate_int8_vec(qparams, mode_type=2, episodes=24, max_steps=1600, seed=2002)
    l3 = evaluate_int8_vec(qparams, mode_type=3, episodes=24, max_steps=1600, seed=2003)
    c8 = evaluate_int8_vec(qparams, mode_type=4, episodes=24, max_steps=1600, speed_x10=15, seed=2004)
    inf = evaluate_int8_vec(qparams, mode_type=8, episodes=16, max_steps=2000, seed=2008)

    score = (
        100.0 * (l1["clear_rate"] + l2["clear_rate"] + l3["clear_rate"] + c8["clear_rate"])
        + min(120.0, inf["mean_hits"] * 1.5)
    )
    return {
        "qparams": qparams,
        "score": float(score),
        "L1": l1,
        "L2": l2,
        "L3": l3,
        "Custom": c8,
        "Endless": inf,
    }


def train(args: argparse.Namespace) -> None:
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)

    device = torch.device("cuda" if torch.cuda.is_available() and not args.cpu else "cpu")
    print(f"[Train] Device={device}, num_envs={args.num_envs}, total_steps={args.steps:,}", flush=True)

    env = C99VecEnv(
        num_envs=args.num_envs,
        seed=args.seed,
        stage=0,
        max_episode_steps=2400,
        substeps_5ms=10,
    )
    model = ThunderActorCritic().to(device)
    optimizer = optim.Adam(model.parameters(), lr=args.lr, eps=1e-5)

    rollout_steps = args.rollout_steps
    batch_size = args.num_envs * rollout_steps
    num_updates = max(1, args.steps // batch_size)
    minibatch_size = max(256, batch_size // args.num_minibatches)

    obs_buf = torch.zeros((rollout_steps, args.num_envs, RL_OBS_DIM), dtype=torch.float32, device=device)
    act_buf = torch.zeros((rollout_steps, args.num_envs), dtype=torch.long, device=device)
    logp_buf = torch.zeros((rollout_steps, args.num_envs), dtype=torch.float32, device=device)
    rew_buf = torch.zeros((rollout_steps, args.num_envs), dtype=torch.float32, device=device)
    done_buf = torch.zeros((rollout_steps, args.num_envs), dtype=torch.float32, device=device)
    val_buf = torch.zeros((rollout_steps, args.num_envs), dtype=torch.float32, device=device)

    artifacts_dir = _RL_DIR / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    best_ckpt_path = artifacts_dir / "best_model.pt"

    next_obs_np = env.reset_all()
    next_obs = torch.from_numpy(next_obs_np).to(device)
    next_done = torch.zeros(args.num_envs, dtype=torch.float32, device=device)

    best_score = -1e9
    best_eval_summary: Dict[str, Any] = {}
    recent_completed: List[Dict[str, float]] = []
    calib_ring: np.ndarray = next_obs_np.copy()

    t_start = time.time()
    eval_every = max(1, num_updates // 12)

    for update in range(1, num_updates + 1):
        progress = float(update - 1) / float(max(1, num_updates - 1))

        # 3-stage curriculum + final QAT fine-tuning
        if progress < 0.20:
            env.set_stage(0)
        elif progress < 0.60:
            env.set_stage(1)
        else:
            env.set_stage(2)

        model.qat_mode = progress >= 0.85

        # Cosine LR & entropy decay
        lr_now = args.lr_min + 0.5 * (args.lr - args.lr_min) * (1.0 + math.cos(math.pi * progress))
        ent_coef = args.ent_end + 0.5 * (args.ent_start - args.ent_end) * (1.0 + math.cos(math.pi * progress))
        for pg in optimizer.param_groups:
            pg["lr"] = lr_now

        model.eval()
        for step in range(rollout_steps):
            obs_buf[step] = next_obs
            done_buf[step] = next_done
            with torch.no_grad():
                action, logprob, _, value = model.get_action_and_value(next_obs)
            act_buf[step] = action
            logp_buf[step] = logprob
            val_buf[step] = value

            next_obs_np, rew_np, done_np, completed = env.step(action.cpu().numpy())
            if completed:
                recent_completed.extend(completed)
                if len(recent_completed) > 600:
                    recent_completed = recent_completed[-600:]
            rew_buf[step] = torch.from_numpy(rew_np).to(device)
            next_obs = torch.from_numpy(next_obs_np).to(device)
            next_done = torch.from_numpy(done_np).to(device)

        calib_ring = next_obs_np.copy()
        if rollout_steps >= 16:
            calib_sample = obs_buf[:: max(1, rollout_steps // 16)].reshape(-1, RL_OBS_DIM).detach().cpu().numpy()
        else:
            calib_sample = calib_ring

        # Compute GAE
        with torch.no_grad():
            next_val = model.get_value(next_obs)
            adv_buf = torch.zeros_like(rew_buf)
            lastgaelam = torch.zeros(args.num_envs, dtype=torch.float32, device=device)
            for t in reversed(range(rollout_steps)):
                if t == rollout_steps - 1:
                    nextnonterminal = 1.0 - next_done
                    nextvalues = next_val
                else:
                    nextnonterminal = 1.0 - done_buf[t + 1]
                    nextvalues = val_buf[t + 1]
                delta = rew_buf[t] + args.gamma * nextvalues * nextnonterminal - val_buf[t]
                lastgaelam = delta + args.gamma * args.gae_lambda * nextnonterminal * lastgaelam
                adv_buf[t] = lastgaelam
            ret_buf = adv_buf + val_buf

        b_obs = obs_buf.reshape(-1, RL_OBS_DIM)
        b_act = act_buf.reshape(-1)
        b_logp = logp_buf.reshape(-1)
        b_adv = adv_buf.reshape(-1)
        b_ret = ret_buf.reshape(-1)
        b_val = val_buf.reshape(-1)

        # PPO update
        model.train()
        inds = np.arange(batch_size)
        pg_losses: List[float] = []
        v_losses: List[float] = []
        entropies: List[float] = []

        for _ in range(args.update_epochs):
            np.random.shuffle(inds)
            for start in range(0, batch_size, minibatch_size):
                mb_inds = torch.from_numpy(inds[start : start + minibatch_size]).to(device)
                _, newlogprob, entropy, newvalue = model.get_action_and_value(b_obs[mb_inds], b_act[mb_inds])
                logratio = newlogprob - b_logp[mb_inds]
                ratio = logratio.exp()

                mb_adv = b_adv[mb_inds]
                mb_adv = (mb_adv - mb_adv.mean()) / (mb_adv.std() + 1e-8)

                pg_loss1 = -mb_adv * ratio
                pg_loss2 = -mb_adv * torch.clamp(ratio, 1.0 - args.clip_coef, 1.0 + args.clip_coef)
                pg_loss = torch.max(pg_loss1, pg_loss2).mean()

                v_loss_unclipped = (newvalue - b_ret[mb_inds]) ** 2
                v_clipped = b_val[mb_inds] + torch.clamp(
                    newvalue - b_val[mb_inds], -args.clip_coef, args.clip_coef
                )
                v_loss_clipped = (v_clipped - b_ret[mb_inds]) ** 2
                v_loss = 0.5 * torch.max(v_loss_unclipped, v_loss_clipped).mean()

                ent_loss = entropy.mean()
                loss = pg_loss - ent_coef * ent_loss + args.vf_coef * v_loss

                optimizer.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(model.parameters(), args.max_grad_norm)
                optimizer.step()

                pg_losses.append(float(pg_loss.item()))
                v_losses.append(float(v_loss.item()))
                entropies.append(float(ent_loss.item()))

        global_step = update * batch_size
        should_eval = (update % eval_every == 0) or (update == num_updates)
        if update % max(1, eval_every // 2) == 0 or should_eval:
            elapsed = time.time() - t_start
            sps = int(global_step / max(1e-3, elapsed))
            mean_ret = float(np.mean([e["return"] for e in recent_completed])) if recent_completed else 0.0
            mean_clr = float(np.mean([e["cleared"] for e in recent_completed])) if recent_completed else 0.0
            print(
                f"upd {update:4d}/{num_updates} | steps={global_step:9,d} ({sps:6,d} sps) | "
                f"stg={env.stage} qat={int(model.qat_mode)} | "
                f"ret={mean_ret:6.2f} clr={mean_clr*100:5.1f}% | "
                f"pg={np.mean(pg_losses):+.4f} vf={np.mean(v_losses):.3f} ent={np.mean(entropies):.3f}",
                flush=True,
            )

        if should_eval:
            model.eval()
            ev = run_full_int8_eval(model, calib_sample)
            l1_c = ev["L1"]["clear_rate"] * 100.0
            l2_c = ev["L2"]["clear_rate"] * 100.0
            l3_c = ev["L3"]["clear_rate"] * 100.0
            c8_c = ev["Custom"]["clear_rate"] * 100.0
            inf_k = ev["Endless"]["mean_hits"]
            print(
                f"  [INT8 Eval] score={ev['score']:6.1f} | "
                f"L1={l1_c:5.1f}% L2={l2_c:5.1f}% L3={l3_c:5.1f}% Custom={c8_c:5.1f}% | "
                f"Endless={inf_k:5.1f} kills (max {ev['Endless']['max_hits']:.0f})",
                flush=True,
            )
            if ev["score"] >= best_score:
                best_score = ev["score"]
                best_eval_summary = {
                    "global_step": int(global_step),
                    "score": ev["score"],
                    "L1": ev["L1"],
                    "L2": ev["L2"],
                    "L3": ev["L3"],
                    "Custom": ev["Custom"],
                    "Endless": ev["Endless"],
                    "flash_bytes": ev["qparams"]["total_bytes"],
                }
                torch.save(
                    {
                        "model_state": model.state_dict(),
                        "meta": {
                            "global_step": int(global_step),
                            "L1_clear": f"{l1_c:.1f}%",
                            "L2_clear": f"{l2_c:.1f}%",
                            "L3_clear": f"{l3_c:.1f}%",
                            "Custom_clear": f"{c8_c:.1f}%",
                            "Endless_mean_kills": f"{inf_k:.1f}",
                        },
                    },
                    best_ckpt_path,
                )

    # Export best checkpoint to mcu/app/rl_weights.h & verify C99 bit-exact parity
    ckpt = torch.load(best_ckpt_path, map_location="cpu")
    model.load_state_dict(ckpt["model_state"])
    model.eval()

    # Gather rich calibration batch with best model
    calib_list = []
    obs_np = env.reset_all()
    calib_list.append(obs_np)
    with torch.no_grad():
        for _ in range(48):
            logits = model.forward_actor(torch.from_numpy(obs_np).to(device))
            acts = torch.argmax(logits, dim=-1).cpu().numpy()
            obs_np, _, _, _ = env.step(acts)
            calib_list.append(obs_np)
    env.close()
    calib_f32 = np.concatenate(calib_list, axis=0)

    qparams = quantize_actor_to_int8(model, calib_f32)
    out_header = write_weights_header(qparams, out_path=DEFAULT_WEIGHTS_H, meta=ckpt.get("meta", {}))
    parity = verify_c_parity(qparams, calib_obs_i8=np.round(calib_f32 * 127.0).astype(np.int8))

    best_eval_summary["parity"] = parity
    summary_path = artifacts_dir / "eval_summary.json"
    summary_path.write_text(json.dumps(best_eval_summary, indent=2), encoding="utf-8")

    print(f"[Done] Exported weights -> {out_header} ({parity['flash_bytes']} B)", flush=True)
    print(f"[Done] C99 parity: {json.dumps(parity)}", flush=True)
    print(f"[Done] Best eval summary saved -> {summary_path}", flush=True)
    if parity["max_logit_diff"] != 0:
        raise RuntimeError(f"C99 parity check failed: max_logit_diff={parity['max_logit_diff']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Train Thunder-Fighter PPO & export STM32 INT8 weights")
    parser.add_argument("--steps", type=int, default=12000000, help="Total environment decision steps")
    parser.add_argument("--num-envs", type=int, default=128, help="Parallel C99 simulation instances")
    parser.add_argument("--rollout-steps", type=int, default=128, help="Rollout horizon per env")
    parser.add_argument("--num-minibatches", type=int, default=8, help="PPO minibatches per epoch")
    parser.add_argument("--update-epochs", type=int, default=4, help="PPO epochs per update")
    parser.add_argument("--lr", type=float, default=3e-4, help="Initial Adam learning rate")
    parser.add_argument("--lr-min", type=float, default=3e-5, help="Final cosine learning rate")
    parser.add_argument("--gamma", type=float, default=0.99, help="Discount factor")
    parser.add_argument("--gae-lambda", type=float, default=0.95, help="GAE lambda")
    parser.add_argument("--clip-coef", type=float, default=0.2, help="PPO clip epsilon")
    parser.add_argument("--ent-start", type=float, default=0.02, help="Initial entropy bonus")
    parser.add_argument("--ent-end", type=float, default=0.002, help="Final entropy bonus")
    parser.add_argument("--vf-coef", type=float, default=0.5, help="Value loss coefficient")
    parser.add_argument("--max-grad-norm", type=float, default=0.5, help="Gradient clipping norm")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    parser.add_argument("--cpu", action="store_true", help="Force CPU even if CUDA is available")
    args = parser.parse_args()
    train(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
