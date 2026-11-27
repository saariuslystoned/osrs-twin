/*
 * freerunescape - Deterministic 600 ms Tick Kernel, FNV-1 & Lua Event Registry
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#include "frs_internal.h"

#include <stdlib.h>
#include <string.h>

#define FRS_AGENT_PATH_CAP 256u

typedef struct frs_agent_runtime {
  frs_coord_t path[FRS_AGENT_PATH_CAP];
  uint32_t    path_head;
  uint32_t    path_len;
  frs_coord_t target_npc_last_pos;
  int         has_target_last_pos;
} frs_agent_runtime_t;

typedef struct frs_pending_hitsplat {
  uint64_t apply_tick;
  uint32_t agent_id;
  uint32_t npc_id;
  int32_t  damage;
  int      landed;
} frs_pending_hitsplat_t;

struct frs_world {
  frs_twin_config_t          cfg;
  frs_collision_map_t*       colmap;        /* Owned mutable map, NULL if borrowing shared_colmap */
  const frs_collision_map_t* shared_colmap; /* Borrowed read-only map across worlds */
  frs_varstore_t*            varstore;      /* Optional; NULL when max_varps==0 && max_varbits==0 */
  uint64_t                   tick;
  uint64_t                   rng_state;

  frs_agent_state_t*         agents;
  frs_agent_state_t*         initial_agents;
  frs_agent_runtime_t*       agent_rt;
  uint32_t                   agent_count;

  frs_npc_state_t*           npcs;
  uint32_t                   npc_count;

  frs_pending_hitsplat_t*    hitsplats;
  uint32_t                   hitsplat_count;
  uint32_t                   hitsplat_cap;

  frs_tick_event_t*          events;
  uint32_t                   event_count;
  uint32_t                   event_cap;
};

static inline const frs_collision_map_t* world_ro_colmap(const frs_world_t* world) {
  return (world->shared_colmap != NULL) ? world->shared_colmap : world->colmap;
}

/* =========================================================================
 * Defaults, FNV-1 32-bit Hash & 65-Entry Lua Event Registry
 * ========================================================================= */

frs_twin_config_t frs_twin_config_default(void) {
  frs_twin_config_t cfg;
  memset(&cfg, 0, sizeof(cfg));
  cfg.struct_size       = (uint32_t)sizeof(frs_twin_config_t);
  cfg.mock_mode         = 1;
  cfg.seed              = 42ULL;
  cfg.tick_ms           = FRS_TICK_MS;
  cfg.map_width         = 64u;
  cfg.map_height        = 64u;
  cfg.max_agents        = 128u;
  cfg.max_npcs          = 128u;
  cfg.max_varps         = 4096u;
  cfg.max_varbits       = 16384u;
  cfg.symmetric_los     = 0;
  cfg.enable_npc_wander = 1;
  return cfg;
}

frs_cs2_vm_limits_t frs_cs2_vm_limits_default(void) {
  frs_cs2_vm_limits_t limits;
  limits.int_stack_capacity  = FRS_CS2_STACK_CAPACITY;
  limits.obj_stack_capacity  = FRS_CS2_STACK_CAPACITY;
  limits.long_stack_capacity = FRS_CS2_STACK_CAPACITY;
  limits.call_depth_max      = FRS_CS2_CALL_DEPTH_MAX;
  limits.array_length_cap    = FRS_CS2_ARRAY_LENGTH_CAP;
  limits.triggerop_max_depth = FRS_CS2_TRIGGEROP_MAX_DEPTH;
  limits.obj_variant_bytes   = FRS_CS2_OBJ_VARIANT_BYTES;
  limits.call_frame_bytes    = FRS_CS2_CALL_FRAME_BYTES;
  limits.default_exec_budget = FRS_CS2_DEFAULT_EXEC_BUDGET;
  return limits;
}

uint32_t frs_fnv1_32(const char* str) {
  if (str == NULL) {
    return 0u;
  }
  uint32_t h = 0x811C9DC5u;
  const unsigned char* p = (const unsigned char*)str;
  while (*p != 0u) {
    h = (h * 0x01000193u) ^ (uint32_t)(*p);
    p++;
  }
  return h;
}

int frs_lua_event_is_global_valid(frs_lua_event_id_t event_id) {
  return ((int)event_id >= FRS_LUA_EVENT_GLOBAL_MIN &&
          (int)event_id <= FRS_LUA_EVENT_GLOBAL_MAX) ? 1 : 0;
}

static const char* const kLuaEventNames[FRS_LUA_EVENT_TOTAL_COUNT] = {
  "NULL_EVENT",
  "POINTER_MOVE",
  "POINTER_PRESS",
  "POINTER_RELEASE",
  "POINTER_DRAG",
  "POINTER_CANCEL",
  "KEYBOARD_INPUT_FOCUS_CHANGE",
  "TEXT_COMMAND_RECEIVED",
  "WHEEL_SCROLL",
  "KEY_DOWN",
  "KEY_UP",
  "KEY_TYPE",
  "ON_VAR_TRANSMIT",
  "ON_INV_TRANSMIT",
  "ON_STAT_TRANSMIT",
  "ON_CHAT_TRANSMIT",
  "ON_FRIEND_TRANSMIT",
  "ON_STOCK_TRANSMIT",
  "ON_ACTIVE_OFFERS_TRANSMIT",
  "ON_CLAN_RECORD_TRANSMIT",
  "ON_CLAN_CHANNEL_TRANSMIT",
  "ON_FRIEND_CHANNEL_TRANSMIT",
  "ON_TARGET_ENTER",
  "ON_TARGET_LEAVE",
  "ON_NPC_OP",
  "ON_LOC_OP",
  "ON_TILE_OP",
  "ON_PLAYER_OP",
  "ON_OBJ_OP",
  "ON_COMPONENT_OP",
  "ON_RUN_ENERGY_TRANSMIT",
  "ON_RUN_WEIGHT_TRANSMIT",
  "ON_REBOOT_TIMER_TRANSMIT",
  "ON_DIALOG_ABORT",
  "ON_SUB_CHANGE",
  "ON_MAP_REBUILD_PRE",
  "ON_MAP_REBUILD_POST",
  "ON_MINIMENU_REBUILD",
  "ON_MINIMENU_CLICK",
  "ON_CLIENTSCRIPT",
  "ON_GAME_STATE_CHANGED",
  "ON_LOC_LOAD",
  "ON_LOC_UNLOAD",
  "ON_NPC_LOAD",
  "ON_NPC_UNLOAD",
  "ON_GAME_TICK",
  "ON_SCREEN_RESIZE",
  "ON_VARBIT_UPDATE",
  "ON_IF_LOAD",
  "ON_IF_CLICK",
  "ON_IF_CLICK_REPEAT",
  "ON_IF_HOLD",
  "ON_IF_MOUSEOVER",
  "ON_IF_MOUSEREPEAT",
  "ON_IF_MOUSELEAVE",
  "ON_IF_DRAG",
  "ON_IF_DRAG_COMPLETE",
  "ON_IF_OP",
  "ON_IF_OPT",
  "ON_IF_TIMER",
  "ON_IF_MISC_TRANSMIT",
  "ON_IF_COMPONENT_CHANGED",
  "ON_PERF_CAPTURE_START",
  "ON_PERF_CAPTURE_END",
  "COUNT"
};

const char* frs_lua_event_name(frs_lua_event_id_t event_id) {
  int idx = (int)event_id - (int)FRS_LUA_EVENT_NULL_EVENT;
  if (idx < 0 || (uint32_t)idx >= FRS_LUA_EVENT_TOTAL_COUNT) {
    return NULL;
  }
  return kLuaEventNames[idx];
}

/* =========================================================================
 * World Helpers
 * ========================================================================= */

static void world_push_event(frs_world_t* world, const frs_tick_event_t* ev) {
  if (world->event_count >= world->event_cap) {
    uint32_t new_cap = (world->event_cap == 0u) ? 64u : (world->event_cap * 2u);
    frs_tick_event_t* grown =
        (frs_tick_event_t*)realloc(world->events, (size_t)new_cap * sizeof(frs_tick_event_t));
    if (grown == NULL) {
      return;
    }
    world->events    = grown;
    world->event_cap = new_cap;
  }
  world->events[world->event_count++] = *ev;
}

static void world_push_hitsplat(frs_world_t* world, const frs_pending_hitsplat_t* splat) {
  if (world->hitsplat_count >= world->hitsplat_cap) {
    uint32_t new_cap = (world->hitsplat_cap == 0u) ? 64u : (world->hitsplat_cap * 2u);
    frs_pending_hitsplat_t* grown = (frs_pending_hitsplat_t*)realloc(
        world->hitsplats, (size_t)new_cap * sizeof(frs_pending_hitsplat_t));
    if (grown == NULL) {
      return;
    }
    world->hitsplats    = grown;
    world->hitsplat_cap = new_cap;
  }
  world->hitsplats[world->hitsplat_count++] = *splat;
}

static int is_melee_adjacent(const frs_collision_map_t* map, frs_coord_t a, frs_coord_t b) {
  if (a.plane != b.plane) {
    return 0;
  }
  int32_t dx = b.x - a.x;
  int32_t dy = b.y - a.y;
  int32_t adx = (dx >= 0) ? dx : -dx;
  int32_t ady = (dy >= 0) ? dy : -dy;
  if ((adx + ady) != 1) {
    return 0;
  }
  frs_collision_flag_t fa = frs_colmap_get(map, a.x, a.y);
  frs_collision_flag_t fb = frs_colmap_get(map, b.x, b.y);
  if (dx == 1) {
    return ((fa & FRS_COL_W_E) == 0u && (fb & FRS_COL_W_W) == 0u) ? 1 : 0;
  }
  if (dx == -1) {
    return ((fa & FRS_COL_W_W) == 0u && (fb & FRS_COL_W_E) == 0u) ? 1 : 0;
  }
  if (dy == 1) {
    return ((fa & FRS_COL_W_N) == 0u && (fb & FRS_COL_W_S) == 0u) ? 1 : 0;
  }
  return ((fa & FRS_COL_W_S) == 0u && (fb & FRS_COL_W_N) == 0u) ? 1 : 0;
}

static void style_bonuses(frs_combat_style_t style, int32_t* atk, int32_t* str, int32_t* def) {
  *atk = 0;
  *str = 0;
  *def = 0;
  switch (style) {
    case FRS_STYLE_ACCURATE:
      *atk = 3;
      break;
    case FRS_STYLE_AGGRESSIVE:
      *str = 3;
      break;
    case FRS_STYLE_DEFENSIVE:
      *def = 3;
      break;
    case FRS_STYLE_CONTROLLED:
      *atk = 1;
      *str = 1;
      *def = 1;
      break;
    default:
      break;
  }
}

static void move_agent_one_tick(frs_world_t* world, uint32_t agent_id) {
  frs_agent_state_t*   agent = &world->agents[agent_id];
  frs_agent_runtime_t* rt    = &world->agent_rt[agent_id];
  int steps = (agent->running != 0) ? 2 : 1;

  for (int s = 0; s < steps; ++s) {
    if (rt->path_head >= rt->path_len) {
      break;
    }
    frs_coord_t nxt = rt->path[rt->path_head];
    int32_t dx = nxt.x - agent->pos.x;
    int32_t dy = nxt.y - agent->pos.y;
    if (frs_colmap_can_step_player(world_ro_colmap(world), agent->pos.x, agent->pos.y, dx, dy)) {
      agent->pos.x = nxt.x;
      agent->pos.y = nxt.y;
      rt->path_head++;
      frs_tick_event_t ev;
      memset(&ev, 0, sizeof(ev));
      ev.type     = FRS_EVT_MOVE;
      ev.tick     = world->tick;
      ev.actor_id = agent_id;
      ev.x        = agent->pos.x;
      ev.y        = agent->pos.y;
      world_push_event(world, &ev);
    } else {
      rt->path_head = 0u;
      rt->path_len  = 0u;
      break;
    }
  }
}

/* =========================================================================
 * World Lifecycle & Stepping API
 * ========================================================================= */

static frs_world_t* world_create_impl(const frs_twin_config_t* cfg,
                                      const frs_collision_map_t* shared_map,
                                      int allow_empty_varstore) {
  frs_twin_config_t eff = (cfg != NULL) ? *cfg : frs_twin_config_default();
  if (eff.tick_ms == 0u) {
    eff.tick_ms = FRS_TICK_MS;
  }
  if (shared_map != NULL) {
    eff.map_width  = frs_colmap_width(shared_map);
    eff.map_height = frs_colmap_height(shared_map);
  }
  if (eff.map_width == 0u || eff.map_height == 0u ||
      eff.max_agents == 0u || eff.max_npcs == 0u) {
    return NULL;
  }
  if (!allow_empty_varstore && eff.max_varps == 0u) {
    eff.max_varps = 256u;
  }

  frs_world_t* world = (frs_world_t*)calloc(1u, sizeof(*world));
  if (world == NULL) {
    return NULL;
  }
  world->cfg       = eff;
  world->rng_state = eff.seed;
  if (shared_map != NULL) {
    world->shared_colmap = shared_map;
    world->colmap        = NULL;
  } else {
    world->colmap        = frs_colmap_create(eff.map_width, eff.map_height);
    world->shared_colmap = NULL;
  }
  if (eff.max_varps > 0u || eff.max_varbits > 0u) {
    uint32_t vp = (eff.max_varps > 0u) ? eff.max_varps : 256u;
    world->varstore = frs_varstore_create(vp, eff.max_varbits);
  }
  world->agents    = (frs_agent_state_t*)calloc((size_t)eff.max_agents, sizeof(frs_agent_state_t));
  world->initial_agents =
      (frs_agent_state_t*)calloc((size_t)eff.max_agents, sizeof(frs_agent_state_t));
  world->agent_rt =
      (frs_agent_runtime_t*)calloc((size_t)eff.max_agents, sizeof(frs_agent_runtime_t));
  world->npcs = (frs_npc_state_t*)calloc((size_t)eff.max_npcs, sizeof(frs_npc_state_t));

  int need_varstore = (eff.max_varps > 0u || eff.max_varbits > 0u);
  if ((shared_map == NULL && world->colmap == NULL) ||
      (need_varstore && world->varstore == NULL) ||
      world->agents == NULL || world->initial_agents == NULL ||
      world->agent_rt == NULL || world->npcs == NULL) {
    frs_world_destroy(world);
    return NULL;
  }
  return world;
}

frs_world_t* frs_world_create(const frs_twin_config_t* cfg) {
  return world_create_impl(cfg, NULL, 0);
}

frs_world_t* frs_world_create_shared(const frs_twin_config_t* cfg,
                                     const frs_collision_map_t* shared_map) {
  if (shared_map == NULL) {
    return NULL;
  }
  return world_create_impl(cfg, shared_map, 1);
}

void frs_world_destroy(frs_world_t* world) {
  if (world == NULL) {
    return;
  }
  /* Never free a borrowed shared_colmap; only destroy an owned colmap. */
  frs_colmap_destroy(world->colmap);
  frs_varstore_destroy(world->varstore);
  free(world->agents);
  free(world->initial_agents);
  free(world->agent_rt);
  free(world->npcs);
  free(world->hitsplats);
  free(world->events);
  free(world);
}

frs_status_t frs_world_reset(frs_world_t* world, uint64_t seed) {
  if (world == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  world->tick           = 0u;
  world->cfg.seed       = seed;
  world->rng_state      = seed;
  world->hitsplat_count = 0u;
  world->event_count    = 0u;
  if (world->varstore != NULL) {
    frs_varstore_reset(world->varstore);
  }

  for (uint32_t i = 0u; i < world->agent_count; ++i) {
    world->agents[i] = world->initial_agents[i];
    memset(&world->agent_rt[i], 0, sizeof(world->agent_rt[i]));
  }
  for (uint32_t i = 0u; i < world->npc_count; ++i) {
    frs_npc_state_t* npc = &world->npcs[i];
    npc->pos              = npc->spawn_pos;
    npc->hp               = npc->spec.max_hp;
    npc->alive            = 1;
    npc->dying_until_tick = -1;
    npc->respawn_tick     = -1;
    npc->last_attacker_id = -1;
  }
  return FRS_OK;
}

frs_collision_map_t* frs_world_colmap(frs_world_t* world) {
  return (world != NULL) ? world->colmap : NULL;
}

const frs_collision_map_t* frs_world_colmap_const(const frs_world_t* world) {
  return (world != NULL) ? world_ro_colmap(world) : NULL;
}

int frs_world_uses_shared_colmap(const frs_world_t* world) {
  return (world != NULL && world->shared_colmap != NULL) ? 1 : 0;
}

size_t frs_world_memory_bytes(const frs_world_t* world) {
  if (world == NULL) {
    return 0u;
  }
  size_t bytes = sizeof(*world);
  if (world->colmap != NULL) {
    bytes += sizeof(frs_collision_map_t) +
             (size_t)world->cfg.map_width * (size_t)world->cfg.map_height *
                 sizeof(frs_collision_flag_t);
  }
  if (world->varstore != NULL) {
    bytes += (size_t)world->cfg.max_varps * sizeof(int32_t) +
             (size_t)world->cfg.max_varbits * sizeof(frs_varbit_def_t);
  }
  bytes += (size_t)world->cfg.max_agents *
           (2u * sizeof(frs_agent_state_t) + sizeof(frs_agent_runtime_t));
  bytes += (size_t)world->cfg.max_npcs * sizeof(frs_npc_state_t);
  bytes += (size_t)world->hitsplat_cap * sizeof(frs_pending_hitsplat_t);
  bytes += (size_t)world->event_cap * sizeof(frs_tick_event_t);
  return bytes;
}

frs_varstore_t* frs_world_varstore(frs_world_t* world) {
  return (world != NULL) ? world->varstore : NULL;
}

frs_status_t frs_world_add_agent(frs_world_t* world, const frs_agent_state_t* initial_state,
                                 uint32_t* out_agent_id) {
  if (world == NULL || initial_state == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (world->agent_count >= world->cfg.max_agents) {
    return FRS_ERR_CAPACITY;
  }
  if (!frs_colmap_in_bounds(world_ro_colmap(world), initial_state->pos.x, initial_state->pos.y)) {
    return FRS_ERR_OOB;
  }

  uint32_t id = world->agent_count++;
  frs_agent_state_t st = *initial_state;
  st.agent_id = id;
  if (st.weapon.attack_speed_ticks <= 0) {
    st.weapon.attack_speed_ticks = 4;
  }
  if (st.weapon.hitsplat_delay_ticks <= 0) {
    st.weapon.hitsplat_delay_ticks = 1;
  }
  world->agents[id]         = st;
  world->initial_agents[id] = st;
  memset(&world->agent_rt[id], 0, sizeof(world->agent_rt[id]));

  if (out_agent_id != NULL) {
    *out_agent_id = id;
  }
  return FRS_OK;
}

frs_status_t frs_world_add_npc(frs_world_t* world, const frs_npc_spec_t* spec,
                               frs_coord_t spawn_pos,
                               int has_wander_bounds,
                               int32_t min_x, int32_t min_y, int32_t max_x, int32_t max_y,
                               uint32_t* out_npc_id) {
  if (world == NULL || spec == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (world->npc_count >= world->cfg.max_npcs) {
    return FRS_ERR_CAPACITY;
  }
  if (!frs_colmap_in_bounds(world_ro_colmap(world), spawn_pos.x, spawn_pos.y)) {
    return FRS_ERR_OOB;
  }

  uint32_t id = world->npc_count++;
  frs_npc_state_t* npc = &world->npcs[id];
  memset(npc, 0, sizeof(*npc));
  npc->npc_id            = id;
  npc->spec              = *spec;
  npc->spawn_pos         = spawn_pos;
  npc->pos               = spawn_pos;
  npc->hp                = spec->max_hp;
  npc->alive             = 1;
  npc->dying_until_tick  = -1;
  npc->respawn_tick      = -1;
  npc->last_attacker_id  = -1;
  npc->has_wander_bounds = has_wander_bounds ? 1 : 0;
  npc->wander_min_x      = min_x;
  npc->wander_min_y      = min_y;
  npc->wander_max_x      = max_x;
  npc->wander_max_y      = max_y;

  if (out_npc_id != NULL) {
    *out_npc_id = id;
  }
  return FRS_OK;
}

frs_status_t frs_world_agent_walk_to(frs_world_t* world, uint32_t agent_id,
                                     int32_t goal_x, int32_t goal_y, int running) {
  if (world == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (agent_id >= world->agent_count) {
    return FRS_ERR_NOT_FOUND;
  }
  const frs_collision_map_t* map = world_ro_colmap(world);
  if (!frs_colmap_in_bounds(map, goal_x, goal_y)) {
    return FRS_ERR_OOB;
  }

  frs_agent_state_t*   agent = &world->agents[agent_id];
  frs_agent_runtime_t* rt    = &world->agent_rt[agent_id];
  agent->running             = running ? 1 : 0;
  agent->target_npc_id       = -1;
  rt->has_target_last_pos    = 0;

  int32_t xs[FRS_AGENT_PATH_CAP];
  int32_t ys[FRS_AGENT_PATH_CAP];
  int32_t n = frs_colmap_bfs_path(
      map, agent->pos.x, agent->pos.y, goal_x, goal_y,
      0, 1, 4096, xs, ys, (int32_t)FRS_AGENT_PATH_CAP);
  rt->path_head = 0u;
  rt->path_len  = 0u;
  if (n > 0) {
    for (int32_t i = 0; i < n; ++i) {
      rt->path[i].x     = xs[i];
      rt->path[i].y     = ys[i];
      rt->path[i].plane = agent->pos.plane;
    }
    rt->path_len = (uint32_t)n;
  }
  return FRS_OK;
}

frs_status_t frs_world_agent_attack_npc(frs_world_t* world, uint32_t agent_id, uint32_t npc_id) {
  if (world == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (agent_id >= world->agent_count || npc_id >= world->npc_count) {
    return FRS_ERR_NOT_FOUND;
  }
  world->agents[agent_id].target_npc_id       = (int32_t)npc_id;
  world->agent_rt[agent_id].has_target_last_pos = 0;
  return FRS_OK;
}

frs_status_t frs_world_step_tick(frs_world_t* world) {
  if (world == NULL) {
    return FRS_ERR_INVALID_ARG;
  }

  world->tick++;
  world->event_count = 0u;

  /* 1. Process NPC death/respawn lifecycle */
  for (uint32_t i = 0u; i < world->npc_count; ++i) {
    frs_npc_state_t* npc = &world->npcs[i];
    if (npc->alive == 0 && npc->respawn_tick >= 0 &&
        (int64_t)world->tick >= npc->respawn_tick) {
      npc->alive            = 1;
      npc->hp               = npc->spec.max_hp;
      npc->pos              = npc->spawn_pos;
      npc->dying_until_tick = -1;
      npc->respawn_tick     = -1;
      npc->last_attacker_id = -1;

      frs_tick_event_t ev;
      memset(&ev, 0, sizeof(ev));
      ev.type     = FRS_EVT_NPC_RESPAWN;
      ev.tick     = world->tick;
      ev.actor_id = npc->npc_id;
      ev.x        = npc->pos.x;
      ev.y        = npc->pos.y;
      world_push_event(world, &ev);
      continue;
    }

    if (npc->alive != 0 && npc->dying_until_tick >= 0 &&
        (int64_t)world->tick >= npc->dying_until_tick) {
      npc->alive            = 0;
      npc->dying_until_tick = -1;
      npc->respawn_tick     = (int64_t)world->tick + (int64_t)npc->spec.respawn_ticks;

      uint32_t killer = 0u;
      if (npc->last_attacker_id >= 0 &&
          (uint32_t)npc->last_attacker_id < world->agent_count) {
        killer = (uint32_t)npc->last_attacker_id;
        world->agents[killer].kills++;
      }

      frs_tick_event_t death_ev;
      memset(&death_ev, 0, sizeof(death_ev));
      death_ev.type      = FRS_EVT_NPC_DEATH;
      death_ev.tick      = world->tick;
      death_ev.actor_id  = killer;
      death_ev.target_id = npc->npc_id;
      death_ev.x         = npc->pos.x;
      death_ev.y         = npc->pos.y;
      world_push_event(world, &death_ev);

      frs_tick_event_t loot_ev;
      memset(&loot_ev, 0, sizeof(loot_ev));
      loot_ev.type      = FRS_EVT_LOOT_DROP;
      loot_ev.tick      = world->tick;
      loot_ev.actor_id  = killer;
      loot_ev.target_id = npc->npc_id;
      loot_ev.x         = npc->pos.x;
      loot_ev.y         = npc->pos.y;
      loot_ev.value_a   = (int32_t)npc->spec.npc_type_id;
      loot_ev.value_b   = 1;
      world_push_event(world, &loot_ev);
    }
  }

  /* 2. Apply queued hitsplats scheduled for this tick */
  uint32_t write_idx = 0u;
  for (uint32_t i = 0u; i < world->hitsplat_count; ++i) {
    frs_pending_hitsplat_t splat = world->hitsplats[i];
    if (splat.apply_tick > world->tick) {
      world->hitsplats[write_idx++] = splat;
      continue;
    }
    if (splat.npc_id >= world->npc_count) {
      continue;
    }
    frs_npc_state_t* npc = &world->npcs[splat.npc_id];
    if (npc->alive == 0 || npc->dying_until_tick >= 0) {
      continue;
    }
    int32_t applied = (splat.damage < npc->hp) ? splat.damage : npc->hp;
    if (applied < 0) {
      applied = 0;
    }
    npc->hp -= applied;
    npc->last_attacker_id = (int32_t)splat.agent_id;

    frs_tick_event_t ev;
    memset(&ev, 0, sizeof(ev));
    ev.type      = FRS_EVT_HITSPLAT;
    ev.tick      = world->tick;
    ev.actor_id  = splat.agent_id;
    ev.target_id = splat.npc_id;
    ev.x         = npc->pos.x;
    ev.y         = npc->pos.y;
    ev.value_a   = applied;
    ev.value_b   = splat.landed;
    world_push_event(world, &ev);

    if (npc->hp <= 0) {
      npc->dying_until_tick = (int64_t)world->tick + (int64_t)npc->spec.death_ticks;
    }
  }
  world->hitsplat_count = write_idx;

  /* 3. Process agents deterministically in ascending agent_id order */
  for (uint32_t aid = 0u; aid < world->agent_count; ++aid) {
    frs_agent_state_t*   agent = &world->agents[aid];
    frs_agent_runtime_t* rt    = &world->agent_rt[aid];

    if (agent->attack_cooldown > 0) {
      agent->attack_cooldown--;
    }

    if (agent->target_npc_id >= 0) {
      if ((uint32_t)agent->target_npc_id >= world->npc_count) {
        agent->target_npc_id    = -1;
        rt->has_target_last_pos = 0;
        continue;
      }
      frs_npc_state_t* npc = &world->npcs[agent->target_npc_id];
      if (npc->alive == 0 || npc->dying_until_tick >= 0) {
        agent->target_npc_id    = -1;
        rt->has_target_last_pos = 0;
        continue;
      }

      const frs_collision_map_t* map = world_ro_colmap(world);
      if (!is_melee_adjacent(map, agent->pos, npc->pos)) {
        int need_repath = (rt->path_head >= rt->path_len) ||
                          (rt->has_target_last_pos == 0) ||
                          (rt->target_npc_last_pos.x != npc->pos.x) ||
                          (rt->target_npc_last_pos.y != npc->pos.y);
        if (need_repath) {
          static const int32_t kAdjOffsets[4][2] = {{-1, 0}, {1, 0}, {0, -1}, {0, 1}};
          int32_t gxs[4];
          int32_t gys[4];
          uint32_t gcount = 0u;
          for (int k = 0; k < 4; ++k) {
            frs_coord_t cand;
            cand.x     = npc->pos.x + kAdjOffsets[k][0];
            cand.y     = npc->pos.y + kAdjOffsets[k][1];
            cand.plane = npc->pos.plane;
            if (frs_colmap_in_bounds(map, cand.x, cand.y) &&
                is_melee_adjacent(map, cand, npc->pos)) {
              gxs[gcount] = cand.x;
              gys[gcount] = cand.y;
              gcount++;
            }
          }
          rt->path_head = 0u;
          rt->path_len  = 0u;
          if (gcount > 0u) {
            int32_t xs[FRS_AGENT_PATH_CAP];
            int32_t ys[FRS_AGENT_PATH_CAP];
            int32_t n = frs_colmap_bfs_path_to_any(
                map, agent->pos.x, agent->pos.y, gxs, gys, gcount,
                0, 0, 4096, xs, ys, (int32_t)FRS_AGENT_PATH_CAP);
            if (n > 0) {
              for (int32_t k = 0; k < n; ++k) {
                rt->path[k].x     = xs[k];
                rt->path[k].y     = ys[k];
                rt->path[k].plane = agent->pos.plane;
              }
              rt->path_len = (uint32_t)n;
            }
          }
          rt->target_npc_last_pos = npc->pos;
          rt->has_target_last_pos = 1;
        }
        move_agent_one_tick(world, aid);
      }

      if (is_melee_adjacent(map, agent->pos, npc->pos) && agent->attack_cooldown == 0) {
        int32_t atk_s = 0, str_s = 0, def_s = 0;
        style_bonuses(agent->style, &atk_s, &str_s, &def_s);
        int32_t eff_atk  = frs_combat_effective_level(agent->attack_lvl, atk_s, 1.0);
        int32_t eff_str  = frs_combat_effective_level(agent->strength_lvl, str_s, 1.0);
        int32_t atk_roll = frs_combat_attack_roll(eff_atk, agent->weapon.attack_bonus, 1.0);
        int32_t def_roll = frs_combat_npc_defence_roll(npc->spec.def_level, npc->spec.def_bonus);
        int32_t max_hit  = frs_combat_max_hit(eff_str, agent->weapon.strength_bonus, 1.0);

        int32_t raw_dmg = 0;
        int landed = frs_combat_roll_melee(
            &world->rng_state, atk_roll, def_roll, max_hit, &raw_dmg);
        int32_t capped_dmg = (raw_dmg < npc->hp) ? raw_dmg : npc->hp;
        if (capped_dmg < 0) {
          capped_dmg = 0;
        }

        agent->attack_cooldown =
            (agent->weapon.attack_speed_ticks > 0) ? agent->weapon.attack_speed_ticks : 4;

        frs_tick_event_t swing_ev;
        memset(&swing_ev, 0, sizeof(swing_ev));
        swing_ev.type      = FRS_EVT_ATTACK_SWING;
        swing_ev.tick      = world->tick;
        swing_ev.actor_id  = aid;
        swing_ev.target_id = npc->npc_id;
        swing_ev.x         = npc->pos.x;
        swing_ev.y         = npc->pos.y;
        swing_ev.value_a   = landed;
        swing_ev.value_b   = capped_dmg;
        world_push_event(world, &swing_ev);

        /* Exact OSRS timing: XP drop emitted on swing tick T,
         * BEFORE the delayed hitsplat applies on tick T + hitsplat_delay_ticks. */
        double dx_atk = 0.0, dx_str = 0.0, dx_def = 0.0, dx_hp = 0.0;
        frs_combat_xp_for_hit(agent->style, capped_dmg, &dx_atk, &dx_str, &dx_def, &dx_hp);
        agent->xp_attack    += dx_atk;
        agent->xp_strength  += dx_str;
        agent->xp_defence   += dx_def;
        agent->xp_hitpoints += dx_hp;

        if (capped_dmg > 0) {
          double primary = dx_atk + dx_str + dx_def;
          frs_tick_event_t xp_ev;
          memset(&xp_ev, 0, sizeof(xp_ev));
          xp_ev.type         = FRS_EVT_XP_DROP;
          xp_ev.tick         = world->tick;
          xp_ev.actor_id     = aid;
          xp_ev.target_id    = npc->npc_id;
          xp_ev.x            = agent->pos.x;
          xp_ev.y            = agent->pos.y;
          xp_ev.value_a      = capped_dmg;
          xp_ev.value_b      = (int32_t)agent->style;
          xp_ev.xp_primary   = primary;
          xp_ev.xp_hitpoints = dx_hp;
          world_push_event(world, &xp_ev);
        }

        int32_t delay = (agent->weapon.hitsplat_delay_ticks > 0)
                            ? agent->weapon.hitsplat_delay_ticks
                            : 1;
        frs_pending_hitsplat_t splat;
        splat.apply_tick = world->tick + (uint64_t)delay;
        splat.agent_id   = aid;
        splat.npc_id     = npc->npc_id;
        splat.damage     = capped_dmg;
        splat.landed     = landed;
        world_push_hitsplat(world, &splat);
      }
    } else {
      move_agent_one_tick(world, aid);
    }
  }

  /* 4. Deterministic NPC wander (uses NPC collision mask omitting bit 21 WR_GRND) */
  if (world->cfg.enable_npc_wander != 0) {
    static const int32_t kCardDirs[4][2] = {{-1, 0}, {1, 0}, {0, -1}, {0, 1}};
    for (uint32_t i = 0u; i < world->npc_count; ++i) {
      frs_npc_state_t* npc = &world->npcs[i];
      if (npc->alive == 0 || npc->dying_until_tick >= 0) {
        continue;
      }
      if ((frs_rng_next(&world->rng_state) & 3ULL) != 0ULL) {
        continue;
      }
      int32_t d  = frs_rng_randint(&world->rng_state, 0, 3);
      int32_t dx = kCardDirs[d][0];
      int32_t dy = kCardDirs[d][1];
      int32_t nx = npc->pos.x + dx;
      int32_t ny = npc->pos.y + dy;
      if (npc->has_wander_bounds != 0) {
        if (nx < npc->wander_min_x || nx > npc->wander_max_x ||
            ny < npc->wander_min_y || ny > npc->wander_max_y) {
          continue;
        }
      }
      if (frs_colmap_can_step_npc(world_ro_colmap(world), npc->pos.x, npc->pos.y, dx, dy)) {
        npc->pos.x = nx;
        npc->pos.y = ny;
      }
    }
  }

  return FRS_OK;
}

frs_status_t frs_world_get_tick_state(const frs_world_t* world, frs_tick_state_t* out_state) {
  if (world == NULL || out_state == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  uint32_t alive = 0u;
  for (uint32_t i = 0u; i < world->npc_count; ++i) {
    if (world->npcs[i].alive != 0) {
      alive++;
    }
  }
  out_state->tick                     = world->tick;
  out_state->sim_time_ms              = world->tick * (uint64_t)world->cfg.tick_ms;
  out_state->rng_state                = world->rng_state;
  out_state->active_agents            = world->agent_count;
  out_state->alive_npcs               = alive;
  out_state->pending_hitsplats        = world->hitsplat_count;
  out_state->events_emitted_last_tick = world->event_count;
  out_state->mock_mode                = world->cfg.mock_mode;
  return FRS_OK;
}

frs_status_t frs_world_get_agent(const frs_world_t* world, uint32_t agent_id,
                                 frs_agent_state_t* out_agent) {
  if (world == NULL || out_agent == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (agent_id >= world->agent_count) {
    return FRS_ERR_NOT_FOUND;
  }
  *out_agent = world->agents[agent_id];
  return FRS_OK;
}

frs_status_t frs_world_get_npc(const frs_world_t* world, uint32_t npc_id,
                               frs_npc_state_t* out_npc) {
  if (world == NULL || out_npc == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (npc_id >= world->npc_count) {
    return FRS_ERR_NOT_FOUND;
  }
  *out_npc = world->npcs[npc_id];
  return FRS_OK;
}

uint32_t frs_world_event_count(const frs_world_t* world) {
  return (world != NULL) ? world->event_count : 0u;
}

frs_status_t frs_world_get_event(const frs_world_t* world, uint32_t index,
                                 frs_tick_event_t* out_event) {
  if (world == NULL || out_event == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (index >= world->event_count) {
    return FRS_ERR_OOB;
  }
  *out_event = world->events[index];
  return FRS_OK;
}
