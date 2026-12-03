/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2026 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"
#include "dma.h"
#include "spi.h"
#include "usart.h"
#include "gpio.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */
#include "flash.h"
#include "game.h"
#include "keypad.h"
#include "matrix.h"
#include "protocol.h"
#include "uart.h"

/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */
#define GAME_STEP_MS             5u
#define STATE_INTERVAL_MS        50u
#define FLASH_RETRY_MS           1000u
#define MATRIX_RETRY_MS          100u
#define RX_BYTES_PER_LOOP        64u
#define TX_REPLY_SLOTS           2u
#define PROTO_WIRE_TYPE_INDEX    2u
#define PROTO_WIRE_SEQ_INDEX     3u
#define PROTO_WIRE_PAYLOAD_INDEX 5u

#if MATRIX_WIDTH != GAME_W || MATRIX_HEIGHT != GAME_H
#error "The matrix and game frame dimensions must match."
#endif

/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/

/* USER CODE BEGIN PV */
static GameContext_t game;
static ProtoParser_t parser;
static uint32_t last_game_tick;
static uint32_t last_state_tx;
static uint32_t last_flash_attempt;
static uint32_t last_matrix_attempt;
static bool matrix_ready;

/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */
static bool App_SaveFlash(void)
{
    uint8_t data[FLASH_DATA_SIZE];

    if (!Game_ConsumeFlashDirty(&game)) {
        return true;
    }

    last_flash_attempt = HAL_GetTick();
    Game_ExportFlashData(&game, data);
    if (Flash_Write(data)) {
        return true;
    }

    game.flash_dirty = true;
    return false;
}

static void App_QueueReply(const uint8_t *frame, uint16_t length, void *user_data)
{
    const uint8_t *ack = &frame[PROTO_WIRE_PAYLOAD_INDEX];
    (void)user_data;

    if (length == PROTO_OVERHEAD + PROTO_ACK_PAYLOAD_LEN &&
        frame[PROTO_WIRE_TYPE_INDEX] == PROTO_TYPE_ACK &&
        ack[0] == PROTO_TYPE_LEVEL_CFG && ack[2] == PROTO_ACK_OK &&
        (parser.payload[0] & 0x7Fu) < GAME_CUSTOM_SLOTS && !App_SaveFlash()) {
        uint8_t payload[PROTO_ACK_PAYLOAD_LEN] = {ack[0], ack[1], PROTO_ACK_FLASH_ERR};
        uint8_t error_frame[PROTO_OVERHEAD + PROTO_ACK_PAYLOAD_LEN];
        uint16_t error_length = Proto_PackFrame(PROTO_TYPE_ACK, frame[PROTO_WIRE_SEQ_INDEX],
                                               payload, sizeof(payload),
                                               error_frame, sizeof(error_frame));
        Uart_QueueTx(error_frame, error_length);
        return;
    }

    Uart_QueueTx(frame, length);
}

static void App_ProcessRx(void)
{
    uint8_t byte;

    if (Uart_TakeRxFault()) {
        parser.state = PARSE_SOF0;
        parser.pc_key_mask = 0u;
    }

    /* A single request can generate an ACK and one additional reply. */
    for (uint8_t count = 0u; count < RX_BYTES_PER_LOOP &&
                             Uart_TxFreeSlots() >= TX_REPLY_SLOTS &&
                             Uart_ReadByte(&byte); ++count) {
        Proto_FeedBytes(&parser, &byte, 1u, HAL_GetTick(), &game, App_QueueReply, NULL);
    }
}

static void App_SendUpdates(uint32_t now)
{
    uint8_t frame[PROTO_MAX_FRAME_LEN];
    uint16_t length;
    LevelResult_t result;

    if (Uart_TxFreeSlots() != 0u && Game_PopLevelResult(&game, &result)) {
        length = Proto_PackResultFrame(&result, parser.tx_seq, frame, sizeof(frame));
        if (Uart_QueueTx(frame, length)) {
            ++parser.tx_seq;
        }
    }

    if (now - last_state_tx >= STATE_INTERVAL_MS && Uart_TxFreeSlots() > TX_REPLY_SLOTS) {
        length = Proto_PackStateFrame(&game, parser.tx_seq, frame, sizeof(frame));
        if (Uart_QueueTx(frame, length)) {
            ++parser.tx_seq;
            last_state_tx = now;
        }
    }
}

static void App_UpdateDisplay(uint32_t now)
{
    if (!matrix_ready && now - last_matrix_attempt >= MATRIX_RETRY_MS) {
        last_matrix_attempt = now;
        matrix_ready = Matrix_Init();
        if (matrix_ready) {
            Matrix_LoadFrame(Game_GetGrayBuffer(&game));
        }
    }

    if (matrix_ready && !Matrix_Refresh()) {
        matrix_ready = false;
    }
}

/* USER CODE END 0 */

/**
  * @brief  The application entry point.
  * @retval int
  */
int main(void)
{

  /* USER CODE BEGIN 1 */

  /* USER CODE END 1 */

  /* MCU Configuration--------------------------------------------------------*/

  /* Reset of all peripherals, Initializes the Flash interface and the Systick. */
  HAL_Init();

  /* USER CODE BEGIN Init */

  /* USER CODE END Init */

  /* Configure the system clock */
  SystemClock_Config();

  /* USER CODE BEGIN SysInit */

  /* USER CODE END SysInit */

  /* Initialize all configured peripherals */
  MX_GPIO_Init();
  MX_DMA_Init();
  MX_SPI1_Init();
  MX_USART1_UART_Init();
  /* USER CODE BEGIN 2 */
  uint8_t saved_game[FLASH_DATA_SIZE];

  Game_Init(&game, HAL_GetUIDw0() ^ HAL_GetTick());
  if (Flash_Read(saved_game)) {
    Game_LoadFlashData(&game, saved_game);
  }
  Proto_Init(&parser);
  last_game_tick = HAL_GetTick();
  last_state_tx = last_game_tick - STATE_INTERVAL_MS;
  last_flash_attempt = last_game_tick - FLASH_RETRY_MS;
  last_matrix_attempt = last_game_tick - MATRIX_RETRY_MS;
  Keypad_Init(last_game_tick);
  Uart_Init();

  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  while (1)
  {
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
    uint32_t now;

    Uart_Service();
    App_ProcessRx();

    now = HAL_GetTick();
    Keypad_Poll(now);
    Proto_TickTimeout(&parser, now);
    if (now - last_game_tick >= GAME_STEP_MS) {
      Game_Tick(&game, now - last_game_tick, Keypad_GetMask(), Proto_GetPcKeyMask(&parser));
      last_game_tick = now;
      Matrix_LoadFrame(Game_GetGrayBuffer(&game));
    }

    App_UpdateDisplay(now);
    App_SendUpdates(now);
    Uart_Service();
    if (now - last_flash_attempt >= FLASH_RETRY_MS) {
      App_SaveFlash();
    }
  }
  /* USER CODE END 3 */
}

/**
  * @brief System Clock Configuration
  * @retval None
  */
void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};

  /** Initializes the RCC Oscillators according to the specified parameters
  * in the RCC_OscInitTypeDef structure.
  */
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  RCC_OscInitStruct.HSEState = RCC_HSE_ON;
  RCC_OscInitStruct.HSEPredivValue = RCC_HSE_PREDIV_DIV1;
  RCC_OscInitStruct.HSIState = RCC_HSI_ON;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  RCC_OscInitStruct.PLL.PLLMUL = RCC_PLL_MUL9;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK)
  {
    Error_Handler();
  }

  /** Initializes the CPU, AHB and APB buses clocks
  */
  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK
                              |RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV2;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV1;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_2) != HAL_OK)
  {
    Error_Handler();
  }
}

/* USER CODE BEGIN 4 */

/* USER CODE END 4 */

/**
  * @brief  This function is executed in case of error occurrence.
  * @retval None
  */
void Error_Handler(void)
{
  /* USER CODE BEGIN Error_Handler_Debug */
  /* User can add his own implementation to report the HAL error return state */
  __disable_irq();
  while (1)
  {
  }
  /* USER CODE END Error_Handler_Debug */
}
#ifdef USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* USER CODE BEGIN 6 */
  /* User can add his own implementation to report the file name and line number,
     ex: printf("Wrong parameters value: file %s on line %d\r\n", file, line) */
  /* USER CODE END 6 */
}
#endif /* USE_FULL_ASSERT */
