/*
 * freerunescape - C11 Public ABI & Core Kernel Verification Suite
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Strictly compiled under: -std=c11 -O2 -Wall -Wextra -Werror
 */
#include "freerunescape.h"

#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* =========================================================================
 * Compile-Time ABI _Static_assert Checks
 * ========================================================================= */

/* Compile-time API version check (v0.5) */
_Static_assert(FRS_API_VERSION_MAJOR == 0u, "FRS_API_VERSION_MAJOR must be 0");
_Static_assert(FRS_API_VERSION_MINOR == 5u, "FRS_API_VERSION_MINOR must be 5");

#if defined(__LP64__) || defined(_WIN64) || defined(__x86_64__) || defined(__aarch64__)
_Static_assert(sizeof(frs_rt7_functor_t) == 0xC0u, "frs_rt7_functor_t size must be 0xC0 (192 B)");
_Static_assert(_Alignof(frs_rt7_functor_t) == 16u, "frs_rt7_functor_t alignment must be 16 B");
_Static_assert(offsetof(frs_rt7_functor_t, invoke) == 0x00u, "invoke offset must be +0x00");
_Static_assert(offsetof(frs_rt7_functor_t, payload) == 0x10u, "payload offset must be +0x10");
_Static_assert(offsetof(frs_rt7_functor_t, move_construct) == 0xB0u, "move_construct offset must be +0xB0");
_Static_assert(offsetof(frs_rt7_functor_t, destroy) == 0xB8u, "destroy offset must be +0xB8");
#endif

/* 5 core RuneTek 7 std140 UBO shadow structs */
_Static_assert(sizeof(frs_ubo_view_transforms_t) == 400u, "ViewTransforms size must be 400 B");
_Static_assert(_Alignof(frs_ubo_view_transforms_t) == 16u, "ViewTransforms align must be 16 B");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uCameraPosition) == 0u, "uCameraPosition +0");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uViewMatrix) == 16u, "uViewMatrix +16");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uInvViewMatrix) == 80u, "uInvViewMatrix +80");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uProjectionMatrix) == 144u, "uProjectionMatrix +144");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uViewProjMatrix) == 208u, "uViewProjMatrix +208");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uInvViewProjMatrix) == 272u, "uInvViewProjMatrix +272");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uZBufferParams) == 336u, "uZBufferParams +336");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uViewportLookupScale) == 352u, "uViewportLookupScale +352");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uViewportOffsetScale) == 368u, "uViewportOffsetScale +368");
_Static_assert(offsetof(frs_ubo_view_transforms_t, uFullScreenLookupScale) == 384u, "uFullScreenLookupScale +384");

_Static_assert(sizeof(frs_ubo_model_consts_t) == 96u, "ModelConsts size must be 96 B");
_Static_assert(_Alignof(frs_ubo_model_consts_t) == 16u, "ModelConsts align must be 16 B");
_Static_assert(offsetof(frs_ubo_model_consts_t, uModelMatrix) == 0u, "ModelConsts.uModelMatrix +0");
_Static_assert(offsetof(frs_ubo_model_consts_t, uPointLightIndicesClampLimits) == 64u, "ModelConsts clamp +64");
_Static_assert(offsetof(frs_ubo_model_consts_t, uPointLightIndicesLevel) == 80u, "ModelConsts level +80");

_Static_assert(sizeof(frs_ubo_terrain_consts_t) == 128u, "TerrainConsts size must be 128 B");
_Static_assert(_Alignof(frs_ubo_terrain_consts_t) == 16u, "TerrainConsts align must be 16 B");
_Static_assert(offsetof(frs_ubo_terrain_consts_t, uFade) == 64u, "TerrainConsts.uFade +64");
_Static_assert(offsetof(frs_ubo_terrain_consts_t, uPointLightIndicesClampLimits) == 80u, "TerrainConsts clamp +80");
_Static_assert(offsetof(frs_ubo_terrain_consts_t, uAtlasMeta) == 96u, "TerrainConsts.uAtlasMeta +96");
_Static_assert(offsetof(frs_ubo_terrain_consts_t, uStippleTransparencyClipParams) == 112u, "TerrainConsts stipple +112");

_Static_assert(sizeof(frs_ubo_water_shader_consts_t) == 64u, "WaterShaderConsts size must be 64 B");
_Static_assert(_Alignof(frs_ubo_water_shader_consts_t) == 16u, "WaterShaderConsts align must be 16 B");
_Static_assert(offsetof(frs_ubo_water_shader_consts_t, uModelMatrix) == 0u, "WaterShaderConsts.uModelMatrix +0");

_Static_assert(sizeof(frs_ubo_sunlight_shadows_t) == 720u, "SunlightShadows size must be 720 B");
_Static_assert(_Alignof(frs_ubo_sunlight_shadows_t) == 16u, "SunlightShadows align must be 16 B");
_Static_assert(offsetof(frs_ubo_sunlight_shadows_t, uCascadeFrustumViewDepths) == 64u, "SunlightShadows depths +64");
_Static_assert(offsetof(frs_ubo_sunlight_shadows_t, uSunlightProjTexMatScale) == 112u, "SunlightShadows scale +112");
_Static_assert(offsetof(frs_ubo_sunlight_shadows_t, uSunlightProjTexMatOffset) == 176u, "SunlightShadows offset +176");
_Static_assert(offsetof(frs_ubo_sunlight_shadows_t, uSunlightViewProjTexMatrix) == 240u, "SunlightShadows mat +240");
_Static_assert(offsetof(frs_ubo_sunlight_shadows_t, uCascadeWorldBoundingSpheres) == 496u, "SunlightShadows spheres +496");
_Static_assert(offsetof(frs_ubo_sunlight_shadows_t, uCascadeSplitSelectionFlags) == 688u, "SunlightShadows split +688");
_Static_assert(offsetof(frs_ubo_sunlight_shadows_t, uLowShadowQualityDepth) == 716u, "SunlightShadows low depth +716");

/* 32-bit collision mask invariants */
_Static_assert(sizeof(frs_collision_flag_t) == 4u, "frs_collision_flag_t must be 4 bytes");
_Static_assert(FRS_COL_WALK_BLOCK_FLAGS == 0x000000FFu, "WALK_BLOCK_FLAGS mismatch");
_Static_assert(FRS_COL_VIS_BLOCK_FLAGS == 0x0001FE00u, "VIS_BLOCK_FLAGS mismatch");
_Static_assert(FRS_COL_SQ_BLOCKED == 0x01240100u, "SQ_BLOCKED mismatch");
_Static_assert(FRS_COL_NPC_SQ_BLOCKED == 0x01040100u, "NPC_SQ_BLOCKED mismatch");
_Static_assert((FRS_COL_SQ_BLOCKED ^ FRS_COL_NPC_SQ_BLOCKED) == FRS_COL_WR_GRND, "SQ_BLOCKED delta must be WR_GRND");
_Static_assert(FRS_COL_LOS_INTERMEDIATE_N == 0x010A0400u, "LOS_INTERMEDIATE_N mismatch");
_Static_assert(FRS_COL_LOS_INTERMEDIATE_E == 0x010A1000u, "LOS_INTERMEDIATE_E mismatch");
_Static_assert(FRS_COL_LOS_INTERMEDIATE_S == 0x010A4000u, "LOS_INTERMEDIATE_S mismatch");
_Static_assert(FRS_COL_LOS_INTERMEDIATE_W == 0x010B0000u, "LOS_INTERMEDIATE_W mismatch");
_Static_assert((FRS_COL_PL_WALK_NW ^ FRS_COL_NPC_WALK_NW) == FRS_COL_WR_GRND, "PL/NPC NW diff WR_GRND");

/* 65 Lua event IDs & CS2 VM limits */
_Static_assert(FRS_LUA_EVENT_TOTAL_COUNT == 65u, "Lua event total count must be 65");
_Static_assert(FRS_LUA_EVENT_NULL_EVENT == -1, "NULL_EVENT must be -1");
_Static_assert(FRS_LUA_EVENT_GLOBAL_MIN == 0, "GLOBAL_MIN must be 0");
_Static_assert(FRS_LUA_EVENT_GLOBAL_MAX == 62, "GLOBAL_MAX must be 62");
_Static_assert(FRS_LUA_EVENT_COUNT == 63, "COUNT must be 63");

_Static_assert(FRS_CS2_STACK_CAPACITY == 1000u, "CS2 stack capacity must be 1000");
_Static_assert(FRS_CS2_CALL_DEPTH_MAX == 50u, "CS2 call depth max must be 50");
_Static_assert(FRS_CS2_ARRAY_LENGTH_CAP == 5000u, "CS2 array length cap must be 5000");
_Static_assert(FRS_CS2_TRIGGEROP_MAX_DEPTH == 10u, "CS2 triggerop max depth must be 10");
_Static_assert(FRS_CS2_OBJ_VARIANT_BYTES == 40u, "CS2 obj variant bytes must be 40");
_Static_assert(FRS_CS2_CALL_FRAME_BYTES == 96u, "CS2 call frame bytes must be 96");
_Static_assert(FRS_CS2_DEFAULT_EXEC_BUDGET == 100000u, "CS2 default exec budget must be 100000");

/* =========================================================================
 * Minimal Assertion Harness
 * ========================================================================= */

static int g_checks_run = 0;

#define CHECK(cond, msg)                                                      \
  do {                                                                        \
    g_checks_run++;                                                           \
    if (!(cond)) {                                                            \
      fprintf(stderr, "[FAIL] %s:%d: %s (%s)\n", __FILE__, __LINE__, (msg),   \
              #cond);                                                         \
      exit(1);                                                                \
    }                                                                         \
  } while (0)

static void test_defaults_and_hashes(void) {
  frs_twin_config_t cfg = frs_twin_config_default();
  CHECK(cfg.struct_size == sizeof(frs_twin_config_t), "config struct_size");
  CHECK(cfg.mock_mode == 1, "default mock_mode must be 1 (offline)");
  CHECK(cfg.tick_ms == FRS_TICK_MS, "default tick_ms must be 600");

  frs_cs2_vm_limits_t lim = frs_cs2_vm_limits_default();
  CHECK(lim.int_stack_capacity == 1000u, "CS2 int_stack_capacity");
  CHECK(lim.obj_stack_capacity == 1000u, "CS2 obj_stack_capacity");
  CHECK(lim.long_stack_capacity == 1000u, "CS2 long_stack_capacity");
  CHECK(lim.call_depth_max == 50u, "CS2 call_depth_max");
  CHECK(lim.array_length_cap == 5000u, "CS2 array_length_cap");
  CHECK(lim.triggerop_max_depth == 10u, "CS2 triggerop_max_depth");
  CHECK(lim.obj_variant_bytes == 40u, "CS2 obj_variant_bytes");
  CHECK(lim.call_frame_bytes == 96u, "CS2 call_frame_bytes");
  CHECK(lim.default_exec_budget == 100000u, "CS2 default_exec_budget");

  /* FNV-1 32-bit hashes for all 5 core RuneTek 7 UBO blocks */
  CHECK(frs_fnv1_32("ViewTransforms") == FRS_UBO_HASH_VIEW_TRANSFORMS, "ViewTransforms FNV-1 hash");
  CHECK(frs_fnv1_32("ModelConsts") == FRS_UBO_HASH_MODEL_CONSTS, "ModelConsts FNV-1 hash");
  CHECK(frs_fnv1_32("TerrainConsts") == FRS_UBO_HASH_TERRAIN_CONSTS, "TerrainConsts FNV-1 hash");
  CHECK(frs_fnv1_32("WaterShaderConsts") == FRS_UBO_HASH_WATER_SHADER_CONSTS, "WaterShaderConsts FNV-1 hash");
  CHECK(frs_fnv1_32("SunlightShadows") == FRS_UBO_HASH_SUNLIGHT_SHADOWS, "SunlightShadows FNV-1 hash");

  /* Lua event registry sanity across all 65 entries (-1..63) */
  CHECK(frs_lua_event_is_global_valid(FRS_LUA_EVENT_NULL_EVENT) == 0, "NULL_EVENT not global valid");
  CHECK(frs_lua_event_is_global_valid(FRS_LUA_EVENT_COUNT) == 0, "COUNT not global valid");
  for (int id = FRS_LUA_EVENT_GLOBAL_MIN; id <= FRS_LUA_EVENT_GLOBAL_MAX; ++id) {
    CHECK(frs_lua_event_is_global_valid((frs_lua_event_id_t)id) == 1, "global event 0..62 valid");
    const char* name = frs_lua_event_name((frs_lua_event_id_t)id);
    CHECK(name != NULL && name[0] != '\0', "global event has non-empty name");
  }
  CHECK(frs_lua_event_name(FRS_LUA_EVENT_NULL_EVENT) != NULL, "NULL_EVENT has name");
  CHECK(frs_lua_event_name(FRS_LUA_EVENT_COUNT) != NULL, "COUNT has name");
}

static void test_ge_tax(void) {
  CHECK(frs_ge_tax_gp(-50) == 0, "GE tax negative -> 0");
  CHECK(frs_ge_tax_gp(0) == 0, "GE tax 0 -> 0");
  CHECK(frs_ge_tax_gp(49) == 0, "GE tax 49 -> 0 (exempt)");
  CHECK(frs_ge_tax_gp(50) == 1, "GE tax 50 -> 1");
  CHECK(frs_ge_tax_gp(99) == 1, "GE tax 99 -> 1 (floor)");
  CHECK(frs_ge_tax_gp(100) == 2, "GE tax 100 -> 2");
  CHECK(frs_ge_tax_gp(1000) == 20, "GE tax 1000 -> 20");
  CHECK(frs_ge_tax_gp(250000000LL) == 5000000LL, "GE tax 250M -> 5M cap boundary");
  CHECK(frs_ge_tax_gp(500000000LL) == 5000000LL, "GE tax 500M -> 5M cap");
}

static void test_collision_map(void) {
  frs_collision_map_t* map = frs_colmap_create(16u, 16u);
  CHECK(map != NULL, "colmap create");
  CHECK(frs_colmap_width(map) == 16u && frs_colmap_height(map) == 16u, "colmap dimensions");
  CHECK(frs_colmap_in_bounds(map, 0, 0) == 1, "in_bounds origin");
  CHECK(frs_colmap_in_bounds(map, -1, 0) == 0, "oob negative x");
  CHECK(frs_colmap_in_bounds(map, 16, 0) == 0, "oob >= width");
  CHECK((frs_colmap_get(map, -1, 0) & FRS_COL_BLOCK_ALL) != 0u, "OOB returns BLOCK_ALL");

  /* Flag manipulation */
  frs_colmap_set(map, 4, 4, FRS_COL_W_N);
  frs_colmap_add(map, 4, 4, FRS_COL_ROOF);
  CHECK(frs_colmap_get(map, 4, 4) == (FRS_COL_W_N | FRS_COL_ROOF), "set + add mask");
  frs_colmap_clear_mask(map, 4, 4, FRS_COL_ROOF);
  CHECK(frs_colmap_get(map, 4, 4) == FRS_COL_W_N, "clear_mask");
  frs_colmap_clear(map);
  CHECK(frs_colmap_get(map, 4, 4) == FRS_COL_NONE, "colmap clear");

  /* Player vs NPC WR_GRND (bit 21) asymmetry */
  frs_colmap_set(map, 5, 6, FRS_COL_WR_GRND);
  CHECK(frs_colmap_can_step_player(map, 5, 5, 0, 1) == 0, "player blocked by WR_GRND");
  CHECK(frs_colmap_can_step_npc(map, 5, 5, 0, 1) == 1, "NPC ignores WR_GRND");
  frs_colmap_clear(map);

  /* Bit 19 intermediate LoS asymmetry & target-tile LoS inclusivity */
  frs_colmap_set(map, 2, 5, FRS_COL_BLOCK_NPC_AND_PLAYERS);
  CHECK(frs_colmap_line_of_sight(map, 2, 5, 6, 5, 0) == 1,
        "start tile bit 19 must NOT block LoS (VIS_*_NON_PC)");
  frs_colmap_clear(map);

  frs_colmap_set(map, 4, 5, FRS_COL_BLOCK_NPC_AND_PLAYERS);
  CHECK(frs_colmap_line_of_sight(map, 2, 5, 6, 5, 0) == 0,
        "intermediate tile bit 19 MUST block LoS");
  frs_colmap_clear(map);

  frs_colmap_set_solid_object(map, 6, 5, 1);
  CHECK(frs_colmap_line_of_sight(map, 2, 5, 6, 5, 0) == 1,
        "target tile solid/VIS_LOC must remain LoS-inclusive");
  CHECK(frs_colmap_line_of_walk(map, 2, 5, 6, 5) == 0,
        "target tile SQ_BLOCKED must fail lineOfWalk");
  frs_colmap_clear(map);

  /* Clear lineOfWalk passes; WR_GRND blocks lineOfWalk */
  CHECK(frs_colmap_line_of_walk(map, 2, 5, 6, 5) == 1, "open lineOfWalk passes");
  frs_colmap_set(map, 4, 5, FRS_COL_WR_GRND);
  CHECK(frs_colmap_line_of_walk(map, 2, 5, 6, 5) == 0, "WR_GRND blocks lineOfWalk");
  frs_colmap_clear(map);

  /* Diagonal no-corner-clip */
  frs_colmap_set_solid_object(map, 3, 2, 1);
  CHECK(frs_colmap_can_step_player(map, 2, 2, 1, 1) == 0, "no diagonal corner-clip around E pillar");
  frs_colmap_clear(map);

  /* Exact BFS around a cardinal fence with a single open gate */
  CHECK(frs_colmap_add_cardinal_wall(map, 4, 2, 'E', 1) == FRS_OK, "add fence y=2");
  CHECK(frs_colmap_add_cardinal_wall(map, 4, 3, 'E', 1) == FRS_OK, "add fence y=3");
  CHECK(frs_colmap_add_cardinal_wall(map, 4, 4, 'E', 1) == FRS_OK, "add fence y=4");
  CHECK(frs_colmap_can_step_player(map, 4, 3, 1, 0) == 0, "fence blocks direct E step");

  int32_t xs[128];
  int32_t ys[128];
  int32_t steps = frs_colmap_bfs_path(map, 3, 3, 6, 3, 0, 0, 512, xs, ys, 128);
  CHECK(steps > 3 && steps < 64, "BFS finds detour around fence");
  CHECK(xs[steps - 1] == 6 && ys[steps - 1] == 3, "BFS terminates at exact goal");

  int32_t cx = 3;
  int32_t cy = 3;
  for (int32_t i = 0; i < steps; ++i) {
    int32_t dx = xs[i] - cx;
    int32_t dy = ys[i] - cy;
    CHECK(dx >= -1 && dx <= 1 && dy >= -1 && dy <= 1 && (dx != 0 || dy != 0),
          "BFS step is 1-tile Chebyshev move");
    CHECK(frs_colmap_can_step_player(map, cx, cy, dx, dy) == 1,
          "every BFS step is collision-legal");
    cx = xs[i];
    cy = ys[i];
  }

  /* bfs_path_to_any chooses nearer goal */
  int32_t goal_xs[2] = {10, 1};
  int32_t goal_ys[2] = {10, 3};
  int32_t any_steps = frs_colmap_bfs_path_to_any(map, 3, 3, goal_xs, goal_ys, 2u, 0, 0, 512, xs, ys, 128);
  CHECK(any_steps == 2, "bfs_path_to_any reaches closer goal in 2 steps");
  CHECK(xs[any_steps - 1] == 1 && ys[any_steps - 1] == 3, "bfs_path_to_any picked (1,3)");

  frs_colmap_destroy(map);
}

static void test_varstore(void) {
  frs_varstore_t* store = frs_varstore_create(64u, 32u);
  CHECK(store != NULL, "varstore create");

  int32_t v = 0;
  CHECK(frs_varstore_set_varp(store, 10u, -12345) == FRS_OK, "set varp");
  CHECK(frs_varstore_get_varp(store, 10u, &v) == FRS_OK && v == -12345, "get varp roundtrip");

  /* Two adjacent bit slices inside varp 20: [0..3] (4-bit) and [4..9] (6-bit) */
  CHECK(frs_varstore_define_varbit(store, 1u, 20u, 0u, 3u) == FRS_OK, "define varbit 1");
  CHECK(frs_varstore_define_varbit(store, 2u, 20u, 4u, 9u) == FRS_OK, "define varbit 2");

  CHECK(frs_varstore_set_varbit(store, 1u, 11u) == FRS_OK, "set varbit 1 = 11");
  CHECK(frs_varstore_set_varbit(store, 2u, 42u) == FRS_OK, "set varbit 2 = 42");

  uint32_t vb1 = 0u;
  uint32_t vb2 = 0u;
  CHECK(frs_varstore_get_varbit(store, 1u, &vb1) == FRS_OK && vb1 == 11u, "varbit 1 preserved");
  CHECK(frs_varstore_get_varbit(store, 2u, &vb2) == FRS_OK && vb2 == 42u, "varbit 2 roundtrip");
  CHECK(frs_varstore_get_varp(store, 20u, &v) == FRS_OK && v == (int32_t)((42u << 4) | 11u),
        "underlying varp packed accurately");

  /* Reset clears state */
  frs_varstore_reset(store);
  CHECK(frs_varstore_get_varp(store, 20u, &v) == FRS_OK && v == 0, "reset clears varps");
  frs_varstore_destroy(store);
}

static void test_world_combat_and_respawn(void) {
  frs_twin_config_t cfg = frs_twin_config_default();
  cfg.seed = 20261126ULL;
  cfg.map_width = 16u;
  cfg.map_height = 16u;
  cfg.enable_npc_wander = 0;

  frs_world_t* world = frs_world_create(&cfg);
  CHECK(world != NULL, "world create");

  frs_agent_state_t init_agent;
  memset(&init_agent, 0, sizeof(init_agent));
  init_agent.pos.x = 5;
  init_agent.pos.y = 5;
  init_agent.pos.plane = 0;
  init_agent.attack_lvl = 40;
  init_agent.strength_lvl = 40;
  init_agent.defence_lvl = 20;
  init_agent.hitpoints_lvl = 30;
  init_agent.style = FRS_STYLE_ACCURATE;
  init_agent.weapon.attack_bonus = 25;
  init_agent.weapon.strength_bonus = 25;
  init_agent.weapon.attack_speed_ticks = 4;
  init_agent.weapon.hitsplat_delay_ticks = 1;
  init_agent.running = 1;
  init_agent.target_npc_id = -1;

  uint32_t agent_id = 0u;
  CHECK(frs_world_add_agent(world, &init_agent, &agent_id) == FRS_OK, "add agent");

  frs_npc_spec_t chicken;
  chicken.npc_type_id = 2692u;
  chicken.combat_level = 1;
  chicken.max_hp = 3;
  chicken.def_level = 1;
  chicken.def_bonus = -42;
  chicken.respawn_ticks = 4;
  chicken.death_ticks = 2;

  frs_coord_t npc_spawn = {6, 5, 0};
  uint32_t npc_id = 0u;
  CHECK(frs_world_add_npc(world, &chicken, npc_spawn, 0, 0, 0, 0, 0, &npc_id) == FRS_OK, "add npc");
  CHECK(frs_world_agent_attack_npc(world, agent_id, npc_id) == FRS_OK, "issue attack");

  int saw_xp = 0;
  uint64_t xp_tick = 0u;
  int saw_hitsplat_after_xp = 0;
  int saw_death = 0;
  int saw_respawn = 0;

  for (int step = 1; step <= 40; ++step) {
    CHECK(frs_world_step_tick(world) == FRS_OK, "step tick");
    frs_tick_state_t st;
    CHECK(frs_world_get_tick_state(world, &st) == FRS_OK, "get tick state");
    CHECK(st.tick == (uint64_t)step, "monotonic tick counter");
    CHECK(st.sim_time_ms == (uint64_t)step * FRS_TICK_MS, "exact 600 ms tick clock");
    CHECK(st.mock_mode == 1, "world remains in mock_mode=1");

    uint32_t n_ev = frs_world_event_count(world);
    for (uint32_t i = 0u; i < n_ev; ++i) {
      frs_tick_event_t ev;
      CHECK(frs_world_get_event(world, i, &ev) == FRS_OK, "get event");
      if (ev.type == FRS_EVT_XP_DROP && !saw_xp) {
        saw_xp = 1;
        xp_tick = ev.tick;
        CHECK(ev.xp_primary > 0.0 && ev.xp_hitpoints > 0.0, "positive XP drop");
      } else if (ev.type == FRS_EVT_HITSPLAT && saw_xp && !saw_hitsplat_after_xp && ev.value_a > 0) {
        CHECK(ev.tick == xp_tick + 1u, "XP-before-hitsplat: hitsplat arrives on tick T+1");
        saw_hitsplat_after_xp = 1;
      } else if (ev.type == FRS_EVT_NPC_DEATH) {
        saw_death = 1;
      } else if (ev.type == FRS_EVT_NPC_RESPAWN) {
        saw_respawn = 1;
      }
    }
    if (saw_xp && saw_hitsplat_after_xp && saw_death && saw_respawn) {
      break;
    }
  }

  CHECK(saw_xp == 1, "observed XP drop event");
  CHECK(saw_hitsplat_after_xp == 1, "observed hitsplat on tick T+1 after XP drop on tick T");
  CHECK(saw_death == 1, "observed NPC death event");
  CHECK(saw_respawn == 1, "observed NPC respawn event");

  frs_npc_state_t npc_out;
  CHECK(frs_world_get_npc(world, npc_id, &npc_out) == FRS_OK, "get respawned npc");
  CHECK(npc_out.alive == 1 && npc_out.hp == chicken.max_hp, "respawned npc restored to full HP");

  frs_agent_state_t agent_out;
  CHECK(frs_world_get_agent(world, agent_id, &agent_out) == FRS_OK, "get agent state");
  CHECK(agent_out.kills >= 1u && agent_out.xp_attack > 0.0 && agent_out.xp_hitpoints > 0.0,
        "agent recorded kill and XP");

  frs_world_destroy(world);
}

static void test_colmap_bulk_load(void) {
  const uint32_t W = 64u;
  const uint32_t H = 64u;
  const uint32_t N = W * H;

  frs_collision_map_t* map = frs_colmap_create(W, H);
  CHECK(map != NULL, "bulk colmap create 64x64");

  frs_collision_flag_t* dense = (frs_collision_flag_t*)calloc((size_t)N, sizeof(frs_collision_flag_t));
  frs_collision_flag_t* dumped = (frs_collision_flag_t*)calloc((size_t)N, sizeof(frs_collision_flag_t));
  CHECK(dense != NULL && dumped != NULL, "allocate 64x64 dense buffers");

  /* Populate diverse 32-bit flags across 64x64 region */
  uint32_t expected_wr = 0u;
  uint32_t expected_loc = 0u;
  uint32_t expected_roof = 0u;
  uint32_t expected_nonzero = 0u;
  for (uint32_t y = 0u; y < H; ++y) {
    for (uint32_t x = 0u; x < W; ++x) {
      frs_collision_flag_t fl = FRS_COL_NONE;
      if (x < 6u) {
        fl |= FRS_COL_WR_GRND;
        expected_wr++;
      }
      if (x == 10u && y < 20u) {
        fl |= (FRS_COL_LOC | FRS_COL_VIS_LOC);
        expected_loc++;
      }
      if (x >= 20u && x < 25u && y >= 20u && y < 24u) {
        fl |= FRS_COL_ROOF;
        expected_roof++;
      }
      if (fl != FRS_COL_NONE) {
        expected_nonzero++;
      }
      dense[x * H + y] = fl;
    }
  }

  /* Error checks for load_dense & dump_dense */
  CHECK(frs_colmap_load_dense(NULL, dense, N) == FRS_ERR_INVALID_ARG, "load_dense NULL map");
  CHECK(frs_colmap_load_dense(map, NULL, N) == FRS_ERR_INVALID_ARG, "load_dense NULL flags");
  CHECK(frs_colmap_load_dense(map, dense, N - 1u) == FRS_ERR_INVALID_ARG, "load_dense wrong count");
  CHECK(frs_colmap_dump_dense(NULL, dumped, N) == FRS_ERR_INVALID_ARG, "dump_dense NULL map");
  CHECK(frs_colmap_dump_dense(map, NULL, N) == FRS_ERR_INVALID_ARG, "dump_dense NULL out");
  CHECK(frs_colmap_dump_dense(map, dumped, N + 1u) == FRS_ERR_INVALID_ARG, "dump_dense wrong count");

  /* Valid dense load & bit-exact dump roundtrip */
  CHECK(frs_colmap_load_dense(map, dense, N) == FRS_OK, "load_dense 64x64 OK");
  CHECK(frs_colmap_get(map, 10, 5) == (FRS_COL_LOC | FRS_COL_VIS_LOC),
        "load_dense column-major lookup (10,5)");
  CHECK(frs_colmap_get(map, 5, 10) == FRS_COL_WR_GRND,
        "load_dense column-major lookup (5,10)");
  CHECK(frs_colmap_dump_dense(map, dumped, N) == FRS_OK, "dump_dense 64x64 OK");
  CHECK(memcmp(dense, dumped, (size_t)N * sizeof(frs_collision_flag_t)) == 0,
        "dense load -> dump bit-exact roundtrip");

  /* count_matching checks */
  CHECK(frs_colmap_count_matching(NULL, FRS_COL_WR_GRND) == 0u, "count_matching NULL map -> 0");
  CHECK(frs_colmap_count_matching(map, FRS_COL_WR_GRND) == expected_wr, "count_matching WR_GRND");
  CHECK(frs_colmap_count_matching(map, FRS_COL_LOC) == expected_loc, "count_matching LOC");
  CHECK(frs_colmap_count_matching(map, FRS_COL_ROOF) == expected_roof, "count_matching ROOF");
  CHECK(frs_colmap_count_matching(map, FRS_COL_NONE) == expected_nonzero, "count_matching mask=0 non-zero");

  /* load_sparse checks: clear_first=1, merge clear_first=0, OOB & NULL guards */
  uint16_t sp_xs[3] = {1u, 15u, 63u};
  uint16_t sp_ys[3] = {2u, 30u, 63u};
  frs_collision_flag_t sp_fl[3] = {
      FRS_COL_W_N | FRS_COL_V_N,
      FRS_COL_LOC | FRS_COL_ROOF,
      FRS_COL_WR_GRND
  };
  CHECK(frs_colmap_load_sparse(NULL, sp_xs, sp_ys, sp_fl, 3u, 1) == FRS_ERR_INVALID_ARG, "load_sparse NULL map");
  CHECK(frs_colmap_load_sparse(map, NULL, sp_ys, sp_fl, 3u, 1) == FRS_ERR_INVALID_ARG, "load_sparse NULL xs");
  CHECK(frs_colmap_load_sparse(map, sp_xs, NULL, sp_fl, 3u, 1) == FRS_ERR_INVALID_ARG, "load_sparse NULL ys");
  CHECK(frs_colmap_load_sparse(map, sp_xs, sp_ys, NULL, 3u, 1) == FRS_ERR_INVALID_ARG, "load_sparse NULL flags");

  CHECK(frs_colmap_load_sparse(map, sp_xs, sp_ys, sp_fl, 3u, 1) == FRS_OK, "load_sparse clear_first=1 OK");
  CHECK(frs_colmap_count_matching(map, FRS_COL_NONE) == 3u, "load_sparse cleared prior flags");
  CHECK(frs_colmap_get(map, 1, 2) == (FRS_COL_W_N | FRS_COL_V_N), "sparse tile 0");
  CHECK(frs_colmap_get(map, 15, 30) == (FRS_COL_LOC | FRS_COL_ROOF), "sparse tile 1");
  CHECK(frs_colmap_get(map, 63, 63) == FRS_COL_WR_GRND, "sparse tile 2");

  /* Merge without clearing (clear_first=0) */
  uint16_t sp2_x[1] = {40u};
  uint16_t sp2_y[1] = {41u};
  frs_collision_flag_t sp2_fl[1] = {FRS_COL_W_E};
  CHECK(frs_colmap_load_sparse(map, sp2_x, sp2_y, sp2_fl, 1u, 0) == FRS_OK, "load_sparse clear_first=0 OK");
  CHECK(frs_colmap_count_matching(map, FRS_COL_NONE) == 4u, "load_sparse preserved existing tiles");
  CHECK(frs_colmap_get(map, 40, 41) == FRS_COL_W_E, "sparse merged tile");

  /* Out-of-bounds tuple rejected with FRS_ERR_OOB */
  uint16_t oob_x[1] = {64u};
  uint16_t oob_y[1] = {0u};
  CHECK(frs_colmap_load_sparse(map, oob_x, oob_y, sp2_fl, 1u, 0) == FRS_ERR_OOB, "load_sparse OOB rejected");

  free(dense);
  free(dumped);
  frs_colmap_destroy(map);
}

static void test_pvm_combat_triangle(void) {
  /* 1. Ranged max hit & attack roll */
  CHECK(frs_combat_ranged_max_hit(100, 64, 1.0) == 20, "ranged max hit eff=100 str=64");
  CHECK(frs_combat_ranged_max_hit(100, 64, 1.15) == 23, "ranged max hit with 1.15x gear mult");
  CHECK(frs_combat_ranged_max_hit(0, -100, 1.0) == 0, "ranged max hit clamped >= 0");

  CHECK(frs_combat_ranged_attack_roll(100, 80, 1.0) == 14400, "ranged attack roll");
  CHECK(frs_combat_ranged_attack_roll(100, 80, 1.15) == 16560, "ranged attack roll 1.15x");
  CHECK(frs_combat_ranged_attack_roll(10, -100, 1.0) == 0, "ranged attack roll clamped >= 0");

  /* 2. Magic max hit, attack roll & NPC magic defence roll */
  CHECK(frs_combat_magic_max_hit(24, 1.0) == 24, "magic max hit base=24");
  CHECK(frs_combat_magic_max_hit(24, 1.25) == 30, "magic max hit 1.25x dmg mult");
  CHECK(frs_combat_magic_max_hit(20, 1.15) == 23, "magic max hit 1.15x floor");
  CHECK(frs_combat_magic_max_hit(-5, 1.0) == 0, "magic max hit clamped >= 0");

  CHECK(frs_combat_magic_attack_roll(80, 50, 1.0) == 9120, "magic attack roll");
  CHECK(frs_combat_magic_attack_roll(80, 50, 1.20) == 10944, "magic attack roll 1.20x");
  CHECK(frs_combat_magic_attack_roll(10, -100, 1.0) == 0, "magic attack roll clamped >= 0");

  CHECK(frs_combat_npc_magic_defence_roll(1, 0) == 640, "NPC magic def roll lvl=1 bonus=0");
  CHECK(frs_combat_npc_magic_defence_roll(100, 50) == 12426, "NPC magic def roll lvl=100 bonus=50");
  CHECK(frs_combat_npc_magic_defence_roll(1, -100) == 0, "NPC magic def roll clamped >= 0");

  /* 3. Projectile travel delays (melee / ranged / magic) */
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_MELEE, 0) == 1, "melee delay dist=0 -> 1");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_MELEE, 5) == 1, "melee delay dist=5 -> 1");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_RANGED, -3) == 1, "ranged delay negative clamped -> 1");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_RANGED, 0) == 1, "ranged delay dist=0 -> 1");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_RANGED, 3) == 2, "ranged delay dist=3 -> 2");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_RANGED, 9) == 3, "ranged delay dist=9 -> 3");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_MAGIC, 0) == 1, "magic delay dist=0 -> 1");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_MAGIC, 2) == 2, "magic delay dist=2 -> 2");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_MAGIC, 5) == 3, "magic delay dist=5 -> 3");
  CHECK(frs_combat_projectile_delay_ticks(FRS_ATK_MAGIC, 8) == 4, "magic delay dist=8 -> 4");

  /* 4. Protection prayers: PvM (100% block) vs PvP (40% reduction) */
  CHECK(frs_combat_apply_prayer_damage(30, FRS_ATK_MELEE, FRS_PRAY_PROTECT_MELEE, 0) == 0,
        "PvM Protect from Melee blocks 100%");
  CHECK(frs_combat_apply_prayer_damage(30, FRS_ATK_RANGED, FRS_PRAY_PROTECT_MISSILES, 0) == 0,
        "PvM Protect from Missiles blocks 100%");
  CHECK(frs_combat_apply_prayer_damage(30, FRS_ATK_MAGIC, FRS_PRAY_PROTECT_MAGIC, 0) == 0,
        "PvM Protect from Magic blocks 100%");

  CHECK(frs_combat_apply_prayer_damage(25, FRS_ATK_MELEE, FRS_PRAY_PROTECT_MELEE, 1) == 15,
        "PvP Protect from Melee leaves 60% damage");
  CHECK(frs_combat_apply_prayer_damage(20, FRS_ATK_RANGED, FRS_PRAY_PROTECT_MISSILES, 1) == 12,
        "PvP Protect from Missiles leaves 60% damage");
  CHECK(frs_combat_apply_prayer_damage(30, FRS_ATK_MAGIC, FRS_PRAY_PROTECT_MAGIC, 1) == 18,
        "PvP Protect from Magic leaves 60% damage");

  CHECK(frs_combat_apply_prayer_damage(25, FRS_ATK_MELEE, FRS_PRAY_PROTECT_MAGIC, 0) == 25,
        "mismatched prayer takes full damage");
  CHECK(frs_combat_apply_prayer_damage(25, FRS_ATK_RANGED, FRS_PRAY_NONE, 0) == 25,
        "no prayer takes full damage");
  CHECK(frs_combat_apply_prayer_damage(0, FRS_ATK_MELEE, FRS_PRAY_NONE, 0) == 0,
        "zero damage stays zero");
  CHECK(frs_combat_apply_prayer_damage(-4, FRS_ATK_MELEE, FRS_PRAY_NONE, 0) == 0,
        "negative damage clamped to zero");

  /* 5. Prayer drain resistance formula */
  CHECK(fabs(frs_combat_prayer_drain_per_tick(FRS_PRAY_NONE, 0) - 0.0) < 1e-9,
        "no active prayers -> 0 drain");
  CHECK(fabs(frs_combat_prayer_drain_per_tick(FRS_PRAY_PROTECT_MELEE, 0) - (12.0 / 60.0)) < 1e-9,
        "Protect Melee bonus 0 -> 12/60");
  CHECK(fabs(frs_combat_prayer_drain_per_tick(FRS_PRAY_PROTECT_MELEE, 30) - (12.0 / 120.0)) < 1e-9,
        "Protect Melee bonus 30 -> 12/120");
  CHECK(fabs(frs_combat_prayer_drain_per_tick(FRS_PRAY_PROTECT_MELEE | FRS_PRAY_PIETY, 10) -
             (36.0 / 80.0)) < 1e-9,
        "Protect Melee + Piety bonus 10 -> 36/80");
  CHECK(fabs(frs_combat_prayer_drain_per_tick(FRS_PRAY_RIGOUR | FRS_PRAY_EAGLE_EYE, 0) -
             (36.0 / 60.0)) < 1e-9,
        "Rigour + Eagle Eye bonus 0 -> 36/60");
  CHECK(fabs(frs_combat_prayer_drain_per_tick(FRS_PRAY_AUGURY | FRS_PRAY_MYSTIC_MIGHT, -10) -
             (36.0 / 60.0)) < 1e-9,
        "negative prayer bonus clamped to 0 resistance bonus");

  /* 6. Food & Shark+Karambwan combo-eating + overheal */
  frs_food_spec_t shark = {20, 3, 0, 0};
  frs_food_spec_t karambwan = {18, 2, 1, 0};
  frs_food_spec_t angler = {22, 3, 0, 1};
  int32_t new_hp = 0;
  int32_t delay = 0;

  CHECK(frs_combat_eat_food(50, 99, NULL, &new_hp, &delay) == FRS_ERR_INVALID_ARG,
        "eat_food NULL food rejected");
  CHECK(frs_combat_eat_food(50, 99, &shark, NULL, &delay) == FRS_ERR_INVALID_ARG,
        "eat_food NULL out_new_hp rejected");
  CHECK(frs_combat_eat_food(50, 99, &shark, &new_hp, NULL) == FRS_ERR_INVALID_ARG,
        "eat_food NULL out_delay rejected");
  CHECK(frs_combat_eat_food(50, 0, &shark, &new_hp, &delay) == FRS_ERR_INVALID_ARG,
        "eat_food max_hp <= 0 rejected");

  CHECK(frs_combat_eat_food(50, 99, &shark, &new_hp, &delay) == FRS_OK, "eat shark OK");
  CHECK(new_hp == 70 && delay == 3, "shark heals +20 HP with 3-tick delay");

  CHECK(frs_combat_eat_food(new_hp, 99, &karambwan, &new_hp, &delay) == FRS_OK, "combo karambwan OK");
  CHECK(new_hp == 88 && delay == 2, "karambwan combo heals +18 HP (total +38) with 2-tick delay");

  CHECK(frs_combat_eat_food(90, 99, &shark, &new_hp, &delay) == FRS_OK, "shark cap at max_hp");
  CHECK(new_hp == 99, "standard food does not overheal");

  CHECK(frs_combat_eat_food(108, 99, &shark, &new_hp, &delay) == FRS_OK, "preserve existing overheal");
  CHECK(new_hp == 108, "eating normal food while overhealed preserves HP");

  CHECK(frs_combat_eat_food(99, 99, &angler, &new_hp, &delay) == FRS_OK, "anglerfish overheal OK");
  CHECK(new_hp == 111 && delay == 3, "anglerfish overheal cap at 99 -> 111 HP");
}

static void test_world_graph_router(void) {
  frs_world_graph_t* g = frs_wgraph_create(16u);
  CHECK(g != NULL, "wgraph create");
  CHECK(frs_wgraph_portal_count(g) == 0u, "initial portal count 0");
  CHECK(frs_wgraph_add_portal(NULL, NULL) == FRS_ERR_INVALID_ARG, "add_portal NULL rejected");

  frs_varstore_t* vs = frs_varstore_create(64u, 512u);
  CHECK(vs != NULL, "varstore for wgraph");
  CHECK(frs_varstore_define_varbit(vs, 273u, 10u, 0u, 7u) == FRS_OK, "define quest varbit 273");
  CHECK(frs_varstore_set_varbit(vs, 273u, 50u) == FRS_OK, "set varbit 273 = 50");

  /* Portal edges: Agility shortcut, Magic global teleport, Varbit gate, Multi-plane stairs */
  frs_portal_edge_t agi_shortcut;
  memset(&agi_shortcut, 0, sizeof(agi_shortcut));
  agi_shortcut.edge_id = 1u;
  agi_shortcut.src = (frs_coord_t){7, 8, 0};
  agi_shortcut.dst = (frs_coord_t){9, 8, 0};
  agi_shortcut.type = FRS_PORTAL_AGILITY_SHORTCUT;
  agi_shortcut.tick_cost = 2u;
  agi_shortcut.req_agility_lvl = 5u;

  frs_portal_edge_t varrock_tp;
  memset(&varrock_tp, 0, sizeof(varrock_tp));
  varrock_tp.edge_id = 2u;
  varrock_tp.src = (frs_coord_t){-1, -1, 0};
  varrock_tp.dst = (frs_coord_t){3213, 3424, 0};
  varrock_tp.type = FRS_PORTAL_TELEPORT;
  varrock_tp.tick_cost = 5u;
  varrock_tp.req_magic_lvl = 25u;

  frs_portal_edge_t quest_gate;
  memset(&quest_gate, 0, sizeof(quest_gate));
  quest_gate.edge_id = 3u;
  quest_gate.src = (frs_coord_t){3267, 3227, 0};
  quest_gate.dst = (frs_coord_t){3269, 3227, 0};
  quest_gate.type = FRS_PORTAL_DOOR;
  quest_gate.tick_cost = 1u;
  quest_gate.req_varbit_id = 273u;
  quest_gate.req_varbit_min = 110u;

  frs_portal_edge_t castle_stairs;
  memset(&castle_stairs, 0, sizeof(castle_stairs));
  castle_stairs.edge_id = 4u;
  castle_stairs.src = (frs_coord_t){20, 20, 0};
  castle_stairs.dst = (frs_coord_t){20, 20, 1};
  castle_stairs.type = FRS_PORTAL_STAIRS;
  castle_stairs.tick_cost = 2u;

  /* Gate checks via frs_wgraph_portal_allowed */
  CHECK(frs_wgraph_portal_allowed(&agi_shortcut, 1u, 1u, vs) == 0, "agility 1 blocked on req 5");
  CHECK(frs_wgraph_portal_allowed(&agi_shortcut, 5u, 1u, vs) == 1, "agility 5 allowed on req 5");
  CHECK(frs_wgraph_portal_allowed(&varrock_tp, 1u, 24u, vs) == 0, "magic 24 blocked on req 25");
  CHECK(frs_wgraph_portal_allowed(&varrock_tp, 1u, 25u, vs) == 1, "magic 25 allowed on req 25");
  CHECK(frs_wgraph_portal_allowed(&quest_gate, 99u, 99u, NULL) == 0, "varbit gate denied without varstore");
  CHECK(frs_wgraph_portal_allowed(&quest_gate, 99u, 99u, vs) == 0, "varbit 50 < 110 denied");
  CHECK(frs_varstore_set_varbit(vs, 273u, 110u) == FRS_OK, "set varbit 273 = 110");
  CHECK(frs_wgraph_portal_allowed(&quest_gate, 1u, 1u, vs) == 1, "varbit 110 >= 110 allowed");

  CHECK(frs_wgraph_add_portal(g, &agi_shortcut) == FRS_OK, "add agi shortcut");
  CHECK(frs_wgraph_add_portal(g, &varrock_tp) == FRS_OK, "add varrock teleport");
  CHECK(frs_wgraph_add_portal(g, &quest_gate) == FRS_OK, "add quest gate");
  CHECK(frs_wgraph_add_portal(g, &castle_stairs) == FRS_OK, "add castle stairs");
  CHECK(frs_wgraph_portal_count(g) == 4u, "portal count == 4");

  /* Global teleport routing: Magic 25 Varrock TP beats Magic 1 running */
  frs_coord_t wps[32];
  uint32_t ticks_low = 0u;
  uint32_t ticks_tp = 0u;
  frs_coord_t lumbridge = {3222, 3218, 0};
  frs_coord_t varrock = {3213, 3424, 0};
  int32_t n_low = frs_wgraph_find_route(g, NULL, 0, 0, lumbridge, varrock, 1u, 1u, 1, vs, wps, 32, &ticks_low);
  CHECK(n_low >= 2 && ticks_low > 80u, "Magic 1 Lumbridge->Varrock runs (>80 ticks)");

  int32_t n_tp = frs_wgraph_find_route(g, NULL, 0, 0, lumbridge, varrock, 1u, 25u, 1, vs, wps, 32, &ticks_tp);
  CHECK(n_tp >= 2 && ticks_tp == 5u && ticks_tp < ticks_low,
        "Magic 25 Lumbridge->Varrock uses 5-tick teleport");
  CHECK(wps[0].x == lumbridge.x && wps[0].y == lumbridge.y, "route starts at Lumbridge");
  CHECK(wps[n_tp - 1].x == varrock.x && wps[n_tp - 1].y == varrock.y, "route ends at Varrock");

  /* Collision-map wall barrier: full wall at x=8 forces Agility 5 shortcut */
  frs_world_graph_t* g_wall = frs_wgraph_create(4u);
  CHECK(g_wall != NULL, "wgraph for wall barrier");
  CHECK(frs_wgraph_add_portal(g_wall, &agi_shortcut) == FRS_OK, "add shortcut to wall graph");
  frs_collision_map_t* cmap = frs_colmap_create(16u, 16u);
  CHECK(cmap != NULL, "colmap for wgraph barrier");
  for (int32_t y = 0; y < 16; ++y) {
    frs_colmap_set_solid_object(cmap, 8, y, 1);
  }
  frs_coord_t west = {3, 8, 0};
  frs_coord_t east = {12, 8, 0};
  uint32_t wall_ticks = 0u;
  int32_t n_blocked = frs_wgraph_find_route(g_wall, cmap, 0, 0, west, east, 1u, 1u, 1, vs, wps, 32, &wall_ticks);
  CHECK(n_blocked == 0, "wall barrier unreachable at Agility 1");

  int32_t n_shortcut = frs_wgraph_find_route(g_wall, cmap, 0, 0, west, east, 5u, 1u, 1, vs, wps, 32, &wall_ticks);
  CHECK(n_shortcut >= 3 && wall_ticks > 0u, "Agility 5 crosses wall barrier via shortcut");
  CHECK(wps[0].x == west.x && wps[n_shortcut - 1].x == east.x, "shortcut route endpoints match");
  frs_wgraph_destroy(g_wall);

  /* Multi-plane stairs: plane 0 -> plane 1 */
  uint32_t stair_ticks = 0u;
  frs_coord_t p0 = {20, 20, 0};
  frs_coord_t p1 = {22, 20, 1};
  int32_t n_stairs = frs_wgraph_find_route(g, NULL, 0, 0, p0, p1, 1u, 1u, 1, vs, wps, 32, &stair_ticks);
  CHECK(n_stairs >= 2 && stair_ticks > 0u, "plane 0 -> plane 1 reachable via stairs");
  CHECK(wps[0].plane == 0 && wps[n_stairs - 1].plane == 1, "stairs route transitions plane 0 -> 1");

  /* Plane 0 -> plane 2 (no stairs to plane 2) must be unreachable */
  frs_coord_t p2 = {22, 20, 2};
  int32_t n_p2 = frs_wgraph_find_route(g, NULL, 0, 0, p0, p2, 99u, 99u, 1, vs, wps, 32, &stair_ticks);
  CHECK(n_p2 == 0, "plane 0 -> plane 2 unreachable without stairs");

  frs_colmap_destroy(cmap);
  frs_varstore_destroy(vs);
  frs_wgraph_destroy(g);
}

static void test_vec_env_v04_batch_rl(void) {
  const uint32_t N = 64u;
  const uint32_t H = 16u;

  /* 1. Argument validation on NULL handles / buffers */
  CHECK(frs_vec_env_get_action_masks(NULL, NULL) == FRS_ERR_INVALID_ARG,
        "get_action_masks NULL vec/out rejected");
  CHECK(frs_vec_env_rollout_linear_policy(NULL, NULL, NULL, 1u, NULL, NULL, NULL, NULL, 1u) ==
            FRS_ERR_INVALID_ARG,
        "rollout_linear_policy NULL vec rejected");
  CHECK(frs_vec_env_snapshot_world(NULL, 0u, NULL, NULL, 0u, NULL) == FRS_ERR_INVALID_ARG,
        "snapshot_world NULL vec rejected");

  /* 2. Action masks & snapshot_world on default 64-world shared-map arena */
  frs_vec_config_t cfg1 = frs_vec_config_default(N);
  cfg1.num_threads = 1u;
  cfg1.base_seed = 4242ULL;
  cfg1.max_ticks_per_episode = 100u;

  frs_vec_env_t* v1 = frs_vec_env_create(&cfg1, NULL);
  CHECK(v1 != NULL, "vec_env create (1 thread)");
  CHECK(frs_vec_env_reset(v1, 4242ULL, NULL) == FRS_OK, "vec_env reset (1 thread)");
  CHECK(frs_vec_env_get_action_masks(v1, NULL) == FRS_ERR_INVALID_ARG,
        "get_action_masks NULL out_masks rejected");

  uint8_t masks[64u * FRS_VEC_ACT_COUNT];
  memset(masks, 0xFF, sizeof(masks));
  CHECK(frs_vec_env_get_action_masks(v1, masks) == FRS_OK, "get_action_masks OK");
  for (uint32_t i = 0u; i < N; ++i) {
    const uint8_t* m = masks + (size_t)i * FRS_VEC_ACT_COUNT;
    CHECK(m[FRS_VEC_ACT_NOOP] == 1u, "NOOP always legal");
    CHECK(m[FRS_VEC_ACT_ATTACK_NEAREST] == 1u, "ATTACK_NEAREST legal when NPCs alive");
    for (uint32_t a = 0u; a < (uint32_t)FRS_VEC_ACT_COUNT; ++a) {
      CHECK(m[a] == 0u || m[a] == 1u, "action mask entries must be boolean 0/1");
    }
  }

  /* snapshot_world checks */
  frs_agent_state_t snap_agent;
  frs_npc_state_t snap_npcs[8];
  uint32_t snap_npc_count = 0u;
  memset(&snap_agent, 0, sizeof(snap_agent));
  memset(snap_npcs, 0, sizeof(snap_npcs));
  CHECK(frs_vec_env_snapshot_world(v1, N, &snap_agent, snap_npcs, 8u, &snap_npc_count) == FRS_ERR_OOB,
        "snapshot_world OOB env_idx rejected");
  CHECK(frs_vec_env_snapshot_world(v1, 0u, &snap_agent, snap_npcs, 8u, &snap_npc_count) == FRS_OK,
        "snapshot_world env 0 OK");
  CHECK(snap_agent.pos.x == 8 && snap_agent.pos.y == 8, "snapshot_world default agent spawn (8,8)");
  CHECK(snap_npc_count == cfg1.npcs_per_env, "snapshot_world returns all NPCs");
  CHECK(snap_npcs[0].alive == 1 && snap_npcs[0].hp > 0, "snapshot_world NPC 0 alive with HP");

  /* 3. Linear policy rollout determinism across 1 vs 4 threads */
  float weights[FRS_VEC_ACT_COUNT * FRS_VEC_OBS_DIM];
  float bias[FRS_VEC_ACT_COUNT];
  memset(weights, 0, sizeof(weights));
  memset(bias, 0, sizeof(bias));
  /* Bias toward attacking nearest NPC + moving toward dx/dy */
  weights[FRS_VEC_ACT_WALK_E * FRS_VEC_OBS_DIM + 5u] = 0.25f;
  weights[FRS_VEC_ACT_WALK_W * FRS_VEC_OBS_DIM + 5u] = -0.25f;
  weights[FRS_VEC_ACT_WALK_N * FRS_VEC_OBS_DIM + 6u] = 0.25f;
  weights[FRS_VEC_ACT_WALK_S * FRS_VEC_OBS_DIM + 6u] = -0.25f;
  weights[FRS_VEC_ACT_ATTACK_NEAREST * FRS_VEC_OBS_DIM + 8u] = 1.5f;
  bias[FRS_VEC_ACT_ATTACK_NEAREST] = 0.5f;

  CHECK(frs_vec_env_rollout_linear_policy(v1, NULL, bias, H, NULL, NULL, NULL, NULL, 1u) ==
            FRS_ERR_INVALID_ARG,
        "rollout_linear_policy NULL weights rejected");
  CHECK(frs_vec_env_rollout_linear_policy(v1, weights, NULL, H, NULL, NULL, NULL, NULL, 1u) ==
            FRS_ERR_INVALID_ARG,
        "rollout_linear_policy NULL bias rejected");
  CHECK(frs_vec_env_rollout_linear_policy(v1, weights, bias, 0u, NULL, NULL, NULL, NULL, 1u) ==
            FRS_ERR_INVALID_ARG,
        "rollout_linear_policy horizon==0 rejected");

  const size_t total_steps = (size_t)H * (size_t)N;
  float* obs1 = (float*)calloc(total_steps * FRS_VEC_OBS_DIM, sizeof(float));
  float* obs4 = (float*)calloc(total_steps * FRS_VEC_OBS_DIM, sizeof(float));
  int32_t* act1 = (int32_t*)calloc(total_steps, sizeof(int32_t));
  int32_t* act4 = (int32_t*)calloc(total_steps, sizeof(int32_t));
  float* rew1 = (float*)calloc(total_steps, sizeof(float));
  float* rew4 = (float*)calloc(total_steps, sizeof(float));
  uint8_t* done1 = (uint8_t*)calloc(total_steps, sizeof(uint8_t));
  uint8_t* done4 = (uint8_t*)calloc(total_steps, sizeof(uint8_t));
  CHECK(obs1 && obs4 && act1 && act4 && rew1 && rew4 && done1 && done4, "allocate rollout buffers");

  frs_vec_config_t cfg4 = cfg1;
  cfg4.num_threads = 4u;
  frs_vec_env_t* v4 = frs_vec_env_create(&cfg4, NULL);
  CHECK(v4 != NULL, "vec_env create (4 threads)");
  CHECK(frs_vec_env_reset(v4, 4242ULL, NULL) == FRS_OK, "vec_env reset (4 threads)");

  CHECK(frs_vec_env_rollout_linear_policy(v1, weights, bias, H, obs1, act1, rew1, done1, 1u) == FRS_OK,
        "rollout_linear_policy 1-thread OK");
  CHECK(frs_vec_env_rollout_linear_policy(v4, weights, bias, H, obs4, act4, rew4, done4, 4u) == FRS_OK,
        "rollout_linear_policy 4-thread OK");

  CHECK(memcmp(obs1, obs4, total_steps * FRS_VEC_OBS_DIM * sizeof(float)) == 0,
        "rollout obs_traj bit-exact across 1 vs 4 threads");
  CHECK(memcmp(act1, act4, total_steps * sizeof(int32_t)) == 0,
        "rollout act_traj bit-exact across 1 vs 4 threads");
  CHECK(memcmp(rew1, rew4, total_steps * sizeof(float)) == 0,
        "rollout rew_traj bit-exact across 1 vs 4 threads");
  CHECK(memcmp(done1, done4, total_steps * sizeof(uint8_t)) == 0,
        "rollout done_traj bit-exact across 1 vs 4 threads");

  /* Also allow NULL optional trajectory pointers */
  CHECK(frs_vec_env_rollout_linear_policy(v1, weights, bias, 4u, NULL, NULL, NULL, NULL, 1u) == FRS_OK,
        "rollout_linear_policy with NULL outputs OK");

  double total_rew = 0.0;
  for (size_t k = 0u; k < total_steps; ++k) {
    CHECK(act1[k] >= 0 && act1[k] < (int32_t)FRS_VEC_ACT_COUNT, "rollout action in range");
    total_rew += (double)rew1[k];
  }
  CHECK(total_rew > 0.0, "attack-biased linear policy earns positive combat reward");

  /* 4. Legal action mask compliance: wall off West of (8,8) and strongly bias WALK_W */
  frs_collision_map_t* walled = frs_colmap_create(16u, 16u);
  CHECK(walled != NULL, "create walled 16x16 map");
  CHECK(frs_colmap_add_cardinal_wall(walled, 8, 8, 'W', 1) == FRS_OK, "add wall W of (8,8)");

  frs_vec_config_t wcfg = frs_vec_config_default(4u);
  wcfg.num_threads = 1u;
  wcfg.enable_npc_wander = 0;
  wcfg.base_seed = 99ULL;
  frs_vec_env_t* vw = frs_vec_env_create(&wcfg, walled);
  CHECK(vw != NULL, "vec_env with walled external shared map");
  CHECK(frs_vec_env_reset(vw, 99ULL, NULL) == FRS_OK, "reset walled vec_env");

  uint8_t wmasks[4u * FRS_VEC_ACT_COUNT];
  CHECK(frs_vec_env_get_action_masks(vw, wmasks) == FRS_OK, "walled action masks OK");
  for (uint32_t i = 0u; i < 4u; ++i) {
    CHECK(wmasks[i * FRS_VEC_ACT_COUNT + FRS_VEC_ACT_WALK_W] == 0u,
          "WALK_W masked out by West wall at (8,8)");
    CHECK(wmasks[i * FRS_VEC_ACT_COUNT + FRS_VEC_ACT_NOOP] == 1u, "NOOP remains legal");
  }

  float mask_weights[FRS_VEC_ACT_COUNT * FRS_VEC_OBS_DIM];
  float mask_bias[FRS_VEC_ACT_COUNT];
  memset(mask_weights, 0, sizeof(mask_weights));
  memset(mask_bias, 0, sizeof(mask_bias));
  mask_bias[FRS_VEC_ACT_WALK_W] = 1000.0f; /* illegal at (8,8) */
  mask_bias[FRS_VEC_ACT_NOOP] = 1.0f;      /* highest legal action */

  int32_t wacts[4];
  CHECK(frs_vec_env_rollout_linear_policy(vw, mask_weights, mask_bias, 1u, NULL, wacts, NULL, NULL, 1u) ==
            FRS_OK,
        "masked rollout OK");
  for (uint32_t i = 0u; i < 4u; ++i) {
    CHECK(wacts[i] != (int32_t)FRS_VEC_ACT_WALK_W,
          "rollout_linear_policy never selects masked-out WALK_W");
    CHECK(wacts[i] == (int32_t)FRS_VEC_ACT_NOOP,
          "rollout_linear_policy falls back to highest legal action (NOOP)");
  }

  free(obs1);
  free(obs4);
  free(act1);
  free(act4);
  free(rew1);
  free(rew4);
  free(done1);
  free(done4);
  frs_vec_env_destroy(vw);
  frs_colmap_destroy(walled);
  frs_vec_env_destroy(v1);
  frs_vec_env_destroy(v4);
}

static void test_v05_atlas_safespots_and_components(void) {
  frs_collision_map_t* m = frs_colmap_create(16u, 16u);
  CHECK(m != NULL, "safespot map create");

  /* Divide map vertically at x=7..8 with a low shoot-over fence (blocks walk, NOT projectiles) */
  for (int32_t y = 0; y < 16; ++y) {
    CHECK(frs_colmap_add_cardinal_wall(m, 7, y, 'E', 0) == FRS_OK, "add low fence wall");
  }

  uint8_t masks[16 * 16];
  uint32_t c1 = 0u, c2 = 0u;
  CHECK(frs_colmap_compute_safespots(NULL, 7, masks, &c1, &c2) == FRS_ERR_INVALID_ARG,
        "safespots NULL map rejected");
  CHECK(frs_colmap_compute_safespots(m, 7, NULL, &c1, &c2) == FRS_ERR_INVALID_ARG,
        "safespots NULL mask rejected");
  CHECK(frs_colmap_compute_safespots(m, 7, masks, &c1, &c2) == FRS_OK,
        "safespots compute OK");
  CHECK(c1 > 0u && c2 > 0u, "low fence produces both 1x1 and 2x2 safespots");
  CHECK((masks[7 * 16 + 8] & FRS_SAFESPOT_1X1) != 0u, "tile (7,8) is 1x1 fence safespot");
  CHECK((masks[7 * 16 + 8] & FRS_SAFESPOT_BARRIER) != 0u, "tile (7,8) flagged as barrier safespot");

  /* Walkable components: fence divides 16x16 into exactly 2 connected regions */
  int32_t comps[16 * 16];
  uint32_t n_comps = 0u;
  CHECK(frs_colmap_walkable_components(m, comps, &n_comps) == FRS_OK, "walkable_components OK");
  CHECK(n_comps == 2u, "vertical fence splits map into 2 walkable components");
  CHECK(comps[0 * 16 + 0] != comps[15 * 16 + 15], "west and east halves have distinct component IDs");

  /* Solid projectile-blocking full wall divides map with ZERO safespots across it */
  frs_colmap_clear(m);
  for (int32_t y = 0; y < 16; ++y) {
    CHECK(frs_colmap_add_cardinal_wall(m, 7, y, 'E', 1) == FRS_OK, "add tall solid wall");
  }
  CHECK(frs_colmap_compute_safespots(m, 7, masks, &c1, &c2) == FRS_OK, "solid wall safespots OK");
  CHECK(c1 == 0u && c2 == 0u, "solid wall spanning full height produces 0 safespots");

  /* Single 1x1 solid pillar in open arena creates 2x2 corner-trap safespots (e.g. Hill Giant) */
  frs_colmap_clear(m);
  frs_colmap_set_solid_object(m, 8, 8, 1);
  CHECK(frs_colmap_compute_safespots(m, 7, masks, &c1, &c2) == FRS_OK, "pillar corner-trap OK");
  CHECK(c2 > 0u, "single pillar in open room enables 2x2 corner-trap safespots");
  CHECK(frs_colmap_walkable_components(m, comps, &n_comps) == FRS_OK, "pillar walkable_components OK");
  CHECK(n_comps == 1u, "open room with 1 pillar has 1 walkable component");
  CHECK(comps[8 * 16 + 8] == -1, "solid pillar tile has component ID -1");

  frs_colmap_destroy(m);
}

int main(void) {
  test_defaults_and_hashes();
  test_ge_tax();
  test_collision_map();
  test_colmap_bulk_load();
  test_varstore();
  test_world_combat_and_respawn();
  test_pvm_combat_triangle();
  test_world_graph_router();
  test_vec_env_v04_batch_rl();
  test_v05_atlas_safespots_and_components();
  printf("[PASS] test_c11_abi: %d runtime checks + all compile-time _Static_asserts verified\n",
         g_checks_run);
  return 0;
}
