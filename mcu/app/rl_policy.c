#include "rl_policy.h"
#include "rl_weights.h"

#include <string.h>

static int8_t clamp_i8(int32_t v) {
    if (v > 127) {
        return 127;
    }
    if (v < -127) {
        return -127;
    }
    return (int8_t)v;
}

static int8_t clamp_u8_i8(int32_t v) {
    if (v > 127) {
        return 127;
    }
    if (v < 0) {
        return 0;
    }
    return (int8_t)v;
}

static int32_t abs_i32(int32_t v) {
    return (v < 0) ? -v : v;
}

static bool cell_blocked_by_obs(const GameContext_t *ctx, int32_t x, int32_t y, int32_t drop_offset) {
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        const Obstacle_t *obs = &ctx->obstacles[i];
        if (obs->active == 0u) {
            continue;
        }
        int32_t ox = (int32_t)obs->x;
        int32_t oy = (int32_t)obs->y + drop_offset;
        int32_t ow = (int32_t)obs->w;
        int32_t oh = (int32_t)obs->h;
        if (x >= ox && x < (ox + ow) && y >= oy && y < (oy + oh)) {
            return true;
        }
    }
    return false;
}

static bool pos_safe(const GameContext_t *ctx, int32_t nx, int32_t ny, bool check_next_drop) {
    if (nx < 0 || nx >= (int32_t)GAME_W || ny < 3 || ny >= (int32_t)GAME_H) {
        return false;
    }
    int32_t max_off = check_next_drop ? 1 : 0;
    for (int32_t off = 0; off <= max_off; ++off) {
        if (cell_blocked_by_obs(ctx, nx, ny - 1, off)) {
            return false;
        }
        if (cell_blocked_by_obs(ctx, nx, ny, off)) {
            return false;
        }
        if (nx > 0 && cell_blocked_by_obs(ctx, nx - 1, ny, off)) {
            return false;
        }
        if ((nx + 1) < (int32_t)GAME_W && cell_blocked_by_obs(ctx, nx + 1, ny, off)) {
            return false;
        }
    }
    return true;
}

static int8_t calc_move_safety(const GameContext_t *ctx, int32_t nx, int32_t ny) {
    if (!pos_safe(ctx, nx, ny, false)) {
        return -127;
    }
    if (pos_safe(ctx, nx, ny, true)) {
        return 127;
    }
    return 0;
}

static int8_t calc_col_clearance(const GameContext_t *ctx, int32_t col, int32_t ref_y) {
    if (col < 0 || col >= (int32_t)GAME_W) {
        return 127;
    }
    int32_t highest_bottom = -1;
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        const Obstacle_t *obs = &ctx->obstacles[i];
        if (obs->active == 0u) {
            continue;
        }
        int32_t ox = (int32_t)obs->x;
        int32_t ow = (int32_t)obs->w;
        if (col < ox || col >= (ox + ow)) {
            continue;
        }
        int32_t ob = (int32_t)obs->y + (int32_t)obs->h - 1;
        if ((int32_t)obs->y <= ref_y && ob > highest_bottom) {
            highest_bottom = ob;
        }
    }
    if (highest_bottom < 0) {
        return clamp_u8_i8(ref_y * 127 / 15);
    }
    if (highest_bottom >= ref_y) {
        return 0;
    }
    int32_t dist = (ref_y - 1) - highest_bottom;
    return clamp_u8_i8(dist * 127 / 15);
}

void RL_ExtractFeatures(const GameContext_t *ctx, int8_t out_feat[RL_OBS_DIM]) {
    if (out_feat == NULL) {
        return;
    }
    memset(out_feat, 0, RL_OBS_DIM);
    if (ctx == NULL) {
        return;
    }

    int32_t px = (int32_t)ctx->px;
    int32_t py = (int32_t)ctx->py;
    if (px < 0) {
        px = 0;
    } else if (px >= (int32_t)GAME_W) {
        px = (int32_t)GAME_W - 1;
    }
    if (py < 3) {
        py = 3;
    } else if (py >= (int32_t)GAME_H) {
        py = (int32_t)GAME_H - 1;
    }

    int32_t spd = (int32_t)ctx->speed_x10;
    if (spd < 5) {
        spd = 5;
    }
    int32_t drop_interval = 10000 / spd;
    if (drop_interval <= 0) {
        drop_interval = 1;
    }

    out_feat[0] = clamp_i8((px * 254 / 7) - 127);
    out_feat[1] = clamp_i8(((py - 3) * 254 / 12) - 127);
    out_feat[2] = clamp_u8_i8(((spd - 5) * 127) / 45);
    out_feat[3] = clamp_u8_i8(((int32_t)ctx->fire_cd_ms * 127) / 320);
    out_feat[4] = clamp_u8_i8(((int32_t)ctx->move_repeat_ms * 127) / 140);
    out_feat[5] = (ctx->buff_type == BUFF_TRIPLE_SHOT) ? 127 : 0;
    out_feat[6] = (ctx->buff_type == BUFF_RAPID_FIRE) ? 127 : 0;
    out_feat[7] = clamp_u8_i8(((int32_t)ctx->drop_acc_ms * 127) / drop_interval);

    int32_t col_lowest_y[GAME_W];
    int32_t col_lowest_hp[GAME_W];
    int32_t col_hp_sum[GAME_W];
    int32_t col_bullets_below[GAME_W];

    for (uint8_t c = 0u; c < GAME_W; ++c) {
        col_lowest_y[c] = -1;
        col_lowest_hp[c] = 0;
        col_hp_sum[c] = 0;
        col_bullets_below[c] = 0;
    }

    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        const Obstacle_t *obs = &ctx->obstacles[i];
        if (obs->active == 0u) {
            continue;
        }
        int32_t ob = (int32_t)obs->y + (int32_t)obs->h - 1;
        int32_t ohp = (int32_t)obs->hp;
        for (uint8_t dx = 0u; dx < obs->w; ++dx) {
            uint8_t c = (uint8_t)(obs->x + dx);
            if (c >= GAME_W) {
                continue;
            }
            col_hp_sum[c] += ohp;
            if (ob > col_lowest_y[c]) {
                col_lowest_y[c] = ob;
                col_lowest_hp[c] = ohp;
            }
        }
    }

    for (uint8_t i = 0u; i < GAME_MAX_BULLETS; ++i) {
        const Bullet_t *b = &ctx->bullets[i];
        if (b->active == 0u || b->x >= GAME_W) {
            continue;
        }
        uint8_t c = b->x;
        if (col_lowest_y[c] >= 0 && (int32_t)b->y >= col_lowest_y[c]) {
            col_bullets_below[c]++;
        }
    }

    for (uint8_t c = 0u; c < GAME_W; ++c) {
        uint8_t base = (uint8_t)(8u + 4u * c);
        out_feat[base + 0u] = (col_lowest_y[c] < 0)
                            ? 0
                            : clamp_u8_i8(((col_lowest_y[c] + 1) * 127) / 16);
        out_feat[base + 1u] = (col_lowest_hp[c] >= 2) ? 127
                            : ((col_lowest_hp[c] == 1) ? 64 : 0);
        out_feat[base + 2u] = clamp_u8_i8(col_hp_sum[c] * 21);
        out_feat[base + 3u] = clamp_u8_i8(col_bullets_below[c] * 64);
    }

    out_feat[40] = calc_col_clearance(ctx, px - 1, py);
    out_feat[41] = calc_col_clearance(ctx, px, py - 1);
    out_feat[42] = calc_col_clearance(ctx, px + 1, py);

    out_feat[43] = calc_move_safety(ctx, px, py - 1);
    out_feat[44] = calc_move_safety(ctx, px, py + 1);
    out_feat[45] = calc_move_safety(ctx, px - 1, py);
    out_feat[46] = calc_move_safety(ctx, px + 1, py);

    int8_t aligned = 0;
    if (col_lowest_y[px] >= 0 && col_lowest_y[px] < (py - 1) && col_hp_sum[px] > col_bullets_below[px]) {
        aligned = 127;
    } else if (ctx->buff_type == BUFF_TRIPLE_SHOT) {
        bool left_hit = (px > 0) && (col_lowest_y[px - 1] >= 0) && (col_hp_sum[px - 1] > col_bullets_below[px - 1]);
        bool right_hit = ((px + 1) < (int32_t)GAME_W) && (col_lowest_y[px + 1] >= 0) && (col_hp_sum[px + 1] > col_bullets_below[px + 1]);
        if (left_hit || right_hit) {
            aligned = 64;
        }
    }
    out_feat[47] = aligned;

    /* Find 1st & 2nd most urgent columns (prioritizing un-doomed obstacles) */
    int32_t best_col = -1;
    int32_t best_score = -100000;
    int32_t second_col = -1;
    int32_t second_score = -100000;
    bool has_undoomed = false;

    for (uint8_t c = 0u; c < GAME_W; ++c) {
        if (col_lowest_y[c] >= 0 && col_bullets_below[c] < col_lowest_hp[c]) {
            has_undoomed = true;
            break;
        }
    }

    for (uint8_t c = 0u; c < GAME_W; ++c) {
        if (col_lowest_y[c] < 0) {
            continue;
        }
        if (has_undoomed && col_bullets_below[c] >= col_lowest_hp[c]) {
            continue;
        }
        int32_t score = col_lowest_y[c] * 16 + col_lowest_hp[c] * 4 - abs_i32((int32_t)c - px);
        if (score > best_score) {
            second_score = best_score;
            second_col = best_col;
            best_score = score;
            best_col = (int32_t)c;
        } else if (score > second_score) {
            second_score = score;
            second_col = (int32_t)c;
        }
    }

    if (best_col >= 0) {
        out_feat[48] = clamp_i8(((best_col - px) * 127) / 7);
        out_feat[49] = clamp_u8_i8(((col_lowest_y[best_col] + 1) * 127) / 16);
        out_feat[50] = (col_lowest_hp[best_col] >= 2) ? 127 : 64;
    }
    if (second_col >= 0) {
        out_feat[51] = clamp_i8(((second_col - px) * 127) / 7);
        out_feat[52] = clamp_u8_i8(((col_lowest_y[second_col] + 1) * 127) / 16);
    }

    if (ctx->powerup.active != 0u) {
        out_feat[53] = 127;
        out_feat[54] = clamp_i8((((int32_t)ctx->powerup.x - px) * 127) / 7);
        out_feat[55] = clamp_i8((((int32_t)ctx->powerup.y - py) * 127) / 15);
    }
}

static int8_t requant_relu_i8(int32_t acc, int32_t mult, uint8_t shift) {
    if (acc <= 0) {
        return 0;
    }
    int64_t round_bias = (shift > 0u) ? ((int64_t)1 << (shift - 1u)) : 0;
    int64_t scaled = ((int64_t)acc * (int64_t)mult + round_bias) >> shift;
    if (scaled >= 127) {
        return 127;
    }
    if (scaled <= 0) {
        return 0;
    }
    return (int8_t)scaled;
}

void RL_ForwardLogits(const int8_t feat[RL_OBS_DIM], int32_t out_logits[RL_ACTION_COUNT]) {
    if (feat == NULL || out_logits == NULL) {
        return;
    }

    int8_t h1[RL_HIDDEN1];
    int8_t h2[RL_HIDDEN2];

    for (uint8_t o = 0u; o < RL_HIDDEN1; ++o) {
        int32_t acc = RL_B1[o];
        const int8_t *w_row = RL_W1[o];
        for (uint8_t i = 0u; i < RL_OBS_DIM; ++i) {
            acc += (int32_t)w_row[i] * (int32_t)feat[i];
        }
        h1[o] = requant_relu_i8(acc, (int32_t)RL_REQ1_MULT, (uint8_t)RL_REQ1_SHIFT);
    }

    for (uint8_t o = 0u; o < RL_HIDDEN2; ++o) {
        int32_t acc = RL_B2[o];
        const int8_t *w_row = RL_W2[o];
        for (uint8_t i = 0u; i < RL_HIDDEN1; ++i) {
            acc += (int32_t)w_row[i] * (int32_t)h1[i];
        }
        h2[o] = requant_relu_i8(acc, (int32_t)RL_REQ2_MULT, (uint8_t)RL_REQ2_SHIFT);
    }

    for (uint8_t o = 0u; o < RL_ACTION_COUNT; ++o) {
        int32_t acc = RL_B3[o];
        const int8_t *w_row = RL_W3[o];
        for (uint8_t i = 0u; i < RL_HIDDEN2; ++i) {
            acc += (int32_t)w_row[i] * (int32_t)h2[i];
        }
        out_logits[o] = acc;
    }
}

uint8_t RL_ActionToKeyMask(uint8_t action_id) {
    static const uint8_t k_action_masks[RL_ACTION_COUNT] = {
        0u,
        KEY_BIT_UP,
        KEY_BIT_DOWN,
        KEY_BIT_LEFT,
        KEY_BIT_RIGHT,
        KEY_BIT_FIRE,
        (uint8_t)(KEY_BIT_UP | KEY_BIT_FIRE),
        (uint8_t)(KEY_BIT_DOWN | KEY_BIT_FIRE),
        (uint8_t)(KEY_BIT_LEFT | KEY_BIT_FIRE),
        (uint8_t)(KEY_BIT_RIGHT | KEY_BIT_FIRE)
    };
    if (action_id >= RL_ACTION_COUNT) {
        return 0u;
    }
    return k_action_masks[action_id];
}

uint8_t RL_SelectAction(const GameContext_t *ctx) {
    int8_t feat[RL_OBS_DIM];
    int32_t logits[RL_ACTION_COUNT];

    RL_ExtractFeatures(ctx, feat);
    RL_ForwardLogits(feat, logits);

    uint8_t best_act = 0u;
    int32_t best_logit = logits[0];
    for (uint8_t a = 1u; a < RL_ACTION_COUNT; ++a) {
        if (logits[a] > best_logit) {
            best_logit = logits[a];
            best_act = a;
        }
    }
    return RL_ActionToKeyMask(best_act);
}
