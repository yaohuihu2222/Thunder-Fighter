#ifndef APP_GAME_H
#define APP_GAME_H

#include "types.h"

#define GAME_MAX_OBSTACLES 64u

typedef struct {
    uint8_t x;
    uint8_t y;
    uint8_t w;
    uint8_t h;
    uint8_t hp;
    uint8_t max_hp;
    uint8_t active;
} Obstacle_t;

typedef struct {
    uint8_t x;
    uint8_t y;
    uint8_t active;
} Bullet_t;

typedef struct {
    uint8_t x;
    uint8_t y;
    uint8_t active;
} PowerUp_t;

typedef struct {
    GameState_t state;
    uint8_t     level;          /* 1..3 built-in, 4..6 custom slots 0..2, 7 RAM preset, 8 endless */
    uint8_t     selected_level; /* Menu selection: 1, 2, 3, 8(endless), 4(C1), 5(C2), 6(C3) */
    uint8_t     speed_x10;
    uint16_t    empty_notice_ms;/* Non-zero while showing "NO" prompt for unset C1~C3 */
    uint8_t     win_scroll_row; /* Vertical scroll offset for WIN banner */

    uint8_t     px;
    uint8_t     py;

    Obstacle_t  obstacles[GAME_MAX_OBSTACLES];
    Bullet_t    bullets[GAME_MAX_BULLETS];
    PowerUp_t   powerup;

    CustomLevel_t active_cfg;
    uint8_t       pending_spawns;
    uint8_t       custom_row_idx;
    uint8_t       spawn_cooldown_drops;

    GameBuff_t  buff_type;
    uint16_t    buff_remain_ms;

    uint32_t    elapsed_ms;
    uint16_t    bullets_fired;
    uint16_t    hits;

    uint32_t    drop_acc_ms;
    uint32_t    bullet_acc_ms;
    uint32_t    powerup_acc_ms;
    uint32_t    powerup_spawn_acc_ms;
    uint32_t    move_repeat_ms;
    uint32_t    fire_cd_ms;
    uint32_t    state_timer_ms;
    uint32_t    blink_acc_ms;

    uint16_t    prev_hw_keys;
    uint8_t     prev_move_mask;
    uint32_t    rng_state;

    uint8_t     gray_fb[GAME_H][GAME_W];
    uint8_t     layer_fb[GAME_H][GAME_W];

    FlashData_t   flash_data;
    bool          flash_dirty;

    bool          has_pending_result;
    LevelResult_t pending_result;

    bool          rl_mode;
    uint8_t       rl_action_mask;
    uint16_t      rl_decision_acc_ms;
} GameContext_t;

void Game_Init(GameContext_t *ctx, uint32_t rand_seed);
void Game_LoadFlashData(GameContext_t *ctx, const uint8_t raw_buf[FLASH_DATA_SIZE]);
void Game_ExportFlashData(const GameContext_t *ctx, uint8_t raw_buf[FLASH_DATA_SIZE]);
bool Game_ConsumeFlashDirty(GameContext_t *ctx);

void Game_ApplyCommand(GameContext_t *ctx, uint8_t cmd, uint8_t arg);
bool Game_ApplyLevelConfig(GameContext_t *ctx, uint8_t slot_action, const CustomLevel_t *cfg);

void Game_Tick(GameContext_t *ctx, uint32_t dt_ms, uint16_t hw_key_mask, uint8_t pc_key_mask);

const uint8_t (*Game_GetGrayBuffer(const GameContext_t *ctx))[GAME_W];
void Game_BuildStatePayload(const GameContext_t *ctx, uint8_t out_buf[PROTO_STATE_PAYLOAD_LEN]);
bool Game_PopLevelResult(GameContext_t *ctx, LevelResult_t *out_res);

#endif /* APP_GAME_H */
