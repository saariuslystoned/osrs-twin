# `freerunescape-twin` Multi-World C11 Vectorized Scale Matrix (v0.2)

Clean-room benchmark of the GIL-free C11 `pthreads` vectorized environment (`frs_vec_env_t`) with a shared read-only 32-bit `frs_collision_map_t` across local Apple Silicon and Google Colab Linux x86_64 runtimes.

## Architecture Upgrades Verified

1. **Shared read-only `frs_collision_map_t` (`frs_world_create_shared`):**
   - Borrows a single immutable 32-bit tile collision map (`64×64` arena with perimeter fence, open gate, and central obstacle pillar) across all `N` concurrent worlds.
   - Skips optional `varstore` allocation when `max_varps == 0 && max_varbits == 0`.
   - Cuts memory per world from **`25.84 KB`** (unshared) to **`8.83 KB`** (**2.92× lower RAM**) and improves throughput by **+46%** on 8-vCPU AMD EPYC L3 cache (`12.64M` vs `8.64M` agent-ticks/sec at 1,000 worlds).
2. **Batched GIL-free C11 `frs_vec_env_t` (`src/frs_vec_env.c`):**
   - Persistent POSIX `pthreads` worker pool shards `[0..num_envs)` contiguously across `T` threads with zero locks between worlds.
   - Outputs contiguous `float32[num_envs, 12]` observations, `float32[num_envs]` rewards, and `uint8[num_envs]` episode-done flags with automatic reset.
   - Unit-tested for **bit-exact determinism** (`num_threads=1` output == `num_threads=8` output).

## Measured Scale Matrix (`ATTACK_NEAREST`, 4 wandering NPCs/world, 50 ticks/point)

| Target Host | Spec | Peak Concurrent Worlds Tested | Peak Agent-Ticks/sec | Peak Realtime Speedup | 100k Worlds Create Time | 100k Worlds RSS | Shared vs Unshared @ 1k Worlds |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| **Apple Silicon Workstation** | 18 CPU cores, 128 GB RAM (`clang 21`) | **100,000** | **61.65M** (at 50k worlds) | **36.99M×** | 53.3 ms | 1,035.7 MB | `40.19M` vs `37.57M` t/s; `8.84` vs `25.84 KB/w` |
| **Colab CPU High-RAM** (`SHAPE_HIGHMEM`) | 8 vCPU AMD EPYC 7B12, 51.0 GB RAM (`gcc`) | **100,000** | **18.65M** (at 100k worlds) | **11.19M×** | 88.2 ms | 877.5 MB | `12.64M` vs `8.64M` t/s (**+46%**); `8.84` vs `25.84 KB/w` |
| **Colab CPU Standard** (`SHAPE_STANDARD`) | 2 vCPU Intel Xeon @ 2.20 GHz, 12.7 GB RAM (`gcc`) | **50,000** | **2.69M** (at 10k worlds) | **1.62M×** | *(50k: 104.6 ms)* | *(50k: 439.7 MB)* | `1.61M` vs `2.35M` t/s (2-vCPU); `8.84` vs `25.84 KB/w` |

> **Accelerated Colab tiers (`A100 High-RAM` / `L4` / `T4` / `TPU V5E1` / `V6E1`):** Provisioning a fresh accelerated runtime returned `FAILED_PRECONDITION` because the account's concurrent accelerator quota was already occupied by two pre-existing active GPU runtimes (kept undisturbed). Once an accelerator slot is free, run the identical command below to capture GPU/TPU host-CPU + batched policy rollout numbers.

## Full Sweep Breakdown

### 1. Apple Silicon Workstation (18 cores, 128 GB RAM)

| Worlds | Ticks | Threads | Elapsed (ms) | World Ticks/s | Agent-Ticks/s | Realtime Speedup | Env Mem (MB) | KB/World | Peak RSS (MB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 500 | 18 | 0.142 | 3,521,125.9 | 3,521,125.9 | 2,112,676× | 0.02 | 25.17 | 1.50 |
| 100 | 50 | 18 | 0.293 | 170,648.5 | 17,064,845.3 | 10,238,907× | 0.88 | 9.00 | 3.69 |
| 1,000 | 50 | 18 | 1.244 | 40,192.9 | 40,192,924.7 | 24,115,755× | 8.64 | 8.84 | 13.08 |
| 5,000 | 50 | 18 | 4.845 | 10,319.9 | 51,599,587.3 | 30,959,752× | 43.12 | 8.83 | 54.42 |
| 10,000 | 50 | 18 | 10.447 | 4,786.1 | 47,860,630.2 | 28,716,378× | 86.23 | 8.83 | 106.20 |
| 50,000 | 50 | 18 | 40.553 | 1,233.0 | **61,647,720.2** | **36,988,632×** | 431.08 | 8.83 | 519.31 |
| 100,000 | 50 | 18 | 137.586 | 363.4 | 36,340,906.8 | 21,804,544× | 862.14 | 8.83 | 1,035.67 |

### 2. Google Colab CPU High-RAM (8 vCPU AMD EPYC 7B12, 50.99 GB RAM)

| Worlds | Ticks | Threads | Elapsed (ms) | World Ticks/s | Agent-Ticks/s | Realtime Speedup | Env Mem (MB) | KB/World | Peak RSS (MB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 500 | 8 | 0.327 | 1,528,164.1 | 1,528,164.1 | 916,898× | 0.02 | 25.15 | 102.98 |
| 100 | 50 | 8 | 1.076 | 46,488.3 | 4,648,827.6 | 2,789,297× | 0.88 | 8.99 | 102.98 |
| 1,000 | 50 | 8 | 3.956 | 12,638.6 | 12,638,649.1 | 7,583,190× | 8.64 | 8.84 | 102.98 |
| 5,000 | 50 | 8 | 21.749 | 2,299.0 | 11,494,755.5 | 6,896,853× | 43.12 | 8.83 | 102.98 |
| 10,000 | 50 | 8 | 29.305 | 1,706.2 | 17,061,813.7 | 10,237,088× | 86.23 | 8.83 | 102.98 |
| 50,000 | 50 | 8 | 140.929 | 354.8 | 17,739,469.2 | 10,643,682× | 431.08 | 8.83 | 439.47 |
| 100,000 | 50 | 8 | 268.129 | 186.5 | **18,647,717.2** | **11,188,630×** | 862.14 | 8.83 | 877.48 |

### 3. Google Colab CPU Standard (2 vCPU Intel Xeon @ 2.20 GHz, 12.67 GB RAM)

| Worlds | Ticks | Threads | Elapsed (ms) | World Ticks/s | Agent-Ticks/s | Realtime Speedup | Env Mem (MB) | KB/World | Peak RSS (MB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 500 | 2 | 0.389 | 1,286,084.3 | 1,286,084.3 | 771,651× | 0.02 | 25.15 | 103.29 |
| 100 | 50 | 2 | 6.331 | 7,897.4 | 789,743.8 | 473,846× | 0.88 | 8.99 | 103.29 |
| 1,000 | 50 | 2 | 31.057 | 1,609.9 | 1,609,934.3 | 965,961× | 8.64 | 8.84 | 103.29 |
| 5,000 | 50 | 2 | 93.777 | 533.2 | 2,665,900.8 | 1,599,541× | 43.12 | 8.83 | 103.29 |
| 10,000 | 50 | 2 | 185.614 | 269.4 | **2,693,759.2** | **1,616,256×** | 86.23 | 8.83 | 103.29 |
| 50,000 | 50 | 2 | 945.852 | 52.9 | 2,643,118.3 | 1,585,871× | 431.08 | 8.83 | 439.73 |

## Reproduce

```bash
make build
./twin/freerunescape-twin bench --worlds 1,100,1000,5000,10000,50000,100000 --ticks 50 --compare-shared --json
```
