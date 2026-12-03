#include "../app/game.h"
#include "../app/protocol.h"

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

    /* Prefix with garbage and feed split chunks */
    uint8_t garbage[3] = { 0x00u, 0xAAu, 0x11u };
    Proto_FeedBytes(&proto, garbage, 3u, 100u, &game, mock_tx_cb, &tx);
    Proto_FeedBytes(&proto, frame, 4u, 100u, &game, mock_tx_cb, &tx);
    Proto_FeedBytes(&proto, frame + 4u, (uint16_t)(flen - 4u), 100u, &game, mock_tx_cb, &tx);
    assert(Proto_GetPcKeyMask(&proto) == (KEY_BIT_LEFT | KEY_BIT_FIRE));

    /* Corrupt CRC frame must be ignored */
    uint8_t bad_payload[1] = { KEY_BIT_RIGHT };
    uint16_t bad_len = Proto_PackFrame(PROTO_TYPE_KEY_MASK, 2u, bad_payload, 1u, frame, sizeof(frame));
    frame[bad_len - 1u] ^= 0xFFu;
    Proto_FeedBytes(&proto, frame, bad_len, 150u, &game, mock_tx_cb, &tx);
    assert(Proto_GetPcKeyMask(&proto) == (KEY_BIT_LEFT | KEY_BIT_FIRE));

    /* Timeout watchdog clears at >= 250ms */
    Proto_TickTimeout(&proto, 349u);
    assert(Proto_GetPcKeyMask(&proto) == (KEY_BIT_LEFT | KEY_BIT_FIRE));
    Proto_TickTimeout(&proto, 350u);
    assert(Proto_GetPcKeyMask(&proto) == 0u);

    /* Unsigned wrap-around test */
    uint16_t wrap_len = Proto_PackFrame(PROTO_TYPE_KEY_MASK, 3u, key_payload, 1u, frame, sizeof(frame));
    Proto_FeedBytes(&proto, frame, wrap_len, 0xFFFFFFF0u, &game, mock_tx_cb, &tx);
    Proto_TickTimeout(&proto, 0x00000010u);
    assert(Proto_GetPcKeyMask(&proto) != 0u);
    Proto_TickTimeout(&proto, 0x00000100u);
    assert(Proto_GetPcKeyMask(&proto) == 0u);
}

static void test_movement_armor_and_grayscale(void) {
    GameContext_t game;
    Game_Init(&game, 100u);
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);
    assert(game.state == GAME_STATE_RUNNING);

    /* Clear spawned obstacles and place controlled normal + armored cells */
    memset(game.obs_hp, 0, sizeof(game.obs_hp));
    memset(game.obs_damaged, 0, sizeof(game.obs_damaged));
    game.pending_spawns = 5u;
    game.obs_hp[10][3] = 2u; /* Armored obstacle directly above start x=3 */
    game.obs_hp[10][4] = 1u; /* Normal obstacle at x=4 */

    Game_Tick(&game, 10u, 0u, 0u);
    assert(game.gray_fb[10][3] == 3u && game.layer_fb[10][3] == LAYER_OBS_ARMOR_FULL);
    assert(game.gray_fb[10][4] == 2u && game.layer_fb[10][4] == LAYER_OBS_NORMAL);
    assert(game.gray_fb[15][3] == 3u && game.layer_fb[15][3] == LAYER_PLAYER);

    /* Fire first shot at armored cell (3,10) */
    Game_Tick(&game, 10u, 0u, KEY_BIT_FIRE);
    assert(game.bullets_fired == 1u);
    for (int i = 0; i < 6; ++i) {
        Game_Tick(&game, 60u, 0u, 0u);
    }
    assert(game.obs_hp[10][3] == 1u);
    assert(game.obs_damaged[10][3] == 1u);
    assert(game.layer_fb[10][3] == LAYER_OBS_ARMOR_DAMAGED);
    assert(game.hits == 0u);

    /* Fire second shot to destroy armored cell */
    Game_Tick(&game, 10u, 0u, KEY_BIT_FIRE);
    for (int i = 0; i < 6; ++i) {
        Game_Tick(&game, 60u, 0u, 0u);
    }
    assert(game.obs_hp[10][3] == 0u);
    assert(game.hits == 1u);

    /* 4-way movement bounds check */
    uint8_t prev_x = game.px;
    uint8_t prev_y = game.py;
    Game_Tick(&game, 10u, 0u, (uint8_t)(KEY_BIT_RIGHT | KEY_BIT_UP));
    assert(game.px == prev_x + 1u);
    assert(game.py == prev_y - 1u);
}

static void test_powerup_and_pause_restart_exit(void) {
    GameContext_t game;
    Game_Init(&game, 77u);
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);
    memset(game.obs_hp, 0, sizeof(game.obs_hp));
    game.pending_spawns = 5u;

    /* Pause freezes elapsed time */
    Game_Tick(&game, 100u, 0u, 0u);
    uint32_t t_before = game.elapsed_ms;
    Game_ApplyCommand(&game, GAME_CMD_PAUSE_TOGGLE, 0u);
    assert(game.state == GAME_STATE_PAUSED);
    Game_Tick(&game, 500u, 0u, KEY_BIT_LEFT);
    assert(game.elapsed_ms == t_before);
    Game_ApplyCommand(&game, GAME_CMD_PAUSE_TOGGLE, 0u);
    assert(game.state == GAME_STATE_RUNNING);

    /* Place power-up right next to player and pick it up */
    game.powerup.active = 1u;
    game.powerup.x = (uint8_t)(game.px + 1u);
    game.powerup.y = game.py;
    Game_Tick(&game, 10u, 0u, KEY_BIT_RIGHT);
    assert(game.powerup.active == 0u);
    assert(game.buff_type == BUFF_TRIPLE_SHOT || game.buff_type == BUFF_RAPID_FIRE);
    assert(game.buff_remain_ms == 6000u);

    /* Force triple-shot verification */
    game.buff_type = BUFF_TRIPLE_SHOT;
    game.fire_cd_ms = 0u;
    uint16_t b_before = game.bullets_fired;
    Game_Tick(&game, 10u, 0u, KEY_BIT_FIRE);
    assert(game.bullets_fired == b_before + 3u);

    /* Buff expiration */
    Game_Tick(&game, 6000u, 0u, 0u);
    assert(game.buff_type == BUFF_NONE);

    /* Exit returns to IDLE cleanly */
    Game_ApplyCommand(&game, GAME_CMD_EXIT, 0u);
    assert(game.state == GAME_STATE_IDLE);
}

static void test_gameover_and_3level_win(void) {
    GameContext_t game;
    LevelResult_t res;

    /* Bottom touch -> GAMEOVER -> IDLE */
    Game_Init(&game, 9u);
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);
    memset(game.obs_hp, 0, sizeof(game.obs_hp));
    game.obs_hp[14][0] = 1u;
    game.drop_acc_ms = 990u;
    Game_Tick(&game, 20u, 0u, 0u);
    assert(game.state == GAME_STATE_GAMEOVER);
    assert(Game_PopLevelResult(&game, &res) && res.result == RESULT_FAIL);
    Game_Tick(&game, 2000u, 0u, 0u);
    assert(game.state == GAME_STATE_IDLE);

    /* 3-level progression -> WIN -> IDLE */
    Game_ApplyCommand(&game, GAME_CMD_START, 0u);
    assert(game.level == 1u);

    for (uint8_t lv = 1u; lv <= 3u; ++lv) {
        assert(game.level == lv);
        memset(game.obs_hp, 0, sizeof(game.obs_hp));
        game.pending_spawns = 0u;
        Game_Tick(&game, 100u, 0u, 0u);
        assert(Game_PopLevelResult(&game, &res));
        assert(res.level == lv);
        if (lv < 3u) {
            assert(res.result == RESULT_CLEAR);
            assert(game.level == lv + 1u);
        } else {
            assert(res.result == RESULT_ALL_WIN);
            assert(game.state == GAME_STATE_WIN);
        }
    }

    /* Verify WIN bitmap rendered on row 1 (W: 0x42) and row 15 (N: 0x62) */
    uint8_t state_payload[PROTO_STATE_PAYLOAD_LEN];
    Game_BuildStatePayload(&game, state_payload);
    assert(state_payload[0] == GAME_STATE_WIN);
    assert(state_payload[16u + 1u] == 0x42u);
    assert(state_payload[16u + 15u] == 0x62u);

    /* Auto-return to IDLE after 3000ms */
    Game_Tick(&game, 3000u, 0u, 0u);
    assert(game.state == GAME_STATE_IDLE);
    assert(Game_ConsumeFlashDirty(&game));
}

static void test_custom_level_and_flash_roundtrip(void) {
    GameContext_t game;
    ProtoParser_t proto;
    MockTx_t tx = {0};

    Game_Init(&game, 123u);
    Proto_Init(&proto);

    /* Send 0x03 custom level frame to write slot 0 and start immediately */
    uint8_t cfg_payload[PROTO_LEVEL_PAYLOAD_LEN];
    memset(cfg_payload, 0, sizeof(cfg_payload));
    cfg_payload[0] = 0x80u | 0u; /* slot 0 + start immediately */
    cfg_payload[1] = 1u;         /* valid */
    cfg_payload[2] = OBS_TYPE_CUSTOM;
    cfg_payload[3] = 15u;        /* 1.5 row/s */
    cfg_payload[4] = 0u;
    cfg_payload[5 + 7] = 0x3Cu;  /* bottom row of 8x8 pattern enters y=0 first */
    cfg_payload[13 + 7] = 0x18u; /* middle 2 cells armored */

    uint8_t frame[64];
    uint16_t flen = Proto_PackFrame(PROTO_TYPE_LEVEL_CFG, 7u, cfg_payload, PROTO_LEVEL_PAYLOAD_LEN,
                                    frame, sizeof(frame));
    Proto_FeedBytes(&proto, frame, flen, 1000u, &game, mock_tx_cb, &tx);
    assert(tx.tx_count == 1u);
    assert(tx.last_frame[2] == PROTO_TYPE_ACK && tx.last_frame[5] == PROTO_TYPE_LEVEL_CFG &&
           tx.last_frame[6] == 7u && tx.last_frame[7] == PROTO_ACK_OK);
    assert(game.state == GAME_STATE_RUNNING && game.level == 4u);
    assert(game.obs_hp[0][2] == 1u && game.obs_hp[0][3] == 2u && game.obs_hp[0][4] == 2u && game.obs_hp[0][5] == 1u);
    assert(Game_ConsumeFlashDirty(&game));

    /* Export Flash -> simulate power-off -> Load Flash */
    uint8_t flash_raw[FLASH_DATA_SIZE];
    Game_ExportFlashData(&game, flash_raw);

    GameContext_t rebooted;
    Game_Init(&rebooted, 999u);
    Game_LoadFlashData(&rebooted, flash_raw);
    assert(rebooted.flash_data.levels[0].valid == 1u);
    assert(rebooted.flash_data.levels[0].pattern_rows[7] == 0x3Cu);
    assert(rebooted.flash_data.levels[0].armor_rows[7] == 0x18u);

    /* Corrupted Flash falls back safely */
    flash_raw[10] ^= 0x01u;
    Game_LoadFlashData(&rebooted, flash_raw);
    assert(rebooted.flash_data.levels[0].valid == 0u);

    /* Read Flash request (0x04) produces valid 0x12 frame */
    uint16_t req_len = Proto_PackFrame(PROTO_TYPE_FLASH_READ, 8u, NULL, 0u, frame, sizeof(frame));
    Proto_FeedBytes(&proto, frame, req_len, 1100u, &game, mock_tx_cb, &tx);
    assert(tx.last_frame[2] == PROTO_TYPE_FLASH_DATA);
    assert(tx.last_frame[4] == FLASH_DATA_SIZE);
    assert(tx.last_len == FLASH_DATA_SIZE + PROTO_OVERHEAD);
}

int main(void) {
    test_crc_vectors();
    test_protocol_key_timeout_and_bad_crc();
    test_movement_armor_and_grayscale();
    test_powerup_and_pause_restart_exit();
    test_gameover_and_3level_win();
    test_custom_level_and_flash_roundtrip();
    printf("ALL APP TESTS PASSED!\n");
    return 0;
}
