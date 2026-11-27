/*
 * freerunescape - Internal C11 Core Runtime Structures
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef FRS_INTERNAL_H_
#define FRS_INTERNAL_H_

#include "freerunescape.h"

#include <stdint.h>

struct frs_collision_map {
  uint32_t              width;
  uint32_t              height;
  frs_collision_flag_t* flags; /* Column-major: flags[(size_t)x * height + (size_t)y] */
};

struct frs_varstore {
  uint32_t          max_varps;
  uint32_t          max_varbits;
  int32_t*          varps;
  frs_varbit_def_t* varbits;
  uint8_t*          varbit_defined;
};

#endif /* FRS_INTERNAL_H_ */
