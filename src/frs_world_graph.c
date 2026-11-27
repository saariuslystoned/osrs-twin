/*
 * freerunescape - v0.3 Multi-Region World Graph & Portal/Teleport/Shortcut Router
 *
 * Copyright 2026 FreeRuneScape Contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#include "frs_internal.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

struct frs_world_graph {
  uint32_t           max_edges;
  uint32_t           edge_count;
  frs_portal_edge_t* edges;
};

typedef struct frs_active_portal {
  int32_t  src_node; /* -1 for global teleport */
  int32_t  dst_node;
  uint64_t tick_cost;
} frs_active_portal_t;

static inline int coord_eq(frs_coord_t a, frs_coord_t b) {
  return (a.x == b.x && a.y == b.y && a.plane == b.plane) ? 1 : 0;
}

static inline int portal_is_global_teleport(const frs_portal_edge_t* edge) {
  return (edge->src.x == -1 && edge->src.y == -1) ? 1 : 0;
}

static uint32_t add_unique_node(frs_coord_t* nodes, uint32_t* count, frs_coord_t coord) {
  for (uint32_t i = 0u; i < *count; ++i) {
    if (coord_eq(nodes[i], coord)) {
      return i;
    }
  }
  uint32_t idx = *count;
  nodes[idx] = coord;
  *count = idx + 1u;
  return idx;
}

static inline uint64_t chebyshev_ticks(frs_coord_t a, frs_coord_t b, int running) {
  int64_t dx = (int64_t)b.x - (int64_t)a.x;
  int64_t dy = (int64_t)b.y - (int64_t)a.y;
  if (dx < 0) dx = -dx;
  if (dy < 0) dy = -dy;
  int64_t dist = (dx > dy) ? dx : dy;
  if (running != 0) {
    return (uint64_t)((dist + 1) / 2);
  }
  return (uint64_t)dist;
}

/*
 * Computes walking tick cost between same-plane points a and b.
 * Returns 1 if walkable (writing *out_ticks), 0 if blocked/unreachable,
 * or -1 on allocation failure inside BFS.
 */
static int compute_walk_ticks(const frs_collision_map_t* colmap,
                              int32_t origin_x, int32_t origin_y,
                              frs_coord_t a, frs_coord_t b,
                              int running,
                              uint64_t* out_ticks) {
  if (a.plane != b.plane) {
    return 0;
  }
  if (coord_eq(a, b)) {
    *out_ticks = 0u;
    return 1;
  }

  if (colmap != NULL) {
    int64_t w = (int64_t)frs_colmap_width(colmap);
    int64_t h = (int64_t)frs_colmap_height(colmap);
    int64_t ax = (int64_t)a.x - (int64_t)origin_x;
    int64_t ay = (int64_t)a.y - (int64_t)origin_y;
    int64_t bx = (int64_t)b.x - (int64_t)origin_x;
    int64_t by = (int64_t)b.y - (int64_t)origin_y;

    if (ax >= 0 && ax < w && ay >= 0 && ay < h &&
        bx >= 0 && bx < w && by >= 0 && by < h) {
      int64_t area = w * h;
      int32_t max_nodes = (area > 16384 && area <= (int64_t)INT32_MAX)
                              ? (int32_t)area
                              : 16384;
      int32_t steps = frs_colmap_bfs_path(
          colmap,
          (int32_t)ax, (int32_t)ay,
          (int32_t)bx, (int32_t)by,
          0, /* player */
          0, /* exact goal only, no partial fallback */
          max_nodes,
          NULL, NULL, 0);
      if (steps == (int32_t)FRS_ERR_NO_MEMORY) {
        return -1;
      }
      if (steps <= 0) {
        return 0;
      }
      if (running != 0) {
        *out_ticks = (uint64_t)(((int64_t)steps + 1) / 2);
      } else {
        *out_ticks = (uint64_t)steps;
      }
      return 1;
    }
  }

  *out_ticks = chebyshev_ticks(a, b, running);
  return 1;
}

frs_world_graph_t* frs_wgraph_create(uint32_t max_edges) {
  if (max_edges == 0u) {
    return NULL;
  }
  if ((size_t)max_edges > SIZE_MAX / sizeof(frs_portal_edge_t)) {
    return NULL;
  }
  frs_world_graph_t* g = (frs_world_graph_t*)calloc(1u, sizeof(*g));
  if (g == NULL) {
    return NULL;
  }
  g->edges = (frs_portal_edge_t*)calloc((size_t)max_edges, sizeof(frs_portal_edge_t));
  if (g->edges == NULL) {
    free(g);
    return NULL;
  }
  g->max_edges  = max_edges;
  g->edge_count = 0u;
  return g;
}

void frs_wgraph_destroy(frs_world_graph_t* g) {
  if (g == NULL) {
    return;
  }
  free(g->edges);
  free(g);
}

frs_status_t frs_wgraph_add_portal(frs_world_graph_t* g, const frs_portal_edge_t* edge) {
  if (g == NULL || edge == NULL) {
    return FRS_ERR_INVALID_ARG;
  }
  if (g->edge_count >= g->max_edges) {
    return FRS_ERR_CAPACITY;
  }
  g->edges[g->edge_count++] = *edge;
  return FRS_OK;
}

uint32_t frs_wgraph_portal_count(const frs_world_graph_t* g) {
  if (g == NULL) {
    return 0u;
  }
  return g->edge_count;
}

int frs_wgraph_portal_allowed(const frs_portal_edge_t* edge,
                              uint32_t agility_lvl, uint32_t magic_lvl,
                              const frs_varstore_t* varstore) {
  if (edge == NULL) {
    return 0;
  }
  if (agility_lvl < edge->req_agility_lvl) {
    return 0;
  }
  if (magic_lvl < edge->req_magic_lvl) {
    return 0;
  }
  if (edge->req_varbit_id != 0u) {
    if (varstore == NULL) {
      return 0;
    }
    uint32_t val = 0u;
    if (frs_varstore_get_varbit(varstore, edge->req_varbit_id, &val) != FRS_OK) {
      return 0;
    }
    if (val < edge->req_varbit_min) {
      return 0;
    }
  }
  return 1;
}

#define FRS_WGRAPH_STACK_NODES 256u
#define FRS_WGRAPH_STACK_EDGES 256u

int32_t frs_wgraph_find_route(const frs_world_graph_t* g,
                              const frs_collision_map_t* colmap,
                              int32_t origin_x, int32_t origin_y,
                              frs_coord_t start, frs_coord_t goal,
                              uint32_t agility_lvl, uint32_t magic_lvl,
                              int running,
                              const frs_varstore_t* varstore,
                              frs_coord_t* out_waypoints, int32_t max_waypoints,
                              uint32_t* out_total_ticks) {
  if (g == NULL || max_waypoints < 0) {
    return (int32_t)FRS_ERR_INVALID_ARG;
  }
  if (max_waypoints > 0 && out_waypoints == NULL) {
    return (int32_t)FRS_ERR_INVALID_ARG;
  }

  /* Trivial zero-tick route when start == goal */
  if (coord_eq(start, goal)) {
    if (out_total_ticks != NULL) {
      *out_total_ticks = 0u;
    }
    if (max_waypoints == 0 && out_waypoints == NULL) {
      return 1;
    }
    if (max_waypoints >= 1) {
      out_waypoints[0] = start;
      return 1;
    }
    return 0;
  }

  size_t max_nodes_cap = (size_t)2u + (size_t)2u * (size_t)g->edge_count;
  size_t max_edges_cap = (size_t)g->edge_count;

  frs_coord_t         stack_nodes[FRS_WGRAPH_STACK_NODES];
  uint64_t            stack_dist[FRS_WGRAPH_STACK_NODES];
  int32_t             stack_parent[FRS_WGRAPH_STACK_NODES];
  uint8_t             stack_visited[FRS_WGRAPH_STACK_NODES];
  uint32_t            stack_rev[FRS_WGRAPH_STACK_NODES];
  frs_active_portal_t stack_portals[FRS_WGRAPH_STACK_EDGES];

  frs_coord_t*         nodes   = stack_nodes;
  uint64_t*            dist    = stack_dist;
  int32_t*             parent  = stack_parent;
  uint8_t*             visited = stack_visited;
  uint32_t*            rev     = stack_rev;
  frs_active_portal_t* portals = stack_portals;

  int heap_nodes = 0;
  int heap_edges = 0;

  if (max_nodes_cap > FRS_WGRAPH_STACK_NODES) {
    nodes   = (frs_coord_t*)malloc(max_nodes_cap * sizeof(frs_coord_t));
    dist    = (uint64_t*)malloc(max_nodes_cap * sizeof(uint64_t));
    parent  = (int32_t*)malloc(max_nodes_cap * sizeof(int32_t));
    visited = (uint8_t*)malloc(max_nodes_cap * sizeof(uint8_t));
    rev     = (uint32_t*)malloc(max_nodes_cap * sizeof(uint32_t));
    if (nodes == NULL || dist == NULL || parent == NULL || visited == NULL || rev == NULL) {
      free(nodes);
      free(dist);
      free(parent);
      free(visited);
      free(rev);
      return (int32_t)FRS_ERR_NO_MEMORY;
    }
    heap_nodes = 1;
  }

  if (max_edges_cap > FRS_WGRAPH_STACK_EDGES) {
    portals = (frs_active_portal_t*)malloc(max_edges_cap * sizeof(frs_active_portal_t));
    if (portals == NULL) {
      if (heap_nodes) {
        free(nodes);
        free(dist);
        free(parent);
        free(visited);
        free(rev);
      }
      return (int32_t)FRS_ERR_NO_MEMORY;
    }
    heap_edges = 1;
  }

  /* Build deterministic unique node table: 0 = start, 1 = goal, then allowed portal endpoints */
  uint32_t node_count   = 0u;
  uint32_t active_count = 0u;
  (void)add_unique_node(nodes, &node_count, start); /* idx 0 */
  (void)add_unique_node(nodes, &node_count, goal);  /* idx 1 */

  for (uint32_t i = 0u; i < g->edge_count; ++i) {
    const frs_portal_edge_t* e = &g->edges[i];
    if (!frs_wgraph_portal_allowed(e, agility_lvl, magic_lvl, varstore)) {
      continue;
    }
    int32_t src_idx = -1;
    if (!portal_is_global_teleport(e)) {
      src_idx = (int32_t)add_unique_node(nodes, &node_count, e->src);
    }
    int32_t dst_idx = (int32_t)add_unique_node(nodes, &node_count, e->dst);
    portals[active_count].src_node  = src_idx;
    portals[active_count].dst_node  = dst_idx;
    portals[active_count].tick_cost = (uint64_t)e->tick_cost;
    active_count++;
  }

  const uint64_t kInf = UINT64_MAX / 4u;
  for (uint32_t i = 0u; i < node_count; ++i) {
    dist[i]    = kInf;
    parent[i]  = -1;
    visited[i] = 0u;
  }
  dist[0] = 0u;

  int32_t status_err = 0;

  /* Deterministic dense Dijkstra (tie-break: lowest node index) */
  for (uint32_t iter = 0u; iter < node_count; ++iter) {
    uint64_t best_d = kInf;
    int32_t  u      = -1;
    for (uint32_t i = 0u; i < node_count; ++i) {
      if (visited[i] == 0u && dist[i] < best_d) {
        best_d = dist[i];
        u = (int32_t)i;
      }
    }
    if (u < 0 || u == 1) {
      break;
    }
    visited[u] = 1u;

    /* 1. Relax same-plane walking edges u -> v */
    for (uint32_t v = 0u; v < node_count; ++v) {
      if (visited[v] != 0u || (int32_t)v == u) {
        continue;
      }
      if (nodes[u].plane != nodes[v].plane) {
        continue;
      }
      /* Admissible lower bound check: BFS steps >= Chebyshev distance always */
      uint64_t lb = chebyshev_ticks(nodes[u], nodes[v], running);
      if (best_d + lb >= dist[v]) {
        continue;
      }
      uint64_t w_ticks = 0u;
      int rc = compute_walk_ticks(colmap, origin_x, origin_y,
                                  nodes[u], nodes[v], running, &w_ticks);
      if (rc < 0) {
        status_err = (int32_t)FRS_ERR_NO_MEMORY;
        break;
      }
      if (rc == 0) {
        continue;
      }
      uint64_t cand = best_d + w_ticks;
      if (cand < dist[v]) {
        dist[v]   = cand;
        parent[v] = u;
      }
    }
    if (status_err != 0) {
      break;
    }

    /* 2. Relax allowed portal/teleport/shortcut edges from u */
    for (uint32_t e = 0u; e < active_count; ++e) {
      int32_t src_idx = portals[e].src_node;
      if (src_idx != -1 && src_idx != u) {
        continue;
      }
      int32_t dst_idx = portals[e].dst_node;
      if (dst_idx == u || visited[dst_idx] != 0u) {
        continue;
      }
      uint64_t cand = best_d + portals[e].tick_cost;
      if (cand < dist[dst_idx]) {
        dist[dst_idx]   = cand;
        parent[dst_idx] = u;
      }
    }
  }

  int32_t result = 0;
  if (status_err != 0) {
    result = status_err;
  } else if (dist[1] >= kInf) {
    if (out_total_ticks != NULL) {
      *out_total_ticks = 0u;
    }
    result = 0;
  } else {
    if (out_total_ticks != NULL) {
      *out_total_ticks = (dist[1] > (uint64_t)UINT32_MAX) ? UINT32_MAX : (uint32_t)dist[1];
    }
    /* Reconstruct reverse path goal(1) -> ... -> start(0) */
    uint32_t path_len = 0u;
    int32_t cur = 1;
    while (cur >= 0 && path_len < node_count) {
      rev[path_len++] = (uint32_t)cur;
      if (cur == 0) {
        break;
      }
      cur = parent[cur];
    }

    if (max_waypoints == 0 && out_waypoints == NULL) {
      result = (int32_t)path_len;
    } else {
      int32_t emit = ((int32_t)path_len < max_waypoints) ? (int32_t)path_len : max_waypoints;
      for (int32_t i = 0; i < emit; ++i) {
        out_waypoints[i] = nodes[rev[path_len - 1u - (uint32_t)i]];
      }
      result = emit;
    }
  }

  if (heap_nodes) {
    free(nodes);
    free(dist);
    free(parent);
    free(visited);
    free(rev);
  }
  if (heap_edges) {
    free(portals);
  }
  return result;
}
