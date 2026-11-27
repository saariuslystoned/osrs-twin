/*
 * freerunescape - Batched Multi-World C11 Vectorized Environment (pthreads, GIL-free)
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Steps 1..100,000+ independent deterministic frs_world_t instances in parallel
 * across a persistent POSIX pthreads pool, sharing a single read-only
 * frs_collision_map_t (when share_colmap=1) for L3 cache locality and minimal
 * per-world memory footprint (~4-8 KB/world).
 */
#include "frs_internal.h"

#include <math.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

typedef struct frs_vec_worker {
  struct frs_vec_env* vec;
  uint32_t            worker_id;
  pthread_t           thread;
} frs_vec_worker_t;

struct frs_vec_env {
  frs_vec_config_t           cfg;
  frs_collision_map_t*       owned_shared_map;
  const frs_collision_map_t* active_shared_map;
  frs_world_t**              worlds;
  uint32_t*                  episode_ticks;
  double*                    prev_xp;
  uint32_t*                  prev_kills;
  uint32_t                   num_envs;

  /* Persistent pthread worker pool */
  uint32_t                   pool_size;
  frs_vec_worker_t*          workers;
  pthread_mutex_t            mtx;
  pthread_cond_t             cv_start;
  pthread_cond_t             cv_done;
  int                        pool_initialized;
  int                        shutdown;
  uint64_t                   job_gen;
  uint32_t                   active_workers;
  uint32_t                   completed_workers;

  /* Current job parameters (read-only by workers during a generation) */
  const int32_t*             cur_actions;
  float*                     cur_obs;
  float*                     cur_rewards;
  uint8_t*                   cur_dones;
  uint32_t                   cur_steps;
};

static const int32_t kVecWalkDeltas[8][2] = {
    {-1, 0},  /* W */
    {1, 0},   /* E */
    {0, -1},  /* S */
    {0, 1},   /* N */
    {-1, -1}, /* SW */
    {1, -1},  /* SE */
    {-1, 1},  /* NW */
    {1, 1}    /* NE */
};

static void build_default_arena_map(frs_collision_map_t* map) {
  uint32_t w = frs_colmap_width(map);
  uint32_t h = frs_colmap_height(map);
  if (w < 16u || h < 16u) {
    return;
  }
  /* Perimeter fence around [4..w-5] x [4..h-5] with an open East gate (walkable interior). */
  int32_t x0 = 4;
  int32_t y0 = 4;
  int32_t x1 = (int32_t)w - 5;
  int32_t y1 = (int32_t)h - 5;
  int32_t gate_y = (y0 + y1) / 2;
  for (int32_t x = x0; x <= x1; ++x) {
    (void)frs_colmap_add_cardinal_wall(map, x, y0, 'S', 0);
    (void)frs_colmap_add_cardinal_wall(map, x, y1, 'N', 0);
  }
  for (int32_t y = y0; y <= y1; ++y) {
    (void)frs_colmap_add_cardinal_wall(map, x0, y, 'W', 0);
    if (y != gate_y) {
      (void)frs_colmap_add_cardinal_wall(map, x1, y, 'E', 0);
    }
  }
  /* Interior obstacle pillar for realistic LoS/BFS tests. */
  if (w >= 20u && h >= 20u) {
    frs_colmap_set_solid_object(map, (int32_t)(w / 2u), (int32_t)(h / 2u), 1);
  }
}

static void populate_world_entities(frs_world_t* world, uint32_t npcs_per_env) {
  const frs_collision_map_t* map = frs_world_colmap_const(world);
  int32_t w = (int32_t)frs_colmap_width(map);
  int32_t h = (int32_t)frs_colmap_height(map);
  int32_t ax = (w > 12) ? 8 : (w / 2);
  int32_t ay = (h > 12) ? 8 : (h / 2);

  frs_agent_state_t ag;
  memset(&ag, 0, sizeof(ag));
  ag.pos.x                       = ax;
  ag.pos.y                       = ay;
  ag.pos.plane                   = 0;
  ag.attack_lvl                  = 20;
  ag.strength_lvl                = 20;
  ag.defence_lvl                 = 20;
  ag.hitpoints_lvl               = 20;
  ag.style                       = FRS_STYLE_AGGRESSIVE;
  ag.weapon.attack_bonus         = 12;
  ag.weapon.strength_bonus       = 12;
  ag.weapon.attack_speed_ticks   = 4;
  ag.weapon.hitsplat_delay_ticks = 1;
  ag.running                     = 1;
  ag.target_npc_id               = -1;
  ag.xp_hitpoints                = 1154.0;
  (void)frs_world_add_agent(world, &ag, NULL);

  frs_npc_spec_t chicken;
  memset(&chicken, 0, sizeof(chicken));
  chicken.npc_type_id   = 2692u;
  chicken.combat_level  = 1;
  chicken.max_hp        = 3;
  chicken.def_level     = 1;
  chicken.def_bonus     = -42;
  chicken.respawn_ticks = 6;
  chicken.death_ticks   = 2;

  int32_t min_x = (w > 12) ? 5 : 1;
  int32_t min_y = (h > 12) ? 5 : 1;
  int32_t max_x = (w > 12) ? (w - 6) : (w - 2);
  int32_t max_y = (h > 12) ? (h - 6) : (h - 2);
  if (max_x < min_x) max_x = min_x;
  if (max_y < min_y) max_y = min_y;

  static const int32_t kNpcOffsets[4][2] = {{1, 0}, {0, 1}, {2, 1}, {1, 2}};
  for (uint32_t k = 0u; k < npcs_per_env; ++k) {
    int32_t ox = kNpcOffsets[k % 4u][0] + (int32_t)(k / 4u) * 2;
    int32_t oy = kNpcOffsets[k % 4u][1];
    frs_coord_t pos;
    pos.x     = ax + ox;
    pos.y     = ay + oy;
    pos.plane = 0;
    if (pos.x > max_x) pos.x = max_x;
    if (pos.y > max_y) pos.y = max_y;
    (void)frs_world_add_npc(world, &chicken, pos, 1, min_x, min_y, max_x, max_y, NULL);
  }
}

static void write_env_obs(const frs_vec_env_t* vec, uint32_t env_idx, float* obs_row) {
  if (obs_row == NULL) {
    return;
  }
  const frs_world_t* world = vec->worlds[env_idx];
  const frs_collision_map_t* map = frs_world_colmap_const(world);
  frs_agent_state_t ag;
  memset(&ag, 0, sizeof(ag));
  (void)frs_world_get_agent(world, 0u, &ag);

  int32_t best_dx = 0;
  int32_t best_dy = 0;
  int32_t best_hp = 0;
  int     best_alive = 0;
  int     best_dist = 1000000;
  int     in_los = 0;
  uint32_t alive_count = 0u;

  for (uint32_t k = 0u; k < vec->cfg.npcs_per_env; ++k) {
    frs_npc_state_t npc;
    if (frs_world_get_npc(world, k, &npc) != FRS_OK) {
      continue;
    }
    if (npc.alive != 0) {
      alive_count++;
      int32_t dx = npc.pos.x - ag.pos.x;
      int32_t dy = npc.pos.y - ag.pos.y;
      int dist = ((dx >= 0) ? dx : -dx) + ((dy >= 0) ? dy : -dy);
      if (dist < best_dist) {
        best_dist  = dist;
        best_dx    = dx;
        best_dy    = dy;
        best_hp    = npc.hp;
        best_alive = 1;
        in_los     = frs_colmap_line_of_sight(map, ag.pos.x, ag.pos.y, npc.pos.x, npc.pos.y, 0);
      }
    }
  }

  float denom = (vec->cfg.max_ticks_per_episode > 0u)
                    ? (float)vec->cfg.max_ticks_per_episode
                    : 1000.0f;
  double xp_total = ag.xp_attack + ag.xp_strength + ag.xp_defence + ag.xp_hitpoints;

  obs_row[0]  = (float)ag.pos.x;
  obs_row[1]  = (float)ag.pos.y;
  obs_row[2]  = (float)ag.attack_cooldown;
  obs_row[3]  = (float)xp_total;
  obs_row[4]  = (float)ag.kills;
  obs_row[5]  = (float)best_dx;
  obs_row[6]  = (float)best_dy;
  obs_row[7]  = (float)best_hp;
  obs_row[8]  = (float)best_alive;
  obs_row[9]  = (float)in_los;
  obs_row[10] = (float)vec->episode_ticks[env_idx] / denom;
  obs_row[11] = (float)alive_count;
}

static void step_single_env(frs_vec_env_t* vec, uint32_t env_idx, int32_t action,
                            uint32_t steps, float* out_obs, float* out_rewards,
                            uint8_t* out_dones) {
  frs_world_t* world = vec->worlds[env_idx];
  const frs_collision_map_t* map = frs_world_colmap_const(world);
  float total_reward = 0.0f;
  uint8_t done = 0u;

  for (uint32_t s = 0u; s < steps; ++s) {
    if (action >= FRS_VEC_ACT_WALK_W && action <= FRS_VEC_ACT_WALK_NE) {
      frs_agent_state_t ag;
      if (frs_world_get_agent(world, 0u, &ag) == FRS_OK) {
        int dir = action - FRS_VEC_ACT_WALK_W;
        int32_t gx = ag.pos.x + kVecWalkDeltas[dir][0];
        int32_t gy = ag.pos.y + kVecWalkDeltas[dir][1];
        if (frs_colmap_in_bounds(map, gx, gy)) {
          (void)frs_world_agent_walk_to(world, 0u, gx, gy, 0);
        }
      }
    } else if (action == FRS_VEC_ACT_ATTACK_NEAREST) {
      frs_agent_state_t ag;
      if (frs_world_get_agent(world, 0u, &ag) == FRS_OK) {
        int32_t best_id = -1;
        int best_dist = 1000000;
        for (uint32_t k = 0u; k < vec->cfg.npcs_per_env; ++k) {
          frs_npc_state_t npc;
          if (frs_world_get_npc(world, k, &npc) == FRS_OK && npc.alive != 0) {
            int32_t dx = npc.pos.x - ag.pos.x;
            int32_t dy = npc.pos.y - ag.pos.y;
            int dist = ((dx >= 0) ? dx : -dx) + ((dy >= 0) ? dy : -dy);
            if (dist < best_dist) {
              best_dist = dist;
              best_id   = (int32_t)k;
            }
          }
        }
        if (best_id >= 0) {
          (void)frs_world_agent_attack_npc(world, 0u, (uint32_t)best_id);
        }
      }
    }

    (void)frs_world_step_tick(world);
    vec->episode_ticks[env_idx]++;

    frs_agent_state_t ag_after;
    memset(&ag_after, 0, sizeof(ag_after));
    (void)frs_world_get_agent(world, 0u, &ag_after);
    double xp_now = ag_after.xp_attack + ag_after.xp_strength +
                    ag_after.xp_defence + ag_after.xp_hitpoints;
    double dxp = xp_now - vec->prev_xp[env_idx];
    uint32_t dkills = ag_after.kills - vec->prev_kills[env_idx];
    vec->prev_xp[env_idx]    = xp_now;
    vec->prev_kills[env_idx] = ag_after.kills;
    total_reward += (float)(dxp * 0.01 + (double)dkills * 1.0);

    if (vec->cfg.max_ticks_per_episode > 0u &&
        vec->episode_ticks[env_idx] >= vec->cfg.max_ticks_per_episode) {
      done = 1u;
      uint64_t next_seed = vec->cfg.base_seed + (uint64_t)env_idx +
                           (uint64_t)vec->episode_ticks[env_idx] * 0x9E3779B97F4A7C15ULL;
      (void)frs_world_reset(world, next_seed);
      vec->episode_ticks[env_idx] = 0u;
      vec->prev_xp[env_idx]       = 1154.0;
      vec->prev_kills[env_idx]    = 0u;
    }
  }

  if (out_obs != NULL) {
    write_env_obs(vec, env_idx, out_obs + (size_t)env_idx * FRS_VEC_OBS_DIM);
  }
  if (out_rewards != NULL) {
    out_rewards[env_idx] = total_reward;
  }
  if (out_dones != NULL) {
    out_dones[env_idx] = done;
  }
}

static void execute_worker_slice(frs_vec_env_t* vec, uint32_t worker_id, uint32_t total_workers) {
  uint32_t n = vec->num_envs;
  uint32_t base = n / total_workers;
  uint32_t rem  = n % total_workers;
  uint32_t start = worker_id * base + ((worker_id < rem) ? worker_id : rem);
  uint32_t count = base + ((worker_id < rem) ? 1u : 0u);
  uint32_t end   = start + count;

  for (uint32_t i = start; i < end; ++i) {
    int32_t act = (vec->cur_actions != NULL) ? vec->cur_actions[i] : (int32_t)FRS_VEC_ACT_NOOP;
    step_single_env(vec, i, act, vec->cur_steps,
                    vec->cur_obs, vec->cur_rewards, vec->cur_dones);
  }
}

static void* vec_worker_main(void* arg) {
  frs_vec_worker_t* w = (frs_vec_worker_t*)arg;
  frs_vec_env_t* vec  = w->vec;
  uint64_t seen_gen   = 0u;

  for (;;) {
    pthread_mutex_lock(&vec->mtx);
    while (!vec->shutdown && vec->job_gen == seen_gen) {
      pthread_cond_wait(&vec->cv_start, &vec->mtx);
    }
    if (vec->shutdown) {
      pthread_mutex_unlock(&vec->mtx);
      break;
    }
    seen_gen = vec->job_gen;
    uint32_t active = vec->active_workers;
    pthread_mutex_unlock(&vec->mtx);

    if (w->worker_id < active) {
      execute_worker_slice(vec, w->worker_id, active);

      pthread_mutex_lock(&vec->mtx);
      vec->completed_workers++;
      if (vec->completed_workers >= active) {
        pthread_cond_signal(&vec->cv_done);
      }
      pthread_mutex_unlock(&vec->mtx);
    }
  }
  return NULL;
}

frs_vec_config_t frs_vec_config_default(uint32_t num_envs) {
  frs_vec_config_t cfg;
  memset(&cfg, 0, sizeof(cfg));
  cfg.num_envs              = (num_envs > 0u) ? num_envs : 1u;
  cfg.num_threads           = 1u;
  cfg.max_ticks_per_episode = 250u;
  cfg.base_seed             = 42ULL;
  cfg.share_colmap          = 1;
  cfg.enable_npc_wander     = 1;
  cfg.map_width             = 64u;
  cfg.map_height            = 64u;
  cfg.npcs_per_env          = 4u;
  return cfg;
}

frs_vec_env_t* frs_vec_env_create(const frs_vec_config_t* cfg,
                                  const frs_collision_map_t* external_shared_map) {
  frs_vec_config_t eff = (cfg != NULL) ? *cfg : frs_vec_config_default(1u);
  if (eff.num_envs == 0u) {
    return NULL;
  }
  if (external_shared_map != NULL) {
    eff.map_width  = frs_colmap_width(external_shared_map);
    eff.map_height = frs_colmap_height(external_shared_map);
    eff.share_colmap = 1;
  }
  if (eff.map_width == 0u)  eff.map_width  = 64u;
  if (eff.map_height == 0u) eff.map_height = 64u;
  if (eff.npcs_per_env == 0u) eff.npcs_per_env = 1u;
  if (eff.num_threads == 0u) eff.num_threads = 1u;

  frs_vec_env_t* vec = (frs_vec_env_t*)calloc(1u, sizeof(*vec));
  if (vec == NULL) {
    return NULL;
  }
  vec->cfg      = eff;
  vec->num_envs = eff.num_envs;

  if (external_shared_map != NULL) {
    vec->active_shared_map = external_shared_map;
  } else if (eff.share_colmap != 0) {
    vec->owned_shared_map = frs_colmap_create(eff.map_width, eff.map_height);
    if (vec->owned_shared_map == NULL) {
      frs_vec_env_destroy(vec);
      return NULL;
    }
    build_default_arena_map(vec->owned_shared_map);
    vec->active_shared_map = vec->owned_shared_map;
  }

  vec->worlds        = (frs_world_t**)calloc((size_t)eff.num_envs, sizeof(frs_world_t*));
  vec->episode_ticks = (uint32_t*)calloc((size_t)eff.num_envs, sizeof(uint32_t));
  vec->prev_xp       = (double*)calloc((size_t)eff.num_envs, sizeof(double));
  vec->prev_kills    = (uint32_t*)calloc((size_t)eff.num_envs, sizeof(uint32_t));
  if (vec->worlds == NULL || vec->episode_ticks == NULL ||
      vec->prev_xp == NULL || vec->prev_kills == NULL) {
    frs_vec_env_destroy(vec);
    return NULL;
  }

  frs_twin_config_t wcfg = frs_twin_config_default();
  wcfg.map_width         = eff.map_width;
  wcfg.map_height        = eff.map_height;
  wcfg.max_agents        = 1u;
  wcfg.max_npcs          = eff.npcs_per_env;
  wcfg.max_varps         = 0u;
  wcfg.max_varbits       = 0u;
  wcfg.enable_npc_wander = eff.enable_npc_wander;

  for (uint32_t i = 0u; i < eff.num_envs; ++i) {
    wcfg.seed = eff.base_seed + (uint64_t)i;
    frs_world_t* w = NULL;
    if (vec->active_shared_map != NULL) {
      w = frs_world_create_shared(&wcfg, vec->active_shared_map);
    } else {
      w = frs_world_create(&wcfg);
      if (w != NULL) {
        build_default_arena_map(frs_world_colmap(w));
      }
    }
    if (w == NULL) {
      frs_vec_env_destroy(vec);
      return NULL;
    }
    populate_world_entities(w, eff.npcs_per_env);
    vec->worlds[i]  = w;
    vec->prev_xp[i] = 1154.0;
  }

  if (eff.num_threads > 1u) {
    uint32_t pool_n = (eff.num_threads > eff.num_envs) ? eff.num_envs : eff.num_threads;
    if (pool_n > 1u) {
      if (pthread_mutex_init(&vec->mtx, NULL) != 0) {
        frs_vec_env_destroy(vec);
        return NULL;
      }
      if (pthread_cond_init(&vec->cv_start, NULL) != 0) {
        pthread_mutex_destroy(&vec->mtx);
        frs_vec_env_destroy(vec);
        return NULL;
      }
      if (pthread_cond_init(&vec->cv_done, NULL) != 0) {
        pthread_cond_destroy(&vec->cv_start);
        pthread_mutex_destroy(&vec->mtx);
        frs_vec_env_destroy(vec);
        return NULL;
      }
      vec->pool_initialized = 1;
      vec->workers = (frs_vec_worker_t*)calloc((size_t)pool_n, sizeof(frs_vec_worker_t));
      if (vec->workers == NULL) {
        frs_vec_env_destroy(vec);
        return NULL;
      }
      for (uint32_t t = 0u; t < pool_n; ++t) {
        vec->workers[t].vec       = vec;
        vec->workers[t].worker_id = t;
        if (pthread_create(&vec->workers[t].thread, NULL, vec_worker_main, &vec->workers[t]) != 0) {
          vec->pool_size = t;
          frs_vec_env_destroy(vec);
          return NULL;
        }
        vec->pool_size = t + 1u;
      }
    }
  }

  return vec;
}

void frs_vec_env_destroy(frs_vec_env_t* vec) {
  if (vec == NULL) {
    return;
  }
  if (vec->pool_initialized) {
    if (vec->pool_size > 0u) {
      pthread_mutex_lock(&vec->mtx);
      vec->shutdown = 1;
      pthread_cond_broadcast(&vec->cv_start);
      pthread_mutex_unlock(&vec->mtx);
      for (uint32_t t = 0u; t < vec->pool_size; ++t) {
        (void)pthread_join(vec->workers[t].thread, NULL);
      }
    }
    free(vec->workers);
    pthread_cond_destroy(&vec->cv_done);
    pthread_cond_destroy(&vec->cv_start);
    pthread_mutex_destroy(&vec->mtx);
  }
  if (vec->worlds != NULL) {
    for (uint32_t i = 0u; i < vec->num_envs; ++i) {
      frs_world_destroy(vec->worlds[i]);
    }
    free(vec->worlds);
  }
  frs_colmap_destroy(vec->owned_shared_map);
  free(vec->episode_ticks);
  free(vec->prev_xp);
  free(vec->prev_kills);
  free(vec);
}

uint32_t frs_vec_env_num_envs(const frs_vec_env_t* vec) {
  return (vec != NULL) ? vec->num_envs : 0u;
}

uint32_t frs_vec_env_obs_dim(const frs_vec_env_t* vec) {
  (void)vec;
  return FRS_VEC_OBS_DIM;
}

int frs_vec_env_uses_shared_colmap(const frs_vec_env_t* vec) {
  return (vec != NULL && vec->active_shared_map != NULL) ? 1 : 0;
}

size_t frs_vec_env_memory_bytes(const frs_vec_env_t* vec) {
  if (vec == NULL) {
    return 0u;
  }
  size_t total = sizeof(*vec);
  total += (size_t)vec->num_envs *
           (sizeof(frs_world_t*) + sizeof(uint32_t) + sizeof(double) + sizeof(uint32_t));
  total += (size_t)vec->pool_size * sizeof(frs_vec_worker_t);
  if (vec->owned_shared_map != NULL) {
    total += sizeof(frs_collision_map_t) +
             (size_t)frs_colmap_width(vec->owned_shared_map) *
                 (size_t)frs_colmap_height(vec->owned_shared_map) *
                 sizeof(frs_collision_flag_t);
  }
  for (uint32_t i = 0u; i < vec->num_envs; ++i) {
    total += frs_world_memory_bytes(vec->worlds[i]);
  }
  return total;
}

frs_status_t frs_vec_env_reset(frs_vec_env_t* vec, uint64_t base_seed, float* out_obs) {
  if (vec == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  vec->cfg.base_seed = base_seed;
  for (uint32_t i = 0u; i < vec->num_envs; ++i) {
    (void)frs_world_reset(vec->worlds[i], base_seed + (uint64_t)i);
    vec->episode_ticks[i] = 0u;
    vec->prev_xp[i]       = 1154.0;
    vec->prev_kills[i]    = 0u;
    if (out_obs != NULL) {
      write_env_obs(vec, i, out_obs + (size_t)i * FRS_VEC_OBS_DIM);
    }
  }
  return FRS_OK;
}

frs_status_t frs_vec_env_step_n(frs_vec_env_t* vec,
                                const int32_t* actions,
                                uint32_t steps,
                                float* out_obs,
                                float* out_rewards,
                                uint8_t* out_dones,
                                uint32_t num_threads) {
  if (vec == NULL || steps == 0u) {
    return FRS_ERR_INVALID_ARG;
  }

  uint32_t req_threads = (num_threads > 0u) ? num_threads : vec->cfg.num_threads;
  if (req_threads > vec->pool_size) {
    req_threads = vec->pool_size;
  }
  if (req_threads > vec->num_envs) {
    req_threads = vec->num_envs;
  }

  /* Inline execution when single-threaded or tiny batch to avoid condvar overhead. */
  if (req_threads <= 1u || !vec->pool_initialized || vec->num_envs < 32u) {
    for (uint32_t i = 0u; i < vec->num_envs; ++i) {
      int32_t act = (actions != NULL) ? actions[i] : (int32_t)FRS_VEC_ACT_NOOP;
      step_single_env(vec, i, act, steps, out_obs, out_rewards, out_dones);
    }
    return FRS_OK;
  }

  pthread_mutex_lock(&vec->mtx);
  vec->cur_actions       = actions;
  vec->cur_obs           = out_obs;
  vec->cur_rewards       = out_rewards;
  vec->cur_dones         = out_dones;
  vec->cur_steps         = steps;
  vec->active_workers    = req_threads;
  vec->completed_workers = 0u;
  vec->job_gen++;
  pthread_cond_broadcast(&vec->cv_start);
  while (vec->completed_workers < req_threads) {
    pthread_cond_wait(&vec->cv_done, &vec->mtx);
  }
  pthread_mutex_unlock(&vec->mtx);
  return FRS_OK;
}

frs_status_t frs_vec_env_step(frs_vec_env_t* vec,
                              const int32_t* actions,
                              float* out_obs,
                              float* out_rewards,
                              uint8_t* out_dones,
                              uint32_t num_threads) {
  return frs_vec_env_step_n(vec, actions, 1u, out_obs, out_rewards, out_dones, num_threads);
}
