#!/usr/bin/env python3
"""Clean-room JS5 container, SQLCache envelope, and CS2 bytecode codec.

Implements:
  1. JS5 container framing (compression 0=none, 1=BZIP2 headerless BZh1, 2=GZIP)
     with compressed/uncompressed length validation, optional 2-byte revision
     trailer, and CRC32 verification.
  2. SQLCache per-archive SQLite envelope reader/writer (`PRAGMA application_id =
     0x656e7552` / `"Rune"`, `PRAGMA user_version = 2`, `ZLB\\x01` storage-layer
     zlib BLOB wrapper, `cache` & `cache_index` tables).
  3. JS5 Index 255 master index and archive reference-table (proto 5/6/7) decoding.
  4. CS2 stack-VM bytecode parser/encoder, branch-target resolver, switch-table
     decoder, stack-effect analyzer, and disassembler supporting modern 16-byte
     and classic 12-byte footers with exact wire operand widths:
       - opcode == 3                     -> null-terminated string
       - opcode == 61                    -> int64 (8-byte BE)
       - opcode in {21, 38, 39, 62, 63}  -> uint8 (1 byte)
       - opcode >= 100                   -> uint8 (1 byte)
       - all other opcode < 100          -> int32 (4-byte BE)

Zero external dependencies (Python 3 stdlib only). Offline `mock_mode=1` by
default; never accesses credentials, cookies, or live game servers unless
explicitly requested.
"""

from __future__ import annotations

import argparse
import bz2
import dataclasses
import json
import sqlite3
import struct
import sys
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

# ---------------------------------------------------------------------------
# JS5 Container Format Constants & Types
# ---------------------------------------------------------------------------

COMPRESSION_NONE = 0
COMPRESSION_BZIP2 = 1
COMPRESSION_GZIP = 2

COMPRESSION_NAMES: Dict[int, str] = {
    COMPRESSION_NONE: "none",
    COMPRESSION_BZIP2: "bzip2",
    COMPRESSION_GZIP: "gzip",
}

BZIP2_MAGIC_PREFIX = b"BZh1"

# SQLCache SQLite identification and storage-layer BLOB compression envelope
SQLCACHE_APPLICATION_ID = 0x656E7552  # "Rune" in little-endian ASCII
SQLCACHE_USER_VERSION = 2
SQLCACHE_ZLB_MAGIC = b"ZLB\x01"


class JS5FormatError(ValueError):
    """Raised when a JS5 container, SQLCache envelope, or reference table is malformed."""


class CS2FormatError(ValueError):
    """Raised when a CS2 bytecode stream or trailer is malformed."""


@dataclasses.dataclass(frozen=True)
class JS5Container:
    compression_type: int
    compression_name: str
    compressed_len: int
    uncompressed_len: int
    payload: bytes
    revision: Optional[int]
    crc32: int
    raw_len: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "compression_type": self.compression_type,
            "compression_name": self.compression_name,
            "compressed_len": self.compressed_len,
            "uncompressed_len": self.uncompressed_len,
            "payload_len": len(self.payload),
            "revision": self.revision,
            "crc32": self.crc32,
            "raw_len": self.raw_len,
        }


@dataclasses.dataclass(frozen=True)
class JS5MasterEntry:
    archive_id: int
    crc32: int
    revision: int


@dataclasses.dataclass(frozen=True)
class JS5ReferenceTable:
    protocol: int
    revision: int
    flags: int
    named: bool
    has_whirlpool: bool
    has_sizes: bool
    has_hashes: bool
    group_count: int
    group_ids: List[int]
    group_crcs: List[int]
    group_revisions: List[int]
    group_file_counts: List[int]

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "protocol": self.protocol,
            "revision": self.revision,
            "flags": self.flags,
            "named": self.named,
            "has_whirlpool": self.has_whirlpool,
            "has_sizes": self.has_sizes,
            "has_hashes": self.has_hashes,
            "group_count": self.group_count,
            "first_group_ids": self.group_ids[:10],
            "last_group_id": self.group_ids[-1] if self.group_ids else None,
            "total_files": sum(self.group_file_counts),
        }


def decode_js5_container(raw: bytes) -> JS5Container:
    """Decode a JS5 container (uncompressed, headerless BZIP2, or GZIP)."""
    if len(raw) < 5:
        raise JS5FormatError(f"Container too short ({len(raw)} bytes < 5)")

    ctype, clen = struct.unpack_from(">BI", raw, 0)
    if ctype not in COMPRESSION_NAMES:
        raise JS5FormatError(f"Unsupported JS5 compression type: {ctype}")

    if ctype == COMPRESSION_NONE:
        header_len = 5
        ulen = clen
        body_end = header_len + clen
        if body_end > len(raw):
            raise JS5FormatError(
                f"Truncated uncompressed payload: need {body_end}, got {len(raw)}"
            )
        payload = raw[header_len:body_end]
    else:
        header_len = 9
        if len(raw) < header_len:
            raise JS5FormatError(
                f"Compressed container missing uncompressed_len ({len(raw)} < 9)"
            )
        ulen = struct.unpack_from(">I", raw, 5)[0]
        body_end = header_len + clen
        if body_end > len(raw):
            raise JS5FormatError(
                f"Truncated compressed payload: need {body_end}, got {len(raw)}"
            )
        compressed = raw[header_len:body_end]
        try:
            if ctype == COMPRESSION_BZIP2:
                # JS5 strips the 4-byte 'BZh1' BZIP2 stream header.
                payload = bz2.decompress(BZIP2_MAGIC_PREFIX + compressed)
            else:
                payload = zlib.decompress(compressed, 16 + zlib.MAX_WBITS)
        except (OSError, zlib.error) as exc:
            raise JS5FormatError(
                f"Decompression failed for {COMPRESSION_NAMES[ctype]}: {exc}"
            ) from exc

        if len(payload) != ulen:
            raise JS5FormatError(
                f"Uncompressed length mismatch: header={ulen}, actual={len(payload)}"
            )

    trailer = raw[body_end:]
    if len(trailer) == 0:
        revision: Optional[int] = None
    elif len(trailer) == 2:
        revision = struct.unpack_from(">H", trailer, 0)[0]
    else:
        raise JS5FormatError(
            f"Unexpected JS5 trailer length {len(trailer)} (expected 0 or 2 bytes)"
        )

    # JS5 archive CRC32 covers header + body (excludes optional 2-byte revision trailer).
    crc = zlib.crc32(raw[:body_end]) & 0xFFFFFFFF

    return JS5Container(
        compression_type=ctype,
        compression_name=COMPRESSION_NAMES[ctype],
        compressed_len=clen,
        uncompressed_len=ulen,
        payload=payload,
        revision=revision,
        crc32=crc,
        raw_len=len(raw),
    )


def encode_js5_container(
    payload: bytes,
    compression_type: int = COMPRESSION_GZIP,
    revision: Optional[int] = None,
) -> bytes:
    """Encode raw bytes into a valid JS5 container."""
    if compression_type not in COMPRESSION_NAMES:
        raise JS5FormatError(f"Unsupported JS5 compression type: {compression_type}")

    if compression_type == COMPRESSION_NONE:
        out = struct.pack(">BI", COMPRESSION_NONE, len(payload)) + payload
    elif compression_type == COMPRESSION_BZIP2:
        full_bz2 = bz2.compress(payload, compresslevel=1)
        if not full_bz2.startswith(BZIP2_MAGIC_PREFIX):
            raise JS5FormatError("Unexpected BZIP2 header from stdlib compressor")
        stripped = full_bz2[len(BZIP2_MAGIC_PREFIX) :]
        out = (
            struct.pack(">BII", COMPRESSION_BZIP2, len(stripped), len(payload))
            + stripped
        )
    else:
        comp = zlib.compressobj(level=9, method=zlib.DEFLATED, wbits=16 + zlib.MAX_WBITS)
        gz = comp.compress(payload) + comp.flush()
        out = struct.pack(">BII", COMPRESSION_GZIP, len(gz), len(payload)) + gz

    if revision is not None:
        if not (0 <= revision <= 0xFFFF):
            raise JS5FormatError(f"Revision out of uint16 range: {revision}")
        out += struct.pack(">H", revision)
    return out


# ---------------------------------------------------------------------------
# SQLCache Envelope & Per-Archive SQLite Reader/Writer
# ---------------------------------------------------------------------------


def encode_sqlcache_blob(data: bytes, *, compress: bool = True) -> bytes:
    """Wrap raw bytes in the SQLCache `ZLB\\x01` zlib BLOB envelope (or pass through)."""
    if not compress:
        return bytes(data)
    compressed = zlib.compress(data)
    return SQLCACHE_ZLB_MAGIC + struct.pack(">I", len(data)) + compressed


def decode_sqlcache_blob(blob: bytes) -> Tuple[bytes, bool]:
    """Unwrap a SQLCache BLOB envelope; returns `(payload_bytes, was_zlb_compressed)`."""
    if blob.startswith(SQLCACHE_ZLB_MAGIC):
        if len(blob) < 8:
            raise JS5FormatError(f"Truncated SQLCache ZLB envelope ({len(blob)} < 8)")
        expected_len = struct.unpack_from(">I", blob, 4)[0]
        try:
            payload = zlib.decompress(blob[8:])
        except zlib.error as exc:
            raise JS5FormatError(f"Corrupt SQLCache ZLB stream: {exc}") from exc
        if len(payload) != expected_len:
            raise JS5FormatError(
                f"SQLCache ZLB length mismatch: header={expected_len}, actual={len(payload)}"
            )
        return payload, True
    return bytes(blob), False


@dataclasses.dataclass(frozen=True)
class SQLCacheEntry:
    """Decoded record read from a SQLCache `cache` or `cache_index` table."""

    group_id: int
    data: bytes
    version: int
    crc32: int
    zlb_compressed: bool


class SQLCache:
    """Clean-room per-archive SQLCache SQLite reader/writer (supports `:memory:` or file)."""

    def __init__(self, path: Union[str, Path] = ":memory:") -> None:
        self.path = str(path)
        self._conn = sqlite3.connect(self.path)
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.execute("PRAGMA synchronous=OFF")
        cur.execute("PRAGMA auto_vacuum=NONE")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS cache (
                KEY     INTEGER PRIMARY KEY,
                DATA    BLOB,
                VERSION INTEGER,
                CRC     INTEGER
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS cache_index (
                KEY     INTEGER PRIMARY KEY,
                DATA    BLOB,
                VERSION INTEGER,
                CRC     INTEGER
            )
            """
        )
        app_id = int(cur.execute("PRAGMA application_id").fetchone()[0])
        user_ver = int(cur.execute("PRAGMA user_version").fetchone()[0])
        if app_id == 0 and user_ver == 0:
            cur.execute(f"PRAGMA application_id = {SQLCACHE_APPLICATION_ID}")
            cur.execute(f"PRAGMA user_version = {SQLCACHE_USER_VERSION}")
        elif app_id != SQLCACHE_APPLICATION_ID or user_ver != SQLCACHE_USER_VERSION:
            raise JS5FormatError(
                f"Incompatible SQLCache header: application_id=0x{app_id:08x}, "
                f"user_version={user_ver}"
            )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SQLCache":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def metadata(self) -> Dict[str, int]:
        cur = self._conn.cursor()
        return {
            "application_id": int(cur.execute("PRAGMA application_id").fetchone()[0]),
            "user_version": int(cur.execute("PRAGMA user_version").fetchone()[0]),
        }

    def write_group(
        self,
        group_id: int,
        data: bytes,
        *,
        version: int = 0,
        crc32: Optional[int] = None,
        compress: bool = True,
    ) -> None:
        """Write a group payload (`group_id >= 0`) or reference table (`group_id == -1`)."""
        crc_val = (zlib.crc32(data) & 0xFFFFFFFF) if crc32 is None else (int(crc32) & 0xFFFFFFFF)
        blob = encode_sqlcache_blob(data, compress=compress)
        if group_id == -1:
            self._conn.execute(
                "INSERT OR REPLACE INTO cache_index(KEY, DATA, VERSION, CRC) VALUES (1, ?, ?, ?)",
                (blob, int(version), crc_val),
            )
        elif group_id >= 0:
            self._conn.execute(
                "INSERT OR REPLACE INTO cache(KEY, DATA, VERSION, CRC) VALUES (?, ?, ?, ?)",
                (int(group_id), blob, int(version), crc_val),
            )
        else:
            raise ValueError(f"group_id must be -1 or >= 0, got {group_id}")
        self._conn.commit()

    def read_group(self, group_id: int) -> Optional[SQLCacheEntry]:
        """Read a group payload (`group_id >= 0`) or reference table (`group_id == -1`)."""
        if group_id == -1:
            row = self._conn.execute(
                "SELECT DATA, VERSION, CRC FROM cache_index WHERE KEY = 1"
            ).fetchone()
        elif group_id >= 0:
            row = self._conn.execute(
                "SELECT DATA, VERSION, CRC FROM cache WHERE KEY = ?",
                (int(group_id),),
            ).fetchone()
        else:
            raise ValueError(f"group_id must be -1 or >= 0, got {group_id}")
        if row is None:
            return None
        raw_blob, version, crc_val = row
        payload, was_zlb = decode_sqlcache_blob(bytes(raw_blob))
        return SQLCacheEntry(
            group_id=group_id,
            data=payload,
            version=int(version),
            crc32=int(crc_val) & 0xFFFFFFFF,
            zlb_compressed=was_zlb,
        )

    def delete_group(self, group_id: int) -> bool:
        """Delete a group (`group_id >= 0`) or reference table (`group_id == -1`)."""
        if group_id == -1:
            cur = self._conn.execute("DELETE FROM cache_index WHERE KEY = 1")
        elif group_id >= 0:
            cur = self._conn.execute("DELETE FROM cache WHERE KEY = ?", (int(group_id),))
        else:
            raise ValueError(f"group_id must be -1 or >= 0, got {group_id}")
        self._conn.commit()
        return cur.rowcount > 0

    def list_group_ids(self) -> List[int]:
        rows = self._conn.execute("SELECT KEY FROM cache ORDER BY KEY").fetchall()
        return [int(r[0]) for r in rows]


# ---------------------------------------------------------------------------
# JS5 Master Index & Reference Table (Protocol 5/6/7)
# ---------------------------------------------------------------------------


def decode_master_index(payload: bytes) -> List[JS5MasterEntry]:
    """Decode an uncompressed Index 255 / Group 255 master index payload."""
    if len(payload) % 8 != 0:
        raise JS5FormatError(
            f"Master index payload length {len(payload)} is not a multiple of 8"
        )
    entries: List[JS5MasterEntry] = []
    for archive_id, off in enumerate(range(0, len(payload), 8)):
        crc, rev = struct.unpack_from(">II", payload, off)
        entries.append(JS5MasterEntry(archive_id=archive_id, crc32=crc, revision=rev))
    return entries


def _read_smart_uint(buf: bytes, off: int, proto: int) -> Tuple[int, int]:
    if proto >= 7:
        if off + 2 > len(buf):
            raise JS5FormatError("Truncated smart32 value")
        if buf[off] & 0x80:
            if off + 4 > len(buf):
                raise JS5FormatError("Truncated 4-byte smart32 value")
            val = struct.unpack_from(">I", buf, off)[0] & 0x7FFFFFFF
            return val, off + 4
        return struct.unpack_from(">H", buf, off)[0], off + 2
    if off + 2 > len(buf):
        raise JS5FormatError("Truncated uint16 value")
    return struct.unpack_from(">H", buf, off)[0], off + 2


def decode_reference_table(payload: bytes) -> JS5ReferenceTable:
    """Decode a decompressed Index 255 archive reference table (protocol 5/6/7)."""
    if len(payload) < 4:
        raise JS5FormatError("Reference table payload too short")

    proto = payload[0]
    if proto not in (5, 6, 7):
        raise JS5FormatError(f"Unsupported reference table protocol: {proto}")

    off = 1
    if proto >= 6:
        revision = struct.unpack_from(">I", payload, off)[0]
        off += 4
    else:
        revision = 0

    flags = payload[off]
    off += 1
    named = bool(flags & 0x01)
    has_whirlpool = bool(flags & 0x02)
    has_sizes = bool(flags & 0x04)
    has_hashes = bool(flags & 0x08)

    group_count, off = _read_smart_uint(payload, off, proto)

    group_ids: List[int] = []
    acc = 0
    for _ in range(group_count):
        delta, off = _read_smart_uint(payload, off, proto)
        acc += delta
        group_ids.append(acc)

    if named:
        off += 4 * group_count

    group_crcs: List[int] = []
    for _ in range(group_count):
        group_crcs.append(struct.unpack_from(">I", payload, off)[0])
        off += 4

    if has_hashes:
        off += 4 * group_count
    if has_whirlpool:
        off += 64 * group_count
    if has_sizes:
        off += 8 * group_count

    group_revisions: List[int] = []
    for _ in range(group_count):
        group_revisions.append(struct.unpack_from(">I", payload, off)[0])
        off += 4

    group_file_counts: List[int] = []
    for _ in range(group_count):
        fc, off = _read_smart_uint(payload, off, proto)
        group_file_counts.append(fc)

    return JS5ReferenceTable(
        protocol=proto,
        revision=revision,
        flags=flags,
        named=named,
        has_whirlpool=has_whirlpool,
        has_sizes=has_sizes,
        has_hashes=has_hashes,
        group_count=group_count,
        group_ids=group_ids,
        group_crcs=group_crcs,
        group_revisions=group_revisions,
        group_file_counts=group_file_counts,
    )


# ---------------------------------------------------------------------------
# CS2 (ClientScript2) Stack-VM Spec & Disassembler
# ---------------------------------------------------------------------------

# Operand wire encoding classes
OP_INT = "int32"
OP_STRING = "string"
OP_LONG = "int64"
OP_BYTE = "uint8"

# Core VM opcodes (0..99) + common stdlib/math/widget opcodes (build 243 wire layout)
# Tuple: (mnemonic, int_stack_delta, obj_stack_delta, long_stack_delta, is_branch)
# None for stack delta means dynamic/runtime-dependent (e.g., INVOKE, JOIN_STRING).
CS2_OPCODES: Dict[int, Tuple[str, Optional[int], Optional[int], Optional[int], bool]] = {
    0: ("PUSH_CONST_INT", +1, 0, 0, False),
    1: ("PUSH_VARP", +1, 0, 0, False),
    2: ("POP_VARP", -1, 0, 0, False),
    3: ("PUSH_CONST_STRING", 0, +1, 0, False),
    6: ("BRANCH", 0, 0, 0, True),
    7: ("BRANCH_NOT", -2, 0, 0, True),
    8: ("BRANCH_EQUALS", -2, 0, 0, True),
    9: ("BRANCH_LESS_THAN", -2, 0, 0, True),
    10: ("BRANCH_GREATER_THAN", -2, 0, 0, True),
    21: ("RETURN", 0, 0, 0, False),
    25: ("PUSH_VARBIT", +1, 0, 0, False),
    27: ("POP_VARBIT", -1, 0, 0, False),
    31: ("BRANCH_LESS_THAN_OR_EQUALS", -2, 0, 0, True),
    32: ("BRANCH_GREATER_THAN_OR_EQUALS", -2, 0, 0, True),
    33: ("LOAD_INT", +1, 0, 0, False),
    34: ("STORE_INT", -1, 0, 0, False),
    35: ("LOAD_OBJ", 0, +1, 0, False),
    36: ("STORE_OBJ", 0, -1, 0, False),
    37: ("JOIN_STRING", 0, None, 0, False),
    38: ("POP_INT_DISCARD", -1, 0, 0, False),
    39: ("POP_OBJ_DISCARD", 0, -1, 0, False),
    40: ("INVOKE", None, None, None, False),
    42: ("PUSH_VARC_INT", +1, 0, 0, False),
    43: ("POP_VARC_INT", -1, 0, 0, False),
    44: ("DEFINE_ARRAY", -1, 0, 0, False),
    45: ("PUSH_ARRAY_INT", 0, 0, 0, False),
    46: ("POP_ARRAY_INT", -2, 0, 0, False),
    49: ("PUSH_VARC_STRING", 0, +1, 0, False),
    50: ("POP_VARC_STRING", 0, -1, 0, False),
    51: ("PUSH_VARC_LONG", 0, 0, +1, False),
    52: ("POP_VARC_LONG", 0, 0, -1, False),
    60: ("SWITCH", -1, 0, 0, True),
    61: ("PUSH_CONST_LONG", 0, 0, +1, False),
    62: ("POP_LONG_DISCARD", 0, 0, -1, False),
    63: ("PUSH_CONST_NULL", 0, +1, 0, False),
    64: ("PUSH_VARP_LONG", 0, 0, +1, False),
    65: ("POP_VARP_LONG", 0, 0, -1, False),
    66: ("LOAD_LONG", 0, 0, +1, False),
    67: ("STORE_LONG", 0, 0, -1, False),
    68: ("BRANCH_LONG_NOT", 0, 0, -2, True),
    69: ("BRANCH_LONG_EQUALS", 0, 0, -2, True),
    70: ("BRANCH_LONG_LESS_THAN", 0, 0, -2, True),
    71: ("BRANCH_LONG_GREATER_THAN", 0, 0, -2, True),
    72: ("BRANCH_LONG_LESS_THAN_OR_EQUALS", 0, 0, -2, True),
    73: ("BRANCH_LONG_GREATER_THAN_OR_EQUALS", 0, 0, -2, True),
    74: ("PUSH_VARCLANSETTING", +1, 0, 0, False),
    76: ("PUSH_VARCLAN", +1, 0, 0, False),
    # Common widget & arithmetic opcodes (>= 100 use 1-byte operand)
    200: ("CC_FIND", -1, 0, 0, False),
    201: ("IF_FIND", 0, 0, 0, False),
    4000: ("ADD", -1, 0, 0, False),
    4001: ("SUB", -1, 0, 0, False),
    4002: ("MULTIPLY", -1, 0, 0, False),
    4003: ("DIV", -1, 0, 0, False),
    4004: ("RANDOM", 0, 0, 0, False),
    4005: ("RANDOMINC", 0, 0, 0, False),
    4006: ("INTERPOLATE", -4, 0, 0, False),
    4011: ("MOD", -1, 0, 0, False),
    4012: ("POW", -1, 0, 0, False),
    4016: ("MIN", -1, 0, 0, False),
    4017: ("MAX", -1, 0, 0, False),
    4018: ("SCALE", -2, 0, 0, False),
    4019: ("BITCOUNT", 0, 0, 0, False),
    4100: ("APPEND_NUM", -1, 0, 0, False),
    4101: ("APPEND", 0, -1, 0, False),
    4106: ("TOSTRING", -1, +1, 0, False),
    4107: ("COMPARE", +1, -2, 0, False),
}

# Exact CS2 wire operand width classes:
#   {21, 38, 39, 62, 63} -> uint8
#   3                    -> null-terminated string
#   61                   -> int64 (8-byte BE)
#   < 100 (other)        -> int32 (4-byte BE)
#   >= 100               -> uint8 (1 byte)
BYTE_OPERAND_LOW_OPCODES = frozenset({21, 38, 39, 62, 63})
LONG_OPERAND_OPCODES = frozenset({61})
STRING_OPERAND_OPCODES = frozenset({3})
BRANCH_OPCODES = frozenset({6, 7, 8, 9, 10, 31, 32, 68, 69, 70, 71, 72, 73})


def operand_kind_for_opcode(opcode: int) -> str:
    """Return the exact wire operand type for a CS2 opcode."""
    if opcode in STRING_OPERAND_OPCODES:
        return OP_STRING
    if opcode in LONG_OPERAND_OPCODES:
        return OP_LONG
    if opcode >= 100 or opcode in BYTE_OPERAND_LOW_OPCODES:
        return OP_BYTE
    return OP_INT


@dataclasses.dataclass(frozen=True)
class CS2Instruction:
    pc: int
    byte_offset: int
    opcode: int
    mnemonic: str
    operand_kind: str
    operand: Any
    branch_target: Optional[int]
    int_delta: Optional[int]
    obj_delta: Optional[int]
    long_delta: Optional[int]


@dataclasses.dataclass(frozen=True)
class CS2StackSummary:
    known_only: bool
    net_int_delta: int
    net_obj_delta: int
    net_long_delta: int
    max_int_depth: int
    min_int_depth: int
    max_obj_depth: int
    min_obj_depth: int
    max_long_depth: int
    min_long_depth: int
    dynamic_or_unknown_pcs: List[int]


@dataclasses.dataclass(frozen=True)
class CS2Script:
    name: str
    header_format: str  # "modern_16" or "classic_12"
    instruction_count: int
    local_int_count: int
    local_obj_count: int
    local_long_count: int
    int_arg_count: int
    obj_arg_count: int
    long_arg_count: int
    instructions: List[CS2Instruction]
    switch_tables: List[Dict[int, int]]
    branch_targets: List[int]
    stack_summary: CS2StackSummary

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "header_format": self.header_format,
            "instruction_count": self.instruction_count,
            "local_int_count": self.local_int_count,
            "local_obj_count": self.local_obj_count,
            "local_long_count": self.local_long_count,
            "int_arg_count": self.int_arg_count,
            "obj_arg_count": self.obj_arg_count,
            "long_arg_count": self.long_arg_count,
            "branch_targets": self.branch_targets,
            "switch_tables": [
                {str(k): v for k, v in tbl.items()} for tbl in self.switch_tables
            ],
            "stack_summary": dataclasses.asdict(self.stack_summary),
            "instructions": [dataclasses.asdict(ins) for ins in self.instructions],
        }


def _parse_switch_tables(buf: bytes, off: int, end: int) -> List[Dict[int, int]]:
    if off >= end:
        raise CS2FormatError("Switch block is empty")
    table_count = buf[off]
    off += 1
    tables: List[Dict[int, int]] = []
    for _ in range(table_count):
        if off + 2 > end:
            raise CS2FormatError("Truncated switch table case count")
        case_count = struct.unpack_from(">H", buf, off)[0]
        off += 2
        if off + case_count * 8 > end:
            raise CS2FormatError("Truncated switch table cases")
        cases: Dict[int, int] = {}
        for _ in range(case_count):
            val, rel = struct.unpack_from(">ii", buf, off)
            off += 8
            cases[val] = rel
        tables.append(cases)
    if off != end:
        raise CS2FormatError(
            f"Switch table size mismatch: parsed {off}, expected {end}"
        )
    return tables


def _try_decode_body(
    buf: bytes, body_end: int, expected_count: int
) -> Optional[Tuple[str, List[CS2Instruction]]]:
    null_pos = buf.find(b"\x00", 0, body_end)
    if null_pos == -1:
        return None
    name = buf[:null_pos].decode("latin-1")
    off = null_pos + 1
    instructions: List[CS2Instruction] = []

    for pc in range(expected_count):
        if off + 2 > body_end:
            return None
        ins_off = off
        opcode = struct.unpack_from(">H", buf, off)[0]
        off += 2
        kind = operand_kind_for_opcode(opcode)

        if kind == OP_STRING:
            end_str = buf.find(b"\x00", off, body_end)
            if end_str == -1:
                return None
            operand: Any = buf[off:end_str].decode("latin-1")
            off = end_str + 1
        elif kind == OP_LONG:
            if off + 8 > body_end:
                return None
            operand = struct.unpack_from(">q", buf, off)[0]
            off += 8
        elif kind == OP_BYTE:
            if off + 1 > body_end:
                return None
            operand = buf[off]
            off += 1
        else:
            if off + 4 > body_end:
                return None
            operand = struct.unpack_from(">i", buf, off)[0]
            off += 4

        meta = CS2_OPCODES.get(opcode)
        if meta is not None:
            mnemonic, i_delta, o_delta, l_delta, _ = meta
        else:
            mnemonic = f"OP_{opcode}"
            i_delta = o_delta = l_delta = None

        # JOIN_STRING pops `operand` strings and pushes 1 concatenated string.
        if opcode == 37:
            o_delta = 1 - int(operand)

        branch_target: Optional[int] = None
        if opcode in BRANCH_OPCODES:
            branch_target = pc + 1 + int(operand)

        instructions.append(
            CS2Instruction(
                pc=pc,
                byte_offset=ins_off,
                opcode=opcode,
                mnemonic=mnemonic,
                operand_kind=kind,
                operand=operand,
                branch_target=branch_target,
                int_delta=i_delta,
                obj_delta=o_delta,
                long_delta=l_delta,
            )
        )

    if off != body_end:
        return None
    return name, instructions


def _compute_stack_summary(instructions: Sequence[CS2Instruction]) -> CS2StackSummary:
    cur_i = cur_o = cur_l = 0
    max_i = min_i = 0
    max_o = min_o = 0
    max_l = min_l = 0
    unknown_pcs: List[int] = []

    for ins in instructions:
        if ins.int_delta is None or ins.obj_delta is None or ins.long_delta is None:
            unknown_pcs.append(ins.pc)
            continue
        cur_i += ins.int_delta
        cur_o += ins.obj_delta
        cur_l += ins.long_delta
        max_i = max(max_i, cur_i)
        min_i = min(min_i, cur_i)
        max_o = max(max_o, cur_o)
        min_o = min(min_o, cur_o)
        max_l = max(max_l, cur_l)
        min_l = min(min_l, cur_l)

    return CS2StackSummary(
        known_only=len(unknown_pcs) == 0,
        net_int_delta=cur_i,
        net_obj_delta=cur_o,
        net_long_delta=cur_l,
        max_int_depth=max_i,
        min_int_depth=min_i,
        max_obj_depth=max_o,
        min_obj_depth=min_o,
        max_long_depth=max_l,
        min_long_depth=min_l,
        dynamic_or_unknown_pcs=unknown_pcs,
    )


def decode_cs2_script(
    payload: bytes, header_format: str = "auto"
) -> CS2Script:
    """Parse a decompressed CS2 script payload into structured instructions."""
    if len(payload) < 15:
        raise CS2FormatError(f"CS2 payload too short ({len(payload)} bytes)")

    switch_block_size = struct.unpack_from(">H", payload, len(payload) - 2)[0]
    switch_start = len(payload) - 2 - switch_block_size
    if switch_start < 12:
        raise CS2FormatError(
            f"Invalid switch_block_size={switch_block_size} for {len(payload)}-byte payload"
        )
    switch_tables = _parse_switch_tables(payload, switch_start, len(payload) - 2)

    candidates: List[str]
    if header_format == "auto":
        candidates = ["modern_16", "classic_12"]
    elif header_format in ("modern_16", "classic_12"):
        candidates = [header_format]
    else:
        raise CS2FormatError(f"Unknown header_format: {header_format}")

    for fmt in candidates:
        meta_len = 16 if fmt == "modern_16" else 12
        meta_start = switch_start - meta_len
        if meta_start < 1:
            continue
        if fmt == "modern_16":
            icount, lint, lobj, llong, iarg, oarg, larg = struct.unpack_from(
                ">IHHHHHH", payload, meta_start
            )
        else:
            icount, lint, lobj, iarg, oarg = struct.unpack_from(
                ">IHHHH", payload, meta_start
            )
            llong = 0
            larg = 0

        if icount > meta_start:
            continue

        decoded = _try_decode_body(payload, meta_start, icount)
        if decoded is None:
            continue

        name, instructions = decoded
        targets = set()
        for ins in instructions:
            if ins.branch_target is not None:
                targets.add(ins.branch_target)
            elif ins.opcode == 60:
                tbl_idx = int(ins.operand)
                if 0 <= tbl_idx < len(switch_tables):
                    for rel in switch_tables[tbl_idx].values():
                        targets.add(ins.pc + 1 + rel)

        return CS2Script(
            name=name,
            header_format=fmt,
            instruction_count=icount,
            local_int_count=lint,
            local_obj_count=lobj,
            local_long_count=llong,
            int_arg_count=iarg,
            obj_arg_count=oarg,
            long_arg_count=larg,
            instructions=instructions,
            switch_tables=switch_tables,
            branch_targets=sorted(targets),
            stack_summary=_compute_stack_summary(instructions),
        )

    raise CS2FormatError(
        "Failed to decode CS2 script with either modern_16 or classic_12 trailer layout"
    )


def encode_cs2_script(
    instructions: Sequence[Tuple[int, Any]],
    *,
    name: str = "",
    local_int_count: int = 0,
    local_obj_count: int = 0,
    local_long_count: int = 0,
    int_arg_count: int = 0,
    obj_arg_count: int = 0,
    long_arg_count: int = 0,
    switch_tables: Sequence[Dict[int, int]] = (),
    header_format: str = "modern_16",
) -> bytes:
    """Assemble a CS2 script payload from (opcode, operand) tuples."""
    buf = bytearray()
    buf.extend(name.encode("latin-1"))
    buf.append(0)

    for opcode, operand in instructions:
        buf.extend(struct.pack(">H", opcode))
        kind = operand_kind_for_opcode(opcode)
        if kind == OP_STRING:
            buf.extend(str(operand).encode("latin-1"))
            buf.append(0)
        elif kind == OP_LONG:
            buf.extend(struct.pack(">q", int(operand)))
        elif kind == OP_BYTE:
            buf.append(int(operand) & 0xFF)
        else:
            buf.extend(struct.pack(">i", int(operand)))

    if header_format == "modern_16":
        buf.extend(
            struct.pack(
                ">IHHHHHH",
                len(instructions),
                local_int_count,
                local_obj_count,
                local_long_count,
                int_arg_count,
                obj_arg_count,
                long_arg_count,
            )
        )
    elif header_format == "classic_12":
        buf.extend(
            struct.pack(
                ">IHHHH",
                len(instructions),
                local_int_count,
                local_obj_count,
                int_arg_count,
                obj_arg_count,
            )
        )
    else:
        raise CS2FormatError(f"Unsupported header_format: {header_format}")

    sw_buf = bytearray()
    sw_buf.append(len(switch_tables))
    for tbl in switch_tables:
        sw_buf.extend(struct.pack(">H", len(tbl)))
        for case_val, rel_off in tbl.items():
            sw_buf.extend(struct.pack(">ii", int(case_val), int(rel_off)))

    buf.extend(sw_buf)
    buf.extend(struct.pack(">H", len(sw_buf)))
    return bytes(buf)


def disassemble_cs2(script: CS2Script) -> str:
    """Render a clean-room textual disassembly of a parsed CS2Script."""
    target_set = set(script.branch_targets)
    lines: List[str] = [
        f"; CS2 Script name={script.name!r} format={script.header_format} "
        f"instructions={script.instruction_count}",
        f"; locals(int={script.local_int_count}, obj={script.local_obj_count}, "
        f"long={script.local_long_count}) "
        f"args(int={script.int_arg_count}, obj={script.obj_arg_count}, "
        f"long={script.long_arg_count})",
    ]
    for ins in script.instructions:
        if ins.pc in target_set:
            lines.append(f"L_{ins.pc:04d}:")
        op_str = repr(ins.operand) if ins.operand_kind == OP_STRING else str(ins.operand)
        extra = ""
        if ins.branch_target is not None:
            extra = f" -> L_{ins.branch_target:04d}"
        elif ins.opcode == 60 and 0 <= int(ins.operand) < len(script.switch_tables):
            tbl = script.switch_tables[int(ins.operand)]
            cases = ", ".join(
                f"{k}=>L_{ins.pc + 1 + rel:04d}" for k, rel in tbl.items()
            )
            extra = f" {{{cases}}}"
        lines.append(
            f"  {ins.pc:04d}  [0x{ins.byte_offset:04x}]  "
            f"{ins.mnemonic:<28s} {op_str}{extra}"
        )

    s = script.stack_summary
    lines.append(
        f"; stack_effect: net=(int={s.net_int_delta:+d}, obj={s.net_obj_delta:+d}, "
        f"long={s.net_long_delta:+d}) "
        f"bounds_int=[{s.min_int_depth},{s.max_int_depth}] "
        f"known_only={s.known_only}"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Offline Synthetic Self-Test (default mock_mode=1)
# ---------------------------------------------------------------------------


def run_mock() -> Dict[str, Any]:
    """Run offline JS5 container, SQLCache envelope, and CS2 bytecode round-trip checks."""
    sample_payload = b"freerunescape-js5-clean-room-payload-" * 8
    c_none = decode_js5_container(encode_js5_container(sample_payload, COMPRESSION_NONE))
    c_bz2 = decode_js5_container(encode_js5_container(sample_payload, COMPRESSION_BZIP2, revision=11))
    c_gz = decode_js5_container(encode_js5_container(sample_payload, COMPRESSION_GZIP, revision=243))

    insns = [
        (0, 42),              # PUSH_CONST_INT 42
        (3, "lumbridge"),     # PUSH_CONST_STRING
        (61, 10**12),         # PUSH_CONST_LONG (int64)
        (62, 0),              # POP_LONG_DISCARD (uint8)
        (63, 0),              # PUSH_CONST_NULL (uint8)
        (39, 0),              # POP_OBJ_DISCARD (uint8)
        (39, 0),              # POP_OBJ_DISCARD (uint8)
        (38, 0),              # POP_INT_DISCARD (uint8)
        (21, 0),              # RETURN (uint8)
    ]
    cs2_raw = encode_cs2_script(
        insns,
        name="mock_cs2_wire",
        local_int_count=1,
        local_obj_count=1,
        local_long_count=1,
        header_format="modern_16",
    )
    cs2_ctr = encode_js5_container(cs2_raw, COMPRESSION_GZIP, revision=7)

    with SQLCache(":memory:") as cache:
        cache.write_group(-1, b"ref-table-bytes", version=243, compress=True)
        cache.write_group(10, cs2_ctr, version=7, compress=True)
        ref_entry = cache.read_group(-1)
        grp_entry = cache.read_group(10)
        meta = cache.metadata()

    script = decode_cs2_script(decode_js5_container(grp_entry.data).payload) if grp_entry else None
    ok = (
        c_none.payload == sample_payload
        and c_bz2.payload == sample_payload
        and c_bz2.revision == 11
        and c_gz.payload == sample_payload
        and c_gz.revision == 243
        and meta["application_id"] == SQLCACHE_APPLICATION_ID
        and meta["user_version"] == SQLCACHE_USER_VERSION
        and ref_entry is not None
        and ref_entry.data == b"ref-table-bytes"
        and ref_entry.zlb_compressed is True
        and grp_entry is not None
        and script is not None
        and script.header_format == "modern_16"
        and script.instruction_count == len(insns)
        and script.instructions[2].operand == 10**12
        and script.instructions[3].operand_kind == OP_BYTE
        and script.instructions[4].operand_kind == OP_BYTE
        and script.stack_summary.known_only
        and script.stack_summary.net_int_delta == 0
        and script.stack_summary.net_obj_delta == 0
        and script.stack_summary.net_long_delta == 0
    )
    return {
        "mode": "mock",
        "mock_mode": 1,
        "ok": ok,
        "js5_containers": {
            "none": c_none.to_dict(),
            "bzip2": c_bz2.to_dict(),
            "gzip": c_gz.to_dict(),
        },
        "sqlcache": {
            "application_id_hex": f"0x{meta['application_id']:08x}",
            "user_version": meta["user_version"],
            "zlb_roundtrip": bool(ref_entry and ref_entry.zlb_compressed),
        },
        "cs2_instruction_count": script.instruction_count if script else 0,
    }


# ---------------------------------------------------------------------------
# Public Cookie-Free OpenRS2 Probe (Opt-in CLI)
# ---------------------------------------------------------------------------

OPENRS2_BASE = "https://archive.openrs2.org"
OPENRS2_UA = "FreeRuneScape-CleanRoom-JS5-CS2/0.1 (public cookie-free metadata probe)"


def probe_openrs2_public(
    *,
    cache_id: Optional[int] = None,
    sample_cs2_group: int = 10,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Fetch public cookie-free OpenRS2 Index 255 + 1 CS2 script and decode them."""
    headers = {"User-Agent": OPENRS2_UA}

    if cache_id is None:
        req = urllib.request.Request(f"{OPENRS2_BASE}/caches.json", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            caches = json.loads(resp.read().decode("utf-8"))
        live_osrs = [
            c
            for c in caches
            if c.get("game") == "oldschool"
            and c.get("environment") == "live"
            and c.get("scope") == "runescape"
        ]
        live_osrs.sort(key=lambda c: (c.get("timestamp") or ""), reverse=True)
        if not live_osrs:
            raise RuntimeError("No live OSRS cache found in OpenRS2 catalog")
        meta = live_osrs[0]
        cache_id = int(meta["id"])
        builds = meta.get("builds", [])
    else:
        builds = []

    def _get(path: str) -> bytes:
        req = urllib.request.Request(f"{OPENRS2_BASE}{path}", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    master_raw = _get(f"/caches/runescape/{cache_id}/archives/255/groups/255.dat")
    master_ctr = decode_js5_container(master_raw)
    master_entries = decode_master_index(master_ctr.payload)

    idx12_raw = _get(f"/caches/runescape/{cache_id}/archives/255/groups/12.dat")
    idx12_ctr = decode_js5_container(idx12_raw)
    idx12_ref = decode_reference_table(idx12_ctr.payload)

    cs2_raw = _get(
        f"/caches/runescape/{cache_id}/archives/12/groups/{sample_cs2_group}.dat"
    )
    cs2_ctr = decode_js5_container(cs2_raw)
    cs2_script = decode_cs2_script(cs2_ctr.payload)

    return {
        "cache_id": cache_id,
        "builds": builds,
        "master_index": {
            "container": master_ctr.to_dict(),
            "archive_count": len(master_entries),
            "archive_12_entry": dataclasses.asdict(master_entries[12])
            if len(master_entries) > 12
            else None,
        },
        "index_12_reference_table": {
            "container": idx12_ctr.to_dict(),
            "crc_matches_master": (
                len(master_entries) > 12
                and idx12_ctr.crc32 == master_entries[12].crc32
            ),
            "table": idx12_ref.to_summary_dict(),
        },
        "sample_cs2": {
            "group_id": sample_cs2_group,
            "container": cs2_ctr.to_dict(),
            "script": cs2_script.to_dict(),
            "disassembly": disassemble_cs2(cs2_script),
        },
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean-room JS5 container, SQLCache envelope, and CS2 disassembler."
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run offline synthetic JS5/SQLCache/CS2 checks (default when no flags given).",
    )
    parser.add_argument(
        "--openrs2-smoke",
        action="store_true",
        help="Run 1 bounded cookie-free public OpenRS2 Index 255 + Index 12 probe.",
    )
    parser.add_argument(
        "--cache-id",
        type=int,
        default=None,
        help="Optional explicit OpenRS2 cache ID for --openrs2-smoke.",
    )
    parser.add_argument(
        "--cs2-group",
        type=int,
        default=10,
        help="CS2 group ID to disassemble during --openrs2-smoke (default: 10).",
    )
    parser.add_argument(
        "--disasm-file",
        type=str,
        default=None,
        help="Decode a local JS5-wrapped CS2 file and print disassembly.",
    )
    args = parser.parse_args(argv)

    if args.openrs2_smoke:
        res = probe_openrs2_public(
            cache_id=args.cache_id, sample_cs2_group=args.cs2_group
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.disasm_file:
        with open(args.disasm_file, "rb") as fh:
            raw = fh.read()
        ctr = decode_js5_container(raw)
        script = decode_cs2_script(ctr.payload)
        print(f"; JS5 container: {ctr.to_dict()}")
        print(disassemble_cs2(script))
        return 0

    res = run_mock()
    print(json.dumps(res, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
