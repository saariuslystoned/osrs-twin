/*
 * freerunescape - 32-Bit Tile CollisionMap, OSRS BFS, 16.16 DDA LoS & LoW
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#include "frs_internal.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

static inline frs_collision_flag_t colmap_read_unchecked(
    const frs_collision_map_t* map, int32_t x, int32_t y) {
  return map->flags[(size_t)x * (size_t)map->height + (size_t)y];
}

static inline void colmap_write_unchecked(
    frs_collision_map_t* map, int32_t x, int32_t y, frs_collision_flag_t val) {
  map->flags[(size_t)x * (size_t)map->height + (size_t)y] = val;
}

frs_collision_map_t* frs_colmap_create(uint32_t width, uint32_t height) {
  if (width == 0u || height == 0u) {
    return NULL;
  }
  size_t w = (size_t)width;
  size_t h = (size_t)height;
  if (w > SIZE_MAX / h) {
    return NULL;
  }
  size_t count = w * h;
  if (count > SIZE_MAX / sizeof(frs_collision_flag_t)) {
    return NULL;
  }

  frs_collision_map_t* map = (frs_collision_map_t*)malloc(sizeof(*map));
  if (map == NULL) {
    return NULL;
  }
  map->flags = (frs_collision_flag_t*)calloc(count, sizeof(frs_collision_flag_t));
  if (map->flags == NULL) {
    free(map);
    return NULL;
  }
  map->width = width;
  map->height = height;
  return map;
}

void frs_colmap_destroy(frs_collision_map_t* map) {
  if (map == NULL) {
    return;
  }
  free(map->flags);
  free(map);
}

void frs_colmap_clear(frs_collision_map_t* map) {
  if (map == NULL || map->flags == NULL) {
    return;
  }
  size_t count = (size_t)map->width * (size_t)map->height;
  memset(map->flags, 0, count * sizeof(frs_collision_flag_t));
}

uint32_t frs_colmap_width(const frs_collision_map_t* map) {
  return (map != NULL) ? map->width : 0u;
}

uint32_t frs_colmap_height(const frs_collision_map_t* map) {
  return (map != NULL) ? map->height : 0u;
}

int frs_colmap_in_bounds(const frs_collision_map_t* map, int32_t x, int32_t y) {
  if (map == NULL || x < 0 || y < 0) {
    return 0;
  }
  return ((uint32_t)x < map->width && (uint32_t)y < map->height) ? 1 : 0;
}

frs_collision_flag_t frs_colmap_get(const frs_collision_map_t* map, int32_t x, int32_t y) {
  if (!frs_colmap_in_bounds(map, x, y)) {
    return FRS_COL_BLOCK_ALL;
  }
  return colmap_read_unchecked(map, x, y);
}

void frs_colmap_set(frs_collision_map_t* map, int32_t x, int32_t y, frs_collision_flag_t flags) {
  if (!frs_colmap_in_bounds(map, x, y)) {
    return;
  }
  colmap_write_unchecked(map, x, y, flags);
}

void frs_colmap_add(frs_collision_map_t* map, int32_t x, int32_t y, frs_collision_flag_t mask) {
  if (!frs_colmap_in_bounds(map, x, y)) {
    return;
  }
  size_t idx = (size_t)x * (size_t)map->height + (size_t)y;
  map->flags[idx] |= mask;
}

void frs_colmap_clear_mask(frs_collision_map_t* map, int32_t x, int32_t y,
                           frs_collision_flag_t mask) {
  if (!frs_colmap_in_bounds(map, x, y)) {
    return;
  }
  size_t idx = (size_t)x * (size_t)map->height + (size_t)y;
  map->flags[idx] &= ~mask;
}

frs_status_t frs_colmap_load_dense(frs_collision_map_t* map,
                                   const frs_collision_flag_t* flags, uint32_t count) {
  if (map == NULL || map->flags == NULL || flags == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  size_t total = (size_t)map->width * (size_t)map->height;
  if ((size_t)count != total) {
    return FRS_ERR_INVALID_ARG;
  }
  memmove(map->flags, flags, total * sizeof(frs_collision_flag_t));
  return FRS_OK;
}

frs_status_t frs_colmap_load_sparse(frs_collision_map_t* map,
                                    const uint16_t* xs, const uint16_t* ys,
                                    const frs_collision_flag_t* flags, uint32_t count,
                                    int clear_first) {
  if (map == NULL || map->flags == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (count > 0u && (xs == NULL || ys == NULL || flags == NULL)) {
    return FRS_ERR_INVALID_ARG;
  }
  for (uint32_t i = 0u; i < count; ++i) {
    if ((uint32_t)xs[i] >= map->width || (uint32_t)ys[i] >= map->height) {
      return FRS_ERR_OOB;
    }
  }
  if (clear_first != 0) {
    frs_colmap_clear(map);
  }
  for (uint32_t i = 0u; i < count; ++i) {
    colmap_write_unchecked(map, (int32_t)xs[i], (int32_t)ys[i], flags[i]);
  }
  return FRS_OK;
}

frs_status_t frs_colmap_dump_dense(const frs_collision_map_t* map,
                                   frs_collision_flag_t* out_flags, uint32_t count) {
  if (map == NULL || map->flags == NULL || out_flags == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  size_t total = (size_t)map->width * (size_t)map->height;
  if ((size_t)count != total) {
    return FRS_ERR_INVALID_ARG;
  }
  memmove(out_flags, map->flags, total * sizeof(frs_collision_flag_t));
  return FRS_OK;
}

uint32_t frs_colmap_count_matching(const frs_collision_map_t* map,
                                   frs_collision_flag_t mask) {
  if (map == NULL || map->flags == NULL) {
    return 0u;
  }
  size_t total = (size_t)map->width * (size_t)map->height;
  uint32_t matched = 0u;
  if (mask == 0u) {
    for (size_t i = 0u; i < total; ++i) {
      if (map->flags[i] != 0u) {
        matched++;
      }
    }
  } else {
    for (size_t i = 0u; i < total; ++i) {
      if ((map->flags[i] & mask) != 0u) {
        matched++;
      }
    }
  }
  return matched;
}

static char normalize_side(char side) {
  if (side >= 'a' && side <= 'z') {
    return (char)(side - ('a' - 'A'));
  }
  return side;
}

frs_status_t frs_colmap_add_cardinal_wall(frs_collision_map_t* map, int32_t x, int32_t y,
                                          char side, int blocks_projectile) {
  if (map == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  char s = normalize_side(side);
  if (s != 'N' && s != 'E' && s != 'S' && s != 'W') {
    return FRS_ERR_INVALID_ARG;
  }
  if (!frs_colmap_in_bounds(map, x, y)) {
    return FRS_ERR_OOB;
  }

  switch (s) {
    case 'N':
      frs_colmap_add(map, x, y, FRS_COL_W_N | (blocks_projectile ? FRS_COL_V_N : 0u));
      frs_colmap_add(map, x, y + 1, FRS_COL_W_S | (blocks_projectile ? FRS_COL_V_S : 0u));
      break;
    case 'S':
      frs_colmap_add(map, x, y, FRS_COL_W_S | (blocks_projectile ? FRS_COL_V_S : 0u));
      frs_colmap_add(map, x, y - 1, FRS_COL_W_N | (blocks_projectile ? FRS_COL_V_N : 0u));
      break;
    case 'E':
      frs_colmap_add(map, x, y, FRS_COL_W_E | (blocks_projectile ? FRS_COL_V_E : 0u));
      frs_colmap_add(map, x + 1, y, FRS_COL_W_W | (blocks_projectile ? FRS_COL_V_W : 0u));
      break;
    case 'W':
      frs_colmap_add(map, x, y, FRS_COL_W_W | (blocks_projectile ? FRS_COL_V_W : 0u));
      frs_colmap_add(map, x - 1, y, FRS_COL_W_E | (blocks_projectile ? FRS_COL_V_E : 0u));
      break;
    default:
      return FRS_ERR_INVALID_ARG;
  }
  return FRS_OK;
}

frs_status_t frs_colmap_remove_cardinal_wall(frs_collision_map_t* map, int32_t x, int32_t y,
                                             char side) {
  if (map == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  char s = normalize_side(side);
  if (s != 'N' && s != 'E' && s != 'S' && s != 'W') {
    return FRS_ERR_INVALID_ARG;
  }
  if (!frs_colmap_in_bounds(map, x, y)) {
    return FRS_ERR_OOB;
  }

  switch (s) {
    case 'N':
      frs_colmap_clear_mask(map, x, y, FRS_COL_W_N | FRS_COL_V_N);
      frs_colmap_clear_mask(map, x, y + 1, FRS_COL_W_S | FRS_COL_V_S);
      break;
    case 'S':
      frs_colmap_clear_mask(map, x, y, FRS_COL_W_S | FRS_COL_V_S);
      frs_colmap_clear_mask(map, x, y - 1, FRS_COL_W_N | FRS_COL_V_N);
      break;
    case 'E':
      frs_colmap_clear_mask(map, x, y, FRS_COL_W_E | FRS_COL_V_E);
      frs_colmap_clear_mask(map, x + 1, y, FRS_COL_W_W | FRS_COL_V_W);
      break;
    case 'W':
      frs_colmap_clear_mask(map, x, y, FRS_COL_W_W | FRS_COL_V_W);
      frs_colmap_clear_mask(map, x - 1, y, FRS_COL_W_E | FRS_COL_V_E);
      break;
    default:
      return FRS_ERR_INVALID_ARG;
  }
  return FRS_OK;
}

void frs_colmap_set_solid_object(frs_collision_map_t* map, int32_t x, int32_t y,
                                 int blocks_projectile) {
  frs_colmap_add(map, x, y, FRS_COL_LOC | (blocks_projectile ? FRS_COL_VIS_LOC : 0u));
}

static int colmap_can_step_impl(const frs_collision_map_t* map, int32_t x, int32_t y,
                                int32_t dx, int32_t dy, int is_npc) {
  if (map == NULL) {
    return 0;
  }
  if (dx == 0 && dy == 0) {
    return frs_colmap_in_bounds(map, x, y);
  }
  if (dx < -1 || dx > 1 || dy < -1 || dy > 1) {
    return 0;
  }
  int32_t nx = x + dx;
  int32_t ny = y + dy;
  if (!frs_colmap_in_bounds(map, x, y) || !frs_colmap_in_bounds(map, nx, ny)) {
    return 0;
  }

  frs_collision_flag_t w_n  = is_npc ? FRS_COL_NPC_WALK_N  : FRS_COL_PL_WALK_N;
  frs_collision_flag_t w_e  = is_npc ? FRS_COL_NPC_WALK_E  : FRS_COL_PL_WALK_E;
  frs_collision_flag_t w_s  = is_npc ? FRS_COL_NPC_WALK_S  : FRS_COL_PL_WALK_S;
  frs_collision_flag_t w_w  = is_npc ? FRS_COL_NPC_WALK_W  : FRS_COL_PL_WALK_W;
  frs_collision_flag_t w_nw = is_npc ? FRS_COL_NPC_WALK_NW : FRS_COL_PL_WALK_NW;
  frs_collision_flag_t w_ne = is_npc ? FRS_COL_NPC_WALK_NE : FRS_COL_PL_WALK_NE;
  frs_collision_flag_t w_se = is_npc ? FRS_COL_NPC_WALK_SE : FRS_COL_PL_WALK_SE;
  frs_collision_flag_t w_sw = is_npc ? FRS_COL_NPC_WALK_SW : FRS_COL_PL_WALK_SW;

  frs_collision_flag_t src = colmap_read_unchecked(map, x, y);
  frs_collision_flag_t dst = colmap_read_unchecked(map, nx, ny);

  /* Cardinal steps */
  if (dx == -1 && dy == 0) {
    return ((dst & w_e) == 0u && (src & FRS_COL_W_W) == 0u) ? 1 : 0;
  }
  if (dx == 1 && dy == 0) {
    return ((dst & w_w) == 0u && (src & FRS_COL_W_E) == 0u) ? 1 : 0;
  }
  if (dx == 0 && dy == -1) {
    return ((dst & w_n) == 0u && (src & FRS_COL_W_S) == 0u) ? 1 : 0;
  }
  if (dx == 0 && dy == 1) {
    return ((dst & w_s) == 0u && (src & FRS_COL_W_N) == 0u) ? 1 : 0;
  }

  /* Diagonal steps: destination corner mask + both orthogonal intermediates + diagonal walls */
  if (dx == -1 && dy == -1) { /* SW */
    frs_collision_flag_t side_x = colmap_read_unchecked(map, x - 1, y);
    frs_collision_flag_t side_y = colmap_read_unchecked(map, x, y - 1);
    return ((dst & w_ne) == 0u &&
            (side_x & w_e) == 0u &&
            (side_y & w_n) == 0u &&
            (src & (FRS_COL_W_W | FRS_COL_W_S | FRS_COL_W_SW)) == 0u &&
            (side_x & FRS_COL_W_S) == 0u &&
            (side_y & FRS_COL_W_W) == 0u) ? 1 : 0;
  }
  if (dx == 1 && dy == -1) { /* SE */
    frs_collision_flag_t side_x = colmap_read_unchecked(map, x + 1, y);
    frs_collision_flag_t side_y = colmap_read_unchecked(map, x, y - 1);
    return ((dst & w_nw) == 0u &&
            (side_x & w_w) == 0u &&
            (side_y & w_n) == 0u &&
            (src & (FRS_COL_W_E | FRS_COL_W_S | FRS_COL_W_SE)) == 0u &&
            (side_x & FRS_COL_W_S) == 0u &&
            (side_y & FRS_COL_W_E) == 0u) ? 1 : 0;
  }
  if (dx == -1 && dy == 1) { /* NW */
    frs_collision_flag_t side_x = colmap_read_unchecked(map, x - 1, y);
    frs_collision_flag_t side_y = colmap_read_unchecked(map, x, y + 1);
    return ((dst & w_se) == 0u &&
            (side_x & w_e) == 0u &&
            (side_y & w_s) == 0u &&
            (src & (FRS_COL_W_W | FRS_COL_W_N | FRS_COL_W_NW)) == 0u &&
            (side_x & FRS_COL_W_N) == 0u &&
            (side_y & FRS_COL_W_W) == 0u) ? 1 : 0;
  }
  /* NE (dx == 1, dy == 1) */
  frs_collision_flag_t side_x = colmap_read_unchecked(map, x + 1, y);
  frs_collision_flag_t side_y = colmap_read_unchecked(map, x, y + 1);
  return ((dst & w_sw) == 0u &&
          (side_x & w_w) == 0u &&
          (side_y & w_s) == 0u &&
          (src & (FRS_COL_W_E | FRS_COL_W_N | FRS_COL_W_NE)) == 0u &&
          (side_x & FRS_COL_W_N) == 0u &&
          (side_y & FRS_COL_W_E) == 0u) ? 1 : 0;
}

int frs_colmap_can_step_player(const frs_collision_map_t* map,
                               int32_t x, int32_t y, int32_t dx, int32_t dy) {
  return colmap_can_step_impl(map, x, y, dx, dy, 0);
}

int frs_colmap_can_step_npc(const frs_collision_map_t* map,
                            int32_t x, int32_t y, int32_t dx, int32_t dy) {
  return colmap_can_step_impl(map, x, y, dx, dy, 1);
}

int frs_colmap_line_of_sight(const frs_collision_map_t* map,
                             int32_t x0, int32_t y0, int32_t x1, int32_t y1,
                             int symmetric_mode) {
  if (map == NULL) {
    return 0;
  }
  if (x0 == x1 && y0 == y1) {
    return 1;
  }
  if (!frs_colmap_in_bounds(map, x0, y0) || !frs_colmap_in_bounds(map, x1, y1)) {
    return 0;
  }

  int32_t cx = x0;
  int32_t cy = y0;
  int32_t tx = x1;
  int32_t ty = y1;

  if (symmetric_mode != 0) {
    /* Canonicalize endpoints FIRST so LoS(A, B) == LoS(B, A) holds unconditionally. */
    if (cx > tx || (cx == tx && cy > ty)) {
      int32_t tmp_x = cx;
      int32_t tmp_y = cy;
      cx = tx;
      cy = ty;
      tx = tmp_x;
      ty = tmp_y;
    }
    if ((colmap_read_unchecked(map, cx, cy) & FRS_COL_LOS_START_BLOCKED) != 0u) {
      return 0;
    }
  }

  int64_t dx  = (int64_t)tx - (int64_t)cx;
  int64_t dy  = (int64_t)ty - (int64_t)cy;
  int64_t adx = (dx >= 0) ? dx : -dx;
  int64_t ady = (dy >= 0) ? dy : -dy;
  int32_t sx  = (dx > 0) ? 1 : ((dx < 0) ? -1 : 0);
  int32_t sy  = (dy > 0) ? 1 : ((dy < 0) ? -1 : 0);

  if (symmetric_mode != 0 && adx == ady) {
    frs_collision_flag_t x_start_wall = (sx > 0) ? FRS_COL_V_E : FRS_COL_V_W;
    frs_collision_flag_t y_start_wall = (sy > 0) ? FRS_COL_V_N : FRS_COL_V_S;
    frs_collision_flag_t x_inter =
        (sx > 0) ? FRS_COL_LOS_INTERMEDIATE_E : FRS_COL_LOS_INTERMEDIATE_W;
    frs_collision_flag_t y_inter =
        (sy > 0) ? FRS_COL_LOS_INTERMEDIATE_N : FRS_COL_LOS_INTERMEDIATE_S;
    int first = 1;
    while (cx != tx) {
      int yx_ok;
      int xy_ok;
      if (first) {
        yx_ok = ((colmap_read_unchecked(map, cx, cy) & y_start_wall) == 0u) &&
                ((colmap_read_unchecked(map, cx, cy + sy) & x_inter) == 0u);
        xy_ok = ((colmap_read_unchecked(map, cx, cy) & x_start_wall) == 0u) &&
                ((colmap_read_unchecked(map, cx + sx, cy) & y_inter) == 0u);
        first = 0;
      } else {
        yx_ok = ((colmap_read_unchecked(map, cx, cy) & y_inter) == 0u) &&
                ((colmap_read_unchecked(map, cx, cy + sy) & x_inter) == 0u);
        xy_ok = ((colmap_read_unchecked(map, cx, cy) & x_inter) == 0u) &&
                ((colmap_read_unchecked(map, cx + sx, cy) & y_inter) == 0u);
      }
      if (!yx_ok && !xy_ok) {
        return 0;
      }
      cx += sx;
      cy += sy;
    }
    return 1;
  }

  /* 16.16 fixed-point DDA: X-major iff ady < adx, else Y-major.
   * Peeled first step uses VIS_*_NON_PC (omits bit 19 BLOCK_NPC_AND_PLAYERS).
   * Intermediate steps include bit 19 (0x010Axxxx / 0x010B0000).
   * Target tile (tx, ty) is intentionally exempted. */
  if (ady < adx) {
    int64_t slope = (ady << 16) / adx;
    frs_collision_flag_t start_maj =
        (sx > 0) ? FRS_COL_VIS_E_NON_PC : FRS_COL_VIS_W_NON_PC;
    frs_collision_flag_t inter_maj =
        (sx > 0) ? FRS_COL_LOS_INTERMEDIATE_E : FRS_COL_LOS_INTERMEDIATE_W;
    frs_collision_flag_t inter_min =
        (sy > 0) ? FRS_COL_LOS_INTERMEDIATE_N : FRS_COL_LOS_INTERMEDIATE_S;

    if ((colmap_read_unchecked(map, cx, cy) & start_maj) != 0u) {
      return 0;
    }
    cx += sx;
    int64_t acc;
    if (slope < 0x8000) {
      acc = slope + 0x8000;
    } else {
      acc = slope - 0x8000;
      if ((colmap_read_unchecked(map, cx, cy) & inter_min) != 0u) {
        return 0;
      }
      cy += sy;
    }

    while (cx != tx) {
      if ((colmap_read_unchecked(map, cx, cy) & inter_maj) != 0u) {
        return 0;
      }
      cx += sx;
      acc += slope;
      if (acc > 0xFFFF) {
        acc -= 0x10000;
        if ((colmap_read_unchecked(map, cx, cy) & inter_min) != 0u) {
          return 0;
        }
        cy += sy;
      }
    }
  } else {
    int64_t slope = (adx << 16) / ady;
    frs_collision_flag_t start_maj =
        (sy > 0) ? FRS_COL_VIS_N_NON_PC : FRS_COL_VIS_S_NON_PC;
    frs_collision_flag_t inter_maj =
        (sy > 0) ? FRS_COL_LOS_INTERMEDIATE_N : FRS_COL_LOS_INTERMEDIATE_S;
    frs_collision_flag_t inter_min =
        (sx > 0) ? FRS_COL_LOS_INTERMEDIATE_E : FRS_COL_LOS_INTERMEDIATE_W;

    if ((colmap_read_unchecked(map, cx, cy) & start_maj) != 0u) {
      return 0;
    }
    cy += sy;
    int64_t acc;
    if (slope < 0x8000) {
      acc = slope + 0x8000;
    } else {
      acc = slope - 0x8000;
      if ((colmap_read_unchecked(map, cx, cy) & inter_min) != 0u) {
        return 0;
      }
      cx += sx;
    }

    while (cy != ty) {
      if ((colmap_read_unchecked(map, cx, cy) & inter_maj) != 0u) {
        return 0;
      }
      cy += sy;
      acc += slope;
      if (acc > 0xFFFF) {
        acc -= 0x10000;
        if ((colmap_read_unchecked(map, cx, cy) & inter_min) != 0u) {
          return 0;
        }
        cx += sx;
      }
    }
  }

  return 1;
}

int frs_colmap_line_of_walk(const frs_collision_map_t* map,
                            int32_t x0, int32_t y0, int32_t x1, int32_t y1) {
  if (map == NULL) {
    return 0;
  }
  if (x0 == x1 && y0 == y1) {
    return 1;
  }
  if (!frs_colmap_in_bounds(map, x0, y0) || !frs_colmap_in_bounds(map, x1, y1)) {
    return 0;
  }

  int32_t cx  = x0;
  int32_t cy  = y0;
  int64_t dx  = (int64_t)x1 - (int64_t)cx;
  int64_t dy  = (int64_t)y1 - (int64_t)cy;
  int64_t adx = (dx >= 0) ? dx : -dx;
  int64_t ady = (dy >= 0) ? dy : -dy;
  int32_t sx  = (dx > 0) ? 1 : ((dx < 0) ? -1 : 0);
  int32_t sy  = (dy > 0) ? 1 : ((dy < 0) ? -1 : 0);
  int64_t acc = 0x8000;

  if (ady < adx) {
    int64_t slope = (ady << 16) / adx;
    frs_collision_flag_t maj_mask = (sx > 0) ? FRS_COL_PL_WALK_E : FRS_COL_PL_WALK_W;
    frs_collision_flag_t min_mask = (sy > 0) ? FRS_COL_PL_WALK_N : FRS_COL_PL_WALK_S;
    while (cx != x1) {
      if ((colmap_read_unchecked(map, cx, cy) & maj_mask) != 0u) {
        return 0;
      }
      cx += sx;
      acc += slope;
      if (acc > 0xFFFF) {
        acc -= 0x10000;
        if ((colmap_read_unchecked(map, cx, cy) & min_mask) != 0u) {
          return 0;
        }
        cy += sy;
      }
    }
  } else {
    int64_t slope = (adx << 16) / ady;
    frs_collision_flag_t maj_mask = (sy > 0) ? FRS_COL_PL_WALK_N : FRS_COL_PL_WALK_S;
    frs_collision_flag_t min_mask = (sx > 0) ? FRS_COL_PL_WALK_E : FRS_COL_PL_WALK_W;
    while (cy != y1) {
      if ((colmap_read_unchecked(map, cx, cy) & maj_mask) != 0u) {
        return 0;
      }
      cy += sy;
      acc += slope;
      if (acc > 0xFFFF) {
        acc -= 0x10000;
        if ((colmap_read_unchecked(map, cx, cy) & min_mask) != 0u) {
          return 0;
        }
        cx += sx;
      }
    }
  }

  return ((colmap_read_unchecked(map, x1, y1) & FRS_COL_SQ_BLOCKED) == 0u) ? 1 : 0;
}

/* Exact OSRS BFS expansion order: W, E, S, N, SW, SE, NW, NE */
static const int32_t kBfsDirs[8][2] = {
  {-1,  0},
  { 1,  0},
  { 0, -1},
  { 0,  1},
  {-1, -1},
  { 1, -1},
  {-1,  1},
  { 1,  1}
};

#define FRS_BFS_STACK_TILES 4096u

int32_t frs_colmap_bfs_path_to_any(const frs_collision_map_t* map,
                                   int32_t start_x, int32_t start_y,
                                   const int32_t* goal_xs, const int32_t* goal_ys,
                                   uint32_t goal_count,
                                   int is_npc, int allow_partial,
                                   int32_t max_nodes,
                                   int32_t* out_xs, int32_t* out_ys,
                                   int32_t max_steps) {
  if (map == NULL || goal_xs == NULL || goal_ys == NULL || goal_count == 0u || max_steps < 0) {
    return (int32_t)FRS_ERR_INVALID_ARG;
  }
  if (max_steps > 0 && (out_xs == NULL || out_ys == NULL)) {
    return (int32_t)FRS_ERR_INVALID_ARG;
  }
  if (!frs_colmap_in_bounds(map, start_x, start_y)) {
    return 0;
  }

  uint32_t valid_goals = 0u;
  for (uint32_t i = 0u; i < goal_count; ++i) {
    if (frs_colmap_in_bounds(map, goal_xs[i], goal_ys[i])) {
      if (goal_xs[i] == start_x && goal_ys[i] == start_y) {
        return 0;
      }
      valid_goals++;
    }
  }
  if (valid_goals == 0u) {
    return 0;
  }

  size_t total = (size_t)map->width * (size_t)map->height;
  int32_t stack_parent[FRS_BFS_STACK_TILES];
  int32_t stack_cost[FRS_BFS_STACK_TILES];
  int32_t stack_queue[FRS_BFS_STACK_TILES];
  uint8_t stack_is_goal[FRS_BFS_STACK_TILES];

  int32_t* parent  = stack_parent;
  int32_t* cost    = stack_cost;
  int32_t* queue   = stack_queue;
  uint8_t* is_goal = stack_is_goal;
  int heap_alloc = 0;

  if (total > FRS_BFS_STACK_TILES) {
    parent  = (int32_t*)malloc(total * sizeof(int32_t));
    cost    = (int32_t*)malloc(total * sizeof(int32_t));
    queue   = (int32_t*)malloc(total * sizeof(int32_t));
    is_goal = (uint8_t*)calloc(total, sizeof(uint8_t));
    if (parent == NULL || cost == NULL || queue == NULL || is_goal == NULL) {
      free(parent);
      free(cost);
      free(queue);
      free(is_goal);
      return (int32_t)FRS_ERR_NO_MEMORY;
    }
    heap_alloc = 1;
  } else {
    memset(is_goal, 0, total * sizeof(uint8_t));
  }

  for (size_t i = 0u; i < total; ++i) {
    parent[i] = -1;
    cost[i]   = -1;
  }

  int32_t h = (int32_t)map->height;
  for (uint32_t i = 0u; i < goal_count; ++i) {
    if (frs_colmap_in_bounds(map, goal_xs[i], goal_ys[i])) {
      is_goal[(size_t)goal_xs[i] * (size_t)h + (size_t)goal_ys[i]] = 1u;
    }
  }

  int32_t start_idx = start_x * h + start_y;
  parent[start_idx] = start_idx;
  cost[start_idx]   = 0;

  size_t q_head = 0u;
  size_t q_tail = 0u;
  queue[q_tail++] = start_idx;

  int32_t limit = (max_nodes > 0) ? max_nodes : 16384;
  int32_t explored = 0;
  int32_t found_idx = -1;

  while (q_head < q_tail && explored < limit) {
    int32_t cur_idx = queue[q_head++];
    int32_t cx = cur_idx / h;
    int32_t cy = cur_idx % h;
    int32_t next_cost = cost[cur_idx] + 1;
    explored++;

    for (int d = 0; d < 8; ++d) {
      int32_t dx = kBfsDirs[d][0];
      int32_t dy = kBfsDirs[d][1];
      int32_t nx = cx + dx;
      int32_t ny = cy + dy;
      if (!frs_colmap_in_bounds(map, nx, ny)) {
        continue;
      }
      int32_t nxt_idx = nx * h + ny;
      if (cost[nxt_idx] >= 0) {
        continue;
      }
      if (!colmap_can_step_impl(map, cx, cy, dx, dy, is_npc)) {
        continue;
      }
      parent[nxt_idx] = cur_idx;
      cost[nxt_idx]   = next_cost;
      if (is_goal[nxt_idx] != 0u) {
        found_idx = nxt_idx;
        break;
      }
      queue[q_tail++] = nxt_idx;
    }
    if (found_idx >= 0) {
      break;
    }
  }

  int32_t target_idx = found_idx;

  /* Exact OSRS alternative-path fallback:
   * Post-BFS 21x21 scan over [goal_x-10..goal_x+10] x [goal_y-10..goal_y+10],
   * requiring cost < 100, minimizing (dist_sq, bfs_cost, x, y) (SW-most tile wins ties). */
  if (target_idx < 0 && allow_partial != 0) {
    int32_t min_gx = INT32_MAX;
    int32_t max_gx = INT32_MIN;
    int32_t min_gy = INT32_MAX;
    int32_t max_gy = INT32_MIN;
    for (uint32_t i = 0u; i < goal_count; ++i) {
      if (!frs_colmap_in_bounds(map, goal_xs[i], goal_ys[i])) {
        continue;
      }
      if (goal_xs[i] < min_gx) min_gx = goal_xs[i];
      if (goal_xs[i] > max_gx) max_gx = goal_xs[i];
      if (goal_ys[i] < min_gy) min_gy = goal_ys[i];
      if (goal_ys[i] > max_gy) max_gy = goal_ys[i];
    }

    int32_t scan_x0 = (min_gx - 10 > 0) ? (min_gx - 10) : 0;
    int32_t scan_x1 = (max_gx + 10 < (int32_t)map->width - 1) ? (max_gx + 10) : ((int32_t)map->width - 1);
    int32_t scan_y0 = (min_gy - 10 > 0) ? (min_gy - 10) : 0;
    int32_t scan_y1 = (max_gy + 10 < (int32_t)map->height - 1) ? (max_gy + 10) : ((int32_t)map->height - 1);

    int64_t best_dist_sq = INT64_MAX;
    int32_t best_cost    = INT32_MAX;
    int32_t best_idx     = -1;

    for (int32_t x = scan_x0; x <= scan_x1; ++x) {
      for (int32_t y = scan_y0; y <= scan_y1; ++y) {
        int32_t idx = x * h + y;
        int32_t c   = cost[idx];
        if (c < 0 || c >= 100) {
          continue;
        }
        int64_t min_d2 = INT64_MAX;
        int within_box = 0;
        for (uint32_t i = 0u; i < goal_count; ++i) {
          if (!frs_colmap_in_bounds(map, goal_xs[i], goal_ys[i])) {
            continue;
          }
          int64_t ddx = (int64_t)x - (int64_t)goal_xs[i];
          int64_t ddy = (int64_t)y - (int64_t)goal_ys[i];
          int64_t adx = (ddx >= 0) ? ddx : -ddx;
          int64_t ady = (ddy >= 0) ? ddy : -ddy;
          if (adx <= 10 && ady <= 10) {
            within_box = 1;
            int64_t d2 = ddx * ddx + ddy * ddy;
            if (d2 < min_d2) {
              min_d2 = d2;
            }
          }
        }
        if (!within_box) {
          continue;
        }
        if (min_d2 < best_dist_sq || (min_d2 == best_dist_sq && c < best_cost)) {
          best_dist_sq = min_d2;
          best_cost    = c;
          best_idx     = idx;
        }
      }
    }
    if (best_idx >= 0 && best_idx != start_idx) {
      target_idx = best_idx;
    }
  }

  int32_t result = 0;
  if (target_idx >= 0 && target_idx != start_idx) {
    /* Reconstruct reverse path into queue[] (guaranteed sufficient capacity) */
    int32_t path_len = 0;
    int32_t cur = target_idx;
    while (cur != start_idx && cur >= 0 && (size_t)path_len < total) {
      queue[path_len++] = cur;
      cur = parent[cur];
    }

    if (max_steps == 0 && out_xs == NULL && out_ys == NULL) {
      result = path_len;
    } else {
      int32_t emit = (path_len < max_steps) ? path_len : max_steps;
      for (int32_t i = 0; i < emit; ++i) {
        int32_t node = queue[path_len - 1 - i];
        out_xs[i] = node / h;
        out_ys[i] = node % h;
      }
      result = emit;
    }
  }

  if (heap_alloc) {
    free(parent);
    free(cost);
    free(queue);
    free(is_goal);
  }
  return result;
}

int32_t frs_colmap_bfs_path(const frs_collision_map_t* map,
                            int32_t start_x, int32_t start_y,
                            int32_t goal_x, int32_t goal_y,
                            int is_npc, int allow_partial,
                            int32_t max_nodes,
                            int32_t* out_xs, int32_t* out_ys,
                            int32_t max_steps) {
  return frs_colmap_bfs_path_to_any(
      map, start_x, start_y, &goal_x, &goal_y, 1u,
      is_npc, allow_partial, max_nodes, out_xs, out_ys, max_steps);
}

/* =========================================================================
 * v0.5 Atlas Spatial Analysis: C11 Safespot Scanner & Walkable Components
 * ========================================================================= */

static int npc_footprint_valid(const frs_collision_map_t* map, int32_t nx, int32_t ny, int32_t sz) {
  for (int32_t ox = 0; ox < sz; ++ox) {
    for (int32_t oy = 0; oy < sz; ++oy) {
      if (!frs_colmap_in_bounds(map, nx + ox, ny + oy)) {
        return 0;
      }
      if ((colmap_read_unchecked(map, nx + ox, ny + oy) & FRS_COL_NPC_SQ_BLOCKED) != 0u) {
        return 0;
      }
      /* Multi-tile NPCs cannot straddle internal walls or corner pillars */
      if (ox + 1 < sz && !colmap_can_step_impl(map, nx + ox, ny + oy, 1, 0, 1)) {
        return 0;
      }
      if (oy + 1 < sz && !colmap_can_step_impl(map, nx + ox, ny + oy, 0, 1, 1)) {
        return 0;
      }
      if (ox + 1 < sz && oy + 1 < sz && !colmap_can_step_impl(map, nx + ox, ny + oy, 1, 1, 1)) {
        return 0;
      }
    }
  }
  return 1;
}

static int npc_can_step_footprint(const frs_collision_map_t* map, int32_t nx, int32_t ny,
                                  int32_t sz, int32_t dx, int32_t dy) {
  if (dx == 0 && dy == 0) {
    return 1;
  }
  for (int32_t ox = 0; ox < sz; ++ox) {
    for (int32_t oy = 0; oy < sz; ++oy) {
      if (!colmap_can_step_impl(map, nx + ox, ny + oy, dx, dy, 1)) {
        return 0;
      }
    }
  }
  return 1;
}

static int npc_is_melee_adjacent(const frs_collision_map_t* map, int32_t nx, int32_t ny,
                                 int32_t sz, int32_t px, int32_t py) {
  /* An sxs NPC occupying [nx..nx+sz-1] x [ny..ny+sz-1] can melee a player at (px, py)
   * iff (px, py) is cardinally adjacent to an edge tile of the footprint without an edge wall. */
  if (px >= nx && px < nx + sz) {
    if (py == ny - 1) {
      return colmap_can_step_impl(map, px, ny, 0, -1, 1);
    }
    if (py == ny + sz) {
      return colmap_can_step_impl(map, px, ny + sz - 1, 0, 1, 1);
    }
  }
  if (py >= ny && py < ny + sz) {
    if (px == nx - 1) {
      return colmap_can_step_impl(map, nx, py, -1, 0, 1);
    }
    if (px == nx + sz) {
      return colmap_can_step_impl(map, nx + sz - 1, py, 1, 0, 1);
    }
  }
  return 0;
}

static int npc_greedy_chase_blocked(const frs_collision_map_t* map, int32_t nx, int32_t ny,
                                    int32_t sz, int32_t px, int32_t py) {
  /* Overlap or melee-adjacent without wall -> not safespotted */
  if (px >= nx && px < nx + sz && py >= ny && py < ny + sz) {
    return 0;
  }
  if (npc_is_melee_adjacent(map, nx, ny, sz, px, py)) {
    return 0;
  }

  /* Exact OSRS greedy NPC chase direction from SW anchor (nx, ny) toward (px, py):
   * try diagonal (dx, dy) if both nonzero, else X-only (dx, 0), else Y-only (0, dy). */
  int32_t dx = 0;
  int32_t dy = 0;
  if (px < nx) {
    dx = -1;
  } else if (px >= nx + sz) {
    dx = 1;
  }
  if (py < ny) {
    dy = -1;
  } else if (py >= ny + sz) {
    dy = 1;
  }

  if (dx != 0 && dy != 0) {
    if (npc_can_step_footprint(map, nx, ny, sz, dx, dy)) {
      return 0;
    }
  }
  if (dx != 0) {
    if (npc_can_step_footprint(map, nx, ny, sz, dx, 0)) {
      return 0;
    }
  }
  if (dy != 0) {
    if (npc_can_step_footprint(map, nx, ny, sz, 0, dy)) {
      return 0;
    }
  }
  return 1;
}

frs_status_t frs_colmap_compute_safespots(const frs_collision_map_t* map,
                                          int32_t max_range,
                                          uint8_t* out_mask,
                                          uint32_t* out_1x1_count,
                                          uint32_t* out_2x2_count) {
  if (map == NULL || map->flags == NULL || out_mask == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (max_range < 1) {
    max_range = 1;
  } else if (max_range > 10) {
    max_range = 10;
  }

  const int32_t w = (int32_t)map->width;
  const int32_t h = (int32_t)map->height;
  const size_t total = (size_t)w * (size_t)h;
  memset(out_mask, 0, total);

  /* Precompute 1x1 and 2x2 valid NPC anchors for fast inner loops */
  uint8_t stack_valid1[4096];
  uint8_t stack_valid2[4096];
  uint8_t* valid1 = stack_valid1;
  uint8_t* valid2 = stack_valid2;
  int heap_alloc = 0;
  if (total > 4096u) {
    valid1 = (uint8_t*)malloc(total);
    valid2 = (uint8_t*)malloc(total);
    if (valid1 == NULL || valid2 == NULL) {
      free(valid1);
      free(valid2);
      return FRS_ERR_NO_MEMORY;
    }
    heap_alloc = 1;
  }

  for (int32_t x = 0; x < w; ++x) {
    for (int32_t y = 0; y < h; ++y) {
      size_t idx = (size_t)x * (size_t)h + (size_t)y;
      valid1[idx] = (uint8_t)(((colmap_read_unchecked(map, x, y) & FRS_COL_NPC_SQ_BLOCKED) == 0u) ? 1u : 0u);
      valid2[idx] = (uint8_t)(npc_footprint_valid(map, x, y, 2) ? 1u : 0u);
    }
  }

  uint32_t count_1x1 = 0u;
  uint32_t count_2x2 = 0u;

  for (int32_t px = 0; px < w; ++px) {
    for (int32_t py = 0; py < h; ++py) {
      frs_collision_flag_t pf = colmap_read_unchecked(map, px, py);
      if ((pf & FRS_COL_SQ_BLOCKED) != 0u) {
        continue;
      }

      /* Check if immediately adjacent to a low shoot-over barrier (fence / water / non-vis object) */
      int has_barrier = 0;
      static const int32_t card_dx[4] = {-1, 1, 0, 0};
      static const int32_t card_dy[4] = {0, 0, -1, 1};
      static const frs_collision_flag_t card_w[4] = {FRS_COL_W_W, FRS_COL_W_E, FRS_COL_W_S, FRS_COL_W_N};
      static const frs_collision_flag_t card_v[4] = {FRS_COL_V_W, FRS_COL_V_E, FRS_COL_V_S, FRS_COL_V_N};
      for (int d = 0; d < 4; ++d) {
        if ((pf & card_w[d]) != 0u && (pf & card_v[d]) == 0u) {
          has_barrier = 1;
          break;
        }
        int32_t ax = px + card_dx[d];
        int32_t ay = py + card_dy[d];
        if (frs_colmap_in_bounds(map, ax, ay)) {
          frs_collision_flag_t af = colmap_read_unchecked(map, ax, ay);
          if ((af & FRS_COL_SQ_BLOCKED) != 0u && (af & FRS_COL_VIS_LOC) == 0u) {
            has_barrier = 1;
            break;
          }
        }
      }

      int32_t x_lo = (px - max_range > 0) ? (px - max_range) : 0;
      int32_t x_hi = (px + max_range < w - 1) ? (px + max_range) : (w - 1);
      int32_t y_lo = (py - max_range > 0) ? (py - max_range) : 0;
      int32_t y_hi = (py + max_range < h - 1) ? (py + max_range) : (h - 1);

      int safe1 = 0;
      int safe2 = 0;
      uint32_t score = 0u;

      for (int32_t nx = x_lo; nx <= x_hi; ++nx) {
        for (int32_t ny = y_lo; ny <= y_hi; ++ny) {
          if (nx == px && ny == py) {
            continue;
          }
          size_t nidx = (size_t)nx * (size_t)h + (size_t)ny;

          /* 1x1 melee NPC safespot check */
          if (valid1[nidx] != 0u) {
            if (npc_greedy_chase_blocked(map, nx, ny, 1, px, py)) {
              if (frs_colmap_line_of_sight(map, px, py, nx, ny, 0) != 0) {
                safe1 = 1;
                if (score < 31u) {
                  score++;
                }
              }
            }
          }

          /* 2x2 large melee NPC safespot check (corner-trapping & barriers) */
          if (valid2[nidx] != 0u) {
            int32_t cx = (px < nx) ? nx : ((px > nx + 1) ? (nx + 1) : px);
            int32_t cy = (py < ny) ? ny : ((py > ny + 1) ? (ny + 1) : py);
            int32_t ddx = (cx >= px) ? (cx - px) : (px - cx);
            int32_t ddy = (cy >= py) ? (cy - py) : (py - cy);
            int32_t cheb = (ddx > ddy) ? ddx : ddy;
            if (cheb >= 1 && cheb <= max_range) {
              if (npc_greedy_chase_blocked(map, nx, ny, 2, px, py)) {
                if (frs_colmap_line_of_sight(map, px, py, cx, cy, 0) != 0) {
                  safe2 = 1;
                  if (score < 31u) {
                    score++;
                  }
                }
              }
            }
          }
        }
      }

      uint8_t mask = FRS_SAFESPOT_NONE;
      if (safe1) {
        mask |= FRS_SAFESPOT_1X1;
        count_1x1++;
      }
      if (safe2) {
        mask |= FRS_SAFESPOT_2X2;
        count_2x2++;
      }
      if (has_barrier && (safe1 || safe2)) {
        mask |= FRS_SAFESPOT_BARRIER;
      }
      mask |= (uint8_t)((score & 0x1Fu) << FRS_SAFESPOT_SCORE_SHIFT);
      out_mask[(size_t)px * (size_t)h + (size_t)py] = mask;
    }
  }

  if (heap_alloc) {
    free(valid1);
    free(valid2);
  }
  if (out_1x1_count != NULL) {
    *out_1x1_count = count_1x1;
  }
  if (out_2x2_count != NULL) {
    *out_2x2_count = count_2x2;
  }
  return FRS_OK;
}

frs_status_t frs_colmap_walkable_components(const frs_collision_map_t* map,
                                            int32_t* out_comp_ids,
                                            uint32_t* out_comp_count) {
  if (map == NULL || map->flags == NULL || out_comp_ids == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  const int32_t w = (int32_t)map->width;
  const int32_t h = (int32_t)map->height;
  const size_t total = (size_t)w * (size_t)h;

  for (size_t i = 0u; i < total; ++i) {
    out_comp_ids[i] = -1;
  }

  int32_t stack_q[4096];
  int32_t* queue = stack_q;
  int heap_alloc = 0;
  if (total > 4096u) {
    queue = (int32_t*)malloc(total * sizeof(int32_t));
    if (queue == NULL) {
      return FRS_ERR_NO_MEMORY;
    }
    heap_alloc = 1;
  }

  static const int32_t dirs[4][2] = {{-1, 0}, {1, 0}, {0, -1}, {0, 1}};
  uint32_t comp_count = 0u;

  for (int32_t x = 0; x < w; ++x) {
    for (int32_t y = 0; y < h; ++y) {
      int32_t start_idx = x * h + y;
      if (out_comp_ids[start_idx] >= 0) {
        continue;
      }
      if ((colmap_read_unchecked(map, x, y) & FRS_COL_SQ_BLOCKED) != 0u) {
        continue;
      }
      int32_t cid = (int32_t)comp_count;
      comp_count++;
      out_comp_ids[start_idx] = cid;
      int32_t q_head = 0;
      int32_t q_tail = 0;
      queue[q_tail++] = start_idx;

      while (q_head < q_tail) {
        int32_t cur = queue[q_head++];
        int32_t cx = cur / h;
        int32_t cy = cur % h;
        for (int d = 0; d < 4; ++d) {
          int32_t dx = dirs[d][0];
          int32_t dy = dirs[d][1];
          int32_t nx = cx + dx;
          int32_t ny = cy + dy;
          if (!frs_colmap_in_bounds(map, nx, ny)) {
            continue;
          }
          int32_t nidx = nx * h + ny;
          if (out_comp_ids[nidx] >= 0) {
            continue;
          }
          if (!colmap_can_step_impl(map, cx, cy, dx, dy, 0)) {
            continue;
          }
          out_comp_ids[nidx] = cid;
          queue[q_tail++] = nidx;
        }
      }
    }
  }

  if (heap_alloc) {
    free(queue);
  }
  if (out_comp_count != NULL) {
    *out_comp_count = comp_count;
  }
  return FRS_OK;
}
