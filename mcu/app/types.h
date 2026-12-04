#ifndef APP_TYPES_H
#define APP_TYPES_H

#include <stdbool.h>
#include <stdint.h>

#define GAME_W                   8u
#define GAME_H                   16u
#define GAME_MAX_BULLETS         24u
#define GAME_BUILTIN_LEVELS      3u
#define GAME_CUSTOM_SLOTS        3u
#define GAME_LEVEL_RAM_PRESET    7u
#define GAME_LEVEL_ENDLESS       8u

#define STATE_FLAG_FLASH_DIRTY   (1u << 0)
#define STATE_FLAG_SLOT_EMPTY    (1u << 1)
#define STATE_FLAG_RL_MODE       (1u << 2)

/* Key bitmask shared by physical 4x4 keypad (bits 0..12) and PC host (bits 0..4) */
#define KEY_BIT_UP               (1u << 0)
#define KEY_BIT_DOWN             (1u << 1)
#define KEY_BIT_LEFT             (1u << 2)
#define KEY_BIT_RIGHT            (1u << 3)
#define KEY_BIT_FIRE             (1u << 4)
#define KEY_BIT_START            (1u << 5)
#define KEY_BIT_PAUSE            (1u << 6)
#define KEY_BIT_RESTART          (1u << 7)
#define KEY_BIT_EXIT             (1u << 8)
#define KEY_BIT_PRESET1          (1u << 9)
#define KEY_BIT_PRESET2          (1u << 10)
#define KEY_BIT_PRESET3          (1u << 11)
#define KEY_BIT_CUSTOM           (1u << 12)
#define KEY_BIT_RL_TOGGLE        (1u << 13)

/* Protocol framing constants */
#define PROTO_SOF0               0xAAu
#define PROTO_SOF1               0x55u
#define PROTO_MAX_PAYLOAD        128u
#define PROTO_OVERHEAD           7u
#define PROTO_MAX_FRAME_LEN      (PROTO_MAX_PAYLOAD + PROTO_OVERHEAD)

#define PROTO_STATE_PAYLOAD_LEN  96u
#define PROTO_RESULT_PAYLOAD_LEN 12u
#define PROTO_FLASH_PAYLOAD_LEN  96u
#define PROTO_ACK_PAYLOAD_LEN    3u
#define PROTO_LEVEL_PAYLOAD_LEN  21u

#define FLASH_MAGIC              0x54463031u /* "TF01" */
#define FLASH_VERSION            1u
#define FLASH_DATA_SIZE          96u

typedef enum {
    PROTO_TYPE_KEY_MASK    = 0x01u,
    PROTO_TYPE_CMD         = 0x02u,
    PROTO_TYPE_LEVEL_CFG   = 0x03u,
    PROTO_TYPE_FLASH_READ  = 0x04u,
    PROTO_TYPE_STATE       = 0x10u,
    PROTO_TYPE_RESULT      = 0x11u,
    PROTO_TYPE_FLASH_DATA  = 0x12u,
    PROTO_TYPE_ACK         = 0x80u
} ProtoFrameType_t;

typedef enum {
    PROTO_ACK_OK        = 0u,
    PROTO_ACK_BAD_LEN   = 1u,
    PROTO_ACK_BAD_PARAM = 2u,
    PROTO_ACK_FLASH_ERR = 3u
} ProtoAckStatus_t;

typedef enum {
    GAME_CMD_START        = 1u,
    GAME_CMD_PAUSE_TOGGLE = 2u,
    GAME_CMD_RESTART      = 3u,
    GAME_CMD_EXIT         = 4u,
    GAME_CMD_LOAD_LEVEL   = 5u,
    GAME_CMD_SYNC_STATE   = 6u,
    GAME_CMD_SET_RL_MODE  = 7u
} GameCmd_t;

typedef enum {
    GAME_STATE_IDLE     = 0u,
    GAME_STATE_RUNNING  = 1u,
    GAME_STATE_PAUSED   = 2u,
    GAME_STATE_WIN      = 3u,
    GAME_STATE_GAMEOVER = 4u
} GameState_t;

typedef enum {
    BUFF_NONE        = 0u,
    BUFF_TRIPLE_SHOT = 1u,
    BUFF_RAPID_FIRE  = 2u
} GameBuff_t;

typedef enum {
    OBS_TYPE_MIX    = 0u,
    OBS_TYPE_1X1    = 1u,
    OBS_TYPE_2X2    = 2u,
    OBS_TYPE_CUSTOM = 3u
} ObsType_t;

typedef enum {
    LAYER_EMPTY             = 0u,
    LAYER_PLAYER            = 1u,
    LAYER_BULLET            = 2u,
    LAYER_OBS_NORMAL        = 3u,
    LAYER_OBS_ARMOR_FULL    = 4u,
    LAYER_OBS_ARMOR_DAMAGED = 5u,
    LAYER_POWERUP           = 6u,
    LAYER_TEXT              = 7u
} EntityLayer_t;

typedef enum {
    RESULT_FAIL    = 0u,
    RESULT_CLEAR   = 1u,
    RESULT_ALL_WIN = 2u
} LevelResultCode_t;

typedef struct {
    uint8_t valid;
    uint8_t obs_type;
    uint8_t speed_x10;
    uint8_t total_obs;
    uint8_t pattern_rows[8];
    uint8_t armor_rows[8];
} CustomLevel_t;

typedef struct {
    uint32_t best_time_ms;
    uint16_t best_bullets;
    uint8_t  valid;
    uint8_t  reserved;
} BestRecord_t;

typedef struct {
    uint32_t      magic;
    uint16_t      version;
    uint16_t      reserved;
    CustomLevel_t levels[GAME_CUSTOM_SLOTS];
    BestRecord_t  records[GAME_BUILTIN_LEVELS];
    uint32_t      crc32;
} FlashData_t;

typedef struct {
    uint8_t  level;
    uint8_t  result;
    uint8_t  speed_x10;
    uint8_t  is_new_record;
    uint32_t elapsed_ms;
    uint16_t bullets_fired;
    uint16_t hits;
} LevelResult_t;

#endif /* APP_TYPES_H */
