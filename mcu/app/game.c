#include "game.h"
#include "protocol.h"
#include "rl_policy.h"

#include <string.h>

/* 4-pixel fighter shape: nose at (px, py-1), wings at (px-1..px+1, py).
 * Nose can reach full width x=0..7; outer wing clips at screen edges so edge obstacles are hittable. */
#define PLAYER_MIN_X           0u
#define PLAYER_MAX_X           (GAME_W - 1u)
#define PLAYER_MIN_Y           3u
#define PLAYER_START_X         3u
#define PLAYER_START_Y         (GAME_H - 1u)

#define MOVE_REPEAT_MS         140u
#define FIRE_CD_NORMAL_MS      320u
#define FIRE_CD_RAPID_MS       140u
#define BULLET_STEP_MS         60u
#define POWERUP_STEP_MS        180u /* ~5.5 row/s: faster than obstacles */
#define POWERUP_SPAWN_CHECK_MS 4500u
#define BUFF_DURATION_MS       6000u
#define WIN_DISPLAY_MS         3600u
#define WIN_SCROLL_STEP_MS     120u
#define GAMEOVER_DISPLAY_MS    2000u
#define EMPTY_NOTICE_MS        1000u

#define ENDLESS_START_SPEED    10u /* 1.0 row/s */
#define ENDLESS_MAX_SPEED      40u /* 4.0 row/s */
#define ENDLESS_KILLS_PER_STEP 3u
#define ENDLESS_SPEED_STEP     2u  /* +0.2 row/s every 3 kills */

#define GRAY_OFF               0u
#define GRAY_LOW               1u
#define GRAY_MID               2u
#define GRAY_HIGH              3u

#define MENU_ITEM_COUNT        7u

/* Menu order in IDLE home screen: 1, 2, 3, Endless(8), C1(4), C2(5), C3(6) */
static const uint8_t k_menu_levels[MENU_ITEM_COUNT] = {
    1u, 2u, 3u, GAME_LEVEL_ENDLESS, 4u, 5u, 6u
};

/* Built-in 3 campaign levels */
static const CustomLevel_t k_builtin_levels[GAME_BUILTIN_LEVELS] = {
    { 1u, OBS_TYPE_MIX, 10u, 15u, {0}, {0} }, /* Level 1: 1.0 row/s, 15 obstacles */
    { 1u, OBS_TYPE_MIX, 15u, 21u, {0}, {0} }, /* Level 2: 1.5 row/s, 21 obstacles */
    { 1u, OBS_TYPE_MIX, 20u, 27u, {0}, {0} }  /* Level 3: 2.0 row/s, 27 obstacles */
};

/* 6-row top-half (y=1..6) menu glyphs (bit x = col x, 0=left .. 7=right) */
static const uint8_t k_glyph_1[6]   = { 0x18u, 0x1Cu, 0x18u, 0x18u, 0x18u, 0x3Cu };
static const uint8_t k_glyph_2[6]   = { 0x3Cu, 0x42u, 0x20u, 0x18u, 0x04u, 0x7Eu };
static const uint8_t k_glyph_3[6]   = { 0x3Cu, 0x42u, 0x38u, 0x20u, 0x42u, 0x3Cu };
static const uint8_t k_glyph_inf[6] = { 0x00u, 0x66u, 0x99u, 0x99u, 0x66u, 0x00u }; /* infinity symbol */
static const uint8_t k_glyph_c1[6]  = { 0x4Eu, 0x61u, 0x41u, 0x41u, 0x41u, 0xEEu }; /* C1 */
static const uint8_t k_glyph_c2[6]  = { 0x6Eu, 0x91u, 0x41u, 0x21u, 0x21u, 0xEEu }; /* C2 */
static const uint8_t k_glyph_c3[6]  = { 0x6Eu, 0x81u, 0x61u, 0x81u, 0x81u, 0x6Eu }; /* C3 */
static const uint8_t k_glyph_no[6]  = { 0x69u, 0x9Bu, 0x9Du, 0x99u, 0x99u, 0x69u }; /* NO (unset prompt) */

/* Vertical scrolling "W I N" banner: 24 rows looping upward across 16x8 */
#define WIN_BANNER_ROWS 24u
static const uint8_t k_win_banner_rows[WIN_BANNER_ROWS] = {
    /* W (5 rows) */
    0x42u, 0x42u, 0x5Au, 0x66u, 0x42u,
    0x00u, 0x00u,
    /* I (5 rows) */
    0x3Cu, 0x18u, 0x18u, 0x18u, 0x3Cu,
    0x00u, 0x00u,
    /* N (5 rows) */
    0x42u, 0x46u, 0x4Au, 0x52u, 0x62u,
    /* Trailing gap (5 rows) */
    0x00u, 0x00u, 0x00u, 0x00u, 0x00u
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

static uint8_t menu_index_of(uint8_t level_num) {
    for (uint8_t i = 0u; i < MENU_ITEM_COUNT; ++i) {
        if (k_menu_levels[i] == level_num) {
            return i;
        }
    }
    return 0u;
}

static bool is_level_available(const GameContext_t *ctx, uint8_t level_num) {
    if (level_num >= 1u && level_num <= GAME_BUILTIN_LEVELS) {
        return true;
    }
    if (level_num == GAME_LEVEL_ENDLESS) {
        return true;
    }
    if (level_num >= 4u && level_num <= (3u + GAME_CUSTOM_SLOTS)) {
        return ctx->flash_data.levels[level_num - 4u].valid != 0u;
    }
    return false;
}

static bool obs_contains(const Obstacle_t *obs, uint8_t x, uint8_t y) {
    return (obs->active != 0u)
        && (x >= obs->x) && (x < (uint8_t)(obs->x + obs->w))
        && (y >= obs->y) && (y < (uint8_t)(obs->y + obs->h));
}

static int find_obstacle_at(const GameContext_t *ctx, uint8_t x, uint8_t y) {
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        if (obs_contains(&ctx->obstacles[i], x, y)) {
            return (int)i;
        }
    }
    return -1;
}

/* Check if (x, y) belongs to the 4-pixel fighter shape (with edge-clipped wings) */
static bool player_occupies(const GameContext_t *ctx, uint8_t x, uint8_t y) {
    if (y == (uint8_t)(ctx->py - 1u) && x == ctx->px) {
        return true;
    }
    if (y == ctx->py) {
        if (x == ctx->px) {
            return true;
        }
        if (ctx->px > 0u && x == (uint8_t)(ctx->px - 1u)) {
            return true;
        }
        if ((uint8_t)(ctx->px + 1u) < GAME_W && x == (uint8_t)(ctx->px + 1u)) {
            return true;
        }
    }
    return false;
}

static bool player_hits_any_obstacle(const GameContext_t *ctx) {
    if (find_obstacle_at(ctx, ctx->px, (uint8_t)(ctx->py - 1u)) >= 0) {
        return true;
    }
    if (find_obstacle_at(ctx, ctx->px, ctx->py) >= 0) {
        return true;
    }
    if (ctx->px > 0u && find_obstacle_at(ctx, (uint8_t)(ctx->px - 1u), ctx->py) >= 0) {
        return true;
    }
    if ((uint8_t)(ctx->px + 1u) < GAME_W && find_obstacle_at(ctx, (uint8_t)(ctx->px + 1u), ctx->py) >= 0) {
        return true;
    }
    return false;
}

static bool is_rect_free(const GameContext_t *ctx, uint8_t x, uint8_t y, uint8_t w, uint8_t h) {
    if ((uint8_t)(x + w) > GAME_W || (uint8_t)(y + h) > GAME_H) {
        return false;
    }
    for (uint8_t dy = 0u; dy < h; ++dy) {
        for (uint8_t dx = 0u; dx < w; ++dx) {
            if (find_obstacle_at(ctx, (uint8_t)(x + dx), (uint8_t)(y + dy)) >= 0) {
                return false;
            }
        }
    }
    return true;
}

static bool add_obstacle(GameContext_t *ctx, uint8_t x, uint8_t y, uint8_t w, uint8_t h, uint8_t hp) {
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        if (ctx->obstacles[i].active == 0u) {
            ctx->obstacles[i].x = x;
            ctx->obstacles[i].y = y;
            ctx->obstacles[i].w = w;
            ctx->obstacles[i].h = h;
            ctx->obstacles[i].hp = hp;
            ctx->obstacles[i].max_hp = hp;
            ctx->obstacles[i].active = 1u;
            return true;
        }
    }
    return false;
}

static uint16_t count_active_obs(const GameContext_t *ctx) {
    uint16_t count = 0u;
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        if (ctx->obstacles[i].active != 0u) {
            ++count;
        }
    }
    return count;
}

static uint16_t count_remaining_obs(const GameContext_t *ctx) {
    uint16_t total = count_active_obs(ctx);
    if (ctx->level == GAME_LEVEL_ENDLESS) {
        return total;
    }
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
    memset(ctx->obstacles, 0, sizeof(ctx->obstacles));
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
    ctx->powerup_spawn_acc_ms = 0u;
    ctx->move_repeat_ms = 0u;
    ctx->fire_cd_ms = 0u;
    ctx->spawn_cooldown_drops = 0u;
    ctx->win_scroll_row = 0u;
    ctx->rl_action_mask = 0u;
    ctx->rl_decision_acc_ms = RL_DECISION_MS;
}

static void draw_glyph_6rows(GameContext_t *ctx, const uint8_t glyph[6], uint8_t y0, uint8_t gray) {
    for (uint8_t r = 0u; r < 6u; ++r) {
        uint8_t y = (uint8_t)(y0 + r);
        if (y >= GAME_H) {
            break;
        }
        for (uint8_t x = 0u; x < GAME_W; ++x) {
            if ((glyph[r] & (uint8_t)(1u << x)) != 0u) {
                ctx->gray_fb[y][x] = gray;
                ctx->layer_fb[y][x] = LAYER_TEXT;
            }
        }
    }
}

static void render_idle_menu(GameContext_t *ctx) {
    bool blink_on = ((ctx->blink_acc_ms / 250u) % 2u) == 0u;

    /* Top half (y=1..6): show "NO" prompt if user tried to start an unset C1~C3 */
    if (ctx->empty_notice_ms > 0u) {
        if (blink_on) {
            draw_glyph_6rows(ctx, k_glyph_no, 1u, GRAY_HIGH);
        }
    } else {
        const uint8_t *glyph = k_glyph_1;
        switch (ctx->selected_level) {
        case 1u: glyph = k_glyph_1; break;
        case 2u: glyph = k_glyph_2; break;
        case 3u: glyph = k_glyph_3; break;
        case GAME_LEVEL_ENDLESS: glyph = k_glyph_inf; break;
        case 4u: glyph = k_glyph_c1; break;
        case 5u: glyph = k_glyph_c2; break;
        case 6u: glyph = k_glyph_c3; break;
        default: glyph = k_glyph_1; break;
        }
        bool avail = is_level_available(ctx, ctx->selected_level);
        uint8_t glyph_gray = avail ? GRAY_HIGH : (blink_on ? GRAY_LOW : GRAY_OFF);
        draw_glyph_6rows(ctx, glyph, 1u, glyph_gray);
    }

    /* Lower half: fighter preview (* / ***) at y=10..11 + blinking left/right indicators */
    ctx->gray_fb[10][3] = GRAY_HIGH;
    ctx->layer_fb[10][3] = LAYER_PLAYER;
    for (uint8_t x = 2u; x <= 4u; ++x) {
        ctx->gray_fb[11][x] = GRAY_HIGH;
        ctx->layer_fb[11][x] = LAYER_PLAYER;
    }
    if (blink_on) {
        ctx->gray_fb[11][0] = GRAY_MID;
        ctx->layer_fb[11][0] = LAYER_TEXT;
        ctx->gray_fb[11][7] = GRAY_MID;
        ctx->layer_fb[11][7] = LAYER_TEXT;
    }

    /* Bottom row (y=15): 7 menu dots (cols 0..6); col 7 indicates RL mode */
    uint8_t sel_idx = menu_index_of(ctx->selected_level);
    for (uint8_t i = 0u; i < MENU_ITEM_COUNT; ++i) {
        if (i == sel_idx) {
            ctx->gray_fb[15][i] = GRAY_HIGH;
            ctx->layer_fb[15][i] = LAYER_TEXT;
        } else if (is_level_available(ctx, k_menu_levels[i])) {
            ctx->gray_fb[15][i] = GRAY_LOW;
            ctx->layer_fb[15][i] = LAYER_TEXT;
        }
    }
    if (ctx->rl_mode) {
        ctx->gray_fb[15][7] = GRAY_HIGH;
        ctx->layer_fb[15][7] = LAYER_TEXT;
    }
}

static void render_frame(GameContext_t *ctx) {
    memset(ctx->gray_fb, GRAY_OFF, sizeof(ctx->gray_fb));
    memset(ctx->layer_fb, LAYER_EMPTY, sizeof(ctx->layer_fb));

    if (ctx->state == GAME_STATE_IDLE) {
        render_idle_menu(ctx);
        return;
    }

    if (ctx->state == GAME_STATE_WIN) {
        /* Vertically scrolling "W / I / N" looping upward across y=0..15 */
        for (uint8_t y = 0u; y < GAME_H; ++y) {
            uint8_t row_bits = k_win_banner_rows[(uint8_t)((ctx->win_scroll_row + y) % WIN_BANNER_ROWS)];
            for (uint8_t x = 0u; x < GAME_W; ++x) {
                if ((row_bits & (uint8_t)(1u << x)) != 0u) {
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

    /* Unified obstacle style:
     * - 1x1 (1 HP) & full 2x2 (2 HP): GRAY_MID steady
     * - damaged 2x2 (1 HP remaining): GRAY_LOW slow blink */
    bool slow_blink = ((ctx->blink_acc_ms / 200u) % 2u) == 0u;
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        const Obstacle_t *obs = &ctx->obstacles[i];
        if (obs->active == 0u) {
            continue;
        }
        uint8_t gray;
        uint8_t layer;
        if (obs->hp >= 2u) {
            gray = GRAY_MID;
            layer = LAYER_OBS_ARMOR_FULL;
        } else if (obs->max_hp >= 2u) {
            gray = slow_blink ? GRAY_LOW : GRAY_OFF;
            layer = LAYER_OBS_ARMOR_DAMAGED;
        } else {
            gray = GRAY_MID;
            layer = LAYER_OBS_NORMAL;
        }

        for (uint8_t dy = 0u; dy < obs->h; ++dy) {
            for (uint8_t dx = 0u; dx < obs->w; ++dx) {
                uint8_t x = (uint8_t)(obs->x + dx);
                uint8_t y = (uint8_t)(obs->y + dy);
                if (x < GAME_W && y < GAME_H) {
                    ctx->gray_fb[y][x] = gray;
                    ctx->layer_fb[y][x] = layer;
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

    /* Bullets: steady GRAY_HIGH */
    for (uint8_t i = 0u; i < GAME_MAX_BULLETS; ++i) {
        if (ctx->bullets[i].active != 0u && ctx->bullets[i].y < GAME_H && ctx->bullets[i].x < GAME_W) {
            ctx->gray_fb[ctx->bullets[i].y][ctx->bullets[i].x] = GRAY_HIGH;
            ctx->layer_fb[ctx->bullets[i].y][ctx->bullets[i].x] = LAYER_BULLET;
        }
    }

    /* 4-pixel fighter (* / ***): steady GRAY_HIGH, outer wings clip cleanly at x=0/7 */
    if (ctx->py >= 1u && ctx->py < GAME_H && ctx->px < GAME_W) {
        ctx->gray_fb[ctx->py - 1u][ctx->px] = GRAY_HIGH;
        ctx->layer_fb[ctx->py - 1u][ctx->px] = LAYER_PLAYER;
        ctx->gray_fb[ctx->py][ctx->px] = GRAY_HIGH;
        ctx->layer_fb[ctx->py][ctx->px] = LAYER_PLAYER;
        if (ctx->px > 0u) {
            ctx->gray_fb[ctx->py][ctx->px - 1u] = GRAY_HIGH;
            ctx->layer_fb[ctx->py][ctx->px - 1u] = LAYER_PLAYER;
        }
        if ((uint8_t)(ctx->px + 1u) < GAME_W) {
            ctx->gray_fb[ctx->py][ctx->px + 1u] = GRAY_HIGH;
            ctx->layer_fb[ctx->py][ctx->px + 1u] = LAYER_PLAYER;
        }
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
                uint8_t hp = ((arm & (uint8_t)(1u << x)) != 0u) ? 2u : 1u;
                add_obstacle(ctx, x, 0u, 1u, 1u, hp);
            }
        }
        ctx->custom_row_idx++;
        if (ctx->pending_spawns > 0u) {
            ctx->pending_spawns--;
        }
        return true;
    }

    bool endless = (ctx->level == GAME_LEVEL_ENDLESS);
    if (!endless && ctx->pending_spawns == 0u) {
        return false;
    }

    bool spawn_2x2 = false;
    if (ctx->active_cfg.obs_type == OBS_TYPE_2X2) {
        spawn_2x2 = true;
    } else if (ctx->active_cfg.obs_type == OBS_TYPE_MIX) {
        uint8_t threshold;
        if (endless) {
            uint16_t extra = (uint16_t)((ctx->hits / 2u) * 5u);
            threshold = (extra >= 30u) ? 65u : (uint8_t)(35u + extra);
        } else {
            threshold = (ctx->level == 1u) ? 35u : ((ctx->level == 2u) ? 50u : 65u);
        }
        spawn_2x2 = ((rng_next(ctx) % 100u) < threshold);
    }

    /* 1x1 obstacle = 1 HP, 2x2 obstacle = 2 HP (whole entity) */
    if (spawn_2x2) {
        uint8_t start_x = (uint8_t)(rng_next(ctx) % (GAME_W - 1u));
        for (uint8_t attempt = 0u; attempt < (GAME_W - 1u); ++attempt) {
            uint8_t x = (uint8_t)((start_x + attempt) % (GAME_W - 1u));
            if (is_rect_free(ctx, x, 0u, 2u, 2u)) {
                if (add_obstacle(ctx, x, 0u, 2u, 2u, 2u)) {
                    if (!endless) {
                        ctx->pending_spawns--;
                    }
                    ctx->spawn_cooldown_drops = 2u;
                    return true;
                }
                return false;
            }
        }
        return false;
    } else {
        uint8_t start_x = (uint8_t)(rng_next(ctx) % GAME_W);
        for (uint8_t attempt = 0u; attempt < GAME_W; ++attempt) {
            uint8_t x = (uint8_t)((start_x + attempt) % GAME_W);
            if (is_rect_free(ctx, x, 0u, 1u, 1u)) {
                if (add_obstacle(ctx, x, 0u, 1u, 1u, 1u)) {
                    if (!endless) {
                        ctx->pending_spawns--;
                    }
                    ctx->spawn_cooldown_drops = 1u;
                    return true;
                }
                return false;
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
    } else if (level_num == GAME_LEVEL_ENDLESS) {
        memset(&cfg, 0, sizeof(cfg));
        cfg.valid = 1u;
        cfg.obs_type = OBS_TYPE_MIX;
        cfg.speed_x10 = ENDLESS_START_SPEED;
        cfg.total_obs = 0u;
    } else if (level_num >= 4u && level_num <= (3u + GAME_CUSTOM_SLOTS)) {
        uint8_t slot = (uint8_t)(level_num - 4u);
        if (ctx->flash_data.levels[slot].valid == 0u) {
            ctx->empty_notice_ms = EMPTY_NOTICE_MS;
            ctx->blink_acc_ms = 0u;
            return false;
        }
        cfg = ctx->flash_data.levels[slot];
    } else {
        return false;
    }

    clear_field(ctx);
    ctx->empty_notice_ms = 0u;
    ctx->level = level_num;
    if (level_num != GAME_LEVEL_RAM_PRESET) {
        ctx->selected_level = level_num;
    }
    ctx->active_cfg = cfg;
    ctx->speed_x10 = (cfg.speed_x10 < 5u) ? 5u : ((cfg.speed_x10 > 50u) ? 50u : cfg.speed_x10);
    ctx->custom_row_idx = 0u;

    if (level_num == GAME_LEVEL_ENDLESS) {
        ctx->pending_spawns = 0u;
    } else if (cfg.obs_type == OBS_TYPE_CUSTOM) {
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

static void hit_obstacle_at(GameContext_t *ctx, uint8_t x, uint8_t y) {
    int idx = find_obstacle_at(ctx, x, y);
    if (idx < 0) {
        return;
    }
    Obstacle_t *obs = &ctx->obstacles[idx];
    if (obs->hp > 1u) {
        obs->hp--;
        return;
    }

    obs->hp = 0u;
    obs->active = 0u;
    ctx->hits++;

    /* Endless mode: speed ramps up smoothly with kill count */
    if (ctx->level == GAME_LEVEL_ENDLESS) {
        uint32_t next_spd = (uint32_t)ENDLESS_START_SPEED
                          + ((uint32_t)(ctx->hits / ENDLESS_KILLS_PER_STEP) * ENDLESS_SPEED_STEP);
        ctx->speed_x10 = (next_spd > ENDLESS_MAX_SPEED) ? ENDLESS_MAX_SPEED : (uint8_t)next_spd;
    }
}

static void spawn_single_bullet(GameContext_t *ctx, uint8_t x, uint8_t y) {
    if (x >= GAME_W || y >= GAME_H) {
        return;
    }
    ctx->bullets_fired++;
    if (find_obstacle_at(ctx, x, y) >= 0) {
        hit_obstacle_at(ctx, x, y);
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
    if (ctx->py < 2u) {
        return;
    }
    uint8_t nose_by = (uint8_t)(ctx->py - 2u);
    uint8_t wing_by = (uint8_t)(ctx->py - 1u);
    if (ctx->buff_type == BUFF_TRIPLE_SHOT) {
        if (ctx->px > 0u) {
            spawn_single_bullet(ctx, (uint8_t)(ctx->px - 1u), wing_by);
        }
        spawn_single_bullet(ctx, ctx->px, nose_by);
        if ((uint8_t)(ctx->px + 1u) < GAME_W) {
            spawn_single_bullet(ctx, (uint8_t)(ctx->px + 1u), wing_by);
        }
    } else {
        spawn_single_bullet(ctx, ctx->px, nose_by);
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
        if (find_obstacle_at(ctx, bx, by) >= 0) {
            ctx->bullets[i].active = 0u;
            hit_obstacle_at(ctx, bx, by);
        }
    }
}

static void step_obstacles_drop(GameContext_t *ctx) {
    for (uint8_t i = 0u; i < GAME_MAX_OBSTACLES; ++i) {
        if (ctx->obstacles[i].active != 0u) {
            ctx->obstacles[i].y++;
            if ((uint8_t)(ctx->obstacles[i].y + ctx->obstacles[i].h - 1u) >= (GAME_H - 1u)) {
                fail_current_level(ctx);
                return;
            }
        }
    }

    if (player_hits_any_obstacle(ctx)) {
        fail_current_level(ctx);
        return;
    }

    /* Resolve bullet overlaps caused by obstacle drop */
    for (uint8_t i = 0u; i < GAME_MAX_BULLETS; ++i) {
        if (ctx->bullets[i].active != 0u) {
            uint8_t bx = ctx->bullets[i].x;
            uint8_t by = ctx->bullets[i].y;
            if (find_obstacle_at(ctx, bx, by) >= 0) {
                ctx->bullets[i].active = 0u;
                hit_obstacle_at(ctx, bx, by);
            }
        }
    }

    /* Spawn new obstacles if due */
    if (ctx->active_cfg.obs_type == OBS_TYPE_CUSTOM) {
        spawn_obstacle_now(ctx);
    } else if (ctx->level == GAME_LEVEL_ENDLESS || ctx->pending_spawns > 0u) {
        if (ctx->spawn_cooldown_drops > 0u) {
            ctx->spawn_cooldown_drops--;
        }
        if (ctx->spawn_cooldown_drops == 0u) {
            spawn_obstacle_now(ctx);
        }
    }
}

static void check_level_clear(GameContext_t *ctx) {
    if (ctx->state != GAME_STATE_RUNNING || ctx->level == GAME_LEVEL_ENDLESS) {
        return;
    }
    if (ctx->pending_spawns > 0u || count_active_obs(ctx) > 0u) {
        return;
    }

    LevelResultCode_t code = (ctx->level == GAME_BUILTIN_LEVELS || ctx->level >= 4u)
                           ? RESULT_ALL_WIN
                           : RESULT_CLEAR;
    record_result(ctx, code);

    /* Advance home menu selection after clearing built-in levels: 1 -> 2 -> 3 -> Endless */
    if (ctx->level == 1u) {
        ctx->selected_level = 2u;
    } else if (ctx->level == 2u) {
        ctx->selected_level = 3u;
    } else if (ctx->level == 3u) {
        ctx->selected_level = GAME_LEVEL_ENDLESS;
    }

    clear_field(ctx);
    ctx->state = GAME_STATE_WIN;
    ctx->state_timer_ms = 0u;
    ctx->win_scroll_row = 0u;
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
    ctx->rl_mode = false;
    ctx->rl_action_mask = 0u;
    ctx->rl_decision_acc_ms = RL_DECISION_MS;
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
        } else if (ctx->state == GAME_STATE_WIN || ctx->state == GAME_STATE_GAMEOVER) {
            clear_field(ctx);
            ctx->state = GAME_STATE_IDLE;
        } else if (ctx->state == GAME_STATE_IDLE) {
            load_and_start_level(ctx, ctx->selected_level, NULL);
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
        if (ctx->level == GAME_LEVEL_RAM_PRESET) {
            CustomLevel_t copy = ctx->active_cfg;
            load_and_start_level(ctx, GAME_LEVEL_RAM_PRESET, &copy);
        } else {
            load_and_start_level(ctx, ctx->level, NULL);
        }
        break;

    case GAME_CMD_EXIT:
        clear_field(ctx);
        ctx->state = GAME_STATE_IDLE;
        ctx->empty_notice_ms = 0u;
        ctx->speed_x10 = k_builtin_levels[0].speed_x10;
        break;

    case GAME_CMD_LOAD_LEVEL:
        load_and_start_level(ctx, arg, NULL);
        break;

    case GAME_CMD_SET_RL_MODE:
        if (arg == 0u) {
            ctx->rl_mode = false;
        } else if (arg == 1u) {
            ctx->rl_mode = true;
        } else {
            ctx->rl_mode = !ctx->rl_mode;
        }
        ctx->rl_action_mask = 0u;
        ctx->rl_decision_acc_ms = RL_DECISION_MS;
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
            load_and_start_level(ctx, GAME_LEVEL_RAM_PRESET, &clean);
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
    } else if ((rising & KEY_BIT_RL_TOGGLE) != 0u) {
        Game_ApplyCommand(ctx, GAME_CMD_SET_RL_MODE, 2u);
    }
}

void Game_Tick(GameContext_t *ctx, uint32_t dt_ms, uint16_t hw_key_mask, uint8_t pc_key_mask) {
    if (ctx == NULL) {
        return;
    }

    ctx->blink_acc_ms += dt_ms;
    handle_hw_control_edges(ctx, hw_key_mask);

    uint8_t combined_act = (uint8_t)((hw_key_mask | pc_key_mask) & 0x1Fu);
    uint8_t act_rising = (uint8_t)(combined_act & (uint8_t)(~ctx->prev_move_mask));

    if (ctx->state == GAME_STATE_IDLE) {
        if (ctx->empty_notice_ms > 0u) {
            ctx->empty_notice_ms = (dt_ms >= ctx->empty_notice_ms)
                                 ? 0u
                                 : (uint16_t)(ctx->empty_notice_ms - dt_ms);
        }
        /* Left/Right (or Up/Down) cycles menu: 1 -> 2 -> 3 -> Endless -> C1 -> C2 -> C3 */
        if ((act_rising & (KEY_BIT_RIGHT | KEY_BIT_DOWN)) != 0u) {
            uint8_t idx = (uint8_t)((menu_index_of(ctx->selected_level) + 1u) % MENU_ITEM_COUNT);
            ctx->selected_level = k_menu_levels[idx];
            ctx->empty_notice_ms = 0u;
        } else if ((act_rising & (KEY_BIT_LEFT | KEY_BIT_UP)) != 0u) {
            uint8_t idx = (uint8_t)((menu_index_of(ctx->selected_level) + MENU_ITEM_COUNT - 1u) % MENU_ITEM_COUNT);
            ctx->selected_level = k_menu_levels[idx];
            ctx->empty_notice_ms = 0u;
        } else if ((act_rising & KEY_BIT_FIRE) != 0u) {
            load_and_start_level(ctx, ctx->selected_level, NULL);
        }
        ctx->prev_move_mask = combined_act;
        render_frame(ctx);
        return;
    }

    if (ctx->state == GAME_STATE_WIN) {
        ctx->state_timer_ms += dt_ms;
        ctx->win_scroll_row = (uint8_t)((ctx->state_timer_ms / WIN_SCROLL_STEP_MS) % WIN_BANNER_ROWS);
        ctx->prev_move_mask = combined_act;
        if (ctx->state_timer_ms >= WIN_DISPLAY_MS) {
            Game_ApplyCommand(ctx, GAME_CMD_EXIT, 0u);
        } else {
            render_frame(ctx);
        }
        return;
    }

    if (ctx->state == GAME_STATE_GAMEOVER) {
        ctx->state_timer_ms += dt_ms;
        ctx->prev_move_mask = combined_act;
        if (ctx->state_timer_ms >= GAMEOVER_DISPLAY_MS) {
            Game_ApplyCommand(ctx, GAME_CMD_EXIT, 0u);
        } else {
            render_frame(ctx);
        }
        return;
    }

    if (ctx->state != GAME_STATE_RUNNING) {
        ctx->prev_move_mask = combined_act;
        render_frame(ctx);
        return;
    }

    ctx->elapsed_ms += dt_ms;

    if (ctx->rl_mode) {
        ctx->rl_decision_acc_ms = (uint16_t)(ctx->rl_decision_acc_ms + dt_ms);
        if (ctx->rl_decision_acc_ms >= RL_DECISION_MS) {
            ctx->rl_decision_acc_ms = 0u;
            ctx->rl_action_mask = RL_SelectAction(ctx);
        }
        combined_act = (uint8_t)(ctx->rl_action_mask & 0x1Fu);
    }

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
    uint8_t move_mask = (uint8_t)(combined_act & 0x0Fu);
    uint8_t prev_move = (uint8_t)(ctx->prev_move_mask & 0x0Fu);
    bool fire_held = (combined_act & KEY_BIT_FIRE) != 0u;

    if (move_mask == 0u) {
        ctx->move_repeat_ms = 0u;
    } else {
        bool trigger_move = (move_mask != prev_move);
        if (!trigger_move) {
            if (dt_ms >= ctx->move_repeat_ms) {
                trigger_move = true;
            } else {
                ctx->move_repeat_ms -= dt_ms;
            }
        }
        if (trigger_move) {
            if ((move_mask & KEY_BIT_LEFT) != 0u && ctx->px > PLAYER_MIN_X) {
                ctx->px--;
            }
            if ((move_mask & KEY_BIT_RIGHT) != 0u && ctx->px < PLAYER_MAX_X) {
                ctx->px++;
            }
            if ((move_mask & KEY_BIT_UP) != 0u && ctx->py > PLAYER_MIN_Y) {
                ctx->py--;
            }
            if ((move_mask & KEY_BIT_DOWN) != 0u && ctx->py + 1u < GAME_H) {
                ctx->py++;
            }
            ctx->move_repeat_ms = MOVE_REPEAT_MS;

            if (player_hits_any_obstacle(ctx)) {
                fail_current_level(ctx);
                ctx->prev_move_mask = combined_act;
                render_frame(ctx);
                return;
            }
            if (ctx->powerup.active != 0u && player_occupies(ctx, ctx->powerup.x, ctx->powerup.y)) {
                collect_powerup(ctx);
            }
        }
    }
    ctx->prev_move_mask = combined_act;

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

    /* Power-up periodic spawn from top (y=0) & fast downward movement */
    if (ctx->powerup.active != 0u) {
        ctx->powerup_acc_ms += dt_ms;
        while (ctx->powerup_acc_ms >= POWERUP_STEP_MS) {
            ctx->powerup_acc_ms -= POWERUP_STEP_MS;
            ctx->powerup.y++;
            if (ctx->powerup.y >= GAME_H) {
                ctx->powerup.active = 0u;
                break;
            }
            if (player_occupies(ctx, ctx->powerup.x, ctx->powerup.y)) {
                collect_powerup(ctx);
                break;
            }
        }
    } else {
        ctx->powerup_acc_ms = 0u;
        ctx->powerup_spawn_acc_ms += dt_ms;
        if (ctx->powerup_spawn_acc_ms >= POWERUP_SPAWN_CHECK_MS) {
            ctx->powerup_spawn_acc_ms = 0u;
            if ((rng_next(ctx) % 100u) < 60u) {
                ctx->powerup.x = (uint8_t)(rng_next(ctx) % GAME_W);
                ctx->powerup.y = 0u;
                ctx->powerup.active = 1u;
            }
        }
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

static void get_menu_level_preview(const GameContext_t *ctx, uint8_t level_num,
                                   uint8_t *out_speed_x10, uint16_t *out_obs_count) {
    if (level_num >= 1u && level_num <= GAME_BUILTIN_LEVELS) {
        *out_speed_x10 = k_builtin_levels[level_num - 1u].speed_x10;
        *out_obs_count = k_builtin_levels[level_num - 1u].total_obs;
        return;
    }
    if (level_num == GAME_LEVEL_ENDLESS) {
        *out_speed_x10 = ENDLESS_START_SPEED;
        *out_obs_count = 0u;
        return;
    }
    if (level_num >= 4u && level_num <= (3u + GAME_CUSTOM_SLOTS)) {
        const CustomLevel_t *lv = &ctx->flash_data.levels[level_num - 4u];
        if (lv->valid == 0u) {
            *out_speed_x10 = 0u;
            *out_obs_count = 0u;
            return;
        }
        *out_speed_x10 = lv->speed_x10;
        if (lv->obs_type == OBS_TYPE_CUSTOM) {
            uint16_t pixels = 0u;
            for (uint8_t r = 0u; r < 8u; ++r) {
                for (uint8_t x = 0u; x < GAME_W; ++x) {
                    if ((lv->pattern_rows[r] & (uint8_t)(1u << x)) != 0u) {
                        ++pixels;
                    }
                }
            }
            *out_obs_count = pixels;
        } else {
            *out_obs_count = lv->total_obs;
        }
        return;
    }
    *out_speed_x10 = 0u;
    *out_obs_count = 0u;
}

void Game_BuildStatePayload(const GameContext_t *ctx, uint8_t out_buf[PROTO_STATE_PAYLOAD_LEN]) {
    if (ctx == NULL || out_buf == NULL) {
        return;
    }
    memset(out_buf, 0, PROTO_STATE_PAYLOAD_LEN);

    uint8_t disp_level = (ctx->state == GAME_STATE_IDLE) ? ctx->selected_level : ctx->level;
    uint8_t disp_speed = ctx->speed_x10;
    uint16_t rem = count_remaining_obs(ctx);
    if (ctx->state == GAME_STATE_IDLE) {
        get_menu_level_preview(ctx, ctx->selected_level, &disp_speed, &rem);
    }

    uint8_t flags = 0u;
    if (ctx->flash_dirty) {
        flags |= STATE_FLAG_FLASH_DIRTY;
    }
    if (ctx->empty_notice_ms > 0u) {
        flags |= STATE_FLAG_SLOT_EMPTY;
    }
    if (ctx->rl_mode) {
        flags |= STATE_FLAG_RL_MODE;
    }

    out_buf[0] = (uint8_t)ctx->state;
    out_buf[1] = disp_level;
    out_buf[2] = disp_speed;
    out_buf[3] = (rem > 255u) ? 255u : (uint8_t)rem;
    out_buf[4] = (uint8_t)ctx->buff_type;
    put_u16_le(&out_buf[5], ctx->buff_remain_ms);
    put_u32_le(&out_buf[7], ctx->elapsed_ms);
    put_u16_le(&out_buf[11], ctx->bullets_fired);
    put_u16_le(&out_buf[13], ctx->hits);
    out_buf[15] = flags;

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
