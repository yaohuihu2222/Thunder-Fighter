#include "../app/game.h"
#include "../app/protocol.h"
#include "../app/rl_policy.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    uint8_t  last_frame[PROTO_MAX_FRAME_LEN];
    uint16_t last_len;
    uint32_t tx_count;
} MockTx_t;

static void mock_tx_cb(const uint8_t *frame, uint16_t len, void *user_data) {
    MockTx_t *m = (MockTx_t *)user_data;
    assert(len <= sizeof(m->last_frame));
    memcpy(m->last_frame, frame, len);
    m->last_len = len;
    m->tx_count++;
}

static void test_crc_vectors(void) {
    const uint8_t msg[9] = { '1','2','3','4','5','6','7','8','9' };
    assert(Proto_Crc16(msg, 9u) == 0x29B1u);
    assert(Proto_Crc32(msg, 9u) == 0xCBF43926u);
}

static void test_protocol_key_timeout_and_bad_crc(void) {
    GameContext_t game;
    ProtoParser_t proto;
    MockTx_t tx = {0};

    Game_Init(&game, 42u);
    Proto_Init(&proto);

    uint8_t key_payload[1] = { (uint8_t)(KEY_BIT_LEFT | KEY_BIT_FIRE) };
    uint8_t frame[32];
    uint16_t flen = Proto_PackFrame(PROTO_TYPE_KEY_MASK, 1u, key_payload, 1u, frame, sizeof(frame));
    assert(flen == 8u);

    uint8_t garbage[3] = { 0x00u, 0xAAu, 0x11u };
    Proto_FeedBytes(&proto, garbage, 3u, 100u, &game, mock_tx_cb, &tx);
    Proto_FeedBytes(&proto, frame, 4u, 100u, &game, mock_tx_cb, &tx);
    Proto_FeedBytes(&proto, frame + 4u, (uint16_t)(flen - 4u), 100u, &game, mock_tx_cb, &tx);
    assert(Proto_GetPcKeyMask(&proto) == (KEY_BIT_LEFT | KEY_BIT_FIRE));

    uint8_t bad_payload[1] = { KEY_BIT_RIGHT };
    uint16_t bad_len = Proto_PackFrame(PROTO_TYPE_KEY_MASK, 2u, bad_payload, 1u, frame, sizeof(frame));
    frame[bad_len - 1u] ^= 0xFFu;
    Proto_FeedBytes(&proto, frame, bad_len, 150u, &game, mock_tx_cb, &tx);
    assert(Proto_GetPcKeyMask(&proto) == (KEY_BIT_LEFT | KEY_BIT_FIRE));

    Proto_TickTimeout(&proto, 349u);
    assert(Proto_GetPcKeyMask(&proto) == (KEY_BIT_LEFT | KEY_BIT_FIRE));
    Proto_TickTimeout(&proto, 350u);
    assert(Proto_GetPcKeyMask(&proto) == 0u);
}

static void test_home_menu_and_unset_custom_notice(void) {
    GameContext_t game;
    Game_Init(&game, 10u);
    assert(game.state == GAME_STATE_IDLE);
    assert(game.selected_level == 1u);

    /* Verify live speed & obstacle count preview while browsing home menu */
    uint8_t state_buf[PROTO_STATE_PAYLOAD_LEN];
    Game_BuildStatePayload(&game, state_buf);
    assert(state_buf[1] == 1u && state_buf[2] == 10u && state_buf[3] == 15u);

    /* Cycle right: 1 -> 2 -> 3 -> Endless(8) -> C1(4) */
    const uint8_t expected_lv[4]  = { 2u, 3u, GAME_LEVEL_ENDLESS, 4u };
    const uint8_t expected_spd[4] = { 15u, 20u, 10u, 0u };
    const uint8_t expected_obs[4] = { 21u, 27u, 0u, 0u };
    for (int i = 0; i < 4; ++i) {
        Game_Tick(&game, 20u, 0u, KEY_BIT_RIGHT);
        Game_Tick(&game, 20u, 0u, 0u);
        assert(game.selected_level == expected_lv[i]);
        Game_BuildStatePayload(&game, state_buf);
        assert(state_buf[1] == expected_lv[i]);
        assert(state_buf[2] == expected_spd[i]);
        assert(state_buf[3] == expected_obs[i]);
    }

    /* Try starting unset C1 -> stays IDLE and sets empty_notice_ms + STATE_FLAG_SLOT_EMPTY */
    Game_Tick(&game, 20u, 0u, KEY_BIT_FIRE);
    assert(game.state == GAME_STATE_IDLE);
    assert(game.empty_notice_ms > 0u);

    Game_BuildStatePayload(&game, state_buf);
    assert((state_buf[15] & STATE_FLAG_SLOT_EMPTY) != 0u);

    /* Notice clears after 1000 ms */
    Game_Tick(&game, 1000u, 0u, 0u);
    assert(game.empty_notice_ms == 0u);

    /* Cycle left back to Endless(8) and start with FIRE */
    Game_Tick(&game, 20u, 0u, KEY_BIT_LEFT);
    Game_Tick(&game, 20u, 0u, 0u);
    assert(game.selected_level == GAME_LEVEL_ENDLESS);
    Game_Tick(&game, 20u, 0u, KEY_BIT_FIRE);
    assert(game.state == GAME_STATE_RUNNING && game.level == GAME_LEVEL_ENDLESS);
}

static void test_fighter_shape_and_unified_grayscale(void) {
    GameContext_t game;
    Game_Init(&game, 100u);
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);

    memset(game.obstacles, 0, sizeof(game.obstacles));
    game.pending_spawns = 5u;
    game.obstacles[0] = (Obstacle_t){ 3u, 8u, 2u, 2u, 2u, 2u, 1u };
    game.obstacles[1] = (Obstacle_t){ 6u, 10u, 1u, 1u, 1u, 1u, 1u };

    Game_Tick(&game, 10u, 0u, 0u);
    /* Fighter 4-pixel shape (* / ***) at px=3, py=15 all GRAY_HIGH(3) */
    assert(game.gray_fb[14][3] == 3u && game.layer_fb[14][3] == LAYER_PLAYER);
    assert(game.gray_fb[15][2] == 3u && game.gray_fb[15][3] == 3u && game.gray_fb[15][4] == 3u);
    /* Both 1x1 and full 2x2 use unified GRAY_MID(2) */
    assert(game.gray_fb[8][3] == 2u && game.gray_fb[9][4] == 2u);
    assert(game.gray_fb[10][6] == 2u);

    /* Shot 1 from nose (3,13) hits (3,9) -> whole 2x2 drops to 1 HP (damaged slow blink) */
    Game_Tick(&game, 10u, 0u, KEY_BIT_FIRE);
    for (int i = 0; i < 6; ++i) {
        Game_Tick(&game, 60u, 0u, 0u);
    }
    assert(game.obstacles[0].active == 1u && game.obstacles[0].hp == 1u);
    assert(game.layer_fb[8][3] == LAYER_OBS_ARMOR_DAMAGED);
    assert(game.layer_fb[9][4] == LAYER_OBS_ARMOR_DAMAGED);

    /* Move right to x=4 and shoot -> whole 2x2 destroyed */
    Game_Tick(&game, 10u, 0u, (uint8_t)(KEY_BIT_RIGHT | KEY_BIT_FIRE));
    assert(game.px == 4u);
    for (int i = 0; i < 6; ++i) {
        Game_Tick(&game, 60u, 0u, 0u);
    }
    assert(game.obstacles[0].active == 0u);
    assert(game.hits == 1u);
}

static void test_edge_shooting_and_top_powerup(void) {
    GameContext_t game;
    Game_Init(&game, 200u);
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);
    game.pending_spawns = 50u;

    /* Fighter nose can reach full width 0..7 with wings cleanly clipped at screen edges */
    for (int i = 0; i < 8; ++i) {
        memset(game.obstacles, 0, sizeof(game.obstacles));
        Game_Tick(&game, 150u, 0u, KEY_BIT_RIGHT);
    }
    assert(game.px == 7u);
    assert(game.layer_fb[14][7] == LAYER_PLAYER && game.layer_fb[15][6] == LAYER_PLAYER && game.layer_fb[15][7] == LAYER_PLAYER);

    for (int i = 0; i < 10; ++i) {
        memset(game.obstacles, 0, sizeof(game.obstacles));
        Game_Tick(&game, 150u, 0u, KEY_BIT_LEFT);
    }
    assert(game.px == 0u);
    assert(game.layer_fb[14][0] == LAYER_PLAYER && game.layer_fb[15][0] == LAYER_PLAYER && game.layer_fb[15][1] == LAYER_PLAYER);

    /* Shoot edge 1x1 obstacle at x=0 */
    memset(game.obstacles, 0, sizeof(game.obstacles));
    game.obstacles[0] = (Obstacle_t){ 0u, 8u, 1u, 1u, 1u, 1u, 1u };
    game.drop_acc_ms = 0u;
    game.fire_cd_ms = 0u;
    uint16_t hits_before = game.hits;
    Game_Tick(&game, 10u, 0u, KEY_BIT_FIRE);
    for (int i = 0; i < 8; ++i) {
        Game_Tick(&game, 60u, 0u, 0u);
    }
    assert(game.obstacles[0].active == 0u && game.hits == hits_before + 1u);

    /* Power-up spawns from top (y=0) periodically and drops fast (180 ms/row) */
    game.powerup.active = 0u;
    game.powerup_spawn_acc_ms = 0u;
    bool spawned_from_top = false;
    for (int step = 0; step < 30; ++step) {
        memset(game.obstacles, 0, sizeof(game.obstacles));
        game.pending_spawns = 50u;
        Game_Tick(&game, 500u, 0u, 0u);
        if (game.powerup.active != 0u) {
            spawned_from_top = true;
            uint8_t y0 = game.powerup.y;
            Game_Tick(&game, 180u, 0u, 0u);
            assert(game.powerup.active == 0u || game.powerup.y >= y0 + 1u);
            break;
        }
    }
    assert(spawned_from_top);
}

static void test_endless_mode_speed_ramp(void) {
    GameContext_t game;
    Game_Init(&game, 55u);
    Game_ApplyCommand(&game, GAME_CMD_LOAD_LEVEL, GAME_LEVEL_ENDLESS);
    assert(game.state == GAME_STATE_RUNNING && game.level == GAME_LEVEL_ENDLESS);
    assert(game.speed_x10 == 10u);

    /* Place 6 single-HP obstacles in column x=3 and shoot them down */
    memset(game.obstacles, 0, sizeof(game.obstacles));
    for (uint8_t i = 0u; i < 6u; ++i) {
        game.obstacles[i] = (Obstacle_t){ 3u, (uint8_t)(6u + i), 1u, 1u, 1u, 1u, 1u };
    }
    game.px = 3u;
    game.py = 15u;

    for (int shot = 0; shot < 6; ++shot) {
        game.fire_cd_ms = 0u;
        Game_Tick(&game, 10u, 0u, KEY_BIT_FIRE);
        for (int s = 0; s < 8; ++s) {
            Game_Tick(&game, 60u, 0u, 0u);
        }
    }
    assert(game.hits >= 6u);
    assert(game.speed_x10 >= 14u); /* +0.2 row/s per 3 kills -> 1.4+ row/s */
    assert(game.state == GAME_STATE_RUNNING); /* Endless does not end on clear */
}

static void test_scrolling_win_and_flash(void) {
    GameContext_t game;
    ProtoParser_t proto;
    MockTx_t tx = {0};
    LevelResult_t res;

    Game_Init(&game, 9u);
    Proto_Init(&proto);
    /* Clear levels 1 -> 2 -> 3: each shows WIN then returns to IDLE pointing at next item (2 -> 3 -> Endless) */
    const uint8_t next_sel[3] = { 2u, 3u, GAME_LEVEL_ENDLESS };
    for (uint8_t lv = 1u; lv <= 3u; ++lv) {
        Game_ApplyCommand(&game, GAME_CMD_START, 0u);
        assert(game.state == GAME_STATE_RUNNING && game.level == lv);
        memset(game.obstacles, 0, sizeof(game.obstacles));
        game.pending_spawns = 0u;
        Game_Tick(&game, 100u, 0u, 0u);
        assert(Game_PopLevelResult(&game, &res));
        assert(res.level == lv);
        assert(game.state == GAME_STATE_WIN);

        if (lv == 1u) {
            uint8_t row0 = game.win_scroll_row;
            Game_Tick(&game, 240u, 0u, 0u);
            assert(game.win_scroll_row != row0);
            Game_Tick(&game, 3400u, 0u, 0u);
        } else {
            Game_Tick(&game, 3600u, 0u, 0u);
        }
        assert(game.state == GAME_STATE_IDLE);
        assert(game.selected_level == next_sel[lv - 1u]);
    }
    assert(Game_ConsumeFlashDirty(&game));

    /* Fail in Endless -> returns to IDLE still selecting Endless */
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);
    assert(game.level == GAME_LEVEL_ENDLESS);
    memset(game.obstacles, 0, sizeof(game.obstacles));
    game.obstacles[0] = (Obstacle_t){ 0u, 14u, 1u, 1u, 1u, 1u, 1u };
    game.drop_acc_ms = 990u;
    Game_Tick(&game, 20u, 0u, 0u);
    assert(game.state == GAME_STATE_GAMEOVER);
    Game_Tick(&game, 2000u, 0u, 0u);
    assert(game.state == GAME_STATE_IDLE && game.selected_level == GAME_LEVEL_ENDLESS);

    /* Save custom C1 via 0x03 -> clear C1 -> WIN -> returns to IDLE still on C1 (4) */
    uint8_t cfg_payload[PROTO_LEVEL_PAYLOAD_LEN];
    memset(cfg_payload, 0, sizeof(cfg_payload));
    cfg_payload[0] = 0x80u | 0u;
    cfg_payload[1] = 1u;
    cfg_payload[2] = OBS_TYPE_CUSTOM;
    cfg_payload[3] = 15u;
    cfg_payload[5 + 7] = 0x3Cu;
    cfg_payload[13 + 7] = 0x18u;

    uint8_t frame[64];
    uint16_t flen = Proto_PackFrame(PROTO_TYPE_LEVEL_CFG, 7u, cfg_payload, PROTO_LEVEL_PAYLOAD_LEN,
                                    frame, sizeof(frame));
    Proto_FeedBytes(&proto, frame, flen, 1000u, &game, mock_tx_cb, &tx);
    assert(game.state == GAME_STATE_RUNNING && game.level == 4u);
    memset(game.obstacles, 0, sizeof(game.obstacles));
    game.pending_spawns = 0u;
    Game_Tick(&game, 100u, 0u, 0u);
    assert(game.state == GAME_STATE_WIN);
    Game_Tick(&game, 3600u, 0u, 0u);
    assert(game.state == GAME_STATE_IDLE && game.selected_level == 4u);

    uint8_t flash_raw[FLASH_DATA_SIZE];
    Game_ExportFlashData(&game, flash_raw);
    GameContext_t rebooted;
    Game_Init(&rebooted, 777u);
    Game_LoadFlashData(&rebooted, flash_raw);
    assert(rebooted.flash_data.levels[0].valid == 1u);
    assert(rebooted.flash_data.levels[0].pattern_rows[7] == 0x3Cu);
}

static void test_rl_mode_switching_and_policy(void) {
    GameContext_t game;
    ProtoParser_t proto;
    MockTx_t tx = {0};

    Game_Init(&game, 123u);
    Proto_Init(&proto);
    assert(game.rl_mode == false);

    /* Switch RL mode via 0xAA55 PROTO_TYPE_CMD (GAME_CMD_SET_RL_MODE) */
    uint8_t cmd_on[2] = { GAME_CMD_SET_RL_MODE, 1u };
    uint8_t frame[32];
    uint16_t flen = Proto_PackFrame(PROTO_TYPE_CMD, 5u, cmd_on, 2u, frame, sizeof(frame));
    Proto_FeedBytes(&proto, frame, flen, 100u, &game, mock_tx_cb, &tx);
    assert(tx.tx_count == 1u);
    assert(tx.last_frame[2] == PROTO_TYPE_ACK);
    assert(tx.last_frame[5 + 2] == PROTO_ACK_OK);
    assert(game.rl_mode == true);

    /* Idle menu bottom-right indicator pixel (7, 15) and STATE_FLAG_RL_MODE */
    uint8_t state_buf[PROTO_STATE_PAYLOAD_LEN];
    Game_BuildStatePayload(&game, state_buf);
    assert((state_buf[15] & STATE_FLAG_RL_MODE) != 0u);
    assert(game.gray_fb[15][7] > 0u);

    /* Start Level 1: manual directional/fire inputs are ignored while RL is active */
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);
    assert(game.state == GAME_STATE_RUNNING);
    uint8_t init_px = game.px;
    game.rl_decision_acc_ms = 0u;
    game.rl_action_mask = 0u;
    Game_Tick(&game, 20u, 0u, (uint8_t)(KEY_BIT_LEFT | KEY_BIT_FIRE));
    assert(game.px == init_px);
    assert(game.bullets_fired == 0u);

    /* Control keys (PAUSE, RL_TOGGLE) still work in RL mode */
    Game_Tick(&game, 20u, KEY_BIT_PAUSE, 0u);
    assert(game.state == GAME_STATE_PAUSED);
    Game_Tick(&game, 20u, 0u, 0u);
    Game_Tick(&game, 20u, KEY_BIT_PAUSE, 0u);
    assert(game.state == GAME_STATE_RUNNING);

    /* Physical * key (KEY_BIT_RL_TOGGLE) toggles RL off -> manual input immediately works */
    Game_Tick(&game, 20u, KEY_BIT_RL_TOGGLE, 0u);
    assert(game.rl_mode == false);
    Game_Tick(&game, 20u, 0u, (uint8_t)(KEY_BIT_LEFT | KEY_BIT_FIRE));
    assert(game.px == (uint8_t)(init_px - 1u));
    assert(game.bullets_fired >= 1u);

    /* Feature extraction bounds & action mask validity */
    int8_t feat[RL_OBS_DIM];
    RL_ExtractFeatures(&game, feat);
    for (uint8_t i = 0u; i < RL_OBS_DIM; ++i) {
        assert(feat[i] >= -127 && feat[i] <= 127);
    }
    uint8_t mask = RL_SelectAction(&game);
    assert((mask & (uint8_t)(~0x1Fu)) == 0u);
}

int main(void) {
    test_crc_vectors();
    test_protocol_key_timeout_and_bad_crc();
    test_home_menu_and_unset_custom_notice();
    test_fighter_shape_and_unified_grayscale();
    test_edge_shooting_and_top_powerup();
    test_endless_mode_speed_ramp();
    test_scrolling_win_and_flash();
    test_rl_mode_switching_and_policy();
    printf("ALL APP TESTS PASSED!\n");
    return 0;
}
