#ifndef APP_PROTOCOL_H
#define APP_PROTOCOL_H

#include "game.h"
#include "types.h"

#define PROTO_PC_KEY_TIMEOUT_MS 250u

typedef void (*ProtoTxCallback_t)(const uint8_t *frame, uint16_t len, void *user_data);

typedef enum {
    PARSE_SOF0 = 0,
    PARSE_SOF1,
    PARSE_TYPE,
    PARSE_SEQ,
    PARSE_LEN,
    PARSE_PAYLOAD,
    PARSE_CRC_LO,
    PARSE_CRC_HI
} ProtoParseState_t;

typedef struct {
    ProtoParseState_t state;
    uint8_t           frame_type;
    uint8_t           frame_seq;
    uint8_t           payload_len;
    uint8_t           payload_idx;
    uint8_t           payload[PROTO_MAX_PAYLOAD];
    uint8_t           crc_lo;

    uint8_t           pc_key_mask;
    uint32_t          last_pc_key_ms;
    uint8_t           tx_seq;
} ProtoParser_t;

void     Proto_Init(ProtoParser_t *p);
void     Proto_FeedBytes(ProtoParser_t *p, const uint8_t *data, uint16_t len,
                         uint32_t now_ms, GameContext_t *game,
                         ProtoTxCallback_t tx_cb, void *user_data);
void     Proto_TickTimeout(ProtoParser_t *p, uint32_t now_ms);
uint8_t  Proto_GetPcKeyMask(const ProtoParser_t *p);

uint16_t Proto_PackFrame(uint8_t type, uint8_t seq,
                         const uint8_t *payload, uint8_t len,
                         uint8_t *out_buf, uint16_t out_cap);
uint16_t Proto_PackStateFrame(const GameContext_t *game, uint8_t seq,
                              uint8_t *out_buf, uint16_t out_cap);
uint16_t Proto_PackResultFrame(const LevelResult_t *res, uint8_t seq,
                               uint8_t *out_buf, uint16_t out_cap);
uint16_t Proto_PackFlashFrame(const GameContext_t *game, uint8_t seq,
                              uint8_t *out_buf, uint16_t out_cap);

uint16_t Proto_Crc16(const uint8_t *data, uint16_t len);
uint32_t Proto_Crc32(const uint8_t *data, uint16_t len);

#endif /* APP_PROTOCOL_H */
