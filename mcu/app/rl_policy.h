#ifndef APP_RL_POLICY_H
#define APP_RL_POLICY_H

#include "game.h"

#define RL_OBS_DIM       56u
#define RL_HIDDEN1       64u
#define RL_HIDDEN2       64u
#define RL_ACTION_COUNT  10u
#define RL_DECISION_MS   50u

void    RL_ExtractFeatures(const GameContext_t *ctx, int8_t out_feat[RL_OBS_DIM]);
void    RL_ForwardLogits(const int8_t feat[RL_OBS_DIM], int32_t out_logits[RL_ACTION_COUNT]);
uint8_t RL_ActionToKeyMask(uint8_t action_id);
uint8_t RL_SelectAction(const GameContext_t *ctx);

#endif /* APP_RL_POLICY_H */
