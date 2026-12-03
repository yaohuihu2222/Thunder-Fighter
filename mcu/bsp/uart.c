#include "uart.h"

#include <string.h>

#include "types.h"
#include "usart.h"

#define UART_DMA_RX_SIZE   1024u
#define UART_RX_RING_SIZE  2048u
#define UART_TX_SLOTS         8u

typedef struct {
    uint8_t bytes[PROTO_MAX_FRAME_LEN];
    uint16_t length;
} UartTxFrame;

static volatile uint8_t dma_rx[UART_DMA_RX_SIZE];
static uint16_t dma_rx_position;
static volatile uint8_t rx_ring[UART_RX_RING_SIZE];
static volatile uint16_t rx_write;
static volatile uint16_t rx_read;
static volatile bool rx_fault;
static volatile bool rx_restart;

static UartTxFrame tx_queue[UART_TX_SLOTS];
static uint8_t tx_head;
static uint8_t tx_count;
static bool tx_active;
static volatile bool tx_done;
static volatile bool tx_retry;

void Uart_Init(void)
{
    dma_rx_position = 0u;
    rx_write = 0u;
    rx_read = 0u;
    rx_fault = false;
    rx_restart = true;
    tx_head = 0u;
    tx_count = 0u;
    tx_active = false;
    tx_done = false;
    tx_retry = false;

    Uart_Service();
}

void Uart_Service(void)
{
    uint32_t irq_state = __get_PRIMASK();
    bool restart;
    bool done;
    bool retry;

    __disable_irq();
    restart = rx_restart;
    rx_restart = false;
    done = tx_done;
    tx_done = false;
    retry = tx_retry;
    tx_retry = false;
    __set_PRIMASK(irq_state);

    if (restart) {
        HAL_UART_AbortReceive(&huart1);
        dma_rx_position = 0u;
        if (HAL_UARTEx_ReceiveToIdle_DMA(&huart1, (uint8_t *)(uintptr_t)dma_rx,
                                       UART_DMA_RX_SIZE) != HAL_OK) {
            rx_fault = true;
            rx_restart = true;
        }
    }

    if (tx_active && done) {
        tx_head = (uint8_t)((tx_head + 1u) % UART_TX_SLOTS);
        --tx_count;
        tx_active = false;
    } else if (tx_active && retry) {
        HAL_UART_AbortTransmit(&huart1);
        tx_active = false;
    }

    if (!tx_active && tx_count != 0u) {
        UartTxFrame *frame = &tx_queue[tx_head];
        tx_active = HAL_UART_Transmit_DMA(&huart1, frame->bytes, frame->length) == HAL_OK;
    }
}

bool Uart_TakeRxFault(void)
{
    uint32_t irq_state = __get_PRIMASK();
    bool fault;

    __disable_irq();
    fault = rx_fault;
    if (fault) {
        rx_read = rx_write;
        rx_fault = false;
    }
    __set_PRIMASK(irq_state);

    return fault;
}

bool Uart_ReadByte(uint8_t *byte)
{
    uint16_t read_position = rx_read;

    if (rx_fault || read_position == rx_write) {
        return false;
    }

    *byte = rx_ring[read_position];
    rx_read = (uint16_t)((read_position + 1u) % UART_RX_RING_SIZE);
    return true;
}

uint8_t Uart_TxFreeSlots(void)
{
    return (uint8_t)(UART_TX_SLOTS - tx_count);
}

bool Uart_QueueTx(const uint8_t *data, uint16_t length)
{
    if (length == 0u || length > PROTO_MAX_FRAME_LEN || tx_count == UART_TX_SLOTS) {
        return false;
    }

    uint8_t slot = (uint8_t)((tx_head + tx_count) % UART_TX_SLOTS);
    memcpy(tx_queue[slot].bytes, data, length);
    tx_queue[slot].length = length;
    ++tx_count;
    return true;
}

void HAL_UARTEx_RxEventCallback(UART_HandleTypeDef *uart, uint16_t size)
{
    (void)size;
    if (uart != &huart1 || rx_restart) {
        return;
    }

    /* DMA half/full and UART IDLE share a priority. Use the current DMA position
       so delayed or duplicate notifications do not copy the same bytes twice. */
    uint16_t end = (uint16_t)((UART_DMA_RX_SIZE - __HAL_DMA_GET_COUNTER(uart->hdmarx))
                             % UART_DMA_RX_SIZE);
    while (dma_rx_position != end && !rx_fault) {
        uint16_t write_position = rx_write;
        uint16_t next = (uint16_t)((write_position + 1u) % UART_RX_RING_SIZE);

        if (next == rx_read) {
            rx_fault = true;
            break;
        }

        rx_ring[write_position] = dma_rx[dma_rx_position];
        rx_write = next;
        dma_rx_position = (uint16_t)((dma_rx_position + 1u) % UART_DMA_RX_SIZE);
    }

    dma_rx_position = end;
}

void HAL_UART_TxCpltCallback(UART_HandleTypeDef *uart)
{
    if (uart == &huart1) {
        tx_done = true;
    }
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *uart)
{
    if (uart == &huart1) {
        rx_fault = true;
        rx_restart = true;
        if ((HAL_UART_GetError(uart) & HAL_UART_ERROR_DMA) != 0u &&
            uart->gState == HAL_UART_STATE_READY) {
            tx_retry = true;
        }
    }
}
