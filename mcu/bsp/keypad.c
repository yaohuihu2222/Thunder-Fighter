#include "keypad.h"

#include <string.h>

#include "main.h"
#include "types.h"

#define KEYPAD_SIDE             4u
#define KEYPAD_KEY_COUNT        16u
#define KEYPAD_ROW_SETTLE_MS    1u
#define KEYPAD_DEBOUNCE_SCANS   3u

static const uint16_t row_pins[KEYPAD_SIDE] = {
    KEY_R1_Pin, KEY_R2_Pin, KEY_R3_Pin, KEY_R4_Pin
};
static const uint16_t col_pins[KEYPAD_SIDE] = {
    KEY_C1_Pin, KEY_C2_Pin, KEY_C3_Pin, KEY_C4_Pin
};

/* Keycaps follow 123A / 456B / 789C / *0#D. */
static const uint16_t key_bits[KEYPAD_KEY_COUNT] = {
    KEY_BIT_PRESET1, KEY_BIT_UP,   KEY_BIT_PRESET2, KEY_BIT_START,
    KEY_BIT_LEFT,    KEY_BIT_FIRE, KEY_BIT_RIGHT,   KEY_BIT_PAUSE,
    KEY_BIT_PRESET3, KEY_BIT_DOWN, KEY_BIT_CUSTOM,  KEY_BIT_RESTART,
    KEY_BIT_RL_TOGGLE, 0u,         0u,              KEY_BIT_EXIT
};

static uint8_t active_row;
static uint32_t row_started_ms;
static uint8_t sampled_rows[KEYPAD_SIDE];
static uint8_t debounce[KEYPAD_KEY_COUNT];
static uint16_t stable_buttons;
static uint16_t key_mask;

static void Keypad_FinishScan(void)
{
    uint16_t sampled = 0u;
    uint16_t ambiguous = 0u;

    for (uint8_t row = 0u; row < KEYPAD_SIDE; ++row) {
        sampled |= (uint16_t)((uint16_t)sampled_rows[row] << (row * KEYPAD_SIDE));

        for (uint8_t other = row + 1u; other < KEYPAD_SIDE; ++other) {
            uint8_t shared = (uint8_t)(sampled_rows[row] & sampled_rows[other]);
            /* Two common columns form an ambiguous rectangle on a diode-less keypad. */
            if ((shared & (shared - 1u)) != 0u) {
                ambiguous |= (uint16_t)((uint16_t)shared << (row * KEYPAD_SIDE));
                ambiguous |= (uint16_t)((uint16_t)shared << (other * KEYPAD_SIDE));
            }
        }
    }

    key_mask = 0u;
    for (uint8_t key = 0u; key < KEYPAD_KEY_COUNT; ++key) {
        uint16_t bit = (uint16_t)(1u << key);

        if ((ambiguous & bit) != 0u || ((sampled ^ stable_buttons) & bit) == 0u) {
            debounce[key] = 0u;
        } else if (++debounce[key] >= KEYPAD_DEBOUNCE_SCANS) {
            stable_buttons ^= bit;
            debounce[key] = 0u;
        }

        if ((stable_buttons & bit) != 0u) {
            key_mask |= key_bits[key];
        }
    }
}

void Keypad_Init(uint32_t now_ms)
{
    active_row = 0u;
    row_started_ms = now_ms;
    stable_buttons = 0u;
    key_mask = 0u;
    memset(sampled_rows, 0, sizeof(sampled_rows));
    memset(debounce, 0, sizeof(debounce));

    HAL_GPIO_WritePin(GPIOB, KEY_R1_Pin | KEY_R2_Pin | KEY_R3_Pin | KEY_R4_Pin, GPIO_PIN_SET);
    HAL_GPIO_WritePin(GPIOB, row_pins[active_row], GPIO_PIN_RESET);
}

void Keypad_Poll(uint32_t now_ms)
{
    uint8_t columns = 0u;

    if (now_ms - row_started_ms < KEYPAD_ROW_SETTLE_MS) {
        return;
    }

    for (uint8_t col = 0u; col < KEYPAD_SIDE; ++col) {
        if (HAL_GPIO_ReadPin(GPIOB, col_pins[col]) == GPIO_PIN_RESET) {
            columns |= (uint8_t)(1u << col);
        }
    }

    sampled_rows[active_row] = columns;
    HAL_GPIO_WritePin(GPIOB, row_pins[active_row], GPIO_PIN_SET);
    active_row = (uint8_t)((active_row + 1u) % KEYPAD_SIDE);
    HAL_GPIO_WritePin(GPIOB, row_pins[active_row], GPIO_PIN_RESET);
    row_started_ms = now_ms;

    if (active_row == 0u) {
        Keypad_FinishScan();
    }
}

uint16_t Keypad_GetMask(void)
{
    return key_mask;
}
