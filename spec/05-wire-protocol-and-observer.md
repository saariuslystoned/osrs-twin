# `osclient` Binary Wire Protocol & Entity Update Bit-Stream Specification

Clean-room architectural and wire-level specification of the Old School RuneScape native macOS C++ client (`osclient`) TCP `:43594` game protocol, ISAAC framing, `BitBuf` primitives, Global Player Info (`GPI`), `NPC_INFO` (small & large), and `ZoneProt` tile/loc/obj delta streams, derived strictly via read-only static analysis for `freerunescape/sim` and `Lost City` interoperability parity.

## Target Binary Identity

| Field | Value |
|---|---|
| Target Binary | `osclient` |
| Format / Architecture | Mach-O 64-bit `x86_64` |
| Mach-O UUID | `7215D2F8-C98E-3A9E-AA17-1244C2FDD823` |
| SHA-256 | `f391adaf287904ba2aaae28de3255714066497b6d7f583728e5d127d7405a9ef` |
| Methodology | Read-only static reverse engineering (Mach-O constant tables, jump tables, disassembly, and control-flow analysis) |

---

## 1. TCP `:43594` Session Framing & Packet Pipeline

### 1.1 Port & Multi-Threaded I/O Architecture

The native client connects to world game servers on default TCP port **`43594`** (`0xAA4A`, configured in `0x100807fa0` when applying world-transfer / world-list host metadata). Network I/O is decoupled from the 600 ms game tick and render loop using **two dedicated background threads** owned by the connection object (`0x1008db4b0` constructor, `0x1008db860` start, `0x1008dba40` / `0x1008dbc20` shutdown):

1. **TX / Login Thread (`0x1008e2a10`)**:
   - Drains outbound lock-free MPSC queue at `conn + 0x20` via atomic `xchgq $0, 0x20(%r14)` followed by in-place singly-linked list reversal to restore FIFO order.
   - Handles TCP connect, login/handshake framing (`0x1008dc6f0`), and blocking `send()` calls for queued client packets (`node.type == 2`).
   - Returns transmitted packet buffers to the game thread via the RX MPSC queue (`conn + 0x10`) so buffer pool recycling stays single-threaded on the game thread.
   - Upon transitioning to authenticated in-game state, spawns the RX framing thread (`0x1008e47a0`) and sleeps on `std::mutex` (`conn + 0x28`) + `std::condition_variable` (`conn + 0x68`) + wake flag (`conn + 0x98`) when idle.
2. **RX Framing Thread (`0x1008e47a0`)**:
   - Continuously reads exact byte counts from the buffered TCP socket (`0x100b4f2b0`, backed by `recv()`).
   - Decrypts incoming 1-byte or 2-byte server opcodes using the RX ISAAC cipher (`conn + 0x1c8`), resolves payload length from the static 153-entry `ServerProt` length table (`0x101079e20`), handles transport-level batching (`op=76`) and encrypted payloads (`op=48`), and pushes completed packet nodes onto `conn + 0x10` via `lock cmpxchgq`.
3. **Game-Thread Consumer & Dispatcher (`0x1008dbed0`, `0x1008dc210`, `0x100820ff0`)**:
   - `0x1008dbed0` atomically swaps `conn + 0x10` to `0` (`xchgq`), reverses the intrusive linked list into `conn + 0x18`, handles internal lifecycle/return nodes (`type 1, 2, 5`), and yields on incoming packet nodes (`type 3` single packet, `type 4` batched packet deque).
   - `0x1008dc210` pops one framed server packet (`opcode`, `len`, `data`, `pos`, `bitbuf`) per call into the game-thread dispatcher `0x100820ff0`.
   - `0x100820ff0` validates `opcode <= 152` (`0x98`) and dispatches through a 153-entry relative `int32_t` jump table at **`0x10082ad54`** (`0..152`, printing `"Unrecognized packet type: %d"` on out-of-range opcodes).

### 1.2 MPSC Node Types, Packet Struct & Buffer Pooling

| MPSC Node Type | Size | Direction | Semantics |
|---|---|---|---|
| `1` | state event | TX → Game | Login/connection state transition event (`conn + 0xa0`: `1`→`2`/`3`/`0`). |
| `2` | `0x50` B | Game ↔ TX | Outgoing `ClientProt` packet sent by TX thread, then returned to game thread for pool recycling. |
| `3` | `0x48` B | RX → Game | Single decoded incoming `ServerProt` packet. |
| `4` | `0x70` B | RX → Game | Batched deque of `0x38`-byte incoming packets (packed in `0xe0`-byte 4-slot slabs) assembled by `PACKET_GROUP_START` (`op=76`). |
| `5` | control | RX → Game | RX thread exit signal; triggers `std::thread::join` on game thread. |

**Embedded `PacketBuf` & RX Packet Layout**:

- `PacketBuf` (`+0x08` within `0x38`-byte RX packet wrapper):
  - `+0x08`: `uint64_t len` (payload byte length or buffer capacity)
  - `+0x10`: `uint8_t* data` (16-byte aligned heap or pooled byte buffer)
  - `+0x18`: `uint64_t pos` (current byte read/write cursor)
  - `+0x20`: `BitBuf* bitbuf` (attached 16-byte bit-mode cursor, `nullptr` in byte mode)
- Wrapper header (`+0x00`): `uint32_t opcode` (and for outgoing `ClientProt` packets, `int32_t declared_length` at `+0x04`, `ISAAC*` at `+0x30`).

**Global Packet Buffer Pools (`0x100aa6fe0`, `0x1008dbed0`, `0x1008dbc20`, `0x10068f280`)**:

| Pool | Buffer Size | Slot Capacity | Static Array VA | Count VA | Selection Rule (`0x100aa6fe0`) |
|---|---|---|---|---|---|
| Small Pool | `100` B | `10` slots (`0x20` B stride) | `0x1022dd110` | `0x1022dd250` | Fixed length `0 <= len < 99` |
| Large Pool | `5000` B | `10` slots (`0x20` B stride) | `0x1022dd258` | `0x1022dd398` | `VAR_BYTE (-1)` or fixed `99 <= len <= 4998` |
| Heap Fallback | exact | unbounded | — | — | `VAR_SHORT (-2)`, `len > 4998`, or empty pool |

### 1.3 ISAAC Stream Cipher (`0x100fade60` / `0x100fae1d0`)

`osclient` embeds two independent 2,064-byte (`0x810` B) ISAAC-32 instances inside the connection state: **RX ISAAC** at `conn + 0x1c8` and **TX ISAAC** at `conn + 0x9d8`:

| Offset | Field | Size | Notes |
|---|---|---|---|
| `+0x000` | `uint32_t count` | 4 B | Remaining keystream words (`256..0`); decremented before indexing `rsl[count]`. |
| `+0x004` | `uint32_t rsl[256]` | 1024 B | Keystream output ring consumed in **reverse order** (`rsl[255]` down to `rsl[0]`). |
| `+0x404` | `uint32_t mm[256]` | 1024 B | Internal 256-word mixing state. |
| `+0x804` | `uint32_t aa` | 4 B | Accumulator (shift schedule mod 4: `<< 13`, `>> 6`, `<< 2`, `>> 16`). |
| `+0x808` | `uint32_t bb` | 4 B | Last result (`bb += ++cc` at the start of every 256-word refill). |
| `+0x80c` | `uint32_t cc` | 4 B | Refill counter. |

Initialization (`0x100fade60`) copies the 4-word (`128`-bit) session seed into `rsl[0..3]`, zeroes the remaining `0x800` bytes, starts the 8 mixing registers from the 4-round pre-mixed golden-ratio (`0x9E3779B9`) vector `[0x1367df5a, 0x95d90059, 0xc3163e4b, 0x0f421ad8, 0xd92a4a78, 0xa51a3c49, 0xc4efea1b, 0x30609119]`, runs two 256-word mixing passes over `rsl` and `mm`, and performs one initial refill (`count = 256`).

### 1.4 Incoming `ServerProt` Framing (`0x1008e47a0`)

1. **Smart 1-Byte vs. 2-Byte ISAAC Opcode Decode**:
   - Read 1 byte `b0` from the socket (`0x100b4f2b0`).
   - Refill RX ISAAC if `count == 0`, then **peek** `k0 = (uint8_t)rsl[count - 1]` without decrementing `count` yet.
   - Compute signed byte difference `diff = (int8_t)(b0 - k0)`.
   - **1-byte opcode (`diff >= 0`, i.e., `0..127`)**: decrement `count`, `opcode = (uint8_t)(b0 - k0)`.
   - **2-byte opcode (`diff < 0`, high bit `0x80` set)**: read a second byte `b1`, consume `k0` and `k1` (refilling if needed), and compute:
     `opcode = (((b0 - k0) & 0x7F) << 8) | ((b1 - k1) & 0xFF)`.
   - Bounds check: `opcode < 153` (`0x99`); otherwise abort framing loop.
2. **Length Table Lookup (`0x101079e20`, 153 `int32_t` entries)**:
   - `len >= 0` (**107** opcodes, max `34` B): fixed payload size.
   - `len == -1` (**11** opcodes): `VAR_BYTE` — read 1 unsigned length byte.
   - `len == -2` (**35** opcodes): `VAR_SHORT` — read 2-byte big-endian unsigned length (`rolw $8`).
3. **Transport-Level Special Opcodes**:
   - **`op=76` (`PACKET_GROUP_START`, `len=2`, `0x1008e4dc4`)**: Reads a big-endian `uint16_t` batch byte count, allocates a `type=4` deque batch (`0x70` B header + `0xe0` B slabs holding 4 × `0x38` B packet slots), and accumulates subsequent packets—subtracting each packet's framed wire bytes from the batch budget—until the budget reaches `0`, then enqueues the entire batch atomically onto `conn + 0x10`.
   - **`op=48` (`URL_OPEN`, `len=-2`, `0x1008e4dd6`)**: Decrypts every payload byte in-place via `payload[i] = (payload[i] - (uint8_t)rx_isaac.next()) & 0xFF` prior to enqueueing to the game thread.

### 1.5 Complete 153-Entry `ServerProt` Length Table (`0x101079e20`)

Legend: `-1` = `VAR_BYTE` (11 opcodes), `-2` = `VAR_SHORT` (35 opcodes), `>= 0` = fixed byte payload (107 opcodes, max `34` B).

| Range | Lengths (`0..9` within each decade) |
|---|---|
| `0..9` | `-1, 7, 8, -2, -2, 5, -2, 1, 0, 1` |
| `10..19` | `0, 7, 7, 1, 2, 2, 2, -2, 0, 4` |
| `20..29` | `-2, 2, 9, 0, -2, -2, 4, 8, -2, -2` |
| `30..39` | `34, 3, -2, 1, 6, 10, 6, 17, -1, 4` |
| `40..49` | `-2, -1, 3, -2, 12, 9, 16, 7, -2, -1` |
| `50..59` | `8, 2, 10, 4, 14, 5, 20, 28, -2, 5` |
| `60..69` | `-2, -2, 8, 1, 6, -2, 1, 2, -1, -2` |
| `70..79` | `6, 6, 10, 0, 0, 2, 2, 8, 4, 4` |
| `80..89` | `8, 5, 6, 3, 0, 0, -2, 1, -2, -2` |
| `90..99` | `6, 4, 6, 5, 4, 0, 1, -1, 5, -2` |
| `100..109` | `-2, 5, -1, -1, 10, 9, 14, 0, 20, 5` |
| `110..119` | `-1, 10, 3, -1, 2, -2, 3, 7, 6, -1` |
| `120..129` | `8, -2, 27, -2, 7, 8, 4, 6, 9, 3` |
| `130..139` | `9, -2, -2, 9, 1, 1, -2, 4, 15, -2` |
| `140..149` | `4, 8, 11, 10, -2, -2, 10, -2, 13, -2` |
| `150..152` | `0, 11, -2` |

### 1.6 Outgoing `ClientProt` Framing (`0x100aa6e60`, `0x10068f280`)

Outgoing client-to-server packets are constructed via `0x100aa6e60(pkt, opcode, tx_isaac)`:

1. Looks up `declared_length = ClientProtLengths[opcode]` from the static **111-entry** `int32_t` table at **`0x10107e6c0`** (`0..110`: 85 fixed, 22 `VAR_BYTE`, 4 `VAR_SHORT`; max fixed `26` B; 111 entries `0..110`).
2. Allocates a buffer from the 100 B / 5000 B pool (or heap) via `0x100aa6fe0`.
3. Consumes one word from TX ISAAC (`conn + 0x9d8`) and writes the 1-byte encrypted opcode: `data[0] = (opcode + (uint8_t)tx_isaac.next()) & 0xFF`. (Client opcodes remain 1-byte; `111 < 128`.)
4. For `VAR_BYTE (-1)` / `VAR_SHORT (-2)`, reserves 1 or 2 length bytes patched with the payload size before enqueueing a `0x50`-byte `type=2` node onto `conn + 0x20` (`lock cmpxchgq`), setting `conn + 0x98 = 1` under `conn + 0x28` mutex, and signaling `conn + 0x68` condition variable.

---

## 2. Bit-Buffer Reader (`BitBuf`) & Wire Primitives

### 2.1 `BitBuf` Layout & Bit-Mode Transitions

`BitBuf` is a 16-byte heap-allocated cursor attached transiently to `PacketBuf.bitbuf` (`+0x20`):

| Offset | Type | Field |
|---|---|---|
| `+0x00` | `PacketBuf*` | `parent_packet` (`data` at `+0x10`, byte `pos` at `+0x18`, `bitbuf` at `+0x20`) |
| `+0x08` | `uint32_t` | `bit_pos` (MSB-first bit offset from `data[0]`) |

- **`enterBitMode`**: Allocates 16 bytes, sets `parent_packet = pkt`, initializes `bit_pos = (uint32_t)(pkt->pos << 3)`, and attaches to `pkt->bitbuf`. If a prior `BitBuf` was attached, exits it first.
- **`readBits(n)`**: Extracts `n` bits MSB-first across byte boundaries (`byte_idx = bit_pos >> 3`, `bit_in_byte = bit_pos & 7`, `remaining = 8 - bit_in_byte`), advancing `bit_pos += n`. The companion 33-entry bit-mask lookup table **`BIT_MASK[0..32]`** resides at **`0x10107c0ac`** (`BIT_MASK[k] = (1u << k) - 1` for `0..31`, `0xFFFFFFFF` for `32`).
- **`exitBitMode`**: Rounds up to the next byte boundary via `pkt->pos = (uint64_t)((bit_pos + 7) >> 3)`, clears `pkt->bitbuf = nullptr`, and frees the 16-byte `BitBuf`.

Static analysis identified **all 8 `enterBitMode` sites** in `osclient`: `0x10066d094` (GPI init), `0x10066d50e` / `0x10066da10` / `0x10066df12` / `0x10066e46a` (GPI 4 passes), `0x1006e20fd` (`REBUILD_REGION`), `0x1006e2f12` (`REBUILD_WORLDENTITY`), and `0x100857ce5` (`NPC_INFO` small & large).

### 2.2 Observed OSRS Wire Integer & String Primitives

| Primitive | Width | Wire Formula / Semantics | Verified Sites |
|---|---|---|---|
| `u8` / `s8` | 1 B | Raw unsigned / two's-complement byte | Throughout |
| `u8_ADD` / `s8_ADD` | 1 B | `(b - 128) & 0xFF` (or `b ^ 0x80` unsigned) | `ZoneProt`, Player/NPC masks |
| `u8_NEG` / `s8_NEG` | 1 B | `(-b) & 0xFF` | `ZoneProt` coords, `NPC_INFO` masks |
| `u8_SUB` / `s8_SUB` | 1 B | `(128 - b) & 0xFF` (signed: `-0x80 - b`) | `ZoneProt`, Player/NPC masks |
| `u16_BE` / `u16_LE` | 2 B | Big-endian (`rolw $8`) / Little-endian | Framing, Entity masks |
| `u16_BE_ADD` / `u16_LE_ADD` | 2 B | BE or LE with low byte transformed by `^ 0x80` | `OBJ_ADD`, `LOC_ANIM`, `EXACT_MOVE` |
| `u32_BE` / `u32_LE` | 4 B | Big-endian (`bswapl`) / Little-endian | `PING`, `OBJ_ADD`, `NPC_INFO` |
| `u32_IME` | 4 B | `(b[2]<<24) \| (b[3]<<16) \| (b[0]<<8) \| b[1]` | `ZoneProt` case 12 (`OBJ_COUNT`) |
| `u32_ME` | 4 B | `(b[1]<<24) \| (b[0]<<16) \| (b[3]<<8) \| b[2]` | Dispatcher handlers |
| `usmart` | 1–2 B | `b0 < 128 ? b0 : ((b0 & 0x7F) << 8) \| b1` (`0xFFFF` sentinel in headbars) | Hitsplats, Headbars |
| `extended_smart` | 2–4 B | `b0 < 128 ? (u16_BE == 0x7FFF ? -1 : u16_BE) : (u32_BE & 0x7FFFFFFF)` | `0x10092d390` (`FACE_ENTITY`) |
| `cstr` | N+1 B | NUL-terminated string (`0x100696220`, `0x100857ae0`) | `FORCE_CHAT`, `NAME_MODIFIERS`, `URL_OPEN` |
| `bytes_rev_ADD` | N B | Reads `N` bytes from `len-1` down to `0`, subtracting `0x80` from each byte | Player `APPEARANCE` (`0x01`), `CHAT` (`0x2000`) |

---

## 3. Global Player Info (`GPI` / `PLAYER_INFO`) Specification

### 3.1 Login Initialization (`0x10066d040`)

Triggered inside the initial map load (`REBUILD_NORMAL`), `0x10066d040` enters bit mode and initializes the 2,048-slot (`1..2047`) GPI tracking table:

1. Reads **30 bits** for the local player's global packed coordinate: `plane = v >> 28` (2 bits), `x = (v >> 14) & 0x3FFF` (14 bits), `z = v & 0x3FFF` (14 bits). Seeds active player list with `[localPlayerIndex]`.
2. Loops `slot = 1..2047` (skipping `localPlayerIndex`), reading **18 bits** per outside player: `(plane:2, rx:8, rz:8)`, unpacked into the 30-bit slot hash `((plane << 28) | (rx << 14) | rz)` and appended to the inactive player list.
3. Exits bit mode (`(bit_pos + 7) >> 3`).

### 3.2 4-Pass GPI Bit-Stream (`op=32`, `len=-2`, `0x10066d4e0`)

`PLAYER_INFO` executes **four sequential `enterBitMode` / `exitBitMode` passes** over the `2048`-slot tables using a per-slot 2-bit NSN ("not-skipped-now") flag byte (`slot + 0x7c`):

| Pass | Player List | NSN Filter | On `bit == 1` | On `bit == 0` |
|---|---|---|---|---|
| 1 | Active (`local`) | `(flag & 1) == 0` | Invoke `0x1006705f0` (local update) | Decode skip count; mark `flag \|= 2` for skipped slots |
| 2 | Active (`local`) | `(flag & 1) != 0` | Invoke `0x1006705f0` (local update) | Decode skip count; mark `flag \|= 2` for skipped slots |
| 3 | Inactive (`outside`) | `(flag & 1) != 0` | Invoke `0x100670db0` (outside update) | Decode skip count; mark `flag \|= 2` for skipped slots |
| 4 | Inactive (`outside`) | `(flag & 1) == 0` | Invoke `0x100670db0` (outside update) | Decode skip count; mark `flag \|= 2` for skipped slots |

After Pass 4, every slot `1..2047` shifts `flag >>= 1` and rebuilds the active and inactive index arrays before entering the byte-aligned update-mask block.

**Skip-Count RLE Encoding** (identical across all 4 passes):

| 2-Bit Tag | Extra Bits | Additional Slots Skipped |
|---|---|---|
| `00` (`0`) | `0` | `0` |
| `01` (`1`) | `5` | `0..31` |
| `10` (`2`) | `8` | `0..255` |
| `11` (`3`) | `11` | `0..2047` |

**Active-Player Movement Decode (`0x1006705f0`)**:
Reads `1`-bit `has_mask_update` (if `1`, appends slot to the mask queue) followed by `2`-bit `move_type`:

| `move_type` | Semantics | Bit Payload |
|---|---|---|
| `0` (`00`) | Mask-only or Remove | If `has_mask == 1`: done. If `has_mask == 0`: remove from active list, pack 18-bit region hash, read `1`-bit `has_outside_update`; if `1`, invoke `0x100670db0`. |
| `1` (`01`) | Walk (1 tile) | `3`-bit 8-way direction (`0..7`). |
| `2` (`10`) | Run (2 tiles) | `4`-bit perimeter direction (`0..15`, Chebyshev radius 2: `(-2..+2)`). |
| `3` (`11`) | Teleport | `1`-bit `is_global`: `0` → `12`-bit local delta (`dPlane:2`, signed `dX:5 [-16..+15]`, signed `dZ:5 [-16..+15]`); `1` → `30`-bit global delta (`dPlane:2`, `dX:14`, `dZ:14` mod `16384`). |

**Outside-Player 2-Bit Update Decode (`0x100670db0`)**:

| 2-Bit Type | Semantics | Bit Payload |
|---|---|---|
| `0` (`00`) | Add to Local | `1`-bit `has_region_update` (if `1`, recurses into `0x100670db0`), then `13`-bit local X + `13`-bit local Z + `1`-bit `has_mask_update`; promotes slot to active list. |
| `1` (`01`) | Plane Delta | `2`-bit `dPlane` added mod 4 to region hash bits `[28..29]`. |
| `2` (`10`) | Adjacent Region | `5`-bit value: `dPlane = v >> 3` (2 bits), `dir = v & 7` (3-bit 8-way step in region grid). |
| `3` (`11`) | Global Region | `18`-bit value: `dPlane = v >> 16` (2 bits), `dRx = (v >> 8) & 0xFF`, `dRz = v & 0xFF` added mod 256. |

### 3.3 Player Extended Update Masks (`0x10066d4e0`, Exact Decode Order)

Each queued player reads a 1-to-3-byte little-endian bitmask:
- `flags = readU8()`
- If `(flags & 0x02) != 0`: `flags |= readU8() << 8`
- If `(flags & 0x400) != 0`: `flags |= readU8() << 16`

*(Note: If `(flags & 0x10) != 0`, a pre-mask reset helper `0x1007022c0` runs before mask `0x40`, while its 1-byte payload is consumed at order 12.)*

| Order | Mask Bit | Name | Wire Payload Layout |
|---|---|---|---|
| 1 | `0x000040` | `SPOTANIM_LIST` | `u8 count`; per entry (`8` B): `u8 slot`, `u16_BE id`, `u32_LE height_delay`, `s8 == 0x7F` flag. |
| 2 | `0x000001` | `APPEARANCE` | `u8 len`, `bytes_rev_ADD(len)` → appearance decoder `0x100700b60`. |
| 3 | `0x000004` | `EXTENDED_BLOB` | `4` header bytes + `u8_NEG len` + `len` raw bytes copied to scratch buffer. |
| 4 | `0x040000` | `FACE_COORD` | `u16_LE x` (`0xFFFF → -1`), `u16_BE z` (`0xFFFF → -1`), `u8 instant` (`5` B). |
| 5 | `0x000008` | `FORCE_CHAT` | `cstr` via `0x100696220` → `0x100700cb0`. |
| 6 | `0x002000` | `CHAT` | `u16_LE color_effects`, `u8_SUB rights`, `u8 autochat (== -1)`, `u8_SUB len`, `bytes_rev_ADD(len)` (Huffman `0x100bd7f30`), optional `1..8` pattern bytes when `(color_effects - 0xD00) <= 0x7FF`. |
| 7 | `0x100000` | `RESERVED_1B_A` | `1` byte skipped (`pos += 1`). |
| 8 | `0x000200` | `RECOLOUR_TINT` | `s16_LE startTick`, `s16_LE endTick`, `u8_ADD hue`, `u8_SUB sat`, `u8_NEG lum`, `u8 amount` (`8` B). |
| 9 | `0x004000` | `MOVEMENT_MODE_PERMANENT` | `s8_SUB speedCode` mapped to 4-state `MoveSpeed` enum (`0x1022d0580..0x1022d0598`). |
| 10 | `0x020000` | `HEADBARS` | `u8_SUB count`; per bar: `usmart id`, `usmart type` (`0xFFFF` removes), else `usmart delay`, `u8 width`, optional `u8_ADD width2` if `type != 0`. |
| 11 | `0x010000` | `HITSPLATS` | `u8_SUB count`; per splat: `4 × usmart` (`type1`, `dmg1`, `type2/delay`, `dmg2`). |
| 12 | `0x000010` | `RESERVED_1B_B` | `1` byte skipped (`pos += 1`). |
| 13 | `0x001000` | `MOVEMENT_MODE_TEMPORARY` | `u8 speedCode` (`0xFF` = none/default, else `b ^ 0x80` → `MoveSpeed`). |
| 14 | `0x008000` | `EXACT_MOVE` | `s8 dx1`, `s8_SUB dz1`, `s8 dx2`, `s8_SUB dz2`, `u16_BE delay1`, `u16_LE_ADD delay2`, `u16_LE_ADD angle` (`10` B). |
| 15 | `0x080000` | `OVERRIDE_TINT_V2` | `s16_LE startDelay`, `s16_BE_ADD endDelay`, `s8_SUB`, `s8_SUB`, `s8 mode` (`7` B). |
| 16 | `0x000100` | `NAME_MODIFIERS` | `3 × cstr` (`prefix`, `infix`, `suffix`) via `0x100696220` → `0x100701d70`. |
| 17 | `0x000080` | `FACE_ENTITY` | `u8 flags` + `0x10092d390` (mode 0: worldEntity byte + `extended_smart`; mode 1/2: `usmart` index). |
| 18 | `0x000020` | `SEQUENCE` | `u16_BE seqId` (`0xFFFF → -1`), `u8_NEG delay` (`3` B). |

---

## 4. `NPC_INFO` (Small & Large Variant) Specification

### 4.1 Local-NPC & New-NPC Bit-Stream (`op=147` Small, `op=145` Large, `0x100857cb0`)

Both `NPC_INFO_SMALL` (`op=147`, `len=-2`, passes `is_large = 0`) and `NPC_INFO_LARGE` (`op=145`, `len=-2`, passes `is_large = 1`) share `0x100857cb0`:

1. **Local-NPC Count**: Enters `BitBuf`, reads **8-bit** `count`. Any previously tracked local NPCs beyond `count` are queued for removal (`client + 0x89468`, flag `+0x768 = 1`).
2. **Existing Local-NPC Loop (`0..count-1`)**:
   - Reads `1`-bit `has_update`. If `0`, NPC remains in place with no mask.
   - If `1`, reads `2`-bit `move_type`:
     - `0` (`00`): **Mask-only** — append slot to mask queue (`client + 0x89448`).
     - `1` (`01`): **Walk** — `3`-bit direction (`0..7`), then `1`-bit `has_mask`.
     - `2` (`10`): **Crawl / Run** — `1`-bit `is_run`: if `0`, `3`-bit crawl step; if `1`, `3`-bit step1 + `3`-bit step2 (2-tile run); then `1`-bit `has_mask`.
     - `3` (`11`): **Remove** — append slot to removal queue (`client + 0x89468`, `+0x768 = 1`).
3. **New-NPC Add Loop**:
   - Guard: `(pkt_len * 8 - bit_pos) > 27` (`0x1B`).
   - Coordinate delta width formula: **`delta_bits = is_large * 2 + 6`**:
     - **Small (`op=147`, `is_large=0`)**: **`6`-bit** signed delta (`if d > 32: d -= 64`, range `[-31..+32]`).
     - **Large (`op=145`, `is_large=1`)**: **`8`-bit** signed delta (`if d > 127: d -= 256`, range `[-128..+127]`).
   - Per added NPC:
     1. **`16`-bit** NPC slot index; **`0xFFFF` (`65535`)** sentinel terminates the loop.
     2. **`2`-bit** `id_tag` → reads **`NPC_ID_BITS[id_tag]`** (`{12, 14, 17, 24}` bits at `0x101079c54`) for NPC definition ID.
     3. **`1`-bit** `discard_walk_queue` (teleport/snap flag).
     4. **`1`-bit** `has_mask` (if `1`, appends slot to mask queue).
     5. **`3`-bit** spawn orientation index → **`NPC_ORIENT[idx]`** (`{768, 1024, 1280, 512, 1536, 256, 0, 1792}` at `0x101079c70`).
     6. **`delta_bits`** signed `deltaZ` relative to local player.
     7. **`1`-bit** `has_ext`: if `1`, reads `2`-bit `ext_tag` → **`NPC_EXT_BITS[ext_tag]`** (`{18, 19, 20, 32}` bits at `0x101079c90`).
     8. **`delta_bits`** signed `deltaX` relative to local player.
4. **Exit Bit Mode & Masks**: Aligns byte cursor (`(bit_pos + 7) >> 3`), invokes `0x10085f560` to decode all queued NPC update masks, then finalizes removals via `0x100864b90`.

### 4.2 NPC Extended Update Masks (`0x10085f560`, Exact Decode Order)

Each queued NPC reads a 1-to-4-byte little-endian bitmask:
- `flags = readU8()`
- If `(flags & 0x04) != 0`: `b1 = readU8(); flags |= b1 << 8`
  - If `(b1 & 0x20) != 0` (`0x2000`): `flags |= readU8() << 16`
- If `(flags & 0x200000) != 0`: `flags |= readU8() << 24`

| Order | Mask Bit | Name | Wire Payload Layout |
|---|---|---|---|
| 1 | `0x00080000` | `CHATHEAD_MODEL_OVERRIDE` | `u8 flags`: bit0=clear; bit1=`u8_NEG` count + model IDs; bit2=recolours; bit3=retextures. |
| 2 | `0x00000800` | `NPC_STATE_BYTE` | `s8_ADD` stored at `npc + 0x74e` (`1` B). |
| 3 | `0x00000020` | `FACE_COORD` | `s16_LE x`, `u16_BE_ADD z`, `u8 instant` (`5` B; `-1`/`0xFFFF` clears). |
| 4 | `0x00000080` | `FORCE_CHAT` | `cstr` via `0x100696220` (`npc + 0x2d8`, duration `100` ticks at `+0x2f4`). |
| 5 | `0x00000040` | `RESERVED_3B_A` | `3` bytes skipped (`pos += 3`). |
| 6 | `0x00800000` | `MODEL_OVERRIDE_V2` | `u8_NEG flags`: bit0=clear; bit1=models; bit2=recolours; bit3=retextures; bit4=localPlayer flag. |
| 7 | `0x02000000` | `MODEL_CUSTOMISE_EXTENDED` | `u8_SUB flags`: bit0=clear; bit1=`u8_ADD` count + `u32_BE` models; bit2=recolours; bit3=retextures; bit4/5=flags. |
| 8 | `0x00000010` | `SPOTANIM_LIST` | `u8_NEG count`; per entry (`8` B): `u8_NEG slot`, `u16_BE_ADD id` (`0xFFFF` clears), `u32_LE height_delay`, `s8 == 0x7F` flag. |
| 9 | `0x00000001` | `TRANSFORM` | `u16_LE npcDefId` → `0x100a20600` (`2` B). |
| 10 | `0x00000400` | `EXACT_MOVE` | `s8 dx1`, `s8_ADD dz1`, `s8_NEG dx2`, `s8_ADD dz2`, `u16_LE_ADD delay1`, `u16_BE delay2`, `u16_LE_ADD angle` (`10` B); fires Lua event `0x32`. |
| 11 | `0x00100000` | `ACTIONS_OR_OPS_OVERRIDE` | Bit-packed sub-mask (bits `0..14`) toggling/overriding NPC menu actions. |
| 12 | `0x00000008` | `FACE_ENTITY` | `u8_ADD flags` + `0x10092d390` (shared 3-mode target decoder). |
| 13 | `0x00000002` | `SEQUENCE` | `u16_LE_ADD seqId` (`0xFFFF → -1`), `u8 delay` → `0x10085b190` (`3` B). |
| 14 | `0x00004000` | `MODEL_OVERRIDE_V1` | `u8_SUB flags`: bit0=clear; bit1=models; bit2=recolours; bit3=retextures; bit4/5=flags → `0x1008656d0`. |
| 15 | `0x00040000` | `RESERVED_1B` | `1` byte skipped (`pos += 1`). |
| 16 | `0x00000100` | `OVERRIDE_TINT_V2` | `s16_BE_ADD start`, `s16_BE_ADD end`, `s8_SUB`, `u8`, `s8 mode` (`7` B). |
| 17 | `0x00010000` | `HITSPLATS` | `u8 count`; per splat: `4 × usmart` → `0x100865b60`. |
| 18 | `0x00020000` | `HEAD_ICON_CUSTOMISE` | `u8 flags` (`0x80` clears; else bits `0..6` select up to 8 overhead slots: `u32_BE` sprite/archive + `usmart` index). |
| 19 | `0x01000000` | `HEADBARS` | `u8 count`; per bar: `usmart id`, `usmart type` (`0xFFFF` removes), `usmart delay`, widths → `0x100866170`. |
| 20 | `0x00000200` | `COMBAT_LEVEL_OR_VISIBLE_OPS` | `u32_BE` stored at `npc + 0x498` (`4` B). |
| 21 | `0x00008000` | `CUSTOM_NAME` | `cstr` via `0x100696220` stored at `npc + 0x710`. |
| 22 | `0x00400000` | `RESERVED_3B_B` | `3` bytes skipped (`pos += 3`). |
| 23 | `0x00001000` | `RECOLOUR_TINT` | `s16_BE_ADD start`, `s16_BE end`, `s8_SUB hue`, `u8 sat`, `s8_ADD lum`, `s8_ADD amount` (`8` B). |

---

## 5. Zone, Loc & Obj Delta Handlers (`ZoneProt`, `0x10085c830`)

### 5.1 Zone Base Headers & Coordinate Packing

Three top-level server opcodes set the active 8×8 zone origin stored at `client + 0x89450` (`zoneBaseX`), `client + 0x89451` (`zoneBaseZ`), and `client + 0x89452` (`zonePlane`, where `-1` resolves to the active world plane):

- **`op=42` (`UPDATE_ZONE_PARTIAL_FOLLOWS`, `len=3`, `0x100822859`)**: Reads `zonePlane` (`u8_ADD`), `zoneBaseX` (`u8_ADD`), `zoneBaseZ` (`u8_SUB`).
- **`op=112` (`UPDATE_ZONE_FULL_FOLLOWS`, `len=3`, `0x100825169`)**: Reads `zoneBaseZ` (`u8_NEG`), `zoneBaseX` (`u8_ADD`), `zonePlane` (`u8_NEG`), then clears all ground items and pending changes across the 8×8 tile zone (`0x10081f600`).
- **`op=40` (`UPDATE_ZONE_PARTIAL_ENCLOSED`, `len=-2`, `0x1008216e5`)**: Reads `zoneBaseZ` (`u8_NEG`), `zoneBaseX` (`u8_NEG`), `zonePlane` (`u8`), then loops `while (pos < len)` reading a 1-byte `ZoneProt` sub-opcode (`0..15`) and calling `0x10085c830`.

Within every `ZoneProt` sub-packet, local tile coordinates are packed into a single byte:
`sceneX = zoneBaseX + ((coord >> 4) & 7)`, `sceneZ = zoneBaseZ + (coord & 7)`.

### 5.2 Loc Shape/Rotation Packing & Collision-Map Side Effects

Loc packets pack shape and orientation into one byte: `shape = packed >> 2` (`0..22`), `rot = packed & 3` (`0..3`, 90° clockwise steps). The static table **`LOC_SHAPE_TO_LAYER[0..22]`** at **`0x10107cf08`** maps each shape to one of the 4 scene loc layers (low byte of each `uint16_t` entry):

- Shapes `0..3` → layer `0` (walls)
- Shapes `4..8` → layer `1` (wall decorations)
- Shapes `9..21` → layer `2` (interactive/scenery locs & roofs)
- Shape `22` → layer `3` (ground decorations)

`LOC_ADD_CHANGE` (cases `7` & `9`) and `LOC_DEL` (case `11`, `locId = -1`) enqueue `0x50`-byte `PendingLocChange` nodes onto `world + 0x148` via `0x10085f210`. When committed on the tick boundary, the client updates both the 3D scene tile slot in layer `0..3` and the corresponding directional wall, solid-loc, ground-decor, and line-of-sight bits in `LuaCollisionMap` (see [`01-collision-and-pathfinding.md`](01-collision-and-pathfinding.md)).

### 5.3 Complete 16-Entry `ZoneProt` Sub-Packet Table (`0x10085c830`)

| Sub-ID | Direct Server Op | Name | Size | Handler VA | Wire Layout |
|---|---|---|---|---|---|
| `0` | `54` | `ZONE_DEPRECATED_14B` | `14` B | `0x10085c830` | Skips 14 bytes (`pos += 14`). |
| `1` | — | `OBJ_ADD` | `14` B | `0x10083d8d0` | `itemId` (`u16_BE_ADD`), `despawn` (`u16_LE_ADD`), `qty` (`u32_LE`), `coord` (`u8_SUB`), `ownership` (`u16_BE`), `opFlags` (`u8_SUB`), `flags` (`u8_ADD`), `priv` (`s8 == -1`). |
| `2` | — | `MAP_PROJANIM_UPDATE_18B` | `18` B | `0x1009233c0` | `18` B projectile target/path update. |
| `3` | — | `MAP_PROJANIM_V2` | `37` B | `0x100923190` | `37` B extended projectile spawn (`0x368` B runtime struct). |
| `4` | — | `OBJ_ENABLED_OPS` | `4` B | `0x10085c830` | `coord` (`u8`), `opFlags` (`u8_ADD`), `itemId` (`u16_LE`). |
| `5` | — | `OBJ_DEL` | `7` B | `0x10083e520` | `coord` (`u8`), `qty` (`u32_LE`), `itemId` (`u16_LE_ADD`). |
| `6` | `118` | `MAP_ANIM` | `6` B | `0x10085b660` | `height` (`u8`), `spotanimId` (`u16_LE_ADD`), `coord` (`u8_NEG`), `delay` (`u16_LE`). |
| `7` | `43` | `LOC_ADD_CHANGE_V2` | `VAR_SHORT` | `0x10085f210` | Extended loc spawn/change with optional custom action strings. |
| `8` | — | `LOC_MERGE` | `VAR_SHORT` | `0x10083e1d0` | Player-attached loc merge bounds, timings, and model recolour/retexture. |
| `9` | `4` | `LOC_ADD_CHANGE_V1` | `VAR_SHORT` | `0x10085f210` | Loc spawn/replace (`locId`, `shape_rot`, `coord`, `opFlags`, optional custom ops). |
| `10` | — | `OBJ_UNCUSTOMISE_OR_DEL_V2` | `7` B | `0x10083dcd0` | `itemId` (`u16_LE`), `coord` (`u8_NEG`), `qty` (`u32_BE`). |
| `11` | `15` | `LOC_DEL` | `2` B | `0x10085f210` | `shape_rot` (`u8`), `coord` (`u8_NEG`); enqueues removal (`locId = -1`). |
| `12` | — | `OBJ_COUNT` | `11` B | `0x10083dfb0` | `oldQty` (`u32_IME`), `itemId` (`u16_BE_ADD`), `coord` (`u8`), `newQty` (`u32_LE`). |
| `13` | — | `MAP_PROJANIM_24B` | `24` B | `0x10086ccb0` | `24` B standard projectile spawn (`0x308` B runtime struct). |
| `14` | `26` | `LOC_ANIM` | `4` B | `0x10085a190` | `coord` (`u8_NEG`), `shape_rot` (`u8_ADD`), `seqId` (`u16_LE_ADD`). |
| `15` | `47` | `SOUND_AREA` | `7` B | `0x10067a050` | `soundId` (`u16_BE_ADD`), radius/loops, delay, `coord` (`u8`), volume/pitch. |

---

## 6. `freerunescape/sim` & `Lost City` (Rev 225) Parity Deltas

| Protocol Dimension | Classic 2004 Lost City (Rev 225) | Native `osclient` (Rev ~240+) | Clean-Room `freerunescape/sim` Parity Note |
|---|---|---|---|
| **Server Opcodes** | 1-byte ISAAC opcode (`0..255`, ~90 active). | Smart 1-byte (`<128`) or 2-byte (`>=0x80`) ISAAC opcode; **153** entries (`0..152`) at `0x101079e20`. | Parameterize frame codec by `smart_server_opcodes: bool` and load length tables declaratively from JSON. |
| **Tick Batching & Payload Cipher** | Flat TCP packet stream; header-only ISAAC. | `op=76` (`PACKET_GROUP_START`) atomic tick batches + `op=48` (`URL_OPEN`) full-payload ISAAC decrypt. | Support optional per-tick `op=76` batch framing in modern transport adapter. |
| **Player Sync** | Classic 3-section `PLAYER_INFO` (local + 8-bit count active + 11-bit add with 5-bit deltas). | 4-pass **GPI** (`op=32`) over `2048` slots with `0/5/8/11`-bit RLE skips and login `30+2047×18`-bit init. | Implement swappable `PlayerSyncEncoder` trait (rev 225 vs GPI) sharing canonical sim actor state. |
| **Player Update Masks** | 1–2 bytes (~8–10 masks; hits & headbars combined). | **21-bit** (3-byte, ext `0x02`/`0x400`), **18 active masks** (split `HITSPLATS` `0x10000`, `HEADBARS` `0x20000`, multi-slot `SPOTANIM_LIST` `0x40`, tints). | Store multi-slot spotanims, hitsplats, and headbars as lists in sim entity deltas. |
| **NPC Sync & Masks** | Single `NPC_INFO`: 14-bit index (`16383`), 5-bit delta (`[-16..+15]`), fixed ID width, 1-byte masks. | Dual `NPC_INFO_SMALL` (`op=147`, **6-bit** `[-31..+32]`) & `NPC_INFO_LARGE` (`op=145`, **8-bit** `[-128..+127]`), 16-bit index (`65535`), variable ID `{12,14,17,24}` bits, **26-bit** (4-byte, **23 masks**). | Select `NPC_INFO_LARGE` automatically whenever view distance exceeds 31 tiles. |
| **Zone Deltas** | 2-byte zone headers (`x, z`), individual top-level packets only. | 3-byte zone headers (`x, z, plane`), `UPDATE_ZONE_PARTIAL_ENCLOSED` (`op=40`) batching 16 `ZoneProt` sub-packets, plus `WORLDENTITY_INFO` (`op=144`). | Emit `op=40` batches per dirty 8×8 zone and mirror `LOC_SHAPE_TO_LAYER` into sim collision updates. |
| **Byte-Order Transforms** | Mostly big-endian with sparse `ADD`/`LE`. | Pervasive `ADD`/`NEG`/`SUB`, `LE`/`BE`/`IME`/`ME`, `usmart`/`extended_smart`, `bytes_rev_ADD`. | Drive wire serialization through explicit primitive codecs rather than raw `struct.pack`. |

---

## 7. Passive Local Observer & Telemetry Schemas

`freerunescape-twin` and `tools/` standardize strictly read-only, privacy-scrubbed JSON/JSONL trace formats for offline simulation replay and parity verification against unmodified RuneLite:

| Schema Identifier | Producer / Consumer | Core Fields |
| --- | --- | --- |
| `freerunescape.observer.v1` | `twin/freerunescape-twin emit-trace`, `tools/parity_diff.py` | `tick`, `ts_ms`/`sim_time_ms`, `event` (`game_tick`, `stat_changed`, `hitsplat_applied`, `animation_changed`, `npc_spawned`/`despawned`, `item_container_changed`) |
| `freerunescape.dink.v1` | `tools/dink_collector.py`, `tools/track_session.py` | `schema_version`, `received_at_utc`, `event_type` (`LOOT`, `LEVEL`, `QUEST`, `DEATH`, `GRAND_EXCHANGE`, ...), sanitized `event` payload |
| `freerunescape.wikisync.v1` | `tools/wikisync_tap.py`, `tools/track_session.py` | `schema`, `source`, `host` (`127.0.0.1`), `port` (`37767..37776`), `ts_ms`, sanitized `data` (skills, equipment, quests, varbits/varps) |
| `freerunescape.session_delta.v1` | `tools/watch_session.py` | `schema`, `ts_utc`, `kind` (`baseline`/`delta`), pseudonymized `player_id`, 6-dimension `changes` diff, `summary` |
| `freerunescape.parity_report.v1` | `tools/parity_diff.py` | `schema`, `ok`, `records_total`, `player_npc_hits`, `invariants[]` (4x combat XP, 1.333x HP XP, XP-before-hitsplat ordering, weapon cadence, BFS step legality, max-hit bound) |

### Clean-Room Privacy & Safety Invariants
1. **Loopback-only local taps**: local telemetry listeners and clients bind/connect solely to `127.0.0.1` / `localhost` / `::1`.
2. **Zero credential or cookie handling**: tokens, cookies, webhooks, IPs, emails, and host user paths are stripped before storage or logging.
3. **Deterministic offline parity**: all tools support `--mock` / `mock_mode=True` without live network or client dependencies.
