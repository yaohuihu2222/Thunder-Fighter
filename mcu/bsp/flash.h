#ifndef THUNDER_FIGHTER_BSP_FLASH_H
#define THUNDER_FIGHTER_BSP_FLASH_H

#include "types.h"

/* Reads the latest complete record from Page 63. False means no record exists. */
bool Flash_Read(uint8_t data[FLASH_DATA_SIZE]);
bool Flash_Write(const uint8_t data[FLASH_DATA_SIZE]);

#endif
