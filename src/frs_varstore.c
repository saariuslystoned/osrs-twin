/*
 * freerunescape - Varp / Varbit 32-Bit Bit-Slice Store
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#include "frs_internal.h"

#include <stdlib.h>
#include <string.h>

frs_varstore_t* frs_varstore_create(uint32_t max_varps, uint32_t max_varbits) {
  if (max_varps == 0u) {
    return NULL;
  }
  frs_varstore_t* store = (frs_varstore_t*)calloc(1u, sizeof(*store));
  if (store == NULL) {
    return NULL;
  }
  store->varps = (int32_t*)calloc((size_t)max_varps, sizeof(int32_t));
  if (store->varps == NULL) {
    free(store);
    return NULL;
  }
  if (max_varbits > 0u) {
    store->varbits = (frs_varbit_def_t*)calloc((size_t)max_varbits, sizeof(frs_varbit_def_t));
    store->varbit_defined = (uint8_t*)calloc((size_t)max_varbits, sizeof(uint8_t));
    if (store->varbits == NULL || store->varbit_defined == NULL) {
      free(store->varbits);
      free(store->varbit_defined);
      free(store->varps);
      free(store);
      return NULL;
    }
  }
  store->max_varps   = max_varps;
  store->max_varbits = max_varbits;
  return store;
}

void frs_varstore_destroy(frs_varstore_t* store) {
  if (store == NULL) {
    return;
  }
  free(store->varps);
  free(store->varbits);
  free(store->varbit_defined);
  free(store);
}

void frs_varstore_reset(frs_varstore_t* store) {
  if (store == NULL || store->varps == NULL) {
    return;
  }
  memset(store->varps, 0, (size_t)store->max_varps * sizeof(int32_t));
}

frs_status_t frs_varstore_define_varbit(frs_varstore_t* store, uint32_t varbit_id,
                                        uint32_t base_varp, uint8_t lsb, uint8_t msb) {
  if (store == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (lsb > msb || msb >= 32u) {
    return FRS_ERR_INVALID_ARG;
  }
  if (varbit_id >= store->max_varbits || base_varp >= store->max_varps) {
    return FRS_ERR_OOB;
  }
  frs_varbit_def_t def;
  def.varbit_id = varbit_id;
  def.base_varp = base_varp;
  def.lsb       = lsb;
  def.msb       = msb;
  def._pad      = 0u;
  store->varbits[varbit_id]        = def;
  store->varbit_defined[varbit_id] = 1u;
  return FRS_OK;
}

frs_status_t frs_varstore_get_varp(const frs_varstore_t* store, uint32_t varp_id,
                                   int32_t* out_val) {
  if (store == NULL || out_val == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (varp_id >= store->max_varps) {
    return FRS_ERR_OOB;
  }
  *out_val = store->varps[varp_id];
  return FRS_OK;
}

frs_status_t frs_varstore_set_varp(frs_varstore_t* store, uint32_t varp_id, int32_t val) {
  if (store == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (varp_id >= store->max_varps) {
    return FRS_ERR_OOB;
  }
  store->varps[varp_id] = val;
  return FRS_OK;
}

static inline uint32_t varbit_mask(uint8_t lsb, uint8_t msb) {
  uint32_t width = (uint32_t)(msb - lsb) + 1u;
  return (width >= 32u) ? 0xFFFFFFFFu : ((1u << width) - 1u);
}

frs_status_t frs_varstore_get_varbit(const frs_varstore_t* store, uint32_t varbit_id,
                                     uint32_t* out_val) {
  if (store == NULL || out_val == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (varbit_id >= store->max_varbits) {
    return FRS_ERR_OOB;
  }
  if (store->varbit_defined[varbit_id] == 0u) {
    return FRS_ERR_NOT_FOUND;
  }
  frs_varbit_def_t def = store->varbits[varbit_id];
  uint32_t mask = varbit_mask(def.lsb, def.msb);
  uint32_t raw  = (uint32_t)store->varps[def.base_varp];
  *out_val = (raw >> def.lsb) & mask;
  return FRS_OK;
}

frs_status_t frs_varstore_set_varbit(frs_varstore_t* store, uint32_t varbit_id, uint32_t val) {
  if (store == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (varbit_id >= store->max_varbits) {
    return FRS_ERR_OOB;
  }
  if (store->varbit_defined[varbit_id] == 0u) {
    return FRS_ERR_NOT_FOUND;
  }
  frs_varbit_def_t def = store->varbits[varbit_id];
  uint32_t mask = varbit_mask(def.lsb, def.msb);
  uint32_t raw  = (uint32_t)store->varps[def.base_varp];
  uint32_t shifted_mask = mask << def.lsb;
  raw = (raw & ~shifted_mask) | ((val & mask) << def.lsb);
  store->varps[def.base_varp] = (int32_t)raw;
  return FRS_OK;
}
