# Clean-Room Binary Decoders (`decoders/`)

Pure Python 3 standard-library binary codecs for JS5 containers, `SQLCache`
envelopes, and Archives `2`, `3`, `5`, `7`, and `12`.

All modules default to offline `mock_mode=1` synthetic fixtures with zero
network access and zero proprietary cache dependencies. Optional local OpenRS2
disk stores may be supplied explicitly via `--openrs2 /tmp/...` CLI flags.

## Modules

| Module | Scope | Summary |
| --- | --- | --- |
| `decoders/js5_cs2.py` | JS5 + `SQLCache` + CS2 | JS5 container encode/decode (none, headerless `BZh1` BZIP2, GZIP, revision trailer, CRC32), `SQLCache` SQLite envelope (`application_id = 0x656e7552`, `user_version = 2`, `ZLB\x01` zlib BLOB wrapper), Index 255 master/ref-table decode, and CS2 16-byte/12-byte wire bytecode codec (`{21,38,39,62,63}` -> `uint8`, `3` -> `string`, `61` -> `int64`, `<100` -> `int32`, `>=100` -> `uint8`) |
| `decoders/openrs2_io.py` | Shared I/O | Full JS5 reference tables (DJB2 name hashes + per-group file IDs), multi-file group split/pack, 32-round XTEA, big-endian `ByteReader`, `DiskStoreReader`, and opt-in public cookie-free `OpenRS2Client` |
| `decoders/config_decoder.py` | Archive 2 (Configs) | 41-group subtype registry + binary decoders/encoders for `loc`, `enum`, `npc`, `item`, `param`, `varbit`, `varp`, `struct`, `dbrow`, `dbtable`, and DBTable `0` `QuestConfig` projection |
| `decoders/interface_decoder.py` | Archive 3 (Interfaces) | `If3` + legacy `If1` widget binary decoders/encoders, multi-file group split, and CS2 hook + transmit-trigger cross-link extraction |
| `decoders/map_decoder.py` | Archive 5 (Maps) | 4x64x64 terrain (`u8`/`u16` auto), delta-encoded map location placements, bridge plane-shifting, and canonical 32-bit tile collision flag derivation matching `include/freerunescape.h` (plus 16.16 DDA LoS/LoW and OSRS BFS) |
| `decoders/model_decoder.py` | Archive 7 (3D Models) | Binary decoders/encoders for `legacy`, `new_v1` (`0xFFFF`), `extended_v2` (`0xFFFE`), and `skeletal_v3` (`0xFFFD`), Jagex 16-bit HSL-to-RGB conversion, bounds, and Wavefront OBJ export |
| `decoders/cs2_indexer.py` | Archive 12 (CS2 Index) | Batch Archive 12 decoder and SQLite cross-reference indexer (`scripts`, `varbit_refs`, `varp_refs`, `widget_refs`, `script_calls`, `opcode_hist`) |
| `decoders/cs2_decompiler.py` | Archive 12 (Decompiler) | BasicBlock CFG builder, 3-stack (`int`/`obj`/`long`) symbolic decompiler, typed IR, pseudocode renderer, and quest/UI/GE varbit state-machine graph extractor |

## Usage

All commands below run 100% offline in `mock_mode=1` by default:

```bash
# Unified package self-test (called by twin/freerunescape-twin self-test)
python3 -c 'from decoders import run_decoders_self_test; r = run_decoders_self_test(); assert r["pass"], r; print(r)'

# Offline unit test suite
python3 -m unittest discover -s decoders/tests -p 'test_*.py' -v

# Individual module offline mock checks
python3 -m decoders.js5_cs2
python3 -m decoders.config_decoder
python3 -m decoders.interface_decoder
python3 -m decoders.map_decoder
python3 -m decoders.model_decoder
python3 -m decoders.cs2_indexer
python3 -m decoders.cs2_decompiler

# Optional local OpenRS2 disk store inspection (explicit opt-in)
python3 -m decoders.interface_decoder --smoke --openrs2 /tmp/freerunescape-runs/openrs2/cache_2777
python3 -m decoders.model_decoder --smoke --openrs2 /tmp/freerunescape-runs/openrs2/cache_2777 --limit 200
```

## Clean-Room Boundary

- Zero external dependencies (Python 3 stdlib only).
- Zero proprietary binaries, caches, or SQLite artifacts stored in the repository.
- All unit tests use in-memory buffers or `tempfile.TemporaryDirectory` fixtures.
