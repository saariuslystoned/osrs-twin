# CS2 Stack Virtual Machine & JS5 / SQLCache Specification

Clean-room behavioral specification paired with [`../include/freerunescape.h`](../include/freerunescape.h) (`FRS_CS2_*` VM limits) and `decoders/`.

## Part I — SQLite `SQLCache` (`.jcache`), JS5 Wire Containers & Bytecode Layout

Clean-room specification combining function-level static analysis of `osclient` (`SQLCache` + `Js5LocalCache`) with empirical verification against public cookie-free OpenRS2 cache `2777` (OSRS build `243`).

## 1. `SQLCache` Architecture (Per-Archive SQLite `.jcache`)

### 1.1 File Layout & Localization (`fn_100d4af90`, `0x100d4af90`)
- Each JS5 archive index `N` is stored in its own SQLite database file formatted as **`<cache_root>[/translate/<lang>]/js5-<N>.jcache`** (`"%sjs5-%d.jcache"`).
- When the archive descriptor's localization flag (`*(archive_desc + 0x0d) == 1`) is set and the active client language is non-default, `fn_100d4af90` routes the database into `translate/<lang>/` and creates missing parent directories.

### 1.2 Database Initialization, Magic IDs & PRAGMAs (`fn_100d514e0`, `0x100d514e0`)
1. Checks whether the target file already exists via `stat`.
2. Opens the database with `sqlite3_open_v2(path, &db, 6 /* SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE */, NULL)` (`0x100dde4a0`).
3. Executes DDL:
   ```sql
   CREATE TABLE IF NOT EXISTS cache (
       KEY     INTEGER PRIMARY KEY,
       DATA    BLOB,
       VERSION INTEGER,
       CRC     INTEGER
   );
   CREATE TABLE IF NOT EXISTS cache_index (
       KEY     INTEGER PRIMARY KEY,
       DATA    BLOB,
       VERSION INTEGER,
       CRC     INTEGER
   );
   ```
4. Applies performance PRAGMAs tuned for disposable/re-downloadable game assets:
   ```sql
   PRAGMA page_size;
   PRAGMA page_count;
   PRAGMA freelist_count;
   PRAGMA temp_store=MEMORY;
   PRAGMA journal_mode=OFF;
   PRAGMA synchronous=OFF;
   PRAGMA auto_vacuum=NONE;
   ```
5. **SQLite Header Identification**:
   - On **new** databases, writes:
     - `PRAGMA application_id = 0x656e7552` — **`"Rune"`** in little-endian ASCII (`52 75 6e 65`)!
     - `PRAGMA user_version = 2`
   - On **existing** databases, queries `PRAGMA application_id; PRAGMA user_version;` through callback `0x100d52860` to validate cache schema compatibility.

### 1.3 Archive/Group Lookup & Prepared Statement Cache (`0x100d4ba40`, `0x100d521e0`, `0x100d52f50`)

Each open `SQLCache` archive handle caches compiled `sqlite3_stmt*` handles (prepared with `SQLITE_PREPARE_PERSISTENT` / flags `0x80` via `0x100ddb6a0`):

| Operation | `group_id` Sentinel | Exact Prepared SQL | Handle Offset |
|---|---|---|---|
| Read reference table | `group_id == -1` | `SELECT DATA,VERSION,CRC FROM cache_index WHERE KEY = 1` | `cache_index` |
| Read group payload | `group_id >= 0` | `SELECT DATA,VERSION,CRC FROM cache WHERE KEY = ?` | `cache` |
| Enumerate inventory | all groups | `SELECT KEY, CRC, VERSION FROM cache` / `SELECT DATA,VERSION,CRC,KEY FROM cache` | startup scan |
| Write reference table (`fn_100d521e0`) | `group_id == -1` | `INSERT OR REPLACE INTO cache_index(KEY,DATA,VERSION,CRC) VALUES(1,?,?,?)` | `db + 0x198` |
| Write group payload (`fn_100d521e0`) | `group_id >= 0` | `INSERT OR REPLACE INTO cache(KEY,DATA,VERSION,CRC) VALUES(?,?,?,?);` | `db + 0x190` |
| Delete reference table (`fn_100d52f50`) | `group_id == -1` | `DELETE FROM cache_index WHERE KEY = 1` | `db + 0x1c0` |
| Delete group payload (`fn_100d52f50`) | `group_id >= 0` | `DELETE FROM cache WHERE KEY = ?` | `db + 0x1b8` |
| Compaction | maintenance | `VACUUM; PRAGMA page_count;` | on-demand |

### 1.4 On-Disk SQLite BLOB Envelope (`ZLB\x01`, `fn_100d521e0`)

Decompilation of `fn_100d521e0` reveals a second, storage-layer compression envelope wrapped around BLOBs written when `compress_flag == 1`:

```text
+0x00  4 bytes   Magic: 0x5A 0x4C 0x42 0x01 ("ZLB\x01", read from 0x101086100)
+0x04  4 bytes   uncompressed_len (uint32, big-endian / bswap32)
+0x08  N bytes   Standard RFC 1950 zlib stream produced by compress()
```

When `compress_flag == 0`, the raw JS5 container bytes are bound directly into `DATA`.

### 1.5 Corruption Detection, Worker Pool & Legacy Fallback
- **Corruption Bitmask (`0x05420800`)**: Checked after SQLite open/prepare/step calls in `fn_100d514e0`, `fn_100d521e0`, and `fn_100d52f50`. Sets bits `{11, 17, 22, 24, 26}` = `SQLITE_CORRUPT (11)`, `SQLITE_SCHEMA (17)`, `SQLITE_NOLFS (22)`, `SQLITE_FORMAT (24)`, `SQLITE_NOTADB (26)` -> marks `*(db + 0x20) = 1` to trigger cache invalidation/re-fetch.
- **Worker Threads (`fn_100d654b0`)**: Spawns pool threads named `"SQLCache-%d"` with dedicated thread-local block allocators (`4 B`–`131,072 B`).
- **Secondary Key-Value `.jcache` (`fn_100dc8460`)**: General-purpose string-keyed SQLite store (`CREATE TABLE IF NOT EXISTS cache(KEY STRING PRIMARY KEY UNIQUE, DATA BLOB)` and named `TEXT` tables with `PRAGMA user_version=%u` migration support).
- **Legacy Flat-File Fallback (`fn_100adc980`, `fn_100ae93c0`)**: Retains `Js5LocalCache` thread and `main_file_cache.dat2` + 26 (`0x1a`) `.idx` file-descriptor slots (`lseek`/`write` block I/O) for classic cache migration/compatibility.

---

## 2. Public JS5 Container & Reference Table Wire Format

Implemented in [`decoders/`](js5_cs2.py):

```text
Offset  Size      Field
0       1 byte    compression_type (0 = none, 1 = BZIP2 headerless, 2 = GZIP)
1       4 bytes   compressed_len (uint32 BE)
5       4 bytes   uncompressed_len (uint32 BE)  [present ONLY when compression_type in {1, 2}]
5 or 9  clen B    payload (type 1 omits the 4-byte "BZh1" BZIP2 magic prefix)
end     0 or 2 B  optional revision trailer (uint16 BE; excluded from JS5 CRC32)
```

### Live Public OpenRS2 Verification (Cache `2777`, OSRS Build `243`)
- **Master Index (`255/255`)**: `compression=0`, `200 B` payload -> `25` `(crc32, revision)` archive entries. Archive `12` (CS2) declares `crc32 = 1967303022`, `revision = 1795531680`.
- **Archive 12 Reference Table (`255/12`)**: `compression=2` (GZIP), `114,138 B` compressed -> `308,528 B` decompressed, computed CRC32 `1967303022` **matches Master Index exactly**, `protocol = 7` (`smart32` group IDs), `flags = 0x05` (`named=True`, `has_sizes=True`), `10,284` CS2 groups (`0..10339`).

---

## 3. CS2 (`ClientScript2`) Stack-VM Bytecode Specification

CS2 scripts reside in JS5 Archive `12`, each group containing one script container.

### 3.1 Binary Layout (Classic 12-Byte vs Modern 16-Byte Footer)

Empirical decoding of live OpenRS2 build `243` scripts (`groups 1, 10, 50, 100, 200`) confirms that modern OSRS extends the classic 12-byte metadata block with 2 additional `uint16` fields for 64-bit `long` locals and arguments:

```text
[0 .. name_end]     Null-terminated script name (often empty "\0")
[code .. meta_pos]  Instruction stream (instruction_count instructions)
[meta_pos]          Metadata block:
                      classic_12 (12 B): >IHHHH   (icount, local_int, local_obj, int_args, obj_args)
                      modern_16  (16 B): >IHHHHHH (icount, local_int, local_obj, local_long, int_args, obj_args, long_args)
[switch_pos]        Switch block (size = switch_block_size bytes):
                      uint8  table_count
                      repeat table_count:
                        uint16 case_count
                        repeat case_count:
                          int32 case_value, int32 rel_branch_offset
[eof - 2]           uint16 BE switch_block_size (>= 1)
```

### 3.2 Instruction Operand Width Rules

Every instruction starts with a `uint16 BE` opcode:

| Opcode Class | Wire Operand | Examples |
|---|---|---|
| `opcode == 3` | Null-terminated `latin-1` string | `PUSH_CONST_STRING` |
| `opcode == 54` | `int64 BE` (8 bytes) | `PUSH_CONST_LONG` |
| `opcode in {21, 38, 39, 63}` or `opcode >= 100` | `uint8` (1 byte) | `RETURN (21)`, `POP_INT_DISCARD (38)`, `POP_OBJ_DISCARD (39)`, `POP_LONG_DISCARD (63)`, `CC_FIND (200)`, `ADD (4000)`, `SUB (4001)` |
| All other `opcode < 100` | `int32 BE` (4 bytes) | `PUSH_CONST_INT (0)`, `PUSH_VARBIT (25)`, `POP_VARBIT (27)`, `LOAD_INT (33)`, `INVOKE (40)`, `BRANCH* (6..10, 31..32)`, `SWITCH (60)` |

### 3.3 Branch Targets & Stack Model
- Separate typed evaluation stacks: `int` (32-bit), `obj`/`string` (reference), and `long` (64-bit).
- Branch instructions (`6, 7, 8, 9, 10, 31, 32`) and `SWITCH (60)` jump to **`target_pc = pc + 1 + rel_offset`**.
- Example live disassembly from OpenRS2 cache `2777`, Archive `12`, Group `10` (`modern_16`, `12` instructions, `locals=(3,0,0)`, `args=(3,0,0)`): checks `local_int[2] == 0x01730016` (interface `371`, child `22`), calls `CC_FIND` with `(local_int[1], local_int[0])`, and if found invokes CS2 script `242` before `RETURN`.

---

## Part II — CS2 Stack-VM Runtime Limits, Core Opcodes & Range Dispatch

Clean-room open-source behavioral specification of the native ClientScript 2 (CS2) stack virtual machine in `osclient` (Mach-O `x86_64`, UUID `7215D2F8-C98E-3A9E-AA17-1244C2FDD823`). 

## 1. Summary & Extraction Coverage

| Metric | Value |
|---|---|
| Target Binary | `osclient` (`Mach-O x86_64`, UUID `7215D2F8-C98E-3A9E-AA17-1244C2FDD823`) |
| Main Interpreter Loop | `0x1008eae30` (`fn_1008eae30`, jump table `0x1008ee358`) |
| Secondary Range Dispatcher | `0x1008ef590` (`fn_1008ef590`, 51 dispatch steps / 44 tail-call handlers + 7 inline ranges) |
| Wire Bytecode Decoder / Script Loader | `0x100924a10` (`fn_100924a10`) / `0x100924730` (`fn_100924730`) |
| Total Opcodes Cataloged | **1338** (1205 unique handler cases + 133 mirrored `IF_*` opcodes) |
| Core VM Opcodes (`0..99`) | **47** active (`0..76`; `77..99` unimplemented) |
| Static vs. Dynamic Stack-Effect Opcodes | **1207** static-delta / **131** dynamic/polymorphic |
| Dispatch Ranges Mapped | **54** contiguous/disjoint ranges (`0..13337`) |

## 2. VM Runtime State & Execution Architecture

### 2.1 Evaluation Stacks & 40-Byte Tagged Object Variants

The VM instance (`vm`, passed in `%rdi` / `%r13` to `fn_1008eae30` and all opcode handlers) maintains three independent fixed-capacity evaluation stacks, each **1,000 elements deep**:

| Stack | Element Representation | Stride | Capacity | Base Offset (`vm+`) | Stack Pointer (`vm+`) | Byte Span |
|---|---|---|---|---|---|---|
| `int` | Signed 32-bit integer (`int32`) | `4 B` | `1000` | `0x0050` | `0x0ff0` (`int32`) | `0x0fa0` (4,000 B) |
| `obj` | Tagged variant (`std::variant`-like) | `40 B` (`0x28`) | `1000` | `0x0ff8` | `0xac38` (`int32`) | `0x9c40` (40,000 B) |
| `long` | Signed 64-bit integer (`int64`) | `8 B` | `1000` | `0xac40` | `0xcb80` (`int32`) | `0x1f40` (8,000 B) |

- **Pop indexing invariant**: Before decrementing `sp`, top-of-stack sits at `base + (sp - 1) * stride` (hence disassembly accesses `0x4c + sp*4` for `int`, `0xfd0 + sp*0x28` for `obj`, `0xac38 + sp*8` for `long`).
- **40-byte `obj` variant layout**: Payload occupies bytes `+0x00..+0x1f`, discriminant tag (`uint32`) sits at `+0x20` (`0xffffffff` = valueless/uninitialized):
  - `tag = 0`: `null` (pushed by opcode `63` `PUSH_CONST_NULL`).
  - `tag = 1`: boxed `int32`.
  - `tag = 2`: 24-byte SSO string (`+0x17` stores `23 - len` when inline; MSB set marks heap-allocated pointer at `+0x00`, length at `+0x08`, `capacity | 0x8000000000000000` at `+0x10`).
  - `tag = 4`: `shared_ptr<TypedArray>` (created by `DEFINE_ARRAY (44)`, mutated by `45/46` and `8000..8029`).
  - `tag = 5`: boxed `int64`.
- **Virtual Stack Helper (`vm + 0xcb88`)**: Selected handlers (e.g., item/entity/world-map helpers) push/pop through a vtable interface embedded at `vm + 0xcb88`:
  - `+0x10`: `push_obj_string` (`obj_delta = +1`)
  - `+0x18`: `push_int32` (`int_delta = +1`)
  - `+0x28`: `pop_obj_string` (`obj_delta = -1`)
  - `+0x30`: `pop_int32` (`int_delta = -1`)

### 2.2 Local Frames, Call Stack, Limits & Active Widget Registers

| Subsystem | Exact `vm+` Offset(s) | Limit / Invariant |
|---|---|---|
| Local variable arrays | `0x0008` (`int32*`), `0x0020` (`int64*`), `0x0038` (`variant40*`) | Allocated per active script frame (`script->local_int`, `local_long`, `local_obj`). |
| Call stack | `0xcbc0` (`call_sp`), `0xcbc8` (`Frame[50]`, stride `0x60` = 96 B) | **Max depth = 50** (`0x12c0 / 0x60 = 50`). Each frame saves caller script ref, return `pc`, and local vectors. |
| Instruction budget | `0xde88` (`exec_count`, incremented every iteration) | Compared against caller-supplied budget (`%edx` to `fn_1008eae30`). Exceeding sets `vm + 0xe0d4 = 1`, captures backtrace into `vm + 0xe0f8..0xe418` if `*(vm + 0xe0d0) == 1`, and aborts. |
| Error status | `0xe0d4` (`int32`) | `0` = normal, `1` = runtime error / budget exceeded / null widget dereference, `2` = unimplemented opcode returned by `fn_1008ef590`. |
| Active widgets | `0xded8` (slot 0), `0xdee8` (slot 1), stride `16 B` (`shared_ptr`) | Indexed by `uint8` instruction operand (`0` = primary `CC_*`, `1` = secondary `.CC_*`). |
| Active ClanSettings / ClanChannel | `0xdef8`/`0xdf00` (ClanSettings), `0xdf10`/`0xdf18` (ClanChannel) | Queried by `74` (`PUSH_VARCLANSETTING`), `76` (`PUSH_VARCLAN`), and `3800..3890`. |
| Typed array length cap | Checked in `OP 44` (`cmpl $0x1389, len`) | **Max length = 5,000** (`0 <= len <= 5000`); `len >= 5001` faults. |
| `TRIGGEROP` recursion cap | `0xe0cc` checked in `fn_1008f8850` (`if (9 < depth)`) | **Max nesting = 10** (`0..9`). |

### 2.3 Wire Bytecode Format & Operand Width Rules (`fn_100924a10`)

Static analysis of the native Archive-12 bytecode decoder `fn_100924a10` (`0x100924a10`) establishes the exact wire decoding contract:

1. **Footer layout**: `osclient` unconditionally decodes the **16-byte modern footer** located at `eof - 2 - switch_block_size - 16`: `uint32 BE instruction_count` followed by six `uint16 BE` counts `(local_int, local_obj, local_long, int_args, obj_args, long_args)` unpacked via `pshufb`.
2. **Instruction stream**: Every instruction begins with a `uint16 BE` opcode `op`, followed by an operand whose wire width is decided by exact native control flow:
   - If `op < 64` and `((0xc00000c000200000 >> op) & 1) != 0` — i.e., **`op in {21, 38, 39, 62, 63}`** — read **1-byte `uint8`** (stored zero-extended in `int_operands[pc]`).
   - Else if **`op == 3`** (`PUSH_CONST_STRING`) — read **null-terminated string** (stored in `string_operands[pc]`).
   - Else if **`op == 61`** (`0x3d`, `PUSH_CONST_LONG`) — read **8-byte `int64 BE`** (stored in `long_operands[pc]`).
   - Else if **`op < 100`** — read **4-byte `int32 BE`** (stored in `int_operands[pc]`).
   - Else (**`op >= 100`**) — read **1-byte `uint8`** (stored zero-extended in `int_operands[pc]`; passed as `bool` `(operand == 1)` to `fn_1008ef590` to select primary vs. dot active widget).
3. **Branch targets**: Both conditional/unconditional branches (`6..10, 31..32, 68..73`) and `SWITCH (60)` evaluate `pc` post-increment, yielding **`target_pc = pc + 1 + rel_offset`**.

## 3. Core VM Opcodes (`0..99`, `fn_1008eae30`)

All **47 active core opcodes** decoded directly from the `0..76` (`0x00..0x4c`) jump table at `0x1008ee358`. Opcodes `4, 5, 11..20, 22..24, 26, 28..30, 41, 47, 48, 53..59, 75, 77..99` jump directly to the loop continuation (`0x1008eb970`, no-op).

| Opcode | Hex | Mnemonic | Wire Operand | Stack `(i, o, l)` | Branch / Term | Case VA | Behavioral Semantics |
|---:|---|---|---|---|---|---|---|
| 0 | `0x00` | `PUSH_CONST_INT` | `int32` | `(+1, +0, +0)` | - | `0x1008eb9d3` | Push int32 immediate operand onto int stack. |
| 1 | `0x01` | `PUSH_VARP` | `int32` | `(+1, +0, +0)` | - | `0x1008ec3c4` | Clear long-varp flag for varp[op] and push int32 player variable value. |
| 2 | `0x02` | `POP_VARP` | `int32` | `(-1, +0, +0)` | - | `0x1008ec07c` | Pop int32, clear long-varp flag, store to varp[op], and notify varp transmit listener (0x10084b410). |
| 3 | `0x03` | `PUSH_CONST_STRING` | `string` | `(+0, +1, +0)` | - | `0x1008ec525` | Copy string immediate operand (variant tag 2) onto obj stack. |
| 6 | `0x06` | `BRANCH` | `int32` | `(+0, +0, +0)` | branch, term | `0x1008ec83b` | Unconditional relative jump: pc += operand (effective target = pc + 1 + operand). |
| 7 | `0x07` | `BRANCH_NOT` | `int32` | `(-2, +0, +0)` | branch | `0x1008ec1ad` | Pop b, a (int32); branch by operand if a != b. |
| 8 | `0x08` | `BRANCH_EQUALS` | `int32` | `(-2, +0, +0)` | branch | `0x1008ec3e3` | Pop b, a (int32); branch by operand if a == b. |
| 9 | `0x09` | `BRANCH_LESS_THAN` | `int32` | `(-2, +0, +0)` | branch | `0x1008ec409` | Pop b, a (int32); branch by operand if a < b (signed). |
| 10 | `0x0a` | `BRANCH_GREATER_THAN` | `int32` | `(-2, +0, +0)` | branch | `0x1008ec6d9` | Pop b, a (int32); branch by operand if a > b (signed). |
| 21 | `0x15` | `RETURN` | `uint8` | `(+0, +0, +0)` | term | `0x1008ec5e4` | Pop call frame from 50-slot call stack (vm+0xcbc8); restore caller script/pc/locals or terminate VM if depth==0. |
| 25 | `0x19` | `PUSH_VARBIT` | `int32` | `(+1, +0, +0)` | - | `0x1008ebe93` | Resolve varbit[op] definition (0x100a398d0), extract (varp[base] >> lsb) & mask, push int32. |
| 27 | `0x1b` | `POP_VARBIT` | `int32` | `(-1, +0, +0)` | - | `0x1008ec1d3` | Pop int32 (clamped to 0 if <0 or >mask), bit-insert into varbit[op]'s backing varp. |
| 31 | `0x1f` | `BRANCH_LESS_THAN_OR_EQUALS` | `int32` | `(-2, +0, +0)` | branch | `0x1008ec04a` | Pop b, a (int32); branch by operand if a <= b (signed). |
| 32 | `0x20` | `BRANCH_GREATER_THAN_OR_EQUALS` | `int32` | `(-2, +0, +0)` | branch | `0x1008ebd3d` | Pop b, a (int32); branch by operand if a >= b (signed). |
| 33 | `0x21` | `LOAD_INT` | `int32` | `(+1, +0, +0)` | - | `0x1008ec470` | Push local int variable local_int[op] (vm+0x08) onto int stack. |
| 34 | `0x22` | `STORE_INT` | `int32` | `(-1, +0, +0)` | - | `0x1008ec49a` | Pop int32 into local int variable local_int[op] (vm+0x08). |
| 35 | `0x23` | `LOAD_OBJ` | `int32` | `(+0, +1, +0)` | - | `0x1008ec7a2` | Copy 40-byte tagged variant local_obj[op] (vm+0x38) onto obj stack. |
| 36 | `0x24` | `STORE_OBJ` | `int32` | `(+0, -1, +0)` | - | `0x1008ec6ff` | Pop 40-byte tagged variant from obj stack into local_obj[op] (vm+0x38). |
| 37 | `0x25` | `JOIN_STRING` | `int32` | `dynamic` | - | `0x1008ebafd` | Pop `operand` strings from obj stack, concatenate in stack order, push 1 string (obj_delta = 1 - operand). |
| 38 | `0x26` | `POP_INT_DISCARD` | `uint8` | `(-1, +0, +0)` | - | `0x1008ec070` | Decrement int stack pointer (vm+0xff0) by 1, discarding top int32. |
| 39 | `0x27` | `POP_OBJ_DISCARD` | `uint8` | `(+0, -1, +0)` | - | `0x1008ec84b` | Decrement obj stack pointer (vm+0xac38) by 1, discarding top obj/string. |
| 40 | `0x28` | `INVOKE` | `int32` | `dynamic` | - | `0x1008ebbcb` | Push 96-byte call frame (max depth 50), resolve script[op] via 0x100924730, allocate callee locals, pop callee arg counts from int/obj/long stacks into callee locals, jump to pc=0. |
| 42 | `0x2a` | `PUSH_VARC_INT` | `int32` | `(+1, +0, +0)` | - | `0x1008ebfa2` | Binary-search client-var (varc) table for key=op; push int32 (tag 1) or -1 if absent. |
| 43 | `0x2b` | `POP_VARC_INT` | `int32` | `(-1, +0, +0)` | - | `0x1008ebe35` | Pop int32 and upsert into varc table key=op with variant tag 1. |
| 44 | `0x2c` | `DEFINE_ARRAY` | `int32` | `(-1, +0, +0)` | - | `0x1008ec273` | Pop length (0..5000, error if >=5001). Operand encodes (local_obj_slot<<16)|type_char ('i'/'1':int=0, 's':string="", 0xcf:long, other:int=-1). Stores shared_ptr<Array> (variant tag 4) in local_obj[slot]. |
| 45 | `0x2d` | `PUSH_ARRAY` | `int32` | `dynamic` | - | `0x1008ebd63` | Pop index (int32), read typed array at local_obj[op] (tag 4), bounds-check, push element onto int (0,0,0), obj (-1,+1,0), or long (-1,0,+1) stack according to element tag. |
| 46 | `0x2e` | `POP_ARRAY` | `int32` | `dynamic` | - | `0x1008ec8d5` | Read mutable typed array at local_obj[op] (tag 4); pop index (int32) and value from int (-2,0,0), long (-1,0,-1), or obj (-1,-1,0) stack according to array element type. |
| 49 | `0x31` | `PUSH_VARC_STRING` | `int32` | `(+0, +1, +0)` | - | `0x1008ec857` | Lookup string varc key=op (0x1009281a0) and push string variant onto obj stack. |
| 50 | `0x32` | `POP_VARC_STRING` | `int32` | `(+0, -1, +0)` | - | `0x1008ebf36` | Pop string variant from obj stack and store into varc key=op (0x100928090). |
| 51 | `0x33` | `PUSH_VARC_LONG` | `int32` | `(+0, +0, +1)` | - | `0x1008ec0c0` | Binary-search varc table for key=op; push int64 (tag 5, or sign-extended int32 tag 1, else -1L) onto long stack. |
| 52 | `0x34` | `POP_VARC_LONG` | `int32` | `(+0, +0, -1)` | - | `0x1008ec4c4` | Pop int64 from long stack and upsert into varc table key=op with variant tag 5. |
| 60 | `0x3c` | `SWITCH` | `int32` | `(-1, +0, +0)` | branch, term | `0x1008ec15e` | Pop selector int32, hash-lookup in script->switch_tables[op]; if found, pc += rel_offset; else fall through. |
| 61 | `0x3d` | `PUSH_CONST_LONG` | `int64` | `(+0, +0, +1)` | - | `0x1008ec9c6` | Push int64 immediate operand (8-byte BE in wire stream, stored in script->long_operands[pc]) onto long stack. |
| 62 | `0x3e` | `POP_LONG_DISCARD` | `uint8` | `(+0, +0, -1)` | - | `0x1008ebf2a` | Decrement long stack pointer (vm+0xcb80) by 1, discarding top int64 (1-byte wire operand). |
| 63 | `0x3f` | `PUSH_CONST_NULL` | `uint8` | `(+0, +1, +0)` | - | `0x1008ec753` | Push null/empty variant (tag 0) onto obj stack (1-byte wire operand). |
| 64 | `0x40` | `PUSH_VARP_LONG` | `int32` | `(+0, +0, +1)` | - | `0x1008ec9a6` | Mark long-varp flag for varp[op] and push int64 value from long-varp array onto long stack. |
| 65 | `0x41` | `POP_VARP_LONG` | `int32` | `(+0, +0, -1)` | - | `0x1008eba95` | Pop int64, set long-varp flag, store to long-varp[op], and notify varp listener (0x10084b410). |
| 66 | `0x42` | `LOAD_LONG` | `int32` | `(+0, +0, +1)` | - | `0x1008ec5d3` | Push local int64 variable local_long[op] (vm+0x20) onto long stack. |
| 67 | `0x43` | `STORE_LONG` | `int32` | `(+0, +0, -1)` | - | `0x1008eba67` | Pop int64 into local int64 variable local_long[op] (vm+0x20). |
| 68 | `0x44` | `BRANCH_LONG_NOT` | `int32` | `(+0, +0, -2)` | branch | `0x1008eba3b` | Pop b, a (int64); branch by operand if a != b. |
| 69 | `0x45` | `BRANCH_LONG_EQUALS` | `int32` | `(+0, +0, -2)` | branch | `0x1008ebf76` | Pop b, a (int64); branch by operand if a == b. |
| 70 | `0x46` | `BRANCH_LONG_LESS_THAN` | `int32` | `(+0, +0, -2)` | branch | `0x1008ec398` | Pop b, a (int64); branch by operand if a < b (signed). |
| 71 | `0x47` | `BRANCH_LONG_GREATER_THAN` | `int32` | `(+0, +0, -2)` | branch | `0x1008ec814` | Pop b, a (int64); branch by operand if a > b (signed). |
| 72 | `0x48` | `BRANCH_LONG_LESS_THAN_OR_EQUALS` | `int32` | `(+0, +0, -2)` | branch | `0x1008eba0f` | Pop b, a (int64); branch by operand if a <= b (signed). |
| 73 | `0x49` | `BRANCH_LONG_GREATER_THAN_OR_EQUALS` | `int32` | `(+0, +0, -2)` | branch | `0x1008ebad1` | Pop b, a (int64); branch by operand if a >= b (signed). |
| 74 | `0x4a` | `PUSH_VARCLANSETTING` | `int32` | `(+1, +0, +0)` | - | `0x1008ec42f` | Lookup active ClanSettings (vm+0xdf00) var map for key=op; push int32 (or -1 if absent). |
| 76 | `0x4c` | `PUSH_VARCLAN` | `int32` | `(+1, +0, +0)` | - | `0x1008ec59c` | Lookup active ClanChannel var map for key=op; push int32 (or -1 if absent). |

## 4. Secondary Opcode Range Dispatch Map (`fn_1008ef590`)

When `op > 99` (`cmpl $0x63, %esi; jg`), `fn_1008eae30` calls `fn_1008ef590(vm, op, operand == 1)`. Before entering the range chain, `fn_1008ef590` applies the **`IF_*` component-addressing remap**:

- `is_if_variant = (2000 <= op < 3000) && !(2500 <= op < 2900)` — i.e., **`op in [2000..2499] U [2900..2999]`**.
- When `is_if_variant == 1`, `effective_op = op - 1000` (mapping `2000..2499 -> 1000..1499` and `2900..2999 -> 1900..1999`). Every handler in those ranges pops **one extra `int32` (`component_id`, `int_delta -= 1`)** and resolves the widget via `(component_id >> 16, component_id & 0xffff)` instead of reading `vm + 0xded8 + (operand << 4)`.
- Return status from `fn_1008ef590`: `1` = continue execution, `0` = stop script cleanly / error already recorded, `2` = unimplemented opcode (main loop sets `vm + 0xe0d4 = 2` and aborts).

| Opcode Range | Handler VA | Dispatch Mode | Active Cases | Semantic Family | Notes |
|---|---|---|---:|---|---|
| `0..99` | `0x1008eae30` | `main_loop` | 47 | `core_vm` | 47 active core opcodes in jump table 0x1008ee358 (0..76); 77..99 unimplemented. |
| `100..999` | `0x1008f3920` | `tail_call` | 31 | `widget_lifecycle_and_find` | CC_CREATE/DELETE/FIND, IF_FIND, sub-widget allocation/lookup (100..222). |
| `1000..1099` | `0x1008ef590` | `inline_jt_0x1008f38f8` | 5 | `cc_widget_layout` | Widget position/size/hide/noclickthrough (1000..1006); mirrored by 2000..2099 (IF_*). |
| `1100..1199` | `0x1008ef590` | `inline_jt_0x1008f381c` | 55 | `cc_widget_visuals` | Widget scroll, color, alpha, graphic, model, text, font, outline, drag, render flags (1100..1154); mirrored by 2100..2199 (IF_*). |
| `1200..1299` | `0x1008ef590` | `inline_jt_0x1008f37dc` | 12 | `cc_widget_object_model` | Widget item/NPC/player/wearable model display (1200..1215); mirrored by 2200..2299 (IF_*). |
| `1300..1399` | `0x1008ef590` | `inline_jt_0x1008f36fc` | 19 | `cc_widget_ops_and_keys` | Widget context ops, opbase, target verb, key bindings (1300..1355); mirrored by 2300..2399 (IF_*). |
| `1400..1499` | `0x1008f6610` | `tail_call` | 39 | `cc_widget_event_hooks` | Widget CS2 callback hook setters (1400..1439, dynamic signature-driven pop); mirrored by 2400..2499 (IF_*). |
| `1500..1599` | `0x1008f7440` | `tail_call` | 7 | `cc_widget_layout_getters` | CC_GETX/Y/WIDTH/HEIGHT/HIDE/LAYER/ID (1500..1506). |
| `1600..1699` | `0x1008f7620` | `tail_call` | 35 | `cc_widget_visual_getters` | CC_GETSCROLL/TEXT/COLOR/GRAPHIC/MODEL/TRANS/FONT/ITEM/etc. (1600..1634). |
| `1700..1799` | `0x1008f7e20` | `tail_call` | 8 | `cc_widget_inv_and_params` | CC_GETINVOBJECT/COUNT/ID/PARAM/SETPARAM (1700..1709). |
| `1800..1899` | `0x1008f82c0` | `tail_call` | 6 | `cc_widget_ops_getters` | CC_GETTARGETMASK/OP/OPBASE/SUBOP (1800..1828). |
| `1900..1999` | `0x1008f8850` | `tail_call` | 3 | `cc_widget_trigger_and_resume` | CC_RESUME_PAUSEBUTTON / CC_TRIGGEROP (1927..1929); mirrored by 2900..2999 (IF_*). |
| `2000..2499` | `0x1008ef590` | `remapped_minus_1000` | 130 | `if_widget_mutators_mirrored` | IF_* counterparts of 1000..1499: dispatcher sets is_if_variant=1, subtracts 1000, pops component_id (int_delta - 1) before delegating. |
| `2500..2599` | `0x1008fa1e0` | `tail_call` | 7 | `if_widget_layout_getters` | IF_GETX/Y/WIDTH/HEIGHT/HIDE/LAYER/ID (2500..2506). |
| `2600..2699` | `0x1008fa450` | `tail_call` | 35 | `if_widget_visual_getters` | IF_GETSCROLL/TEXT/COLOR/GRAPHIC/MODEL/TRANS/FONT/etc. (2600..2634). |
| `2700..2799` | `0x1008fad10` | `tail_call` | 7 | `if_widget_inv_and_params` | IF_GETINVOBJECT/COUNT/ID/PARAM/SETPARAM (2700..2709). |
| `2800..2899` | `0x1008fb320` | `tail_call` | 3 | `if_widget_ops_getters` | IF_GETTARGETMASK/OP/OPBASE (2800..2802). |
| `2900..2999` | `0x1008f8850` | `remapped_minus_1000` | 3 | `if_widget_trigger_and_resume` | IF_* counterparts of 1927..1929 (2927..2929), pops extra component_id. |
| `3100..3199` | `0x1008fb880` | `tail_call` | 92 | `client_and_game_actions` | MES, ANIM, IF_CLOSE, RESUME_COUNTDIALOG, URL, mobile/settings/client state (3100..3198). |
| `3200..3299` | `0x1008fe6e0` | `tail_call` | 29 | `audio_and_sound` | SOUND_SYNTH, SOUND_SONG, SOUND_JINGLE, volume/area audio controls (3200..3229). |
| `3300..3399` | `0x1008ff590` | `tail_call` | 34 | `player_stats_and_inventory` | CLIENTCLOCK, INV_GETOBJ/GETNUM/TOTAL/SIZE, STAT/STAT_BASE/XP, COORD/COORDX/Y/Z, ENERGY/WEIGHT (3300..3339). |
| `3400..3499` | `0x100900340` | `tail_call` | 3 | `enum_lookup` | ENUM_STRING (3400), ENUM (3408, polymorphic), ENUM_GETOUTPUTCOUNT (3411). |
| `3500..3599` | `0x1008f2f31` | `inline_dispatcher` | 3 | `keyboard_input` | KEYHELD (3500), KEYPRESSED (3501), KEYRELEASED (3502). |
| `3600..3699` | `0x100900960` | `tail_call` | 57 | `friends_ignore_and_fc` | Friend list, ignore list, Friends Chat (legacy clan chat) queries & actions (3600..3657). |
| `3700..3799` | `0x100902150` | `tail_call` | 3 | `legacy_social_stubs` | Stubbed client-side social checks (3700..3702, return 0). |
| `3800..3899` | `0x1009021c0` | `tail_call` | 35 | `clan_system` | Modern ClanSettings (3800..3829) and ClanChannel (3850..3890) queries & rank ops. |
| `3900..3999` | `0x100902fb0` | `tail_call` | 26 | `grand_exchange_and_trading_post` | STOCKMARKET / TRADINGPOST offer queries, search, and sorting (3903..3939). |
| `4000..4099` | `0x1009041b0` | `tail_call` | 57 | `math_int_and_long` | 32-bit int arithmetic/bitwise/trig (4000..4036) and 64-bit long arithmetic/bitwise/pack-unpack (4037..4065). |
| `4100..4199` | `0x100905370` | `tail_call` | 28 | `string_and_text` | String concatenation, formatting, case, char tests, substring, indexOf, removeTags, long-to-string (4100..4128, 4105 unimplemented). |
| `4200..4299` | `0x1008bb4d0` | `tail_call` | 30 | `item_obj_config` | OC_NAME/OP/IOP/COST/STACKABLE/CERT/UNCERT/MEMBERS/PLACEHOLDER/FIND/SEARCH (4200..4255). |
| `5000..5099` | `0x1008bc7d0` | `tail_call` | 22 | `chat_and_public_history` | CHAT_GETFILTER, CHAT_SENDABUSEREPORT, CHAT_GETHISTORY, CHAT_SETFILTER, CHAT_PLAYERNAME (5000..5031). |
| `5100..5199` | `0x1008c0280` | `tail_call` | 9 | `urls_and_platform_browser` | External URL open / platform web routing (5100..5108). |
| `5300..5399` | `0x1008c10e0` | `tail_call` | 10 | `window_and_viewport` | GETWINDOWMODE, SETWINDOWMODE, GETDEFAULTWINDOWMODE, viewport/aspect queries (5306..5352). |
| `5500..5599` | `0x1008c2560` | `tail_call` | 5 | `camera_control` | CAM_FORCEANGLE, CAM_GETANGLE_XA/YA, CAM_SETFOLLOWHEIGHT, CAM_GETFOLLOWHEIGHT (5504..5531). |
| `5600..5699` | `0x1008c27a0` | `tail_call` | 4 | `login_and_logout` | LOGOUT, login screen state transitions (5630..5633). |
| `6200..6299` | `0x1008c2a40` | `tail_call` | 14 | `viewport_and_fov` | VIEWPORT_SETFOV, VIEWPORT_SETZOOM, VIEWPORT_CLAMPFOV, VIEWPORT_GETEFFECTIVESIZE/ZOOM (6200..6232). |
| `6500..6599` | `0x1008c2fa0` | `tail_call` | 24 | `world_list_and_config_params` | WORLDLIST_FETCH/START/NEXT/SPECIFIC/SORT, NC/LC/OC/STRUCT_PARAM, FOLLOWER/WORLD flags (6500..6531). |
| `6600..6699` | `0x1008c4f80` | `tail_call` | 48 | `world_map` | WORLDMAP_* zoom, jump, map elements, labels, categories, tooltips, flashing (6600..6699). |
| `6700..6799` | `0x1008c7110` | `tail_call` | 26 | `npc_and_loc_queries` | NPC/Loc/Active entity queries, coord/name/param/model checks (6700..6765). |
| `6800..6899` | `0x1008c8620` | `tail_call` | 26 | `object_and_entity_queries` | Active obj/entity/player/ground-item inspection (6800..6863). |
| `6900..6999` | `0x1008c9ec0` | `tail_call` | 10 | `entity_ops_and_overlays` | Entity interaction / overlay / menu inspection (6900..6951). |
| `7000..7099` | `0x1008cac30` | `tail_call` | 60 | `tile_and_scene_highlights` | Scene/tile/entity highlight & visual effect controls (7000..7074). |
| `7100..7199` | `0x1008cc130` | `tail_call` | 14 | `friends_and_account_platform` | Platform/account/session utility opcodes (7100..7122). |
| `7200..7299` | `0x1008cdae0` | `tail_call` | 27 | `renderer_and_graphics_options` | Graphics/GPU/renderer settings, FPS, draw distance, shadows, lighting (7200..7264). |
| `7400..7499` | `0x1008cf4a0` | `tail_call` | 35 | `cutscene_and_camera_ext` | Extended camera, smoothing, fog, skybox, and cutscene controls (7400..7474). |
| `7500..7599` | `0x1008d0500` | `tail_call` | 8 | `dbtable_and_dbrow` | DB_FIND, DB_FIND_WITH_COUNT, DB_GETFIELD (polymorphic), DB_GETFIELDCOUNT, DB_LISTALL, DB_GETROWTABLE (7500..7507). |
| `7600..7699` | `0x1008d1d40` | `tail_call` | 31 | `client_extended_state` | Extended client/session/input/haptics/accessibility queries (7600..7630). |
| `7800..7899` | `0x1008d2bb0` | `tail_call` | 25 | `telemetry_and_ui_extensions` | UI/client telemetry, metrics, and extended widget state (7800..7824). |
| `7900..7999` | `0x1008f3366` | `inline_dispatcher` | 2 | `client_config_scalar` | Set/get clamped non-negative client scalar at client+0x4774 (7900, 7901). |
| `8000..8099` | `0x1008d41d0` | `tail_call` | 30 | `typed_arrays_stdlib` | Modern typed array stdlib: create, copy, fill, push/pop, sort, slice, search, compare, length (8000..8029). |
| `8200..8299` | `0x1008d7ca0` | `tail_call` | 9 | `world_entity_and_instance_map` | Instance/world-entity map lookups and iteration (8202..8210). |
| `8300..8399` | `0x1008d8d40` | `tail_call` | 44 | `world_entity_controls` | WorldEntity/Sailing/dynamic-zone transform, camera, collision, and state opcodes (8300..8345). |
| `8500..8599` | `0x1008daec0` | `tail_call` | 5 | `world_entity_uid_registry` | 64-bit WorldEntity UID registry lookup, type check, and typed field access (8501, 8520, 8521, 8560, 8570). |
| `13337` | `0x1008f3467` | `inline_dispatcher` | 1 | `vm_diagnostics` | GET_INSTRUCTION_COUNT (13337 / 0x3419): pushes current VM instruction counter (vm+0xde88). |

