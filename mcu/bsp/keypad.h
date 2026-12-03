#ifndef THUNDER_FIGHTER_BSP_KEYPAD_H
#define THUNDER_FIGHTER_BSP_KEYPAD_H

#include <stdint.h>

/* Call after MX_GPIO_Init(), then call Keypad_Poll from the main loop. */
void Keypad_Init(uint32_t now_ms);
void Keypad_Poll(uint32_t now_ms);

/* Returns the shared KEY_BIT_* mask from app/types.h. */
uint16_t Keypad_GetMask(void);

#endif
