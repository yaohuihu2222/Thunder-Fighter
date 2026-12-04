#include "protocol.h"

#include <string.h>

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

uint16_t Proto_Crc16(const uint8_t *data, uint16_t len) {
    uint16_t crc = 0xFFFFu;
    for (uint16_t i = 0; i < len; ++i) {
        crc ^= (uint16_t)((uint16_t)data[i] << 8);
        for (uint8_t bit = 0; bit < 8u; ++bit) {
            if ((crc & 0x8000u) != 0u) {
                crc = (uint16_t)((crc << 1) ^ 0x1021u);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

uint32_t Proto_Crc32(const uint8_t *data, uint16_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint16_t i = 0; i < len; ++i) {
        crc ^= (uint32_t)data[i];
        for (uint8_t bit = 0; bit < 8u; ++bit) {
            if ((crc & 1u) != 0u) {
                crc = (crc >> 1) ^ 0xEDB88320u;
            } else {
                crc >>= 1;
            }
        }
    }
    return ~crc;
}

void Proto_Init(ProtoParser_t *p) {
    if (p == NULL) {
        return;
    }
    memset(p, 0, sizeof(*p));
    p->state = PARSE_SOF0;
}

uint16_t Proto_PackFrame(uint8_t type, uint8_t seq,
                         const uint8_t *payload, uint8_t len,
                         uint8_t *out_buf, uint16_t out_cap) {
    uint16_t total = (uint16_t)len + PROTO_OVERHEAD;
    if (out_buf == NULL || len > PROTO_MAX_PAYLOAD || out_cap < total) {
        return 0u;
    }
    out_buf[0] = PROTO_SOF0;
    out_buf[1] = PROTO_SOF1;
    out_buf[2] = type;
    out_buf[3] = seq;
    out_buf[4] = len;
    if (len > 0u && payload != NULL) {
        memcpy(&out_buf[5], payload, len);
    }
    uint16_t crc = Proto_Crc16(&out_buf[2], (uint16_t)(3u + len));
    put_u16_le(&out_buf[5u + len], crc);
    return total;
}

uint16_t Proto_PackStateFrame(const GameContext_t *game, uint8_t seq,
                              uint8_t *out_buf, uint16_t out_cap) {
    if (game == NULL) {
        return 0u;
    }
    uint8_t payload[PROTO_STATE_PAYLOAD_LEN];
    Game_BuildStatePayload(game, payload);
    return Proto_PackFrame(PROTO_TYPE_STATE, seq, payload, PROTO_STATE_PAYLOAD_LEN, out_buf, out_cap);
}

uint16_t Proto_PackResultFrame(const LevelResult_t *res, uint8_t seq,
                               uint8_t *out_buf, uint16_t out_cap) {
    if (res == NULL) {
        return 0u;
    }
    uint8_t payload[PROTO_RESULT_PAYLOAD_LEN];
    payload[0] = res->level;
    payload[1] = res->result;
    payload[2] = res->speed_x10;
    payload[3] = res->is_new_record;
    put_u32_le(&payload[4], res->elapsed_ms);
    put_u16_le(&payload[8], res->bullets_fired);
    put_u16_le(&payload[10], res->hits);
    return Proto_PackFrame(PROTO_TYPE_RESULT, seq, payload, PROTO_RESULT_PAYLOAD_LEN, out_buf, out_cap);
}

uint16_t Proto_PackFlashFrame(const GameContext_t *game, uint8_t seq,
                              uint8_t *out_buf, uint16_t out_cap) {
    if (game == NULL) {
        return 0u;
    }
    uint8_t payload[FLASH_DATA_SIZE];
    Game_ExportFlashData(game, payload);
    return Proto_PackFrame(PROTO_TYPE_FLASH_DATA, seq, payload, FLASH_DATA_SIZE, out_buf, out_cap);
}

static void send_ack(ProtoParser_t *p, uint8_t ack_type, uint8_t ack_seq, uint8_t status,
                     ProtoTxCallback_t tx_cb, void *user_data) {
    if (tx_cb == NULL) {
        return;
    }
    uint8_t payload[PROTO_ACK_PAYLOAD_LEN] = { ack_type, ack_seq, status };
    uint8_t frame[PROTO_ACK_PAYLOAD_LEN + PROTO_OVERHEAD];
    uint16_t n = Proto_PackFrame(PROTO_TYPE_ACK, p->tx_seq++, payload, PROTO_ACK_PAYLOAD_LEN,
                                 frame, (uint16_t)sizeof(frame));
    if (n > 0u) {
        tx_cb(frame, n, user_data);
    }
}

static void dispatch_frame(ProtoParser_t *p, uint32_t now_ms, GameContext_t *game,
                           ProtoTxCallback_t tx_cb, void *user_data) {
    uint8_t tx_buf[PROTO_MAX_FRAME_LEN];

    switch (p->frame_type) {
    case PROTO_TYPE_KEY_MASK:
        if (p->payload_len == 1u) {
            p->pc_key_mask = (uint8_t)(p->payload[0] & 0x1Fu);
            p->last_pc_key_ms = now_ms;
        }
        break;

    case PROTO_TYPE_CMD:
        if (p->payload_len != 2u) {
            send_ack(p, p->frame_type, p->frame_seq, PROTO_ACK_BAD_LEN, tx_cb, user_data);
            break;
        }
        if (game != NULL) {
            uint8_t cmd = p->payload[0];
            uint8_t arg = p->payload[1];
            if (cmd < GAME_CMD_START || cmd > GAME_CMD_SET_RL_MODE) {
                send_ack(p, p->frame_type, p->frame_seq, PROTO_ACK_BAD_PARAM, tx_cb, user_data);
                break;
            }
            Game_ApplyCommand(game, cmd, arg);
            send_ack(p, p->frame_type, p->frame_seq, PROTO_ACK_OK, tx_cb, user_data);
            if (cmd == GAME_CMD_SYNC_STATE && tx_cb != NULL) {
                uint16_t n = Proto_PackStateFrame(game, p->tx_seq++, tx_buf, (uint16_t)sizeof(tx_buf));
                if (n > 0u) {
                    tx_cb(tx_buf, n, user_data);
                }
            }
        }
        break;

    case PROTO_TYPE_LEVEL_CFG:
        if (p->payload_len != PROTO_LEVEL_PAYLOAD_LEN) {
            send_ack(p, p->frame_type, p->frame_seq, PROTO_ACK_BAD_LEN, tx_cb, user_data);
            break;
        }
        if (game != NULL) {
            uint8_t slot_action = p->payload[0];
            CustomLevel_t cfg;
            cfg.valid     = p->payload[1];
            cfg.obs_type  = p->payload[2];
            cfg.speed_x10 = p->payload[3];
            cfg.total_obs = p->payload[4];
            memcpy(cfg.pattern_rows, &p->payload[5], 8u);
            memcpy(cfg.armor_rows, &p->payload[13], 8u);
            bool ok = Game_ApplyLevelConfig(game, slot_action, &cfg);
            send_ack(p, p->frame_type, p->frame_seq,
                     ok ? PROTO_ACK_OK : PROTO_ACK_BAD_PARAM, tx_cb, user_data);
        }
        break;

    case PROTO_TYPE_FLASH_READ:
        if (p->payload_len != 0u) {
            send_ack(p, p->frame_type, p->frame_seq, PROTO_ACK_BAD_LEN, tx_cb, user_data);
            break;
        }
        if (game != NULL && tx_cb != NULL) {
            uint16_t n = Proto_PackFlashFrame(game, p->tx_seq++, tx_buf, (uint16_t)sizeof(tx_buf));
            if (n > 0u) {
                tx_cb(tx_buf, n, user_data);
            }
        }
        break;

    default:
        send_ack(p, p->frame_type, p->frame_seq, PROTO_ACK_BAD_PARAM, tx_cb, user_data);
        break;
    }
}

void Proto_FeedBytes(ProtoParser_t *p, const uint8_t *data, uint16_t len,
                     uint32_t now_ms, GameContext_t *game,
                     ProtoTxCallback_t tx_cb, void *user_data) {
    if (p == NULL || data == NULL) {
        return;
    }

    for (uint16_t i = 0; i < len; ++i) {
        uint8_t b = data[i];
        switch (p->state) {
        case PARSE_SOF0:
            if (b == PROTO_SOF0) {
                p->state = PARSE_SOF1;
            }
            break;

        case PARSE_SOF1:
            if (b == PROTO_SOF1) {
                p->state = PARSE_TYPE;
            } else if (b != PROTO_SOF0) {
                p->state = PARSE_SOF0;
            }
            break;

        case PARSE_TYPE:
            p->frame_type = b;
            p->state = PARSE_SEQ;
            break;

        case PARSE_SEQ:
            p->frame_seq = b;
            p->state = PARSE_LEN;
            break;

        case PARSE_LEN:
            if (b > PROTO_MAX_PAYLOAD) {
                p->state = PARSE_SOF0;
            } else {
                p->payload_len = b;
                p->payload_idx = 0u;
                p->state = (b == 0u) ? PARSE_CRC_LO : PARSE_PAYLOAD;
            }
            break;

        case PARSE_PAYLOAD:
            p->payload[p->payload_idx++] = b;
            if (p->payload_idx >= p->payload_len) {
                p->state = PARSE_CRC_LO;
            }
            break;

        case PARSE_CRC_LO:
            p->crc_lo = b;
            p->state = PARSE_CRC_HI;
            break;

        case PARSE_CRC_HI: {
            uint16_t rx_crc = (uint16_t)p->crc_lo | (uint16_t)((uint16_t)b << 8);
            uint8_t check_buf[3u + PROTO_MAX_PAYLOAD];
            check_buf[0] = p->frame_type;
            check_buf[1] = p->frame_seq;
            check_buf[2] = p->payload_len;
            if (p->payload_len > 0u) {
                memcpy(&check_buf[3], p->payload, p->payload_len);
            }
            uint16_t calc_crc = Proto_Crc16(check_buf, (uint16_t)(3u + p->payload_len));
            p->state = PARSE_SOF0;
            if (rx_crc == calc_crc) {
                dispatch_frame(p, now_ms, game, tx_cb, user_data);
            }
            break;
        }
        }
    }
}

void Proto_TickTimeout(ProtoParser_t *p, uint32_t now_ms) {
    if (p == NULL || p->pc_key_mask == 0u) {
        return;
    }
    if ((uint32_t)(now_ms - p->last_pc_key_ms) >= PROTO_PC_KEY_TIMEOUT_MS) {
        p->pc_key_mask = 0u;
    }
}

uint8_t Proto_GetPcKeyMask(const ProtoParser_t *p) {
    return (p != NULL) ? p->pc_key_mask : 0u;
}
