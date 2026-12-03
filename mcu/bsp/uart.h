#ifndef THUNDER_FIGHTER_BSP_UART_H
#define THUNDER_FIGHTER_BSP_UART_H

#include <stdbool.h>
#include <stdint.h>

/* Call after MX_DMA_Init() and MX_USART1_UART_Init(). */
void Uart_Init(void);
void Uart_Service(void);

/* Call from the main loop. A fault invalidates the queued RX bytes. */
bool Uart_TakeRxFault(void);
bool Uart_ReadByte(uint8_t *byte);

/* Each queue slot owns a copy of one complete frame until DMA finishes. */
uint8_t Uart_TxFreeSlots(void);
bool Uart_QueueTx(const uint8_t *data, uint16_t length);

#endif
