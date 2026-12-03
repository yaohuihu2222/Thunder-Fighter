#include "game.h"
#include "protocol.h"

#include <string.h>

#define PLAYER_MIN_Y           2u
#define PLAYER_START_X         3u
#define PLAYER_START_Y         (GAME_H - 1u)

#define MOVE_REPEAT_MS         140u
#define FIRE_CD_NORMAL_MS      320u
#define FIRE_CD_RAPID_MS       140u
#define BULLET_STEP_MS         60u
#define POWERUP_STEP_MS        350u
#define BUFF_DURATION_MS       6000u
#define WIN_DISPLAY_MS         3000u
#define GAMEOVER_DISPLAY_MS    2000u

#define GRAY_OFF               0u
#define GRAY_LOW               1u
#define GRAY_MID               2u
#define GRAY_HIGH              3u

/* Built-in 3 campaign levels */
static const CustomLevel_t k_builtin_levels[GAME_BUILTIN_LEVELS] = {
    { 1u, OBS_TYPE_MIX, 10u, 10u, {0}, {0} }, /* Level 1: 1.0 row/s, 10 obstacles */
    { 1u, OBS_TYPE_MIX, 15u, 14u, {0}, {0} }, /* Level 2: 1.5 row/s, 14 obstacles */
    { 1u, OBS_TYPE_MIX, 20u, 18u, {0}, {0} }  /* Level 3: 2.0 row/s, 18 obstacles */
};

/* 16x8 vertical "WIN" bitmap (bit x corresponds to column x, 0=left .. 7=right) */
static const uint8_t k_win_bitmap[GAME_H] = {
    0x00u, /* y=0  */
    0x42u, /* y=1  W */
    0x42u, /* y=2  W */
    0x5Au, /* y=3  W */
    0x66u, /* y=4  W */
    0x42u, /* y=5  W */
    0x00u, /* y=6  */
    0x3Cu, /* y=7  I */
    0x18u, /* y=8  I */
    0x3Cu, /* y=9  I */
    0x00u, /* y=10 */
    0x42u, /* y=11 N */
    0x46u, /* y=12 N */
    0x4Au, /* y=13 N */
    0x52u, /* y=14 N */
    0x62u  /* y=15 N */
};

/* 16x8 "X" bitmap for game over */
static const uint8_t k_gameover_bitmap[GAME_H] = {
    0x00u, 0x00u, 0x00u, 0x00u,
    0x42u, 0x24u, 0x18u, 0x18u,
    0x24u, 0x42u, 0x00u, 0x00u,
    0x00u, 0x00u, 0x00u, 0x00u
};

static uint32_t rng_next(GameContext_t *ctx) {
    uint32_t x = ctx->rng_state;
    if (x == 0u) {
        x = 0x12345678u;
    }
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    ctx->rng_state = x;
    return x;
}

static uint16_t get_u16_le(const uint8_t *src) {
    return (uint16_t)src[0] | (uint16_t)((uint16_t)src[1] << 8);
}

static uint32_t get_u32_le(const uint8_t *src) {
    return (uint32_t)src[0]
         | ((uint32_t)src[1] << 8)
         | ((uint32_t)src[2] << 16)
         | ((uint32_t)src[3] << 24);
}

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

static uint16_t count_on_screen_obs(const GameContext_t *ctx) {
    uint16_t count = 0u;
    for (uint8_t y = 0u; y < GAME_H; ++y) {
        for (uint8_t x = 0u; x < GAME_W; ++x) {
            if (ctx->obs_hp[y][x] > 0u) {
                ++count;
            }
        }
    }
    return count;
}

static uint16_t count_remaining_obs(const GameContext_t *ctx) {
    uint16_t total = count_on_screen_obs(ctx);
    if (ctx->active_cfg.obs_type == OBS_TYPE_CUSTOM) {
        for (uint8_t idx = ctx->custom_row_idx; idx < 8u; ++idx) {
            uint8_t bits = ctx->active_cfg.pattern_rows[7u - idx];
            for (uint8_t x = 0u; x < GAME_W; ++x) {
                if ((bits & (uint8_t)(1u << x)) != 0u) {
                    ++total;
                }
            }
        }
    } else {
        total = (uint16_t)(total + ctx->pending_spawns);
    }
    return total;
}

static void clear_field(GameContext_t *ctx) {
    memset(ctx->obs_hp, 0, sizeof(ctx->obs_hp));
    memset(ctx->obs_damaged, 0, sizeof(ctx->obs_damaged));
    memset(ctx->bullets, 0, sizeof(ctx->bullets));
    memset(&ctx->powerup, 0, sizeof(ctx->powerup));
    ctx->px = PLAYER_START_X;
    ctx->py = PLAYER_START_Y;
    ctx->buff_type = BUFF_NONE;
    ctx->buff_remain_ms = 0u;
    ctx->elapsed_ms = 0u;
    ctx->bullets_fired = 0u;
    ctx->hits = 0u;
    ctx->drop_acc_ms = 0u;
    ctx->bullet_acc_ms = 0u;
    ctx->powerup_acc_ms = 0u;
    ctx->move_repeat_ms = 0u;
    ctx->fire_cd_ms = 0u;
    ctx->spawn_cooldown_drops = 0u;
}

static void render_frame(GameContext_t *ctx) {
    memset(ctx->gray_fb, GRAY_OFF, sizeof(ctx->gray_fb));
    memset(ctx->layer_fb, LAYER_EMPTY, sizeof(ctx->layer_fb));

    if (ctx->state == GAME_STATE_WIN) {
        for (uint8_t y = 0u; y < GAME_H; ++y) {
            for (uint8_t x = 0u; x < GAME_W; ++x) {
                if ((k_win_bitmap[y] & (uint8_t)(1u << x)) != 0u) {
                    ctx->gray_fb[y][x] = GRAY_HIGH;
                    ctx->layer_fb[y][x] = LAYER_TEXT;
                }
            }
        }
        return;
    }

    if (ctx->state == GAME_STATE_GAMEOVER) {
        bool blink_on = ((ctx->blink_acc_ms / 250u) % 2u) == 0u;
        if (blink_on) {
            for (uint8_t y = 0u; y < GAME_H; ++y) {
                for (uint8_t x = 0u; x < GAME_W; ++x) {
                    if ((k_gameover_bitmap[y] & (uint8_t)(1u << x)) != 0u) {
                        ctx->gray_fb[y][x] = GRAY_HIGH;
                        ctx->layer_fb[y][x] = LAYER_TEXT;
                    }
                }
            }
        }
        return;
    }

    /* Obstacles */
    bool slow_blink = ((ctx->blink_acc_ms / 200u) % 2u) == 0u;
    for (uint8_t y = 0u; y < GAME_H; ++y) {
        for (uint8_t x = 0u; x < GAME_W; ++x) {
            uint8_t hp = ctx->obs_hp[y][x];
            if (hp >= 2u) {
                ctx->gray_fb[y][x] = GRAY_HIGH;
                ctx->layer_fb[y][x] = LAYER_OBS_ARMOR_FULL;
            } else if (hp == 1u) {
                if (ctx->obs_damaged[y][x] != 0u) {
                    ctx->gray_fb[y][x] = slow_blink ? GRAY_LOW : GRAY_OFF;
                    ctx->layer_fb[y][x] = LAYER_OBS_ARMOR_DAMAGED;
                } else {
                    ctx->gray_fb[y][x] = GRAY_MID;
                    ctx->layer_fb[y][x] = LAYER_OBS_NORMAL;
                }
            }
        }
    }

    /* Power-up (fast blink 8 Hz on physical display) */
    if (ctx->powerup.active != 0u && ctx->powerup.y < GAME_H && ctx->powerup.x < GAME_W) {
        bool fast_blink = ((ctx->blink_acc_ms / 60u) % 2u) == 0u;
        ctx->gray_fb[ctx->powerup.y][ctx->powerup.x] = fast_blink ? GRAY_HIGH : GRAY_OFF;
        ctx->layer_fb[ctx->powerup.y][ctx->powerup.x] = LAYER_POWERUP;
    }

    /* Bullets */
    for (uint8_t i = 0u; i < GAME_MAX_BULLETS; ++i) {
        if (ctx->bullets[i].active != 0u && ctx->bullets[i].y < GAME_H && ctx->bullets[i].x < GAME_W) {
            ctx->gray_fb[ctx->bullets[i].y][ctx->bullets[i].x] = GRAY_HIGH;
            ctx->layer_fb[ctx->bullets[i].y][ctx->bullets[i].x] = LAYER_BULLET;
        }
    }

    /* Player (highest visual priority) */
    if (ctx->py < GAME_H && ctx->px < GAME_W) {
        ctx->gray_fb[ctx->py][ctx->px] = GRAY_HIGH;
        ctx->layer_fb[ctx->py][ctx->px] = LAYER_PLAYER;
    }
}

static bool spawn_obstacle_now(GameContext_t *ctx) {
    if (ctx->active_cfg.obs_type == OBS_TYPE_CUSTOM) {
        if (ctx->custom_row_idx >= 8u) {
            return false;
        }
        uint8_t pat = ctx->active_cfg.pattern_rows[7u - ctx->custom_row_idx];
        uint8_t arm = (uint8_t)(ctx->active_cfg.armor_rows[7u - ctx->custom_row_idx] & pat);
        for (uint8_t x = 0u; x < GAME_W; ++x) {
            if ((pat & (uint8_t)(1u << x)) != 0u) {
                ctx->obs_hp[0][x] = ((arm & (uint8_t)(1u << x)) != 0u) ? 2u : 1u;
                ctx->obs_damaged[0][x] = 0u;
            }
        }
        ctx->custom_row_idx++;
        if (ctx->pending_spawns > 0u) {
            ctx->pending_spawns--;
        }
        return true;
    }

    if (ctx->pending_spawns == 0u) {
        return false;
    }

    bool spawn_2x2 = false;
    if (ctx->active_cfg.obs_type == OBS_TYPE_2X2) {
        spawn_2x2 = true;
    } else if (ctx->active_cfg.obs_type == OBS_TYPE_MIX) {
        uint8_t threshold = (ctx->level == 1u) ? 35u : ((ctx->level == 2u) ? 50u : 65u);
        spawn_2x2 = ((rng_next(ctx) % 100u) < threshold);
    }

    uint8_t armor_pct = (ctx->level == 2u) ? 20u : ((ctx->level == 3u) ? 35u : 0u);
    uint8_t hp = ((armor_pct > 0u) && ((rng_next(ctx) % 100u) < armor_pct)) ? 2u : 1u;

    if (spawn_2x2) {
        uint8_t start_x = (uint8_t)(rng_next(ctx) % (GAME_W - 1u));
        for (uint8_t attempt = 0u; attempt < (GAME_W - 1u); ++attempt) {
            uint8_t x = (uint8_t)((start_x + attempt) % (GAME_W - 1u));
            if (ctx->obs_hp[0][x] == 0u && ctx->obs_hp[0][x + 1u] == 0u &&
                ctx->obs_hp[1][x] == 0u && ctx->obs_hp[1][x + 1u] == 0u) {
                ctx->obs_hp[0][x] = hp;
                ctx->obs_hp[0][x + 1u] = hp;
                ctx->obs_hp[1][x] = hp;
                ctx->obs_hp[1][x + 1u] = hp;
                ctx->pending_spawns--;
                ctx->spawn_cooldown_drops = 2u;
                return true;
            }
        }
        return false;
    } else {
        uint8_t start_x = (uint8_t)(rng_next(ctx) % GAME_W);
        for (uint8_t attempt = 0u; attempt < GAME_W; ++attempt) {
            uint8_t x = (uint8_t)((start_x + attempt) % GAME_W);
            if (ctx->obs_hp[0][x] == 0u) {
                ctx->obs_hp[0][x] = hp;
                ctx->pending_spawns--;
                ctx->spawn_cooldown_drops = 1u;
                return true;
            }
        }
        return false;
    }
}

static bool load_and_start_level(GameContext_t *ctx, uint8_t level_num, const CustomLevel_t *override_cfg) {
    CustomLevel_t cfg;
    if (override_cfg != NULL) {
        cfg = *override_cfg;
    } else if (level_num >= 1u && level_num <= GAME_BUILTIN_LEVELS) {
        cfg = k_builtin_levels[level_num - 1u];
    } else if (level_num >= 4u && level_num <= (3u + GAME_CUSTOM_SLOTS)) {
        uint8_t slot = (uint8_t)(level_num - 4u);
        if (ctx->flash_data.levels[slot].valid == 0u) {
            return false;
        }
        cfg = ctx->flash_data.levels[slot];
    } else {
        return false;
    }

    clear_field(ctx);
    ctx->level = level_num;
    ctx->selected_level = level_num;
    ctx->active_cfg = cfg;
    ctx->speed_x10 = (cfg.speed_x10 < 5u) ? 5u : ((cfg.speed_x10 > 50u) ? 50u : cfg.speed_x10);
    ctx->custom_row_idx = 0u;

    if (cfg.obs_type == OBS_TYPE_CUSTOM) {
        ctx->pending_spawns = 8u;
    } else {
        ctx->pending_spawns = (cfg.total_obs == 0u) ? 10u : cfg.total_obs;
    }

    ctx->state = GAME_STATE_RUNNING;
    ctx->state_timer_ms = 0u;
    spawn_obstacle_now(ctx);
    render_frame(ctx);
    return true;
}

static void record_result(GameContext_t *ctx, LevelResultCode_t code) {
    uint8_t is_new_record = 0u;
    if (code != RESULT_FAIL && ctx->level >= 1u && ctx->level <= GAME_BUILTIN_LEVELS) {
        BestRecord_t *rec = &ctx->flash_data.records[ctx->level - 1u];
        if (rec->valid == 0u || ctx->elapsed_ms < rec->best_time_ms) {
            rec->best_time_ms = ctx->elapsed_ms;
            rec->best_bullets = ctx->bullets_fired;
            rec->valid = 1u;
            ctx->flash_dirty = true;
            is_new_record = 1u;
        }
    }
    ctx->pending_result.level = ctx->level;
    ctx->pending_result.result = (uint8_t)code;
    ctx->pending_result.speed_x10 = ctx->speed_x10;
    ctx->pending_result.is_new_record = is_new_record;
    ctx->pending_result.elapsed_ms = ctx->elapsed_ms;
    ctx->pending_result.bullets_fired = ctx->bullets_fired;
    ctx->pending_result.hits = ctx->hits;
    ctx->has_pending_result = true;
}

static void fail_current_level(GameContext_t *ctx) {
    record_result(ctx, RESULT_FAIL);
    ctx->state = GAME_STATE_GAMEOVER;
    ctx->state_timer_ms = 0u;
    ctx->blink_acc_ms = 0u;
}

static void collect_powerup(GameContext_t *ctx) {
    ctx->powerup.active = 0u;
    ctx->buff_type = ((rng_next(ctx) & 1u) == 0u) ? BUFF_TRIPLE_SHOT : BUFF_RAPID_FIRE;
    ctx->buff_remain_ms = BUFF_DURATION_MS;
}

static void hit_obstacle_cell(GameContext_t *ctx, uint8_t x, uint8_t y) {
    if (ctx->obs_hp[y][x] == 0u) {
        return;
    }
    if (ctx->obs_hp[y][x] >= 2u) {
        ctx->obs_hp[y][x] = 1u;
        ctx->obs_damaged[y][x] = 1u;
        return;
    }
    ctx->obs_hp[y][x] = 0u;
    ctx->obs_damaged[y][x] = 0u;
    ctx->hits++;

    /* 15% chance to drop a power-up if none is currently active on screen */
    if (ctx->powerup.active == 0u && y < (GAME_H - 2u) && (rng_next(ctx) % 100u) < 15u) {
        ctx->powerup.x = x;
        ctx->powerup.y = y;
        ctx->powerup.active = 1u;
    }
}

static void spawn_single_bullet(GameContext_t *ctx, uint8_t x, uint8_t y) {
    if (x >= GAME_W || y >= GAME_H) {
        return;
    }
    ctx->bullets_fired++;
    if (ctx->obs_hp[y][x] > 0u) {
        hit_obstacle_cell(ctx, x, y);
        return;
    }
    for (uint8_t i = 0u; i < GAME_MAX_BULLETS; ++i) {
        if (ctx->bullets[i].active == 0u) {
            ctx->bullets[i].x = x;
            ctx->bullets[i].y = y;
            ctx->bullets[i].active = 1u;
            return;
        }
    }
}

static void fire_weapons(GameContext_t *ctx) {
    if (ctx->py == 0u) {
        return;
    }
    uint8_t by = (uint8_t)(ctx->py - 1u);
    if (ctx->buff_type == BUFF_TRIPLE_SHOT) {
        if (ctx->px > 0u) {
            spawn_single_bullet(ctx, (uint8_t)(ctx->px - 1u), by);
        }
        spawn_single_bullet(ctx, ctx->px, by);
        if (ctx->px + 1u < GAME_W) {
            spawn_single_bullet(ctx, (uint8_t)(ctx->px + 1u), by);
        }
    } else {
        spawn_single_bullet(ctx, ctx->px, by);
    }
    ctx->fire_cd_ms = (ctx->buff_type == BUFF_RAPID_FIRE) ? FIRE_CD_RAPID_MS : FIRE_CD_NORMAL_MS;
}

static void step_bullets(GameContext_t *ctx) {
    for (uint8_t i = 0u; i < GAME_MAX_BULLETS; ++i) {
        if (ctx->bullets[i].active == 0u) {
            continue;
        }
        if (ctx->bullets[i].y == 0u) {
            ctx->bullets[i].active = 0u;
            continue;
        }
        ctx->bullets[i].y--;
        uint8_t bx = ctx->bullets[i].x;
        uint8_t by = ctx->bullets[i].y;
        if (ctx->obs_hp[by][bx] > 0u) {
            ctx->bullets[i].active = 0u;
            hit_obstacle_cell(ctx, bx, by);
        }
    }
}

static void step_obstacles_drop(GameContext_t *ctx) {
    for (int y = (int)GAME_H - 2; y >= 0; --y) {
        for (uint8_t x = 0u; x < GAME_W; ++x) {
            ctx->obs_hp[y + 1][x] = ctx->obs_hp[y][x];
            ctx->obs_damaged[y + 1][x] = ctx->obs_damaged[y][x];
        }
    }
    for (uint8_t x = 0u; x < GAME_W; ++x) {
        ctx->obs_hp[0][x] = 0u;
        ctx->obs_damaged[0][x] = 0u;
    }

    /* Check bottom touch (y == GAME_H - 1) or player collision */
    for (uint8_t x = 0u; x < GAME_W; ++x) {
        if (ctx->obs_hp[GAME_H - 1u][x] > 0u) {
            fail_current_level(ctx);
            return;
        }
    }
    if (ctx->obs_hp[ctx->py][ctx->px] > 0u) {
        fail_current_level(ctx);
        return;
    }

    /* Resolve bullet overlaps caused by obstacle drop */
    for (uint8_t i = 0u; i < GAME_MAX_BULLETS; ++i) {
        if (ctx->bullets[i].active != 0u) {
            uint8_t bx = ctx->bullets[i].x;
            uint8_t by = ctx->bullets[i].y;
            if (ctx->obs_hp[by][bx] > 0u) {
                ctx->bullets[i].active = 0u;
                hit_obstacle_cell(ctx, bx, by);
            }
        }
    }

    /* Spawn new obstacles if due */
    if (ctx->active_cfg.obs_type == OBS_TYPE_CUSTOM) {
        spawn_obstacle_now(ctx);
    } else if (ctx->pending_spawns > 0u) {
        if (ctx->spawn_cooldown_drops > 0u) {
            ctx->spawn_cooldown_drops--;
        }
        if (ctx->spawn_cooldown_drops == 0u) {
            spawn_obstacle_now(ctx);
        }
    }
}

static void check_level_clear(GameContext_t *ctx) {
    if (ctx->state != GAME_STATE_RUNNING) {
        return;
    }
    if (ctx->pending_spawns > 0u || count_on_screen_obs(ctx) > 0u) {
        return;
    }

    if (ctx->level >= 1u && ctx->level < GAME_BUILTIN_LEVELS) {
        record_result(ctx, RESULT_CLEAR);
        load_and_start_level(ctx, (uint8_t)(ctx->level + 1u), NULL);
    } else {
        record_result(ctx, RESULT_ALL_WIN);
        clear_field(ctx);
        ctx->state = GAME_STATE_WIN;
        ctx->state_timer_ms = 0u;
    }
}

static void init_default_flash_data(FlashData_t *fd) {
    memset(fd, 0, sizeof(*fd));
    fd->magic = FLASH_MAGIC;
    fd->version = FLASH_VERSION;
}

void Game_Init(GameContext_t *ctx, uint32_t rand_seed) {
    if (ctx == NULL) {
        return;
    }
    memset(ctx, 0, sizeof(*ctx));
    ctx->rng_state = (rand_seed != 0u) ? rand_seed : 0xA5A55A5Au;
    ctx->state = GAME_STATE_IDLE;
    ctx->level = 1u;
    ctx->selected_level = 1u;
    ctx->speed_x10 = k_builtin_levels[0].speed_x10;
    ctx->active_cfg = k_builtin_levels[0];
    ctx->px = PLAYER_START_X;
    ctx->py = PLAYER_START_Y;
    init_default_flash_data(&ctx->flash_data);
    render_frame(ctx);
}

void Game_LoadFlashData(GameContext_t *ctx, const uint8_t raw_buf[FLASH_DATA_SIZE]) {
    if (ctx == NULL || raw_buf == NULL) {
        return;
    }
    uint32_t magic = get_u32_le(&raw_buf[0]);
    uint16_t version = get_u16_le(&raw_buf[4]);
    uint32_t stored_crc = get_u32_le(&raw_buf[92]);
    uint32_t calc_crc = Proto_Crc32(raw_buf, 92u);

    if (magic != FLASH_MAGIC || version != FLASH_VERSION || stored_crc != calc_crc) {
        init_default_flash_data(&ctx->flash_data);
        return;
    }

    ctx->flash_data.magic = magic;
    ctx->flash_data.version = version;
    ctx->flash_data.reserved = get_u16_le(&raw_buf[6]);

    for (uint8_t i = 0u; i < GAME_CUSTOM_SLOTS; ++i) {
        uint16_t base = (uint16_t)(8u + i * 20u);
        CustomLevel_t *lv = &ctx->flash_data.levels[i];
        lv->valid     = raw_buf[base + 0u];
        lv->obs_type  = raw_buf[base + 1u];
        lv->speed_x10 = raw_buf[base + 2u];
        lv->total_obs = raw_buf[base + 3u];
        memcpy(lv->pattern_rows, &raw_buf[base + 4u], 8u);
        memcpy(lv->armor_rows, &raw_buf[base + 12u], 8u);
    }

    for (uint8_t i = 0u; i < GAME_BUILTIN_LEVELS; ++i) {
        uint16_t base = (uint16_t)(68u + i * 8u);
        BestRecord_t *rec = &ctx->flash_data.records[i];
        rec->best_time_ms = get_u32_le(&raw_buf[base + 0u]);
        rec->best_bullets = get_u16_le(&raw_buf[base + 4u]);
        rec->valid        = raw_buf[base + 6u];
        rec->reserved     = raw_buf[base + 7u];
    }
    ctx->flash_data.crc32 = stored_crc;
    ctx->flash_dirty = false;
}

void Game_ExportFlashData(const GameContext_t *ctx, uint8_t raw_buf[FLASH_DATA_SIZE]) {
    if (ctx == NULL || raw_buf == NULL) {
        return;
    }
    memset(raw_buf, 0, FLASH_DATA_SIZE);
    put_u32_le(&raw_buf[0], FLASH_MAGIC);
    put_u16_le(&raw_buf[4], FLASH_VERSION);
    put_u16_le(&raw_buf[6], 0u);

    for (uint8_t i = 0u; i < GAME_CUSTOM_SLOTS; ++i) {
        uint16_t base = (uint16_t)(8u + i * 20u);
        const CustomLevel_t *lv = &ctx->flash_data.levels[i];
        raw_buf[base + 0u] = lv->valid;
        raw_buf[base + 1u] = lv->obs_type;
        raw_buf[base + 2u] = lv->speed_x10;
        raw_buf[base + 3u] = lv->total_obs;
        memcpy(&raw_buf[base + 4u], lv->pattern_rows, 8u);
        memcpy(&raw_buf[base + 12u], lv->armor_rows, 8u);
    }

    for (uint8_t i = 0u; i < GAME_BUILTIN_LEVELS; ++i) {
        uint16_t base = (uint16_t)(68u + i * 8u);
        const BestRecord_t *rec = &ctx->flash_data.records[i];
        put_u32_le(&raw_buf[base + 0u], rec->best_time_ms);
        put_u16_le(&raw_buf[base + 4u], rec->best_bullets);
        raw_buf[base + 6u] = rec->valid;
        raw_buf[base + 7u] = 0u;
    }

    uint32_t crc = Proto_Crc32(raw_buf, 92u);
    put_u32_le(&raw_buf[92], crc);
}

bool Game_ConsumeFlashDirty(GameContext_t *ctx) {
    if (ctx == NULL || !ctx->flash_dirty) {
        return false;
    }
    ctx->flash_dirty = false;
    return true;
}

void Game_ApplyCommand(GameContext_t *ctx, uint8_t cmd, uint8_t arg) {
    if (ctx == NULL) {
        return;
    }
    switch (cmd) {
    case GAME_CMD_START:
        if (ctx->state == GAME_STATE_PAUSED) {
            ctx->state = GAME_STATE_RUNNING;
        } else if (ctx->state != GAME_STATE_RUNNING) {
            uint8_t target = (ctx->selected_level >= 1u && ctx->selected_level <= 6u) ? ctx->selected_level : 1u;
            if (!load_and_start_level(ctx, target, NULL)) {
                load_and_start_level(ctx, 1u, NULL);
            }
        }
        break;

    case GAME_CMD_PAUSE_TOGGLE:
        if (ctx->state == GAME_STATE_RUNNING) {
            ctx->state = GAME_STATE_PAUSED;
        } else if (ctx->state == GAME_STATE_PAUSED) {
            ctx->state = GAME_STATE_RUNNING;
        }
        break;

    case GAME_CMD_RESTART:
        if (ctx->level == 7u) {
            CustomLevel_t copy = ctx->active_cfg;
            load_and_start_level(ctx, 7u, &copy);
        } else if (!load_and_start_level(ctx, ctx->level, NULL)) {
            load_and_start_level(ctx, 1u, NULL);
        }
        break;

    case GAME_CMD_EXIT:
        clear_field(ctx);
        ctx->state = GAME_STATE_IDLE;
        ctx->level = 1u;
        ctx->selected_level = 1u;
        ctx->speed_x10 = k_builtin_levels[0].speed_x10;
        break;

    case GAME_CMD_LOAD_LEVEL:
        load_and_start_level(ctx, arg, NULL);
        break;

    case GAME_CMD_SYNC_STATE:
    default:
        break;
    }
    render_frame(ctx);
}

bool Game_ApplyLevelConfig(GameContext_t *ctx, uint8_t slot_action, const CustomLevel_t *cfg) {
    if (ctx == NULL || cfg == NULL) {
        return false;
    }
    if (cfg->valid != 0u) {
        if (cfg->obs_type > OBS_TYPE_CUSTOM || cfg->speed_x10 < 5u || cfg->speed_x10 > 50u) {
            return false;
        }
        if (cfg->obs_type != OBS_TYPE_CUSTOM && (cfg->total_obs == 0u || cfg->total_obs > 50u)) {
            return false;
        }
    }

    uint8_t slot = (uint8_t)(slot_action & 0x7Fu);
    bool start_now = (slot_action & 0x80u) != 0u;

    CustomLevel_t clean = *cfg;
    for (uint8_t r = 0u; r < 8u; ++r) {
        clean.armor_rows[r] &= clean.pattern_rows[r];
    }

    if (slot < GAME_CUSTOM_SLOTS) {
        ctx->flash_data.levels[slot] = clean;
        ctx->flash_dirty = true;
        if (start_now && clean.valid != 0u) {
            load_and_start_level(ctx, (uint8_t)(4u + slot), NULL);
        }
        return true;
    }

    if (slot == 0x7Fu) {
        if (clean.valid == 0u) {
            return false;
        }
        ctx->active_cfg = clean;
        ctx->speed_x10 = clean.speed_x10;
        if (start_now) {
            load_and_start_level(ctx, 7u, &clean);
        }
        return true;
    }

    return false;
}

static void handle_hw_control_edges(GameContext_t *ctx, uint16_t hw_keys) {
    uint16_t rising = (uint16_t)(hw_keys & (uint16_t)(~ctx->prev_hw_keys));
    ctx->prev_hw_keys = hw_keys;

    if ((rising & KEY_BIT_START) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_START, 0u);
    } else if ((rising & KEY_BIT_PAUSE) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_PAUSE_TOGGLE, 0u);
    } else if ((rising & KEY_BIT_RESTART) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_RESTART, 0u);
    } else if ((rising & KEY_BIT_EXIT) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_EXIT, 0u);
    } else if ((rising & KEY_BIT_PRESET1) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_LOAD_LEVEL, 1u);
    } else if ((rising & KEY_BIT_PRESET2) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_LOAD_LEVEL, 2u);
    } else if ((rising & KEY_BIT_PRESET3) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_LOAD_LEVEL, 3u);
    } else if ((rising & KEY_BIT_CUSTOM) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_LOAD_LEVEL, 4u);
    }
}

void Game_Tick(GameContext_t *ctx, uint32_t dt_ms, uint16_t hw_key_mask, uint8_t pc_key_mask) {
    if (ctx == NULL) {
        return;
    }

    ctx->blink_acc_ms += dt_ms;
    handle_hw_control_edges(ctx, hw_key_mask);

    if (ctx->state == GAME_STATE_WIN) {
        ctx->state_timer_ms += dt_ms;
        if (ctx->state_timer_ms >= WIN_DISPLAY_MS) {
            Game_ApplyCommand(ctx, GAME_CMD_EXIT, 0u);
        } else {
            render_frame(ctx);
        }
        return;
    }

    if (ctx->state == GAME_STATE_GAMEOVER) {
        ctx->state_timer_ms += dt_ms;
        if (ctx->state_timer_ms >= GAMEOVER_DISPLAY_MS) {
            Game_ApplyCommand(ctx, GAME_CMD_EXIT, 0u);
        } else {
            render_frame(ctx);
        }
        return;
    }

    if (ctx->state != GAME_STATE_RUNNING) {
        render_frame(ctx);
        return;
    }

    ctx->elapsed_ms += dt_ms;

    /* Buff duration countdown */
    if (ctx->buff_type != BUFF_NONE) {
        if (dt_ms >= ctx->buff_remain_ms) {
            ctx->buff_remain_ms = 0u;
            ctx->buff_type = BUFF_NONE;
        } else {
            ctx->buff_remain_ms = (uint16_t)(ctx->buff_remain_ms - dt_ms);
        }
    }

    /* Merged movement & firing inputs */
    uint8_t combined_act = (uint8_t)((hw_key_mask | pc_key_mask) & 0x1Fu);
    uint8_t move_mask = (uint8_t)(combined_act & 0x0Fu);
    bool fire_held = (combined_act & KEY_BIT_FIRE) != 0u;

    if (move_mask == 0u) {
        ctx->move_repeat_ms = 0u;
    } else {
        bool trigger_move = (move_mask != ctx->prev_move_mask);
        if (!trigger_move) {
            if (dt_ms >= ctx->move_repeat_ms) {
                trigger_move = true;
            } else {
                ctx->move_repeat_ms -= dt_ms;
            }
        }
        if (trigger_move) {
            if ((move_mask & KEY_BIT_LEFT) != 0u && ctx->px > 0u) {
                ctx->px--;
            }
            if ((move_mask & KEY_BIT_RIGHT) != 0u && ctx->px + 1u < GAME_W) {
                ctx->px++;
            }
            if ((move_mask & KEY_BIT_UP) != 0u && ctx->py > PLAYER_MIN_Y) {
                ctx->py--;
            }
            if ((move_mask & KEY_BIT_DOWN) != 0u && ctx->py + 1u < GAME_H) {
                ctx->py++;
            }
            ctx->move_repeat_ms = MOVE_REPEAT_MS;

            if (ctx->obs_hp[ctx->py][ctx->px] > 0u) {
                fail_current_level(ctx);
                render_frame(ctx);
                return;
            }
            if (ctx->powerup.active != 0u && ctx->powerup.x == ctx->px && ctx->powerup.y == ctx->py) {
                collect_powerup(ctx);
            }
        }
    }
    ctx->prev_move_mask = move_mask;

    /* Weapon cooldown and firing */
    if (ctx->fire_cd_ms > dt_ms) {
        ctx->fire_cd_ms -= dt_ms;
    } else {
        ctx->fire_cd_ms = 0u;
    }
    if (fire_held && ctx->fire_cd_ms == 0u) {
        fire_weapons(ctx);
    }

    /* Bullet advancement */
    ctx->bullet_acc_ms += dt_ms;
    while (ctx->bullet_acc_ms >= BULLET_STEP_MS) {
        ctx->bullet_acc_ms -= BULLET_STEP_MS;
        step_bullets(ctx);
    }

    /* Power-up advancement */
    if (ctx->powerup.active != 0u) {
        ctx->powerup_acc_ms += dt_ms;
        while (ctx->powerup_acc_ms >= POWERUP_STEP_MS) {
            ctx->powerup_acc_ms -= POWERUP_STEP_MS;
            ctx->powerup.y++;
            if (ctx->powerup.y >= GAME_H) {
                ctx->powerup.active = 0u;
                break;
            }
            if (ctx->powerup.x == ctx->px && ctx->powerup.y == ctx->py) {
                collect_powerup(ctx);
                break;
            }
        }
    } else {
        ctx->powerup_acc_ms = 0u;
    }

    /* Obstacle drop advancement */
    uint32_t drop_interval_ms = 10000u / (uint32_t)ctx->speed_x10;
    ctx->drop_acc_ms += dt_ms;
    while (ctx->drop_acc_ms >= drop_interval_ms && ctx->state == GAME_STATE_RUNNING) {
        ctx->drop_acc_ms -= drop_interval_ms;
        step_obstacles_drop(ctx);
    }

    check_level_clear(ctx);
    render_frame(ctx);
}

const uint8_t (*Game_GetGrayBuffer(const GameContext_t *ctx))[GAME_W] {
    return (ctx != NULL) ? ctx->gray_fb : NULL;
}

void Game_BuildStatePayload(const GameContext_t *ctx, uint8_t out_buf[PROTO_STATE_PAYLOAD_LEN]) {
    if (ctx == NULL || out_buf == NULL) {
        return;
    }
    memset(out_buf, 0, PROTO_STATE_PAYLOAD_LEN);

    uint16_t rem = count_remaining_obs(ctx);
    out_buf[0] = (uint8_t)ctx->state;
    out_buf[1] = ctx->level;
    out_buf[2] = ctx->speed_x10;
    out_buf[3] = (rem > 255u) ? 255u : (uint8_t)rem;
    out_buf[4] = (uint8_t)ctx->buff_type;
    put_u16_le(&out_buf[5], ctx->buff_remain_ms);
    put_u32_le(&out_buf[7], ctx->elapsed_ms);
    put_u16_le(&out_buf[11], ctx->bullets_fired);
    put_u16_le(&out_buf[13], ctx->hits);
    out_buf[15] = ctx->flash_dirty ? 1u : 0u;

    /* Offset 16..31: mono_bitmap[16] */
    for (uint8_t y = 0u; y < GAME_H; ++y) {
        uint8_t row_bits = 0u;
        for (uint8_t x = 0u; x < GAME_W; ++x) {
            if (ctx->gray_fb[y][x] > 0u) {
                row_bits |= (uint8_t)(1u << x);
            }
        }
        out_buf[16u + y] = row_bits;
    }

    /* Offset 32..95: layer_packed[64] (2 cells per byte: low nibble even x, high nibble odd x) */
    for (uint8_t y = 0u; y < GAME_H; ++y) {
        for (uint8_t k = 0u; k < (GAME_W / 2u); ++k) {
            uint8_t lo = (uint8_t)(ctx->layer_fb[y][2u * k] & 0x0Fu);
            uint8_t hi = (uint8_t)(ctx->layer_fb[y][2u * k + 1u] & 0x0Fu);
            out_buf[32u + y * 4u + k] = (uint8_t)(lo | (hi << 4));
        }
    }
}

bool Game_PopLevelResult(GameContext_t *ctx, LevelResult_t *out_res) {
    if (ctx == NULL || out_res == NULL || !ctx->has_pending_result) {
        return false;
    }
    *out_res = ctx->pending_result;
    ctx->has_pending_result = false;
    return true;
}
