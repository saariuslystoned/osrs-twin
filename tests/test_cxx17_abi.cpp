/*
 * freerunescape - C++17 Public ABI & Linkage Verification Suite
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Strictly compiled under: -std=c++17 -O2 -Wall -Wextra -Werror -fno-exceptions -fno-rtti
 */
#include "freerunescape.h"

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <type_traits>

/* =========================================================================
 * C++17 Compile-Time Layout & ABI static_asserts
 * ========================================================================= */

#if defined(__LP64__) || defined(_WIN64) || defined(__x86_64__) || defined(__aarch64__)
static_assert(sizeof(frs_rt7_functor_t) == 0xC0u, "frs_rt7_functor_t must be 192 bytes");
static_assert(alignof(frs_rt7_functor_t) == 16u, "frs_rt7_functor_t must be 16-byte aligned");
static_assert(offsetof(frs_rt7_functor_t, invoke) == 0x00u, "invoke at +0x00");
static_assert(offsetof(frs_rt7_functor_t, payload) == 0x10u, "payload at +0x10");
static_assert(offsetof(frs_rt7_functor_t, move_construct) == 0xB0u, "move_construct at +0xB0");
static_assert(offsetof(frs_rt7_functor_t, destroy) == 0xB8u, "destroy at +0xB8");
#endif

static_assert(std::is_standard_layout_v<frs_rt7_functor_t>, "frs_rt7_functor_t standard layout");
static_assert(std::is_standard_layout_v<frs_ubo_view_transforms_t>, "ViewTransforms standard layout");
static_assert(std::is_standard_layout_v<frs_ubo_model_consts_t>, "ModelConsts standard layout");
static_assert(std::is_standard_layout_v<frs_ubo_terrain_consts_t>, "TerrainConsts standard layout");
static_assert(std::is_standard_layout_v<frs_ubo_water_shader_consts_t>, "WaterShaderConsts standard layout");
static_assert(std::is_standard_layout_v<frs_ubo_sunlight_shadows_t>, "SunlightShadows standard layout");

static_assert(sizeof(frs_ubo_view_transforms_t) == 400u, "ViewTransforms 400 B");
static_assert(alignof(frs_ubo_view_transforms_t) == 16u, "ViewTransforms align 16");
static_assert(offsetof(frs_ubo_view_transforms_t, uViewMatrix) == 16u, "ViewTransforms uViewMatrix +16");
static_assert(offsetof(frs_ubo_view_transforms_t, uZBufferParams) == 336u, "ViewTransforms uZBufferParams +336");
static_assert(offsetof(frs_ubo_view_transforms_t, uFullScreenLookupScale) == 384u, "ViewTransforms scale +384");

static_assert(sizeof(frs_ubo_model_consts_t) == 96u, "ModelConsts 96 B");
static_assert(alignof(frs_ubo_model_consts_t) == 16u, "ModelConsts align 16");
static_assert(offsetof(frs_ubo_model_consts_t, uPointLightIndicesLevel) == 80u, "ModelConsts level +80");

static_assert(sizeof(frs_ubo_terrain_consts_t) == 128u, "TerrainConsts 128 B");
static_assert(alignof(frs_ubo_terrain_consts_t) == 16u, "TerrainConsts align 16");
static_assert(offsetof(frs_ubo_terrain_consts_t, uPointLightIndicesClampLimits) == 80u, "TerrainConsts clamp +80");
static_assert(offsetof(frs_ubo_terrain_consts_t, uStippleTransparencyClipParams) == 112u, "TerrainConsts stipple +112");

static_assert(sizeof(frs_ubo_water_shader_consts_t) == 64u, "WaterShaderConsts 64 B");
static_assert(alignof(frs_ubo_water_shader_consts_t) == 16u, "WaterShaderConsts align 16");

static_assert(sizeof(frs_ubo_sunlight_shadows_t) == 720u, "SunlightShadows 720 B");
static_assert(alignof(frs_ubo_sunlight_shadows_t) == 16u, "SunlightShadows align 16");
static_assert(offsetof(frs_ubo_sunlight_shadows_t, uSunlightViewProjTexMatrix) == 240u, "SunlightShadows mat +240");
static_assert(offsetof(frs_ubo_sunlight_shadows_t, uCascadeSplitSelectionFlags) == 688u, "SunlightShadows split +688");
static_assert(offsetof(frs_ubo_sunlight_shadows_t, uLowShadowQualityDepth) == 716u, "SunlightShadows depth +716");

static_assert(sizeof(frs_collision_flag_t) == 4u, "32-bit collision flags");
static_assert(FRS_LUA_EVENT_TOTAL_COUNT == 65u, "65 Lua events");
static_assert(FRS_CS2_STACK_CAPACITY == 1000u && FRS_CS2_CALL_DEPTH_MAX == 50u && FRS_CS2_ARRAY_LENGTH_CAP == 5000u,
              "CS2 VM canonical limits");

namespace {

int g_checks = 0;

void check_impl(bool cond, const char* msg, int line) {
  ++g_checks;
  if (!cond) {
    std::fprintf(stderr, "[FAIL] %s:%d: %s\n", __FILE__, line, msg);
    std::exit(1);
  }
}

#define CXX_CHECK(cond, msg) check_impl((cond), (msg), __LINE__)

}  // namespace

int main() {
  /* Verify extern "C" defaults and utility linkage */
  const frs_twin_config_t cfg = frs_twin_config_default();
  CXX_CHECK(cfg.struct_size == sizeof(frs_twin_config_t), "frs_twin_config_default struct_size");
  CXX_CHECK(cfg.mock_mode == 1, "frs_twin_config_default mock_mode == 1");
  CXX_CHECK(cfg.tick_ms == 600u, "frs_twin_config_default tick_ms == 600");

  const frs_cs2_vm_limits_t lim = frs_cs2_vm_limits_default();
  CXX_CHECK(lim.int_stack_capacity == 1000u, "CS2 int stack 1000");
  CXX_CHECK(lim.obj_stack_capacity == 1000u, "CS2 obj stack 1000");
  CXX_CHECK(lim.long_stack_capacity == 1000u, "CS2 long stack 1000");
  CXX_CHECK(lim.call_depth_max == 50u, "CS2 call depth 50");
  CXX_CHECK(lim.array_length_cap == 5000u, "CS2 array length cap 5000");
  CXX_CHECK(lim.triggerop_max_depth == 10u, "CS2 triggerop depth 10");
  CXX_CHECK(lim.obj_variant_bytes == 40u, "CS2 obj variant 40 B");
  CXX_CHECK(lim.call_frame_bytes == 96u, "CS2 call frame 96 B");
  CXX_CHECK(lim.default_exec_budget == 100000u, "CS2 exec budget 100000");

  CXX_CHECK(frs_fnv1_32("ViewTransforms") == FRS_UBO_HASH_VIEW_TRANSFORMS, "FNV-1 ViewTransforms");
  CXX_CHECK(frs_fnv1_32("ModelConsts") == FRS_UBO_HASH_MODEL_CONSTS, "FNV-1 ModelConsts");
  CXX_CHECK(frs_fnv1_32("TerrainConsts") == FRS_UBO_HASH_TERRAIN_CONSTS, "FNV-1 TerrainConsts");
  CXX_CHECK(frs_fnv1_32("WaterShaderConsts") == FRS_UBO_HASH_WATER_SHADER_CONSTS, "FNV-1 WaterShaderConsts");
  CXX_CHECK(frs_fnv1_32("SunlightShadows") == FRS_UBO_HASH_SUNLIGHT_SHADOWS, "FNV-1 SunlightShadows");

  CXX_CHECK(frs_ge_tax_gp(49) == 0 && frs_ge_tax_gp(50) == 1 && frs_ge_tax_gp(500000000LL) == 5000000LL,
            "GE tax linkage");

  /* Basic frs_world lifecycle */
  frs_twin_config_t wcfg = cfg;
  wcfg.seed = 42ULL;
  wcfg.map_width = 16u;
  wcfg.map_height = 16u;

  frs_world_t* world = frs_world_create(&wcfg);
  CXX_CHECK(world != nullptr, "frs_world_create");
  CXX_CHECK(frs_world_colmap(world) != nullptr, "frs_world_colmap");
  CXX_CHECK(frs_world_varstore(world) != nullptr, "frs_world_varstore");

  frs_agent_state_t agent{};
  agent.pos = {2, 2, 0};
  agent.attack_lvl = 10;
  agent.strength_lvl = 10;
  agent.defence_lvl = 10;
  agent.hitpoints_lvl = 15;
  agent.style = FRS_STYLE_ACCURATE;
  agent.weapon = {8, 8, 4, 1};
  agent.running = 1;
  agent.target_npc_id = -1;

  uint32_t agent_id = 0u;
  CXX_CHECK(frs_world_add_agent(world, &agent, &agent_id) == FRS_OK, "add agent");
  CXX_CHECK(frs_world_agent_walk_to(world, agent_id, 6, 2, 1) == FRS_OK, "walk_to");

  for (int i = 0; i < 3; ++i) {
    CXX_CHECK(frs_world_step_tick(world) == FRS_OK, "step_tick");
  }

  frs_tick_state_t st{};
  CXX_CHECK(frs_world_get_tick_state(world, &st) == FRS_OK, "get_tick_state");
  CXX_CHECK(st.tick == 3u && st.sim_time_ms == 1800u && st.mock_mode == 1, "3 ticks == 1800 ms");

  frs_agent_state_t moved{};
  CXX_CHECK(frs_world_get_agent(world, agent_id, &moved) == FRS_OK, "get_agent");
  CXX_CHECK(moved.pos.x == 6 && moved.pos.y == 2, "agent arrived at (6, 2)");

  CXX_CHECK(frs_world_reset(world, 99ULL) == FRS_OK, "frs_world_reset");
  CXX_CHECK(frs_world_get_tick_state(world, &st) == FRS_OK && st.tick == 0u, "reset tick == 0");

  frs_world_destroy(world);

  std::printf("[PASS] test_cxx17_abi: %d runtime checks + all C++17 static_asserts verified\n",
              g_checks);
  return 0;
}
