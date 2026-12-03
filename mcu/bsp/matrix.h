#ifndef THUNDER_FIGHTER_BSP_MATRIX_H
#define THUNDER_FIGHTER_BSP_MATRIX_H

#include <stdbool.h>
#include <stdint.h>

#define MATRIX_WIDTH       8u
#define MATRIX_HEIGHT      16u
#define MATRIX_MAX_LEVEL   3u

/* Call after MX_GPIO_Init() and MX_SPI1_Init(). */
bool Matrix_Init(void);

/* Coordinates are relative to the top left, with the input header at the bottom.
 * A level of 0 is off, and levels 1 through 3 select increasing brightness.
 * Out-of-bounds coordinates are ignored and levels above 3 are clamped.
 */
void Matrix_ClearBuffer(void);
void Matrix_SetPixel(uint8_t x, uint8_t y, uint8_t level);

/* Copy a complete frame in [row][column] order. */
void Matrix_LoadFrame(const uint8_t frame[MATRIX_HEIGHT][MATRIX_WIDTH]);

/* Immediately display every nonzero pixel at the same brightness. */
bool Matrix_Flush(void);

/* Call frequently from the main loop for grayscale. No delay is required here.
 * Returns false if an SPI transfer fails, true when successful or not yet due.
 */
bool Matrix_Refresh(void);

#endif
