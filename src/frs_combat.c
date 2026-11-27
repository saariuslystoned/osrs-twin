/*
 * freerunescape - Deterministic SplitMix64 PRNG, OSRS Combat Formulas & GE Tax
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#include "freerunescape.h"

#include <math.h>
#include <stddef.h>

uint64_t frs_rng_next(uint64_t* state) {
  if (state == NULL) {
    return 0u;
  }
  uint64_t z = (*state += 0x9E3779B97F4A7C15ULL);
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
  return z ^ (z >> 31);
}

int32_t frs_rng_randint(uint64_t* state, int32_t lo, int32_t hi) {
  if (state == NULL || hi <= lo) {
    return lo;
  }
  uint64_t span = (uint64_t)((int64_t)hi - (int64_t)lo) + 1ULL;
  if (span == 0ULL) {
    return (int32_t)frs_rng_next(state);
  }
  uint64_t threshold = (0ULL - span) % span;
  uint64_t r;
  do {
    r = frs_rng_next(state);
  } while (r < threshold);
  return (int32_t)((int64_t)lo + (int64_t)(r % span));
}

int32_t frs_combat_effective_level(int32_t base_level, int32_t style_bonus, double prayer_mult) {
  return (int32_t)floor((double)base_level * prayer_mult) + style_bonus + 8;
}

int32_t frs_combat_max_hit(int32_t effective_strength, int32_t equip_strength_bonus,
                           double gear_mult) {
  int64_t num = (int64_t)effective_strength * ((int64_t)equip_strength_bonus + 64LL) + 320LL;
  int64_t base = (num >= 0LL) ? (num / 640LL) : -(((-num) + 639LL) / 640LL);
  return (int32_t)floor((double)base * gear_mult);
}

int32_t frs_combat_attack_roll(int32_t effective_attack, int32_t equip_attack_bonus,
                               double gear_mult) {
  double raw = (double)effective_attack * (double)(equip_attack_bonus + 64) * gear_mult;
  return (int32_t)floor(raw);
}

int32_t frs_combat_npc_defence_roll(int32_t npc_def_level, int32_t npc_def_bonus) {
  return (npc_def_level + 9) * (npc_def_bonus + 64);
}

double frs_combat_hit_chance(int32_t attack_roll, int32_t defence_roll) {
  double atk = (attack_roll > 0) ? (double)attack_roll : 0.0;
  double dfn = (defence_roll > 0) ? (double)defence_roll : 0.0;
  if (atk > dfn) {
    return 1.0 - (dfn + 2.0) / (2.0 * (atk + 1.0));
  }
  return atk / (2.0 * (dfn + 1.0));
}

int frs_combat_roll_melee(uint64_t* rng_state, int32_t attack_roll, int32_t defence_roll,
                          int32_t max_hit, int32_t* out_damage) {
  int32_t atk_hi = (attack_roll > 0) ? attack_roll : 0;
  int32_t def_hi = (defence_roll > 0) ? defence_roll : 0;
  int32_t mh     = (max_hit > 0) ? max_hit : 0;

  int32_t atk_val = frs_rng_randint(rng_state, 0, atk_hi);
  int32_t def_val = frs_rng_randint(rng_state, 0, def_hi);
  if (atk_val > def_val) {
    int32_t dmg = frs_rng_randint(rng_state, 0, mh);
    if (out_damage != NULL) {
      *out_damage = dmg;
    }
    return 1;
  }
  if (out_damage != NULL) {
    *out_damage = 0;
  }
  return 0;
}

void frs_combat_xp_for_hit(frs_combat_style_t style, int32_t damage,
                           double* out_atk, double* out_str, double* out_def, double* out_hp) {
  if (out_atk != NULL) *out_atk = 0.0;
  if (out_str != NULL) *out_str = 0.0;
  if (out_def != NULL) *out_def = 0.0;
  if (out_hp  != NULL) *out_hp  = 0.0;

  if (damage <= 0) {
    return;
  }

  /* Matches round(damage * 1.33, 2) exactly to 2 decimal places */
  double hp_xp   = (double)((int64_t)damage * 133LL) / 100.0;
  double main_xp = (double)((int64_t)damage * 4LL);

  if (out_hp != NULL) {
    *out_hp = hp_xp;
  }
  switch (style) {
    case FRS_STYLE_ACCURATE:
      if (out_atk != NULL) *out_atk = main_xp;
      break;
    case FRS_STYLE_AGGRESSIVE:
      if (out_str != NULL) *out_str = main_xp;
      break;
    case FRS_STYLE_DEFENSIVE:
      if (out_def != NULL) *out_def = main_xp;
      break;
    case FRS_STYLE_CONTROLLED:
      if (out_atk != NULL) *out_atk = hp_xp;
      if (out_str != NULL) *out_str = hp_xp;
      if (out_def != NULL) *out_def = hp_xp;
      break;
    default:
      break;
  }
}

int64_t frs_ge_tax_gp(int64_t unit_price_gp) {
  if (unit_price_gp < FRS_GE_TAX_EXEMPT_THRESHOLD) {
    return 0LL;
  }
  /* 2.00% floor (200 bps = 1/50), capped at 5,000,000 gp */
  int64_t tax = unit_price_gp / 50LL;
  if (tax > FRS_GE_TAX_CAP_GP) {
    tax = FRS_GE_TAX_CAP_GP;
  }
  return tax;
}
