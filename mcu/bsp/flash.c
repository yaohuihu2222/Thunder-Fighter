#include "flash.h"

#include <string.h>

#include "main.h"

#define FLASH_SAVE_ADDRESS   (FLASH_BASE + 63u * FLASH_PAGE_SIZE)
#define FLASH_RECORD_SIZE    (FLASH_DATA_SIZE + 2u)
#define FLASH_RECORD_COUNT   (FLASH_PAGE_SIZE / FLASH_RECORD_SIZE)
#define FLASH_RECORD_VALID   0xA55Au

static const uint8_t *Flash_Record(uint32_t slot)
{
    return (const uint8_t *)(uintptr_t)(FLASH_SAVE_ADDRESS + slot * FLASH_RECORD_SIZE);
}

static const uint8_t *Flash_FindLatest(void)
{
    for (uint32_t slot = FLASH_RECORD_COUNT; slot != 0u; --slot) {
        const uint8_t *record = Flash_Record(slot - 1u);
        const volatile uint16_t *marker = (const volatile uint16_t *)(record + FLASH_DATA_SIZE);

        if (*marker == FLASH_RECORD_VALID) {
            return record;
        }
    }

    return NULL;
}

static bool Flash_IsErased(const uint8_t *record)
{
    const volatile uint16_t *halfwords = (const volatile uint16_t *)record;

    for (uint32_t index = 0u; index < FLASH_RECORD_SIZE / 2u; ++index) {
        if (halfwords[index] != 0xFFFFu) {
            return false;
        }
    }

    return true;
}

bool Flash_Read(uint8_t data[FLASH_DATA_SIZE])
{
    const uint8_t *latest = Flash_FindLatest();

    if (latest == NULL) {
        return false;
    }

    memcpy(data, latest, FLASH_DATA_SIZE);
    return true;
}

bool Flash_Write(const uint8_t data[FLASH_DATA_SIZE])
{
    const uint8_t *latest = Flash_FindLatest();
    uint32_t slot = (latest == NULL) ? 0u :
                    (uint32_t)(((uintptr_t)latest - FLASH_SAVE_ADDRESS) / FLASH_RECORD_SIZE) + 1u;
    bool saved = false;

    if (latest != NULL && memcmp(latest, data, FLASH_DATA_SIZE) == 0) {
        return true;
    }

    while (slot < FLASH_RECORD_COUNT && !Flash_IsErased(Flash_Record(slot))) {
        ++slot;
    }

    if (HAL_FLASH_Unlock() != HAL_OK) {
        return false;
    }

    __HAL_FLASH_CLEAR_FLAG(FLASH_FLAG_EOP | FLASH_FLAG_PGERR | FLASH_FLAG_WRPERR);
    if (slot == FLASH_RECORD_COUNT) {
        FLASH_EraseInitTypeDef erase = {
            .TypeErase = FLASH_TYPEERASE_PAGES,
            .PageAddress = FLASH_SAVE_ADDRESS,
            .NbPages = 1u
        };
        uint32_t page_error;

        if (HAL_FLASHEx_Erase(&erase, &page_error) != HAL_OK) {
            goto lock;
        }
        slot = 0u;
    }

    uint32_t address = (uint32_t)(uintptr_t)Flash_Record(slot);
    for (uint32_t offset = 0u; offset < FLASH_DATA_SIZE; offset += 2u) {
        uint16_t value = (uint16_t)(data[offset] | ((uint16_t)data[offset + 1u] << 8u));

        if (value != 0xFFFFu &&
            HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD, address + offset, value) != HAL_OK) {
            goto lock;
        }
    }

    /* Commit the slot after verifying its payload. */
    if (memcmp(Flash_Record(slot), data, FLASH_DATA_SIZE) == 0) {
        saved = HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD, address + FLASH_DATA_SIZE,
                                  FLASH_RECORD_VALID) == HAL_OK;
    }

lock:
    if (HAL_FLASH_Lock() != HAL_OK) {
        return false;
    }
    return saved;
}
