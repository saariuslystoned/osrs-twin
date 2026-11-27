/*
 * freerunescape - Multi-World C11 Vectorized Scale Benchmark (pthreads + Shared CollisionMap)
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#if defined(__APPLE__)
#define _DARWIN_C_SOURCE
#else
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#endif

#include "freerunescape.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

static double now_sec(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static double peak_rss_mb(void) {
  struct rusage ru;
  if (getrusage(RUSAGE_SELF, &ru) != 0) {
    return 0.0;
  }
#if defined(__APPLE__)
  /* macOS reports ru_maxrss in bytes */
  return (double)ru.ru_maxrss / (1024.0 * 1024.0);
#else
  /* Linux reports ru_maxrss in kilobytes */
  return (double)ru.ru_maxrss / 1024.0;
#endif
}

static uint32_t default_num_cpus(void) {
  long n = sysconf(_SC_NPROCESSORS_ONLN);
  return (n > 0) ? (uint32_t)n : 1u;
}

typedef struct bench_point {
  uint32_t worlds;
  uint32_t ticks;
  uint32_t threads;
  int      shared_map;
  double   create_ms;
  double   elapsed_ms;
  double   world_ticks_per_sec;
  double   agent_ticks_per_sec;
  double   realtime_speedup;
  double   env_mem_mb;
  double   kb_per_world;
  double   peak_rss_mb;
  int      ok;
} bench_point_t;

static bench_point_t run_point(uint32_t worlds, uint32_t ticks, uint32_t threads, int shared_map) {
  bench_point_t pt;
  memset(&pt, 0, sizeof(pt));
  pt.worlds     = worlds;
  pt.ticks      = ticks;
  pt.threads    = threads;
  pt.shared_map = shared_map;

  frs_vec_config_t cfg = frs_vec_config_default(worlds);
  cfg.num_threads           = threads;
  cfg.share_colmap          = shared_map;
  cfg.max_ticks_per_episode = 250u;
  cfg.npcs_per_env          = 4u;
  cfg.base_seed             = 1337ULL;

  double tc0 = now_sec();
  frs_vec_env_t* vec = frs_vec_env_create(&cfg, NULL);
  double tc1 = now_sec();
  if (vec == NULL) {
    pt.ok = 0;
    return pt;
  }
  pt.create_ms = (tc1 - tc0) * 1000.0;

  int32_t* actions = (int32_t*)malloc((size_t)worlds * sizeof(int32_t));
  float*   obs     = (float*)malloc((size_t)worlds * FRS_VEC_OBS_DIM * sizeof(float));
  float*   rewards = (float*)malloc((size_t)worlds * sizeof(float));
  uint8_t* dones   = (uint8_t*)malloc((size_t)worlds * sizeof(uint8_t));
  if (actions == NULL || obs == NULL || rewards == NULL || dones == NULL) {
    free(actions);
    free(obs);
    free(rewards);
    free(dones);
    frs_vec_env_destroy(vec);
    pt.ok = 0;
    return pt;
  }

  for (uint32_t i = 0u; i < worlds; ++i) {
    actions[i] = (int32_t)FRS_VEC_ACT_ATTACK_NEAREST;
  }

  /* Warmup 1 tick */
  (void)frs_vec_env_step(vec, actions, obs, rewards, dones, threads);

  double t0 = now_sec();
  (void)frs_vec_env_step_n(vec, actions, ticks, obs, rewards, dones, threads);
  double t1 = now_sec();

  double elapsed = (t1 - t0);
  if (elapsed < 1e-9) {
    elapsed = 1e-9;
  }
  size_t mem_bytes = frs_vec_env_memory_bytes(vec);

  pt.elapsed_ms          = elapsed * 1000.0;
  pt.world_ticks_per_sec = (double)ticks / elapsed;
  pt.agent_ticks_per_sec = ((double)worlds * (double)ticks) / elapsed;
  pt.realtime_speedup    = ((double)worlds * (double)ticks * 0.6) / elapsed;
  pt.env_mem_mb          = (double)mem_bytes / (1024.0 * 1024.0);
  pt.kb_per_world        = ((double)mem_bytes / (double)worlds) / 1024.0;
  pt.peak_rss_mb         = peak_rss_mb();
  pt.ok                  = 1;

  free(actions);
  free(obs);
  free(rewards);
  free(dones);
  frs_vec_env_destroy(vec);
  return pt;
}

int main(int argc, char** argv) {
  uint32_t world_list[16] = {1u, 100u, 1000u, 5000u, 10000u};
  size_t   world_count    = 5u;
  uint32_t ticks          = 50u;
  uint32_t threads        = default_num_cpus();
  int      shared_map     = 1;
  int      compare_shared = 0;
  int      json_out       = 0;

  for (int i = 1; i < argc; ++i) {
    if (strcmp(argv[i], "--worlds") == 0 && i + 1 < argc) {
      world_count = 0u;
      const char* p = argv[++i];
      while (*p != '\0' && world_count < 16u) {
        char* end = NULL;
        unsigned long v = strtoul(p, &end, 10);
        if (v > 0ul) {
          world_list[world_count++] = (uint32_t)v;
        }
        if (end == NULL || *end == '\0') {
          break;
        }
        p = (*end == ',') ? (end + 1) : end;
      }
    } else if (strcmp(argv[i], "--ticks") == 0 && i + 1 < argc) {
      ticks = (uint32_t)strtoul(argv[++i], NULL, 10);
      if (ticks == 0u) ticks = 1u;
    } else if (strcmp(argv[i], "--threads") == 0 && i + 1 < argc) {
      threads = (uint32_t)strtoul(argv[++i], NULL, 10);
      if (threads == 0u) threads = default_num_cpus();
    } else if (strcmp(argv[i], "--shared") == 0 && i + 1 < argc) {
      shared_map = (atoi(argv[++i]) != 0) ? 1 : 0;
    } else if (strcmp(argv[i], "--compare-shared") == 0) {
      compare_shared = 1;
    } else if (strcmp(argv[i], "--json") == 0) {
      json_out = 1;
    }
  }

  bench_point_t results[32];
  size_t res_count = 0u;

  for (size_t i = 0u; i < world_count && res_count < 32u; ++i) {
    uint32_t w = world_list[i];
    uint32_t t = ticks;
    /* Keep single/small sweeps longer for clean timer resolution. */
    if (w <= 10u && t < 500u) {
      t = 500u;
    }
    results[res_count++] = run_point(w, t, threads, shared_map);
  }

  bench_point_t unshared_ref;
  memset(&unshared_ref, 0, sizeof(unshared_ref));
  if (compare_shared) {
    unshared_ref = run_point(1000u, ticks, threads, 0);
  }

  if (json_out) {
    printf("{\n");
    printf("  \"schema_version\": \"freerunescape.twin.v1\",\n");
    printf("  \"domain\": \"bench-scale\",\n");
    printf("  \"cpus_online\": %u,\n", default_num_cpus());
    printf("  \"threads\": %u,\n", threads);
    printf("  \"shared_colmap\": %s,\n", shared_map ? "true" : "false");
    printf("  \"points\": [\n");
    for (size_t i = 0u; i < res_count; ++i) {
      const bench_point_t* pt = &results[i];
      printf("    {\"worlds\": %u, \"ticks\": %u, \"threads\": %u, \"shared_colmap\": %s, "
             "\"create_ms\": %.2f, \"elapsed_ms\": %.3f, \"world_ticks_per_sec\": %.1f, "
             "\"agent_ticks_per_sec\": %.1f, \"realtime_speedup\": %.1f, "
             "\"env_mem_mb\": %.2f, \"kb_per_world\": %.2f, \"peak_rss_mb\": %.2f, \"ok\": %s}%s\n",
             pt->worlds, pt->ticks, pt->threads, pt->shared_map ? "true" : "false",
             pt->create_ms, pt->elapsed_ms, pt->world_ticks_per_sec,
             pt->agent_ticks_per_sec, pt->realtime_speedup,
             pt->env_mem_mb, pt->kb_per_world, pt->peak_rss_mb,
             pt->ok ? "true" : "false",
             (i + 1u < res_count) ? "," : "");
    }
    printf("  ]");
    if (compare_shared) {
      printf(",\n  \"unshared_1000_ref\": {\"worlds\": %u, \"ticks\": %u, \"threads\": %u, "
             "\"agent_ticks_per_sec\": %.1f, \"env_mem_mb\": %.2f, \"kb_per_world\": %.2f, \"ok\": %s}\n",
             unshared_ref.worlds, unshared_ref.ticks, unshared_ref.threads,
             unshared_ref.agent_ticks_per_sec, unshared_ref.env_mem_mb,
             unshared_ref.kb_per_world, unshared_ref.ok ? "true" : "false");
    } else {
      printf("\n");
    }
    printf("}\n");
  } else {
    printf("freerunescape C11 pthreads scale benchmark (cpus=%u, threads=%u, shared_map=%d)\n",
           default_num_cpus(), threads, shared_map);
    printf("%-10s %-7s %-10s %-14s %-12s %-10s %-10s\n",
           "worlds", "ticks", "ms", "agent-t/s", "mem(MB)", "KB/world", "RSS(MB)");
    for (size_t i = 0u; i < res_count; ++i) {
      const bench_point_t* pt = &results[i];
      printf("%-10u %-7u %-10.2f %-14.0f %-12.2f %-10.2f %-10.2f\n",
             pt->worlds, pt->ticks, pt->elapsed_ms, pt->agent_ticks_per_sec,
             pt->env_mem_mb, pt->kb_per_world, pt->peak_rss_mb);
    }
  }

  for (size_t i = 0u; i < res_count; ++i) {
    if (!results[i].ok) {
      return 1;
    }
  }
  return 0;
}
