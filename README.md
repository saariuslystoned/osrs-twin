# freerunescape

Clean-room open-source specifications, binary format decoders, accelerated headless simulation, and compliant developer/copilot tooling for the RuneScape ecosystem.

> **Status:** Initial repository scaffold. Clean-room modules will be promoted here once individually audited.

## Clean-Room & Compliance Boundary

- **100% original clean-room code and specifications** (Apache-2.0).
- **Zero proprietary assets:** no game caches (`.dat2`, `.idx*`, `.jcache`), no shipped binaries (`.app`, `.apk`, `.so`, `.dylib`, `.jar`), no decompiled vendor source, and no credentials or tokens.
- **Strictly compliant:** read-only observation, offline public-archive decoding, accelerated local simulation, and upstream open-source contributions only. No live-server automation/macroing or auth/anti-cheat bypass.

## Planned Layout

| Directory | Purpose |
| --- | --- |
| `spec/` | Clean-room VM, collision, graphics HAL, and wire-format specifications |
| `decoders/` | Clean-room JS5, CS2, config, interface, model, and map decoders |
| `sim/` | Deterministic accelerated headless 600 ms tick / pathfinding / combat simulator |
| `tools/` | Read-only telemetry bridges, parity verifiers, and public-API copilot / MCP tools |
| `tests/` | Offline synthetic unit and parity test suites (`mock_mode=1` first) |
| `docs/` | Architecture guides, benchmarks, and upstream contribution notes |
| `scripts/` | Automated CI clean-room audit (`scripts/clean-room-audit.sh`) |

## Verification

```bash
bash scripts/clean-room-audit.sh
```
