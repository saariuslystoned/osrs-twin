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

/* =========================================================================
 * v0.3 PvM Combat Triangle: Ranged, Magic, Protection Prayers & Eating
 * ========================================================================= */

int32_t frs_combat_ranged_max_hit(int32_t effective_ranged, int32_t ranged_strength_bonus,
                                  double gear_mult) {
  int64_t num  = (int64_t)effective_ranged * ((int64_t)ranged_strength_bonus + 64LL) + 320LL;
  int64_t base = (num >= 0LL) ? (num / 640LL) : -(((-num) + 639LL) / 640LL);
  double  val  = floor((double)base * gear_mult);
  if (isnan(val) || val <= 0.0) {
    return 0;
  }
  return (int32_t)val;
}

int32_t frs_combat_ranged_attack_roll(int32_t effective_ranged, int32_t ranged_attack_bonus,
                                      double gear_mult) {
  double raw = (double)effective_ranged * (double)((int64_t)ranged_attack_bonus + 64LL) * gear_mult;
  double val = floor(raw);
  if (isnan(val) || val <= 0.0) {
    return 0;
  }
  return (int32_t)val;
}

int32_t frs_combat_magic_max_hit(int32_t base_max_hit, double magic_dmg_mult) {
  if (base_max_hit <= 0 || isnan(magic_dmg_mult) || magic_dmg_mult <= 0.0) {
    return 0;
  }
  double val = floor((double)base_max_hit * magic_dmg_mult);
  if (isnan(val) || val <= 0.0) {
    return 0;
  }
  return (int32_t)val;
}

int32_t frs_combat_magic_attack_roll(int32_t effective_magic, int32_t magic_attack_bonus,
                                     double gear_mult) {
  double raw = (double)effective_magic * (double)((int64_t)magic_attack_bonus + 64LL) * gear_mult;
  double val = floor(raw);
  if (isnan(val) || val <= 0.0) {
    return 0;
  }
  return (int32_t)val;
}

int32_t frs_combat_npc_magic_defence_roll(int32_t npc_magic_lvl, int32_t npc_magic_def_bonus) {
  int64_t val = ((int64_t)npc_magic_lvl + 9LL) * ((int64_t)npc_magic_def_bonus + 64LL);
  if (val <= 0LL) {
    return 0;
  }
  return (int32_t)val;
}

int32_t frs_combat_projectile_delay_ticks(frs_attack_type_t atk_type, int32_t chebyshev_dist) {
  int32_t dist = (chebyshev_dist > 0) ? chebyshev_dist : 0;
  switch (atk_type) {
    case FRS_ATK_MELEE:
      return 1;
    case FRS_ATK_RANGED:
      return 1 + (3 + dist) / 6;
    case FRS_ATK_MAGIC:
      return 1 + (1 + dist) / 3;
    default:
      return 1;
  }
}

int32_t frs_combat_apply_prayer_damage(int32_t raw_damage, frs_attack_type_t incoming_type,
                                       frs_prayer_flags_t active_prayers, int is_pvp) {
  if (raw_damage <= 0) {
    return 0;
  }
  int is_protected = 0;
  switch (incoming_type) {
    case FRS_ATK_MELEE:
      is_protected = (active_prayers & FRS_PRAY_PROTECT_MELEE) != 0u;
      break;
    case FRS_ATK_RANGED:
      is_protected = (active_prayers & FRS_PRAY_PROTECT_MISSILES) != 0u;
      break;
    case FRS_ATK_MAGIC:
      is_protected = (active_prayers & FRS_PRAY_PROTECT_MAGIC) != 0u;
      break;
    default:
      is_protected = 0;
      break;
  }
  if (is_protected) {
    return is_pvp ? (int32_t)(((int64_t)raw_damage * 6LL) / 10LL) : 0;
  }
  return raw_damage;
}

double frs_combat_prayer_drain_per_tick(frs_prayer_flags_t active_prayers, int32_t prayer_bonus) {
  int32_t drain_effect = 0;
  if ((active_prayers & FRS_PRAY_PROTECT_MELEE) != 0u)    drain_effect += 12;
  if ((active_prayers & FRS_PRAY_PROTECT_MISSILES) != 0u) drain_effect += 12;
  if ((active_prayers & FRS_PRAY_PROTECT_MAGIC) != 0u)    drain_effect += 12;
  if ((active_prayers & FRS_PRAY_EAGLE_EYE) != 0u)        drain_effect += 12;
  if ((active_prayers & FRS_PRAY_MYSTIC_MIGHT) != 0u)     drain_effect += 12;
  if ((active_prayers & FRS_PRAY_PIETY) != 0u)            drain_effect += 24;
  if ((active_prayers & FRS_PRAY_RIGOUR) != 0u)           drain_effect += 24;
  if ((active_prayers & FRS_PRAY_AUGURY) != 0u)           drain_effect += 24;
  if (drain_effect == 0) {
    return 0.0;
  }
  int32_t bonus      = (prayer_bonus > 0) ? prayer_bonus : 0;
  double  resistance = 60.0 + 2.0 * (double)bonus;
  return (double)drain_effect / resistance;
}

frs_status_t frs_combat_eat_food(int32_t current_hp, int32_t max_hp,
                                 const frs_food_spec_t* food,
                                 int32_t* out_new_hp, int32_t* out_attack_delay_delta) {
  if (food == NULL || out_new_hp == NULL || out_attack_delay_delta == NULL || max_hp <= 0) {
    return FRS_ERR_INVALID_ARG;
  }
  int32_t cap  = food->allow_overheal ? (max_hp + (max_hp / 10) + 3) : max_hp;
  int32_t heal = (food->heal_hp > 0) ? food->heal_hp : 0;
  if (current_hp > cap) {
    *out_new_hp = current_hp;
  } else {
    int64_t sum = (int64_t)current_hp + (int64_t)heal;
    *out_new_hp = (sum > (int64_t)cap) ? cap : (int32_t)sum;
  }
  *out_attack_delay_delta = food->eat_delay_ticks;
  return FRS_OK;
}
