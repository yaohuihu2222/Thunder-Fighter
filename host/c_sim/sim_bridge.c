#include "game.h"
#include "protocol.h"
#include "rl_policy.h"

#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define SIM_API __declspec(dllexport)
#else
#define SIM_API
#endif

static GameContext_t g_game;
static ProtoParser_t g_proto;

static void put_u16_le(uint8_t *dst, uint16_t v) {
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)((v >> 8) & 0xFFu);
}

static void put_u32_le(uint8_t *dst, uint32_t v) {
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)((v >> 8) & 0xFFu);
    dst[2] = (uint8_t)((v >> 16) & 0xFFu);
    dst[3] = (uint8_t)((v >> 24) & 0xFFu);
}

SIM_API void sim_init(uint32_t seed) {
    Game_Init(&g_game, seed);
    Proto_Init(&g_proto);
}

SIM_API void sim_load_flash(const uint8_t *raw96) {
    Game_LoadFlashData(&g_game, raw96);
}

SIM_API int sim_poll_save_flash(uint8_t *out96) {
    if (!Game_ConsumeFlashDirty(&g_game)) {
        return 0;
    }
    Game_ExportFlashData(&g_game, out96);
    return 1;
}

SIM_API void sim_get_flash_data(uint8_t *out96) {
    Game_ExportFlashData(&g_game, out96);
}

SIM_API void sim_get_player_xy(uint8_t *out2) {
    out2[0] = g_game.px;
    out2[1] = g_game.py;
}

SIM_API void sim_tick(uint32_t dt_ms, uint16_t hw_keys, uint8_t pc_keys) {
    Game_Tick(&g_game, dt_ms, hw_keys, pc_keys);
}

SIM_API void sim_cmd(uint8_t cmd, uint8_t arg) {
    Game_ApplyCommand(&g_game, cmd, arg);
}

SIM_API void sim_feed_proto(const uint8_t *bytes, uint16_t len, uint32_t now_ms) {
    Proto_FeedBytes(&g_proto, bytes, len, now_ms, &g_game, NULL, NULL);
}

SIM_API void sim_get_gray(uint8_t *out128) {
    const uint8_t (*fb)[GAME_W] = Game_GetGrayBuffer(&g_game);
    memcpy(out128, fb, GAME_H * GAME_W);
}

SIM_API void sim_get_state_payload(uint8_t *out96) {
    Game_BuildStatePayload(&g_game, out96);
}

SIM_API int sim_pop_result(uint8_t *out12) {
    LevelResult_t res;
    if (!Game_PopLevelResult(&g_game, &res)) {
        return 0;
    }
    out12[0] = res.level;
    out12[1] = res.result;
    out12[2] = res.speed_x10;
    out12[3] = res.is_new_record;
    put_u32_le(&out12[4], res.elapsed_ms);
    put_u16_le(&out12[8], res.bullets_fired);
    put_u16_le(&out12[10], res.hits);
    return 1;
}

SIM_API void sim_extract_rl_features(int8_t *out56) {
    RL_ExtractFeatures(&g_game, out56);
}

SIM_API void sim_rl_forward_logits(const int8_t *in56, int32_t *out10) {
    RL_ForwardLogits(in56, out10);
}

/* -------------------------------------------------------------------------
 * Multi-instance vectorized C99 simulation API for high-speed RL training
 * ------------------------------------------------------------------------- */

typedef struct {
    int num_envs;
    GameContext_t *envs;
} SimVecEnv;

static int32_t count_damaged_2hp(const GameContext_t *ctx) {
    int32_t cnt = 0;
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        const Obstacle_t *obs = &ctx->obstacles[i];
        if (obs->active != 0u && obs->max_hp >= 2u && obs->hp == 1u) {
            cnt++;
        }
    }
    return cnt;
}

static uint8_t max_obs_bottom_y(const GameContext_t *ctx) {
    uint8_t max_y = 0u;
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        const Obstacle_t *obs = &ctx->obstacles[i];
        if (obs->active != 0u) {
            uint8_t bottom = (uint8_t)(obs->y + obs->h - 1u);
            if (bottom > max_y) {
                max_y = bottom;
            }
        }
    }
    return max_y;
}

SIM_API SimVecEnv *sim_vec_create(int num_envs, uint32_t base_seed) {
    if (num_envs <= 0) {
        return NULL;
    }
    SimVecEnv *vec = (SimVecEnv *)malloc(sizeof(SimVecEnv));
    if (vec == NULL) {
        return NULL;
    }
    vec->envs = (GameContext_t *)calloc((size_t)num_envs, sizeof(GameContext_t));
    if (vec->envs == NULL) {
        free(vec);
        return NULL;
    }
    vec->num_envs = num_envs;
    for (int i = 0; i < num_envs; ++i) {
        uint32_t s = base_seed + (uint32_t)(i * 2654435761u) + 1u;
        Game_Init(&vec->envs[i], s);
    }
    return vec;
}

SIM_API void sim_vec_destroy(SimVecEnv *vec) {
    if (vec == NULL) {
        return;
    }
    free(vec->envs);
    free(vec);
}

SIM_API void sim_vec_reset_one(
    SimVecEnv *vec,
    int idx,
    int mode_type,
    uint8_t speed_x10,
    uint8_t total_obs,
    uint8_t obs_type,
    const uint8_t *pat8,
    const uint8_t *arm8,
    int8_t *out_feat56
) {
    if (vec == NULL || idx < 0 || idx >= vec->num_envs) {
        return;
    }
    GameContext_t *env = &vec->envs[idx];
    env->rl_mode = false;
    env->has_pending_result = false;

    if (mode_type == 7 || mode_type == 4) {
        CustomLevel_t cfg;
        memset(&cfg, 0, sizeof(cfg));
        cfg.valid = 1u;
        cfg.obs_type = (mode_type == 4) ? (uint8_t)OBS_TYPE_CUSTOM : obs_type;
        cfg.speed_x10 = (speed_x10 < 5u) ? 5u : ((speed_x10 > 50u) ? 50u : speed_x10);
        cfg.total_obs = (total_obs == 0u) ? 15u : ((total_obs > 50u) ? 50u : total_obs);
        if (pat8 != NULL) {
            memcpy(cfg.pattern_rows, pat8, 8u);
        }
        if (arm8 != NULL) {
            memcpy(cfg.armor_rows, arm8, 8u);
        }
        Game_ApplyLevelConfig(env, (uint8_t)(0x80u | 0x7Fu), &cfg);
    } else {
        uint8_t lv = (uint8_t)mode_type;
        Game_ApplyCommand(env, GAME_CMD_LOAD_LEVEL, lv);
    }

    env->has_pending_result = false;
    if (out_feat56 != NULL) {
        RL_ExtractFeatures(env, out_feat56);
    }
}

SIM_API void sim_vec_step(
    SimVecEnv *vec,
    const uint8_t *actions,
    int substeps_5ms,
    int8_t *out_feats,
    float *out_rewards,
    uint8_t *out_dones,
    int32_t *out_metrics
) {
    if (vec == NULL || actions == NULL) {
        return;
    }
    int steps = (substeps_5ms > 0) ? substeps_5ms : 10;

    for (int i = 0; i < vec->num_envs; ++i) {
        GameContext_t *env = &vec->envs[i];
        uint16_t prev_hits = env->hits;
        uint16_t prev_bullets = env->bullets_fired;
        int32_t prev_damaged = count_damaged_2hp(env);
        bool prev_powerup = (env->powerup.active != 0u);
        uint8_t action_mask = RL_ActionToKeyMask(actions[i]);

        for (int s = 0; s < steps; ++s) {
            Game_Tick(env, 5u, 0u, action_mask);
            if (env->state == GAME_STATE_WIN || env->state == GAME_STATE_GAMEOVER) {
                break;
            }
        }

        bool cleared = (env->state == GAME_STATE_WIN);
        bool failed = (env->state == GAME_STATE_GAMEOVER);
        uint8_t done = (cleared || failed) ? 1u : 0u;

        uint16_t cur_hits = env->hits;
        uint16_t cur_bullets = env->bullets_fired;
        uint32_t cur_elapsed = env->elapsed_ms;
        uint8_t cur_speed = env->speed_x10;
        int32_t cur_damaged = count_damaged_2hp(env);

        LevelResult_t res;
        if (Game_PopLevelResult(env, &res)) {
            cur_hits = res.hits;
            cur_bullets = res.bullets_fired;
            cur_elapsed = res.elapsed_ms;
            cur_speed = res.speed_x10;
            if (cleared) {
                cur_damaged = 0;
            }
        }

        int32_t delta_hits = (int32_t)cur_hits - (int32_t)prev_hits;
        if (delta_hits < 0) {
            delta_hits = 0;
        }
        int32_t delta_bullets = (int32_t)cur_bullets - (int32_t)prev_bullets;
        if (delta_bullets < 0) {
            delta_bullets = 0;
        }
        /* Exact damage proxy: 1x1 kill = +2, 2x2 hit1 = +1, 2x2 hit2 = +1 */
        int32_t dmg_units = 2 * delta_hits + (cur_damaged - prev_damaged);
        if (dmg_units < 0) {
            dmg_units = 0;
        }
        int32_t armor_chip = dmg_units - 2 * delta_hits;
        if (armor_chip < 0) {
            armor_chip = 0;
        }
        bool picked_powerup = (prev_powerup && env->powerup.active == 0u && env->buff_remain_ms >= 5800u);

        float reward = 0.0f;
        reward += 0.60f * (float)armor_chip;
        reward += 1.80f * (float)delta_hits;
        if (picked_powerup) {
            reward += 2.00f;
        }
        reward -= 0.04f * (float)delta_bullets;

        if (!done) {
            reward += 0.02f;
            uint8_t lowest_y = max_obs_bottom_y(env);
            if (lowest_y >= 13u) {
                reward -= 0.08f * (float)(lowest_y - 12u);
            }
        } else if (cleared) {
            reward += 15.0f;
        } else {
            reward -= 15.0f;
        }

        if (out_feats != NULL) {
            RL_ExtractFeatures(env, &out_feats[(size_t)i * RL_OBS_DIM]);
        }
        if (out_rewards != NULL) {
            out_rewards[i] = reward;
        }
        if (out_dones != NULL) {
            out_dones[i] = done;
        }
        if (out_metrics != NULL) {
            int32_t *m = &out_metrics[i * 6];
            m[0] = cleared ? 1 : 0;
            m[1] = failed ? 1 : 0;
            m[2] = (int32_t)cur_hits;
            m[3] = (int32_t)cur_bullets;
            m[4] = (int32_t)cur_elapsed;
            m[5] = (int32_t)cur_speed;
        }
    }
}
