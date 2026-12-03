#include "game.h"
#include "protocol.h"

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
