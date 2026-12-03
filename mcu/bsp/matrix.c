#include "matrix.h"

#include <string.h>

#include "spi.h"

#define MAX7219_ROWS_PER_CHIP   8u
#define MAX7219_FIRST_DIGIT     0x01u
#define MAX7219_DECODE_MODE     0x09u
#define MAX7219_INTENSITY       0x0Au
#define MAX7219_SCAN_LIMIT      0x0Bu
#define MAX7219_SHUTDOWN        0x0Cu
#define MAX7219_DISPLAY_TEST    0x0Fu
#define MATRIX_SPI_TIMEOUT_MS   2u
#define MATRIX_PHASE_PERIOD_MS  2u

static uint8_t pixels[MATRIX_HEIGHT][MATRIX_WIDTH];
static uint8_t refresh_phase;
static uint32_t refresh_tick;

static bool Matrix_WritePair(uint8_t reg, uint8_t far_value, uint8_t near_value)
{
    /* The first word shifts through the near chip into the far chip. */
    uint8_t transfer[] = {reg, far_value, reg, near_value};
    HAL_StatusTypeDef result;

    HAL_GPIO_WritePin(MATRIX_CS_GPIO_Port, MATRIX_CS_Pin, GPIO_PIN_RESET);
    result = HAL_SPI_Transmit(&hspi1, transfer, sizeof(transfer), MATRIX_SPI_TIMEOUT_MS);
    HAL_GPIO_WritePin(MATRIX_CS_GPIO_Port, MATRIX_CS_Pin, GPIO_PIN_SET);

    return result == HAL_OK;
}

static uint8_t Matrix_PackRow(const uint8_t row[MATRIX_WIDTH], uint8_t phase)
{
    uint8_t packed = 0u;

    for (uint8_t x = 0u; x < MATRIX_WIDTH; ++x) {
        if (row[x] > phase) {
            packed |= (uint8_t)(0x80u >> x);
        }
    }

    return packed;
}

static bool Matrix_WritePhase(uint8_t phase)
{
    /* In the portrait mounting, the far chip is above the near chip. */
    for (uint8_t row = 0u; row < MAX7219_ROWS_PER_CHIP; ++row) {
        uint8_t top = Matrix_PackRow(pixels[row], phase);
        uint8_t bottom = Matrix_PackRow(pixels[row + MAX7219_ROWS_PER_CHIP], phase);

        if (!Matrix_WritePair((uint8_t)(MAX7219_FIRST_DIGIT + row), top, bottom)) {
            return false;
        }
    }

    return true;
}

bool Matrix_Init(void)
{
    HAL_GPIO_WritePin(MATRIX_CS_GPIO_Port, MATRIX_CS_Pin, GPIO_PIN_SET);
    Matrix_ClearBuffer();

    if (!Matrix_WritePair(MAX7219_DISPLAY_TEST, 0u, 0u) ||
        !Matrix_WritePair(MAX7219_SHUTDOWN, 0u, 0u) ||
        !Matrix_WritePair(MAX7219_DECODE_MODE, 0u, 0u) ||
        !Matrix_WritePair(MAX7219_SCAN_LIMIT, 7u, 7u) ||
        !Matrix_WritePair(MAX7219_INTENSITY, 0u, 0u) ||
        !Matrix_Flush() ||
        !Matrix_WritePair(MAX7219_SHUTDOWN, 1u, 1u)) {
        return false;
    }

    refresh_phase = MATRIX_MAX_LEVEL - 1u;
    refresh_tick = HAL_GetTick() - MATRIX_PHASE_PERIOD_MS;
    return true;
}

void Matrix_ClearBuffer(void)
{
    memset(pixels, 0, sizeof(pixels));
}

void Matrix_SetPixel(uint8_t x, uint8_t y, uint8_t level)
{
    if (x < MATRIX_WIDTH && y < MATRIX_HEIGHT) {
        pixels[y][x] = (level > MATRIX_MAX_LEVEL) ? MATRIX_MAX_LEVEL : level;
    }
}

void Matrix_LoadFrame(const uint8_t frame[MATRIX_HEIGHT][MATRIX_WIDTH])
{
    memcpy(pixels, frame, sizeof(pixels));
}

bool Matrix_Flush(void)
{
    return Matrix_WritePhase(0u);
}

bool Matrix_Refresh(void)
{
    uint32_t now = HAL_GetTick();
    uint8_t next_phase = (uint8_t)((refresh_phase + 1u) % MATRIX_MAX_LEVEL);

    if (now - refresh_tick < MATRIX_PHASE_PERIOD_MS) {
        return true;
    }

    if (!Matrix_WritePhase(next_phase)) {
        return false;
    }

    refresh_tick = now;
    refresh_phase = next_phase;
    return true;
}
