/*
 * freerunescape - Clean-Room Digital Twin, Collision/Tick Kernel & HAL ABI
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Frozen Pure C11 / C++17 Public ABI Header.
 *
 * Strictly clean-room open-source behavioral specification and C11 runtime ABI:
 *   - Bit-exact 32-bit tile collision flags, BFS pathing, 16.16 DDA LoS/LoW
 *   - Deterministic 600 ms tick kernel, combat/XP-before-hitsplat, Varbit/Varp store
 *   - 0xC0 (192-byte, 16-byte aligned) deferred render functor & core std140 UBOs
 *   - 65-entry Lua event registry IDs & CS2 VM runtime limits
 */
#ifndef FREERUNESCAPE_H_
#define FREERUNESCAPE_H_

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
#include <cstddef>
#define FRS_ALIGNAS(n) alignas(n)
#define FRS_ALIGNOF(t) alignof(t)
#define FRS_STATIC_ASSERT(cond, msg) static_assert((cond), msg)
extern "C" {
#else
#include <stdalign.h>
#define FRS_ALIGNAS(n) _Alignas(n)
#define FRS_ALIGNOF(t) _Alignof(t)
#define FRS_STATIC_ASSERT(cond, msg) _Static_assert((cond), msg)
#endif

/* =========================================================================
 * Version & Compile-Time Constants
 * ========================================================================= */

#define FRS_API_VERSION_MAJOR 0u
#define FRS_API_VERSION_MINOR 5u
#define FRS_API_VERSION_PATCH 0u

#define FRS_TICK_MS                 600u
#define FRS_MAX_INVENTORY_SLOTS     28u
#define FRS_MAX_NAME_LEN            64u
#define FRS_MAX_SHADOW_CASCADES     4u
#define FRS_GE_TAX_RATE_BPS         200u   /* 2.00% Grand Exchange tax */
#define FRS_GE_TAX_CAP_GP           5000000LL
#define FRS_GE_TAX_EXEMPT_THRESHOLD 50LL
#define FRS_LUA_WATCHDOG_DEFAULT_MS 1000u

/* =========================================================================
 * Status Codes
 * ========================================================================= */

typedef enum frs_status {
  FRS_OK              = 0,
  FRS_ERR_INVALID_ARG = -1,
  FRS_ERR_NO_MEMORY   = -2,
  FRS_ERR_OOB         = -3,
  FRS_ERR_NOT_FOUND   = -4,
  FRS_ERR_CAPACITY    = -5,
  FRS_ERR_LIMIT       = -6,
  FRS_ERR_STATE       = -7
} frs_status_t;

/* =========================================================================
 * Bit-Exact 32-Bit Tile Collision Flags (bits 0..31)
 * ========================================================================= */

typedef uint32_t frs_collision_flag_t;

/* Primitive walk wall bits (0..7) */
#define FRS_COL_NONE                  ((frs_collision_flag_t)0x00000000u)
#define FRS_COL_W_NW                  ((frs_collision_flag_t)(1u << 0))   /* 0x00000001 */
#define FRS_COL_W_N                   ((frs_collision_flag_t)(1u << 1))   /* 0x00000002 */
#define FRS_COL_W_NE                  ((frs_collision_flag_t)(1u << 2))   /* 0x00000004 */
#define FRS_COL_W_E                   ((frs_collision_flag_t)(1u << 3))   /* 0x00000008 */
#define FRS_COL_W_SE                  ((frs_collision_flag_t)(1u << 4))   /* 0x00000010 */
#define FRS_COL_W_S                   ((frs_collision_flag_t)(1u << 5))   /* 0x00000020 */
#define FRS_COL_W_SW                  ((frs_collision_flag_t)(1u << 6))   /* 0x00000040 */
#define FRS_COL_W_W                   ((frs_collision_flag_t)(1u << 7))   /* 0x00000080 */

/* Solid object walk block (bit 8) */
#define FRS_COL_LOC                   ((frs_collision_flag_t)(1u << 8))   /* 0x00000100 */

/* Primitive projectile / sight wall bits (9..16) */
#define FRS_COL_V_NW                  ((frs_collision_flag_t)(1u << 9))   /* 0x00000200 */
#define FRS_COL_V_N                   ((frs_collision_flag_t)(1u << 10))  /* 0x00000400 */
#define FRS_COL_V_NE                  ((frs_collision_flag_t)(1u << 11))  /* 0x00000800 */
#define FRS_COL_V_E                   ((frs_collision_flag_t)(1u << 12))  /* 0x00001000 */
#define FRS_COL_V_SE                  ((frs_collision_flag_t)(1u << 13))  /* 0x00002000 */
#define FRS_COL_V_S                   ((frs_collision_flag_t)(1u << 14))  /* 0x00004000 */
#define FRS_COL_V_SW                  ((frs_collision_flag_t)(1u << 15))  /* 0x00008000 */
#define FRS_COL_V_W                   ((frs_collision_flag_t)(1u << 16))  /* 0x00010000 */

/* Solid object sight/projectile block, terrain, actor, roof & universal bits (17..31) */
#define FRS_COL_VIS_LOC               ((frs_collision_flag_t)(1u << 17))  /* 0x00020000 */
#define FRS_COL_WR_GROUND_DECOR       ((frs_collision_flag_t)(1u << 18))  /* 0x00040000 */
#define FRS_COL_BLOCK_NPC_AND_PLAYERS ((frs_collision_flag_t)(1u << 19))  /* 0x00080000: intermediate LoS + actor block */
#define FRS_COL_ROOF                  ((frs_collision_flag_t)(1u << 20))  /* 0x00100000 */
#define FRS_COL_WR_GRND               ((frs_collision_flag_t)(1u << 21))  /* 0x00200000: player-only floor/water/void */
#define FRS_COL_RESERVED_22           ((frs_collision_flag_t)(1u << 22))  /* 0x00400000 */
#define FRS_COL_RESERVED_23           ((frs_collision_flag_t)(1u << 23))  /* 0x00800000 */
#define FRS_COL_BLOCK_ALL             ((frs_collision_flag_t)(1u << 24))  /* 0x01000000: universal / OOB block */
#define FRS_COL_NPCS_OR_PLAYERS       ((frs_collision_flag_t)(1u << 25))  /* 0x02000000: dynamic actor occupancy */
#define FRS_COL_UNUSED_26             ((frs_collision_flag_t)(1u << 26))  /* 0x04000000 */
#define FRS_COL_UNUSED_27             ((frs_collision_flag_t)(1u << 27))  /* 0x08000000 */
#define FRS_COL_UNUSED_28             ((frs_collision_flag_t)(1u << 28))  /* 0x10000000 */
#define FRS_COL_UNUSED_29             ((frs_collision_flag_t)(1u << 29))  /* 0x20000000 */
#define FRS_COL_UNUSED_30             ((frs_collision_flag_t)(1u << 30))  /* 0x40000000 */
#define FRS_COL_UNUSED_31             ((frs_collision_flag_t)(1u << 31))  /* 0x80000000 */

/* Composite masks matching the 32-bit Lua CollisionFlag table */
#define FRS_COL_WALK_BLOCK_FLAGS      ((frs_collision_flag_t)0x000000FFu)
#define FRS_COL_VIS_BLOCK_FLAGS       ((frs_collision_flag_t)0x0001FE00u)
#define FRS_COL_SQ_BLOCKED            ((frs_collision_flag_t)0x01240100u) /* BLOCK_ALL | WR_GRND | WR_GROUND_DECOR | LOC */
#define FRS_COL_NPC_SQ_BLOCKED        ((frs_collision_flag_t)0x01040100u) /* BLOCK_ALL | WR_GROUND_DECOR | LOC */

/* Start-tile LoS masks (omit bit 19 BLOCK_NPC_AND_PLAYERS) */
#define FRS_COL_VIS_N_NON_PC          ((frs_collision_flag_t)0x01020400u)
#define FRS_COL_VIS_E_NON_PC          ((frs_collision_flag_t)0x01021000u)
#define FRS_COL_VIS_S_NON_PC          ((frs_collision_flag_t)0x01024000u)
#define FRS_COL_VIS_W_NON_PC          ((frs_collision_flag_t)0x01030000u)

/* Intermediate-tile LoS masks (include bit 19 BLOCK_NPC_AND_PLAYERS) */
#define FRS_COL_LOS_INTERMEDIATE_N    ((frs_collision_flag_t)0x010A0400u)
#define FRS_COL_LOS_INTERMEDIATE_E    ((frs_collision_flag_t)0x010A1000u)
#define FRS_COL_LOS_INTERMEDIATE_S    ((frs_collision_flag_t)0x010A4000u)
#define FRS_COL_LOS_INTERMEDIATE_W    ((frs_collision_flag_t)0x010B0000u)
#define FRS_COL_LOS_START_BLOCKED     ((frs_collision_flag_t)0x01020000u) /* BLOCK_ALL | VIS_LOC */

/* Player directional walk composite masks (include WR_GRND) */
#define FRS_COL_PL_WALK_NW            ((frs_collision_flag_t)0x01240183u)
#define FRS_COL_PL_WALK_N             ((frs_collision_flag_t)0x01240102u)
#define FRS_COL_PL_WALK_NE            ((frs_collision_flag_t)0x0124010Eu)
#define FRS_COL_PL_WALK_E             ((frs_collision_flag_t)0x01240108u)
#define FRS_COL_PL_WALK_SE            ((frs_collision_flag_t)0x01240138u)
#define FRS_COL_PL_WALK_S             ((frs_collision_flag_t)0x01240120u)
#define FRS_COL_PL_WALK_SW            ((frs_collision_flag_t)0x012401E0u)
#define FRS_COL_PL_WALK_W             ((frs_collision_flag_t)0x01240180u)
#define FRS_COL_PL_WALK_NWSW          ((frs_collision_flag_t)0x012401E3u)
#define FRS_COL_PL_WALK_NESE          ((frs_collision_flag_t)0x0124013Eu)
#define FRS_COL_PL_WALK_NWNE          ((frs_collision_flag_t)0x0124018Fu)
#define FRS_COL_PL_WALK_SWSE          ((frs_collision_flag_t)0x012401F8u)

/* NPC directional walk composite masks (omit WR_GRND) */
#define FRS_COL_NPC_WALK_NW           ((frs_collision_flag_t)0x01040183u)
#define FRS_COL_NPC_WALK_N            ((frs_collision_flag_t)0x01040102u)
#define FRS_COL_NPC_WALK_NE           ((frs_collision_flag_t)0x0104010Eu)
#define FRS_COL_NPC_WALK_E            ((frs_collision_flag_t)0x01040108u)
#define FRS_COL_NPC_WALK_SE           ((frs_collision_flag_t)0x01040138u)
#define FRS_COL_NPC_WALK_S            ((frs_collision_flag_t)0x01040120u)
#define FRS_COL_NPC_WALK_SW           ((frs_collision_flag_t)0x010401E0u)
#define FRS_COL_NPC_WALK_W            ((frs_collision_flag_t)0x01040180u)
#define FRS_COL_NPC_WALK_NWSW         ((frs_collision_flag_t)0x010401E3u)
#define FRS_COL_NPC_WALK_NESE         ((frs_collision_flag_t)0x0104013Eu)
#define FRS_COL_NPC_WALK_NWNE         ((frs_collision_flag_t)0x0104018Fu)
#define FRS_COL_NPC_WALK_SWSE         ((frs_collision_flag_t)0x010401F8u)
#define FRS_COL_NPC_WALK_NESW         ((frs_collision_flag_t)0x010401EEu)

FRS_STATIC_ASSERT(sizeof(frs_collision_flag_t) == 4u, "frs_collision_flag_t must be 32-bit");
FRS_STATIC_ASSERT(
    FRS_COL_SQ_BLOCKED == (FRS_COL_BLOCK_ALL | FRS_COL_WR_GRND | FRS_COL_WR_GROUND_DECOR | FRS_COL_LOC),
    "SQ_BLOCKED must equal BLOCK_ALL | WR_GRND | WR_GROUND_DECOR | LOC");
FRS_STATIC_ASSERT(
    FRS_COL_LOS_INTERMEDIATE_N == (FRS_COL_VIS_N_NON_PC | FRS_COL_BLOCK_NPC_AND_PLAYERS),
    "Intermediate LoS N mask must add bit 19 BLOCK_NPC_AND_PLAYERS");
FRS_STATIC_ASSERT(
    (FRS_COL_PL_WALK_N ^ FRS_COL_NPC_WALK_N) == FRS_COL_WR_GRND,
    "PL_WALK_N and NPC_WALK_N must differ solely by bit 21 WR_GRND");

/* =========================================================================
 * Deterministic Twin Configuration, Coordinates, Combat & Tick State
 * ========================================================================= */

typedef struct frs_coord {
  int32_t x;
  int32_t y;
  int32_t plane;
} frs_coord_t;

typedef enum frs_combat_style {
  FRS_STYLE_ACCURATE   = 0,
  FRS_STYLE_AGGRESSIVE = 1,
  FRS_STYLE_DEFENSIVE  = 2,
  FRS_STYLE_CONTROLLED = 3
} frs_combat_style_t;

typedef enum frs_tick_event_type {
  FRS_EVT_NONE          = 0,
  FRS_EVT_MOVE          = 1,
  FRS_EVT_ATTACK_SWING  = 2,
  FRS_EVT_XP_DROP       = 3,
  FRS_EVT_HITSPLAT      = 4,
  FRS_EVT_NPC_DEATH     = 5,
  FRS_EVT_NPC_RESPAWN   = 6,
  FRS_EVT_LOOT_DROP     = 7,
  FRS_EVT_VARP_CHANGE   = 8,
  FRS_EVT_VARBIT_CHANGE = 9
} frs_tick_event_type_t;

typedef struct frs_twin_config {
  uint32_t struct_size;
  int      mock_mode;         /* Default: 1 (strictly offline, zero live server I/O) */
  uint64_t seed;              /* Deterministic SplitMix64 / XorShift64* PRNG seed */
  uint32_t tick_ms;           /* Default: 600 ms */
  uint32_t map_width;
  uint32_t map_height;
  uint32_t max_agents;
  uint32_t max_npcs;
  uint32_t max_varps;
  uint32_t max_varbits;
  int      symmetric_los;     /* 0 = Lua mode (default), 1 = internal symmetric OR-corner */
  int      enable_npc_wander; /* 1 = NPCs wander inside bounds, 0 = stationary */
} frs_twin_config_t;

typedef struct frs_weapon_spec {
  int32_t attack_bonus;
  int32_t strength_bonus;
  int32_t attack_speed_ticks;
  int32_t hitsplat_delay_ticks;
} frs_weapon_spec_t;

typedef struct frs_npc_spec {
  uint32_t npc_type_id;
  int32_t  combat_level;
  int32_t  max_hp;
  int32_t  def_level;
  int32_t  def_bonus;
  int32_t  respawn_ticks;
  int32_t  death_ticks;
} frs_npc_spec_t;

typedef struct frs_agent_state {
  uint32_t           agent_id;
  frs_coord_t        pos;
  int32_t            attack_lvl;
  int32_t            strength_lvl;
  int32_t            defence_lvl;
  int32_t            hitpoints_lvl;
  frs_combat_style_t style;
  frs_weapon_spec_t  weapon;
  int                running;
  int32_t            target_npc_id;   /* -1 if none */
  int32_t            attack_cooldown;
  double             xp_attack;
  double             xp_strength;
  double             xp_defence;
  double             xp_hitpoints;
  uint32_t           kills;
  uint32_t           inventory_count;
} frs_agent_state_t;

typedef struct frs_npc_state {
  uint32_t       npc_id;
  frs_npc_spec_t spec;
  frs_coord_t    spawn_pos;
  frs_coord_t    pos;
  int32_t        hp;
  int            alive;
  int64_t        dying_until_tick; /* -1 if not dying */
  int64_t        respawn_tick;     /* -1 if alive */
  int32_t        last_attacker_id; /* -1 if none */
  int32_t        wander_min_x;
  int32_t        wander_min_y;
  int32_t        wander_max_x;
  int32_t        wander_max_y;
  int            has_wander_bounds;
} frs_npc_state_t;

typedef struct frs_tick_event {
  frs_tick_event_type_t type;
  uint64_t              tick;
  uint32_t              actor_id;
  uint32_t              target_id;
  int32_t               x;
  int32_t               y;
  int32_t               value_a;  /* damage, varp/varbit id, or landed flag */
  int32_t               value_b;  /* new value, qty, or secondary detail */
  double                xp_primary;
  double                xp_hitpoints;
} frs_tick_event_t;

typedef struct frs_tick_state {
  uint64_t tick;
  uint64_t sim_time_ms;
  uint64_t rng_state;
  uint32_t active_agents;
  uint32_t alive_npcs;
  uint32_t pending_hitsplats;
  uint32_t events_emitted_last_tick;
  int      mock_mode;
} frs_tick_state_t;

typedef struct frs_varbit_def {
  uint32_t varbit_id;
  uint32_t base_varp;
  uint8_t  lsb;
  uint8_t  msb;
  uint16_t _pad;
} frs_varbit_def_t;

/* =========================================================================
 * RuneTek 7 Deferred Render Functor (0xC0 / 192 B, 16 B aligned)
 * ========================================================================= */

typedef void (*frs_rt7_invoke_fn)(void* payload, void* render_ctx);
typedef void (*frs_rt7_move_fn)(void* src_payload, void* dst_payload);
typedef void (*frs_rt7_destroy_fn)(void* payload);

typedef struct frs_rt7_functor {
  FRS_ALIGNAS(16) frs_rt7_invoke_fn invoke;         /* +0x00 (8 B): NULL == empty/moved-from */
  uint64_t                          _pad0;          /* +0x08 (8 B): aligns payload to 16 B */
  uint8_t                           payload[160];   /* +0x10 (160 B): inline SBO capture 0x10..0xAF */
  frs_rt7_move_fn                   move_construct; /* +0xB0 (8 B): vector reallocation / splice */
  frs_rt7_destroy_fn                destroy;        /* +0xB8 (8 B): post-replay destructor */
} frs_rt7_functor_t;

#if defined(__LP64__) || defined(_WIN64) || defined(__x86_64__) || defined(__aarch64__)
FRS_STATIC_ASSERT(sizeof(frs_rt7_functor_t) == 0xC0u, "frs_rt7_functor_t must be 192 bytes (0xC0)");
FRS_STATIC_ASSERT(FRS_ALIGNOF(frs_rt7_functor_t) == 16u, "frs_rt7_functor_t must be 16-byte aligned");
FRS_STATIC_ASSERT(offsetof(frs_rt7_functor_t, invoke) == 0x00u, "invoke must sit at +0x00");
FRS_STATIC_ASSERT(offsetof(frs_rt7_functor_t, payload) == 0x10u, "payload must sit at +0x10");
FRS_STATIC_ASSERT(offsetof(frs_rt7_functor_t, move_construct) == 0xB0u, "move_construct must sit at +0xB0");
FRS_STATIC_ASSERT(offsetof(frs_rt7_functor_t, destroy) == 0xB8u, "destroy must sit at +0xB8");
#endif

/* =========================================================================
 * Core RuneTek 7 std140 UBO Shadow Structs (FNV-1 32-bit block hashes)
 * ========================================================================= */

#define FRS_UBO_HASH_VIEW_TRANSFORMS     0x376F8FC1u
#define FRS_UBO_HASH_MODEL_CONSTS        0x013430ACu
#define FRS_UBO_HASH_TERRAIN_CONSTS      0x9A1F3608u
#define FRS_UBO_HASH_WATER_SHADER_CONSTS 0x88F8D181u
#define FRS_UBO_HASH_SUNLIGHT_SHADOWS    0x36F51266u

/* 1. ViewTransforms (400 bytes, std140 align 16) */
typedef struct frs_ubo_view_transforms {
  FRS_ALIGNAS(16) float uCameraPosition[3]; /* +0   (12 B) */
  float _pad_camera_w;                      /* +12  (4 B std140 pad before mat4) */
  float uViewMatrix[4][4];                  /* +16  (64 B) */
  float uInvViewMatrix[4][4];               /* +80  (64 B) */
  float uProjectionMatrix[4][4];            /* +144 (64 B) */
  float uViewProjMatrix[4][4];              /* +208 (64 B) */
  float uInvViewProjMatrix[4][4];           /* +272 (64 B) */
  float uZBufferParams[4];                  /* +336 (16 B) */
  float uViewportLookupScale[4];            /* +352 (16 B) */
  float uViewportOffsetScale[4];            /* +368 (16 B) */
  float uFullScreenLookupScale[4];          /* +384 (16 B) */
} frs_ubo_view_transforms_t;

FRS_STATIC_ASSERT(sizeof(frs_ubo_view_transforms_t) == 400u, "ViewTransforms must be 400 bytes");
FRS_STATIC_ASSERT(FRS_ALIGNOF(frs_ubo_view_transforms_t) == 16u, "ViewTransforms must be 16-byte aligned");
FRS_STATIC_ASSERT(offsetof(frs_ubo_view_transforms_t, uViewMatrix) == 16u, "uViewMatrix offset 16");
FRS_STATIC_ASSERT(offsetof(frs_ubo_view_transforms_t, uZBufferParams) == 336u, "uZBufferParams offset 336");
FRS_STATIC_ASSERT(offsetof(frs_ubo_view_transforms_t, uFullScreenLookupScale) == 384u, "uFullScreenLookupScale offset 384");

/* 2. ModelConsts (96 bytes, std140 align 16, slot 18) */
typedef struct frs_ubo_model_consts {
  FRS_ALIGNAS(16) float uModelMatrix[4][4]; /* +0  (64 B) */
  float uPointLightIndicesClampLimits[4];   /* +64 (16 B) */
  float uPointLightIndicesLevel;            /* +80 (4 B) */
  float uModelConsts_spare1;                /* +84 (4 B) */
  float uModelConsts_spare2;                /* +88 (4 B) */
  float uModelConsts_spare3;                /* +92 (4 B) */
} frs_ubo_model_consts_t;

FRS_STATIC_ASSERT(sizeof(frs_ubo_model_consts_t) == 96u, "ModelConsts must be 96 bytes");
FRS_STATIC_ASSERT(FRS_ALIGNOF(frs_ubo_model_consts_t) == 16u, "ModelConsts must be 16-byte aligned");
FRS_STATIC_ASSERT(offsetof(frs_ubo_model_consts_t, uPointLightIndicesLevel) == 80u, "uPointLightIndicesLevel offset 80");

/* 3. TerrainConsts (128 bytes, std140 align 16, slot 18) */
typedef struct frs_ubo_terrain_consts {
  FRS_ALIGNAS(16) float uModelMatrix[4][4]; /* +0   (64 B) */
  float uFade;                              /* +64  (4 B) */
  float uPointLightIndicesLevel;            /* +68  (4 B) */
  float uGridSize;                          /* +72  (4 B) */
  float uTerrainConsts_Spare1;              /* +76  (4 B) */
  float uPointLightIndicesClampLimits[4];   /* +80  (16 B) */
  float uAtlasMeta[4];                      /* +96  (16 B) */
  float uStippleTransparencyClipParams[4];  /* +112 (16 B) */
} frs_ubo_terrain_consts_t;

FRS_STATIC_ASSERT(sizeof(frs_ubo_terrain_consts_t) == 128u, "TerrainConsts must be 128 bytes");
FRS_STATIC_ASSERT(FRS_ALIGNOF(frs_ubo_terrain_consts_t) == 16u, "TerrainConsts must be 16-byte aligned");
FRS_STATIC_ASSERT(offsetof(frs_ubo_terrain_consts_t, uPointLightIndicesClampLimits) == 80u, "clamp offset 80");
FRS_STATIC_ASSERT(offsetof(frs_ubo_terrain_consts_t, uStippleTransparencyClipParams) == 112u, "stipple offset 112");

/* 4. WaterShaderConsts (64 bytes, std140 align 16, slot 23) */
typedef struct frs_ubo_water_shader_consts {
  FRS_ALIGNAS(16) float uModelMatrix[4][4]; /* +0 (64 B) */
} frs_ubo_water_shader_consts_t;

FRS_STATIC_ASSERT(sizeof(frs_ubo_water_shader_consts_t) == 64u, "WaterShaderConsts must be 64 bytes");
FRS_STATIC_ASSERT(FRS_ALIGNOF(frs_ubo_water_shader_consts_t) == 16u, "WaterShaderConsts must be 16-byte aligned");

/* 5. SunlightShadows (720 bytes, std140 align 16, MAX_SHADOW_CASCADES = 4) */
typedef struct frs_ubo_sunlight_shadows {
  FRS_ALIGNAS(16) float uSunlightViewMatrix[4][4];               /* +0   (64 B) */
  float uCascadeFrustumViewDepths[4];                            /* +64  (16 B) */
  float uMappingParams[4];                                       /* +80  (16 B) */
  float uSunlightFadeAttenParams[4];                             /* +96  (16 B) */
  float uSunlightProjTexMatScale[FRS_MAX_SHADOW_CASCADES][4];    /* +112 (64 B) */
  float uSunlightProjTexMatOffset[FRS_MAX_SHADOW_CASCADES][4];   /* +176 (64 B) */
  float uSunlightViewProjTexMatrix[FRS_MAX_SHADOW_CASCADES][4][4]; /* +240 (256 B) */
  float uCascadeWorldBoundingSpheres[FRS_MAX_SHADOW_CASCADES][4];  /* +496 (64 B) */
  float uCascadeMinAtlasExtents[FRS_MAX_SHADOW_CASCADES][4];       /* +560 (64 B) */
  float uCascadeMaxAtlasExtents[FRS_MAX_SHADOW_CASCADES][4];       /* +624 (64 B) */
  float uCascadeSplitSelectionFlags[4];                          /* +688 (16 B) */
  float uSunlightShadowsDummy[3];                                /* +704 (12 B) */
  float uLowShadowQualityDepth;                                  /* +716 (4 B) */
} frs_ubo_sunlight_shadows_t;

FRS_STATIC_ASSERT(sizeof(frs_ubo_sunlight_shadows_t) == 720u, "SunlightShadows must be 720 bytes");
FRS_STATIC_ASSERT(FRS_ALIGNOF(frs_ubo_sunlight_shadows_t) == 16u, "SunlightShadows must be 16-byte aligned");
FRS_STATIC_ASSERT(offsetof(frs_ubo_sunlight_shadows_t, uSunlightViewProjTexMatrix) == 240u, "uSunlightViewProjTexMatrix offset 240");
FRS_STATIC_ASSERT(offsetof(frs_ubo_sunlight_shadows_t, uCascadeSplitSelectionFlags) == 688u, "split flags offset 688");
FRS_STATIC_ASSERT(offsetof(frs_ubo_sunlight_shadows_t, uLowShadowQualityDepth) == 716u, "low quality depth offset 716");

/* =========================================================================
 * Lua Event Registry IDs (65 enum entries: -1..63)
 * ========================================================================= */

#define FRS_LUA_EVENT_TOTAL_COUNT 65u
#define FRS_LUA_EVENT_GLOBAL_MIN  0
#define FRS_LUA_EVENT_GLOBAL_MAX  62

typedef enum frs_lua_event_id {
  FRS_LUA_EVENT_NULL_EVENT                  = -1,
  FRS_LUA_EVENT_POINTER_MOVE                = 0,
  FRS_LUA_EVENT_POINTER_PRESS               = 1,
  FRS_LUA_EVENT_POINTER_RELEASE             = 2,
  FRS_LUA_EVENT_POINTER_DRAG                = 3,
  FRS_LUA_EVENT_POINTER_CANCEL              = 4,
  FRS_LUA_EVENT_KEYBOARD_INPUT_FOCUS_CHANGE = 5,
  FRS_LUA_EVENT_TEXT_COMMAND_RECEIVED       = 6,
  FRS_LUA_EVENT_WHEEL_SCROLL                = 7,
  FRS_LUA_EVENT_KEY_DOWN                    = 8,
  FRS_LUA_EVENT_KEY_UP                      = 9,
  FRS_LUA_EVENT_KEY_TYPE                    = 10,
  FRS_LUA_EVENT_ON_VAR_TRANSMIT             = 11,
  FRS_LUA_EVENT_ON_INV_TRANSMIT             = 12,
  FRS_LUA_EVENT_ON_STAT_TRANSMIT            = 13,
  FRS_LUA_EVENT_ON_CHAT_TRANSMIT            = 14,
  FRS_LUA_EVENT_ON_FRIEND_TRANSMIT          = 15,
  FRS_LUA_EVENT_ON_STOCK_TRANSMIT           = 16,
  FRS_LUA_EVENT_ON_ACTIVE_OFFERS_TRANSMIT   = 17,
  FRS_LUA_EVENT_ON_CLAN_RECORD_TRANSMIT     = 18,
  FRS_LUA_EVENT_ON_CLAN_CHANNEL_TRANSMIT    = 19,
  FRS_LUA_EVENT_ON_FRIEND_CHANNEL_TRANSMIT  = 20,
  FRS_LUA_EVENT_ON_TARGET_ENTER             = 21,
  FRS_LUA_EVENT_ON_TARGET_LEAVE             = 22,
  FRS_LUA_EVENT_ON_NPC_OP                   = 23,
  FRS_LUA_EVENT_ON_LOC_OP                   = 24,
  FRS_LUA_EVENT_ON_TILE_OP                  = 25,
  FRS_LUA_EVENT_ON_PLAYER_OP                = 26,
  FRS_LUA_EVENT_ON_OBJ_OP                   = 27,
  FRS_LUA_EVENT_ON_COMPONENT_OP             = 28,
  FRS_LUA_EVENT_ON_RUN_ENERGY_TRANSMIT      = 29,
  FRS_LUA_EVENT_ON_RUN_WEIGHT_TRANSMIT      = 30,
  FRS_LUA_EVENT_ON_REBOOT_TIMER_TRANSMIT    = 31,
  FRS_LUA_EVENT_ON_DIALOG_ABORT             = 32,
  FRS_LUA_EVENT_ON_SUB_CHANGE               = 33,
  FRS_LUA_EVENT_ON_MAP_REBUILD_PRE          = 34,
  FRS_LUA_EVENT_ON_MAP_REBUILD_POST         = 35,
  FRS_LUA_EVENT_ON_MINIMENU_REBUILD         = 36,
  FRS_LUA_EVENT_ON_MINIMENU_CLICK           = 37,
  FRS_LUA_EVENT_ON_CLIENTSCRIPT             = 38,
  FRS_LUA_EVENT_ON_GAME_STATE_CHANGED       = 39,
  FRS_LUA_EVENT_ON_LOC_LOAD                 = 40,
  FRS_LUA_EVENT_ON_LOC_UNLOAD               = 41,
  FRS_LUA_EVENT_ON_NPC_LOAD                 = 42,
  FRS_LUA_EVENT_ON_NPC_UNLOAD               = 43,
  FRS_LUA_EVENT_ON_GAME_TICK                = 44,
  FRS_LUA_EVENT_ON_SCREEN_RESIZE            = 45,
  FRS_LUA_EVENT_ON_VARBIT_UPDATE            = 46,
  FRS_LUA_EVENT_ON_IF_LOAD                  = 47,
  FRS_LUA_EVENT_ON_IF_CLICK                 = 48,
  FRS_LUA_EVENT_ON_IF_CLICK_REPEAT          = 49,
  FRS_LUA_EVENT_ON_IF_HOLD                  = 50,
  FRS_LUA_EVENT_ON_IF_MOUSEOVER             = 51,
  FRS_LUA_EVENT_ON_IF_MOUSEREPEAT           = 52,
  FRS_LUA_EVENT_ON_IF_MOUSELEAVE            = 53,
  FRS_LUA_EVENT_ON_IF_DRAG                  = 54,
  FRS_LUA_EVENT_ON_IF_DRAG_COMPLETE         = 55,
  FRS_LUA_EVENT_ON_IF_OP                    = 56,
  FRS_LUA_EVENT_ON_IF_OPT                   = 57,
  FRS_LUA_EVENT_ON_IF_TIMER                 = 58,
  FRS_LUA_EVENT_ON_IF_MISC_TRANSMIT         = 59,
  FRS_LUA_EVENT_ON_IF_COMPONENT_CHANGED     = 60,
  FRS_LUA_EVENT_ON_PERF_CAPTURE_START       = 61,
  FRS_LUA_EVENT_ON_PERF_CAPTURE_END         = 62,
  FRS_LUA_EVENT_COUNT                       = 63
} frs_lua_event_id_t;

FRS_STATIC_ASSERT(
    (FRS_LUA_EVENT_COUNT - FRS_LUA_EVENT_NULL_EVENT + 1) == (int)FRS_LUA_EVENT_TOTAL_COUNT,
    "frs_lua_event_id_t must span exactly 65 enum entries (-1..63)");

/* =========================================================================
 * CS2 Virtual Machine Limits
 * ========================================================================= */

#define FRS_CS2_STACK_CAPACITY          1000u
#define FRS_CS2_CALL_DEPTH_MAX          50u
#define FRS_CS2_ARRAY_LENGTH_CAP        5000u
#define FRS_CS2_TRIGGEROP_MAX_DEPTH     10u
#define FRS_CS2_OBJ_VARIANT_BYTES       40u
#define FRS_CS2_CALL_FRAME_BYTES        96u
#define FRS_CS2_DEFAULT_EXEC_BUDGET     100000u

typedef struct frs_cs2_vm_limits {
  uint32_t int_stack_capacity;
  uint32_t obj_stack_capacity;
  uint32_t long_stack_capacity;
  uint32_t call_depth_max;
  uint32_t array_length_cap;
  uint32_t triggerop_max_depth;
  uint32_t obj_variant_bytes;
  uint32_t call_frame_bytes;
  uint32_t default_exec_budget;
} frs_cs2_vm_limits_t;

/* =========================================================================
 * Opaque Core Runtime Handles
 * ========================================================================= */

typedef struct frs_collision_map frs_collision_map_t;
typedef struct frs_varstore      frs_varstore_t;
typedef struct frs_world         frs_world_t;
typedef struct frs_world_graph   frs_world_graph_t;
typedef struct frs_vec_env       frs_vec_env_t;

/* =========================================================================
 * v0.3 PvM Combat Triangle: Ranged, Magic, Protection Prayers & Eating
 * ========================================================================= */

typedef enum frs_attack_type {
  FRS_ATK_MELEE  = 0,
  FRS_ATK_RANGED = 1,
  FRS_ATK_MAGIC  = 2
} frs_attack_type_t;

typedef uint32_t frs_prayer_flags_t;

#define FRS_PRAY_NONE             ((frs_prayer_flags_t)0x00000000u)
#define FRS_PRAY_PROTECT_MELEE    ((frs_prayer_flags_t)(1u << 0)) /* drain 12 */
#define FRS_PRAY_PROTECT_MISSILES ((frs_prayer_flags_t)(1u << 1)) /* drain 12 */
#define FRS_PRAY_PROTECT_MAGIC    ((frs_prayer_flags_t)(1u << 2)) /* drain 12 */
#define FRS_PRAY_PIETY            ((frs_prayer_flags_t)(1u << 3)) /* drain 24 */
#define FRS_PRAY_RIGOUR           ((frs_prayer_flags_t)(1u << 4)) /* drain 24 */
#define FRS_PRAY_AUGURY           ((frs_prayer_flags_t)(1u << 5)) /* drain 24 */
#define FRS_PRAY_EAGLE_EYE        ((frs_prayer_flags_t)(1u << 6)) /* drain 12 */
#define FRS_PRAY_MYSTIC_MIGHT     ((frs_prayer_flags_t)(1u << 7)) /* drain 12 */

typedef struct frs_food_spec {
  int32_t heal_hp;
  int32_t eat_delay_ticks; /* 3 for standard food (shark/manta), 2 for karambwan combo-eat */
  int     is_karambwan;    /* 1 = combo-eatable on same tick as standard food */
  int     allow_overheal;  /* 1 = anglerfish / brew overheal cap */
} frs_food_spec_t;

typedef struct frs_spell_spec {
  int32_t base_max_hit;
  int32_t attack_speed_ticks; /* 5 standard spellbook, 4 powered staff */
  int32_t range_tiles;        /* 10 standard, 7-8 powered staves */
  double  magic_dmg_mult;     /* 1.0 + equipment magic damage % */
} frs_spell_spec_t;

/* =========================================================================
 * v0.3 Multi-Region World Graph & Portal / Shortcut / Teleport Edges
 * ========================================================================= */

typedef enum frs_portal_type {
  FRS_PORTAL_DOOR             = 0,
  FRS_PORTAL_STAIRS           = 1,
  FRS_PORTAL_AGILITY_SHORTCUT = 2,
  FRS_PORTAL_TELEPORT         = 3,
  FRS_PORTAL_FAIRY_RING       = 4,
  FRS_PORTAL_SPIRIT_TREE      = 5
} frs_portal_type_t;

typedef struct frs_portal_edge {
  uint32_t          edge_id;
  frs_coord_t       src;            /* For global teleports, src.x = -1, src.y = -1 */
  frs_coord_t       dst;
  frs_portal_type_t type;
  uint32_t          tick_cost;
  uint32_t          req_agility_lvl;
  uint32_t          req_magic_lvl;
  uint32_t          req_varbit_id;  /* 0 = no varbit gate */
  uint32_t          req_varbit_min;
} frs_portal_edge_t;

/* =========================================================================
 * Defaults, Utilities & HAL Verification API
 * ========================================================================= */

frs_twin_config_t   frs_twin_config_default(void);
frs_cs2_vm_limits_t frs_cs2_vm_limits_default(void);
uint32_t            frs_fnv1_32(const char* str);
int                 frs_lua_event_is_global_valid(frs_lua_event_id_t event_id);
const char*         frs_lua_event_name(frs_lua_event_id_t event_id);
int64_t             frs_ge_tax_gp(int64_t unit_price_gp);

/* =========================================================================
 * 32-Bit CollisionMap, BFS, Line-of-Sight & Line-of-Walk API
 * ========================================================================= */

frs_collision_map_t* frs_colmap_create(uint32_t width, uint32_t height);
void                 frs_colmap_destroy(frs_collision_map_t* map);
void                 frs_colmap_clear(frs_collision_map_t* map);
uint32_t             frs_colmap_width(const frs_collision_map_t* map);
uint32_t             frs_colmap_height(const frs_collision_map_t* map);
int                  frs_colmap_in_bounds(const frs_collision_map_t* map, int32_t x, int32_t y);
frs_collision_flag_t frs_colmap_get(const frs_collision_map_t* map, int32_t x, int32_t y);
void                 frs_colmap_set(frs_collision_map_t* map, int32_t x, int32_t y, frs_collision_flag_t flags);
void                 frs_colmap_add(frs_collision_map_t* map, int32_t x, int32_t y, frs_collision_flag_t mask);
void                 frs_colmap_clear_mask(frs_collision_map_t* map, int32_t x, int32_t y, frs_collision_flag_t mask);

/* Bulk region loading / inspection (OpenRS2 64x64 tiles & sparse caches) */
frs_status_t         frs_colmap_load_dense(frs_collision_map_t* map,
                                           const frs_collision_flag_t* flags, uint32_t count);
frs_status_t         frs_colmap_load_sparse(frs_collision_map_t* map,
                                            const uint16_t* xs, const uint16_t* ys,
                                            const frs_collision_flag_t* flags, uint32_t count,
                                            int clear_first);
frs_status_t         frs_colmap_dump_dense(const frs_collision_map_t* map,
                                           frs_collision_flag_t* out_flags, uint32_t count);
uint32_t             frs_colmap_count_matching(const frs_collision_map_t* map,
                                               frs_collision_flag_t mask);

/* Convenience bidirectional edge wall & solid object helpers (32-bit native layout) */
frs_status_t         frs_colmap_add_cardinal_wall(frs_collision_map_t* map, int32_t x, int32_t y,
                                                  char side, int blocks_projectile);
frs_status_t         frs_colmap_remove_cardinal_wall(frs_collision_map_t* map, int32_t x, int32_t y, char side);
void                 frs_colmap_set_solid_object(frs_collision_map_t* map, int32_t x, int32_t y,
                                                 int blocks_projectile);

/* Step checks: player (includes bit 21 WR_GRND) vs NPC (omits WR_GRND) */
int                  frs_colmap_can_step_player(const frs_collision_map_t* map,
                                                int32_t x, int32_t y, int32_t dx, int32_t dy);
int                  frs_colmap_can_step_npc(const frs_collision_map_t* map,
                                             int32_t x, int32_t y, int32_t dx, int32_t dy);

/* Bit-exact 16.16 fixed-point DDA Line-of-Sight & Line-of-Walk */
int                  frs_colmap_line_of_sight(const frs_collision_map_t* map,
                                              int32_t x0, int32_t y0, int32_t x1, int32_t y1,
                                              int symmetric_mode);
int                  frs_colmap_line_of_walk(const frs_collision_map_t* map,
                                             int32_t x0, int32_t y0, int32_t x1, int32_t y1);

/*
 * Exact OSRS BFS pathfinder (W, E, S, N, SW, SE, NW, NE expansion order).
 * Writes step coordinates (excluding start, including goal/best-partial) into
 * out_xs/out_ys up to max_steps. Returns step count (>= 0), or negative frs_status_t.
 */
int32_t              frs_colmap_bfs_path(const frs_collision_map_t* map,
                                         int32_t start_x, int32_t start_y,
                                         int32_t goal_x, int32_t goal_y,
                                         int is_npc, int allow_partial,
                                         int32_t max_nodes,
                                         int32_t* out_xs, int32_t* out_ys,
                                         int32_t max_steps);

int32_t              frs_colmap_bfs_path_to_any(const frs_collision_map_t* map,
                                                int32_t start_x, int32_t start_y,
                                                const int32_t* goal_xs, const int32_t* goal_ys,
                                                uint32_t goal_count,
                                                int is_npc, int allow_partial,
                                                int32_t max_nodes,
                                                int32_t* out_xs, int32_t* out_ys,
                                                int32_t max_steps);

/*
 * v0.5 Atlas Spatial Analysis API (X-major layout: index = x * height + y)
 *
 * Safespot bitmask per tile written by frs_colmap_compute_safespots:
 *   bit 0 (0x01): safespot against a 1x1 melee NPC (shoot-over fence/river/pillar)
 *   bit 1 (0x02): safespot against a 2x2 melee NPC (corner-trap or barrier)
 *   bit 2 (0x04): immediately adjacent to a low shoot-over barrier/water edge
 *   bits 3..7:    safespottable enemy target count clamped to 0..31
 */
#define FRS_SAFESPOT_NONE        ((uint8_t)0x00u)
#define FRS_SAFESPOT_1X1         ((uint8_t)(1u << 0))
#define FRS_SAFESPOT_2X2         ((uint8_t)(1u << 1))
#define FRS_SAFESPOT_BARRIER     ((uint8_t)(1u << 2))
#define FRS_SAFESPOT_SCORE_SHIFT 3u

frs_status_t         frs_colmap_compute_safespots(const frs_collision_map_t* map,
                                                  int32_t max_range,
                                                  uint8_t* out_mask,
                                                  uint32_t* out_1x1_count,
                                                  uint32_t* out_2x2_count);

/*
 * Labels player-walkable connected components using exact directional step checks.
 * Blocked tiles receive -1; walkable tiles receive component IDs 0..(comp_count - 1)
 * in X-major order (index = x * height + y).
 */
frs_status_t         frs_colmap_walkable_components(const frs_collision_map_t* map,
                                                    int32_t* out_comp_ids,
                                                    uint32_t* out_comp_count);

/* =========================================================================
 * Combat Formulas & Deterministic PRNG API
 * ========================================================================= */

uint64_t frs_rng_next(uint64_t* state);
int32_t  frs_rng_randint(uint64_t* state, int32_t lo, int32_t hi);
int32_t  frs_combat_effective_level(int32_t base_level, int32_t style_bonus, double prayer_mult);
int32_t  frs_combat_max_hit(int32_t effective_strength, int32_t equip_strength_bonus, double gear_mult);
int32_t  frs_combat_attack_roll(int32_t effective_attack, int32_t equip_attack_bonus, double gear_mult);
int32_t  frs_combat_npc_defence_roll(int32_t npc_def_level, int32_t npc_def_bonus);
double   frs_combat_hit_chance(int32_t attack_roll, int32_t defence_roll);
int      frs_combat_roll_melee(uint64_t* rng_state, int32_t attack_roll, int32_t defence_roll,
                               int32_t max_hit, int32_t* out_damage);
void     frs_combat_xp_for_hit(frs_combat_style_t style, int32_t damage,
                               double* out_atk, double* out_str, double* out_def, double* out_hp);

/* v0.3 PvM Combat Triangle API (Ranged, Magic, Protection Prayers, Combo-Eating) */
int32_t  frs_combat_ranged_max_hit(int32_t effective_ranged, int32_t ranged_strength_bonus,
                                   double gear_mult);
int32_t  frs_combat_ranged_attack_roll(int32_t effective_ranged, int32_t ranged_attack_bonus,
                                       double gear_mult);
int32_t  frs_combat_magic_max_hit(int32_t base_max_hit, double magic_dmg_mult);
int32_t  frs_combat_magic_attack_roll(int32_t effective_magic, int32_t magic_attack_bonus,
                                      double gear_mult);
int32_t  frs_combat_npc_magic_defence_roll(int32_t npc_magic_lvl, int32_t npc_magic_def_bonus);
int32_t  frs_combat_projectile_delay_ticks(frs_attack_type_t atk_type, int32_t chebyshev_dist);
int32_t  frs_combat_apply_prayer_damage(int32_t raw_damage, frs_attack_type_t incoming_type,
                                        frs_prayer_flags_t active_prayers, int is_pvp);
double   frs_combat_prayer_drain_per_tick(frs_prayer_flags_t active_prayers, int32_t prayer_bonus);
frs_status_t frs_combat_eat_food(int32_t current_hp, int32_t max_hp,
                                 const frs_food_spec_t* food,
                                 int32_t* out_new_hp, int32_t* out_attack_delay_delta);

/* =========================================================================
 * v0.3 Multi-Region World Graph Router API
 * ========================================================================= */

frs_world_graph_t* frs_wgraph_create(uint32_t max_edges);
void               frs_wgraph_destroy(frs_world_graph_t* g);
frs_status_t       frs_wgraph_add_portal(frs_world_graph_t* g, const frs_portal_edge_t* edge);
uint32_t           frs_wgraph_portal_count(const frs_world_graph_t* g);
int                frs_wgraph_portal_allowed(const frs_portal_edge_t* edge,
                                             uint32_t agility_lvl, uint32_t magic_lvl,
                                             const frs_varstore_t* varstore);
/*
 * Hybrid world router: computes lowest-tick route from `start` to `goal` using
 * walking speed (1 or 2 tiles/tick) plus unlocked portal/teleport/shortcut edges.
 * When `colmap != NULL`, walking segments inside `[origin_x..origin_x+w) x [origin_y..origin_y+h)`
 * use exact C11 BFS step counts; outside bounds or when `colmap == NULL`, Chebyshev estimate is used.
 * Writes waypoints (start -> portal hops -> goal) into `out_waypoints` up to `max_waypoints`.
 * Returns waypoint count (> 0), 0 if unreachable, or negative frs_status_t on error.
 */
int32_t            frs_wgraph_find_route(const frs_world_graph_t* g,
                                         const frs_collision_map_t* colmap,
                                         int32_t origin_x, int32_t origin_y,
                                         frs_coord_t start, frs_coord_t goal,
                                         uint32_t agility_lvl, uint32_t magic_lvl,
                                         int running,
                                         const frs_varstore_t* varstore,
                                         frs_coord_t* out_waypoints, int32_t max_waypoints,
                                         uint32_t* out_total_ticks);

/* =========================================================================
 * Varp / Varbit Bit-Store API
 * ========================================================================= */

frs_varstore_t* frs_varstore_create(uint32_t max_varps, uint32_t max_varbits);
void            frs_varstore_destroy(frs_varstore_t* store);
void            frs_varstore_reset(frs_varstore_t* store);
frs_status_t    frs_varstore_define_varbit(frs_varstore_t* store, uint32_t varbit_id,
                                           uint32_t base_varp, uint8_t lsb, uint8_t msb);
frs_status_t    frs_varstore_get_varp(const frs_varstore_t* store, uint32_t varp_id, int32_t* out_val);
frs_status_t    frs_varstore_set_varp(frs_varstore_t* store, uint32_t varp_id, int32_t val);
frs_status_t    frs_varstore_get_varbit(const frs_varstore_t* store, uint32_t varbit_id, uint32_t* out_val);
frs_status_t    frs_varstore_set_varbit(frs_varstore_t* store, uint32_t varbit_id, uint32_t val);

/* =========================================================================
 * Deterministic 600 ms Tick World Kernel API
 * ========================================================================= */

frs_world_t*               frs_world_create(const frs_twin_config_t* cfg);
/*
 * Create a world borrowing an immutable read-only shared collision map.
 * The caller owns `shared_map` and must keep it alive for the world's lifetime.
 * Passing max_varps=0 and max_varbits=0 skips varstore allocation for compact RL worlds.
 */
frs_world_t*               frs_world_create_shared(const frs_twin_config_t* cfg,
                                                   const frs_collision_map_t* shared_map);
void                       frs_world_destroy(frs_world_t* world);
frs_status_t               frs_world_reset(frs_world_t* world, uint64_t seed);
frs_collision_map_t*       frs_world_colmap(frs_world_t* world);
const frs_collision_map_t* frs_world_colmap_const(const frs_world_t* world);
int                        frs_world_uses_shared_colmap(const frs_world_t* world);
size_t                     frs_world_memory_bytes(const frs_world_t* world);
frs_varstore_t*            frs_world_varstore(frs_world_t* world);

frs_status_t         frs_world_add_agent(frs_world_t* world, const frs_agent_state_t* initial_state,
                                         uint32_t* out_agent_id);
frs_status_t         frs_world_add_npc(frs_world_t* world, const frs_npc_spec_t* spec,
                                       frs_coord_t spawn_pos,
                                       int has_wander_bounds,
                                       int32_t min_x, int32_t min_y, int32_t max_x, int32_t max_y,
                                       uint32_t* out_npc_id);
frs_status_t         frs_world_agent_walk_to(frs_world_t* world, uint32_t agent_id,
                                             int32_t goal_x, int32_t goal_y, int running);
frs_status_t         frs_world_agent_attack_npc(frs_world_t* world, uint32_t agent_id, uint32_t npc_id);
frs_status_t         frs_world_step_tick(frs_world_t* world);
frs_status_t         frs_world_get_tick_state(const frs_world_t* world, frs_tick_state_t* out_state);
frs_status_t         frs_world_get_agent(const frs_world_t* world, uint32_t agent_id,
                                         frs_agent_state_t* out_agent);
frs_status_t         frs_world_get_npc(const frs_world_t* world, uint32_t npc_id,
                                       frs_npc_state_t* out_npc);
uint32_t             frs_world_event_count(const frs_world_t* world);
frs_status_t         frs_world_get_event(const frs_world_t* world, uint32_t index,
                                         frs_tick_event_t* out_event);

/* =========================================================================
 * Vectorized Multi-World C11 RL Environment API (pthreads, GIL-free)
 * ========================================================================= */

#define FRS_VEC_OBS_DIM 12u

typedef enum frs_vec_action {
  FRS_VEC_ACT_NOOP           = 0,
  FRS_VEC_ACT_WALK_W         = 1,
  FRS_VEC_ACT_WALK_E         = 2,
  FRS_VEC_ACT_WALK_S         = 3,
  FRS_VEC_ACT_WALK_N         = 4,
  FRS_VEC_ACT_WALK_SW        = 5,
  FRS_VEC_ACT_WALK_SE        = 6,
  FRS_VEC_ACT_WALK_NW        = 7,
  FRS_VEC_ACT_WALK_NE        = 8,
  FRS_VEC_ACT_ATTACK_NEAREST = 9,
  FRS_VEC_ACT_COUNT          = 10
} frs_vec_action_t;

typedef struct frs_vec_config {
  uint32_t num_envs;
  uint32_t num_threads;            /* Persistent pthread pool size (0 or 1 = single-threaded) */
  uint32_t max_ticks_per_episode;  /* Auto-reset episode horizon (0 = unlimited) */
  uint64_t base_seed;              /* Per-env deterministic seed = base_seed + env_id */
  int      share_colmap;           /* 1 = share one read-only CollisionMap across all worlds */
  int      enable_npc_wander;      /* 1 = NPCs wander inside bounds */
  uint32_t map_width;              /* Default 64 */
  uint32_t map_height;             /* Default 64 */
  uint32_t npcs_per_env;           /* Default 4 */
} frs_vec_config_t;

frs_vec_config_t frs_vec_config_default(uint32_t num_envs);
frs_vec_env_t*   frs_vec_env_create(const frs_vec_config_t* cfg,
                                    const frs_collision_map_t* external_shared_map);
void             frs_vec_env_destroy(frs_vec_env_t* vec);
uint32_t         frs_vec_env_num_envs(const frs_vec_env_t* vec);
uint32_t         frs_vec_env_obs_dim(const frs_vec_env_t* vec);
int              frs_vec_env_uses_shared_colmap(const frs_vec_env_t* vec);
size_t           frs_vec_env_memory_bytes(const frs_vec_env_t* vec);

frs_status_t     frs_vec_env_reset(frs_vec_env_t* vec, uint64_t base_seed, float* out_obs);
frs_status_t     frs_vec_env_step(frs_vec_env_t* vec,
                                  const int32_t* actions,
                                  float* out_obs,
                                  float* out_rewards,
                                  uint8_t* out_dones,
                                  uint32_t num_threads);
frs_status_t     frs_vec_env_step_n(frs_vec_env_t* vec,
                                    const int32_t* actions,
                                    uint32_t steps,
                                    float* out_obs,
                                    float* out_rewards,
                                    uint8_t* out_dones,
                                    uint32_t num_threads);

/* v0.4 Zero-Copy RL Action Masking, C11 Rollout Collector & Policy Replay Snapshots */
frs_status_t     frs_vec_env_get_action_masks(const frs_vec_env_t* vec, uint8_t* out_masks);

/*
 * Run a full [horizon, num_envs] rollout in C11 pthreads using a linear policy:
 *   logits[a] = bias[a] + sum_d weights[a * FRS_VEC_OBS_DIM + d] * obs[d]
 * Illegal actions (from action mask) are masked out; argmax action is executed.
 * Any of out_obs_traj [horizon * num_envs * FRS_VEC_OBS_DIM], out_act_traj [horizon * num_envs],
 * out_rew_traj [horizon * num_envs], out_done_traj [horizon * num_envs] may be NULL if unneeded.
 */
frs_status_t     frs_vec_env_rollout_linear_policy(frs_vec_env_t* vec,
                                                   const float* weights,
                                                   const float* bias,
                                                   uint32_t horizon,
                                                   float* out_obs_traj,
                                                   int32_t* out_act_traj,
                                                   float* out_rew_traj,
                                                   uint8_t* out_done_traj,
                                                   uint32_t num_threads);

frs_status_t     frs_vec_env_snapshot_world(const frs_vec_env_t* vec,
                                            uint32_t env_idx,
                                            frs_agent_state_t* out_agent,
                                            frs_npc_state_t* out_npcs,
                                            uint32_t max_npcs,
                                            uint32_t* out_npc_count);

#ifdef __cplusplus
}
#endif

#endif /* FREERUNESCAPE_H_ */
