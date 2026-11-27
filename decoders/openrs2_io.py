#!/usr/bin/env python3
"""Shared clean-room JS5/OpenRS2 I/O primitives (Python 3 stdlib only).

Provides:
  - Re-exports of JS5 container, SQLCache envelope & CS2 bytecode primitives from
    `decoders.js5_cs2`
  - Full JS5 Reference Table decoding (including group name hashes & per-group file IDs)
  - JS5 multi-file archive chunk splitting and packing
  - Standard 32-round XTEA block cipher (for optional encrypted map loc payloads)
  - Big-endian ByteReader cursor with OSRS smart-int & CP1252 string helpers
  - DiskStoreReader for local OpenRS2 disk stores (`--openrs2 /tmp/...`)
  - Cookie-free public OpenRS2 HTTP client with local `/tmp` caching
"""

from __future__ import annotations

import dataclasses
import json
import os
import struct
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from . import js5_cs2
except ImportError:
    import js5_cs2  # type: ignore[no-redef]

COMPRESSION_NONE = js5_cs2.COMPRESSION_NONE
COMPRESSION_BZIP2 = js5_cs2.COMPRESSION_BZIP2
COMPRESSION_GZIP = js5_cs2.COMPRESSION_GZIP
SQLCACHE_APPLICATION_ID = js5_cs2.SQLCACHE_APPLICATION_ID
SQLCACHE_USER_VERSION = js5_cs2.SQLCACHE_USER_VERSION
SQLCACHE_ZLB_MAGIC = js5_cs2.SQLCACHE_ZLB_MAGIC
JS5FormatError = js5_cs2.JS5FormatError
CS2FormatError = js5_cs2.CS2FormatError
JS5Container = js5_cs2.JS5Container
JS5MasterEntry = js5_cs2.JS5MasterEntry
SQLCache = js5_cs2.SQLCache
SQLCacheEntry = js5_cs2.SQLCacheEntry
decode_js5_container = js5_cs2.decode_js5_container
encode_js5_container = js5_cs2.encode_js5_container
decode_sqlcache_blob = js5_cs2.decode_sqlcache_blob
encode_sqlcache_blob = js5_cs2.encode_sqlcache_blob
decode_master_index = js5_cs2.decode_master_index
decode_cs2_script = js5_cs2.decode_cs2_script
encode_cs2_script = js5_cs2.encode_cs2_script
disassemble_cs2 = js5_cs2.disassemble_cs2

OPENRS2_BASE = "https://archive.openrs2.org"
OPENRS2_UA = "FreeRuneScape-CleanRoom-OpenRS2/0.1 (public cookie-free reader)"
DEFAULT_CACHE_ID = 2777
DEFAULT_RUN_DIR = Path("/tmp/freerunescape-runs/openrs2")


# ---------------------------------------------------------------------------
# DJB2 Name Hash (Signed 32-bit, CP1252 bytes)
# ---------------------------------------------------------------------------


def djb2_hash(name: str) -> int:
    """Compute JS5 signed 32-bit DJB2 hash for an archive group/file name."""
    h = 0
    for b in name.encode("cp1252", errors="replace"):
        sb = b - 256 if b >= 128 else b
        h = ((h << 5) - h + sb) & 0xFFFFFFFF
    return h - 0x100000000 if h >= 0x80000000 else h


# ---------------------------------------------------------------------------
# Full JS5 Reference Table (with group name hashes & per-group file IDs)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class JS5GroupEntry:
    group_id: int
    name_hash: Optional[int]
    crc32: int
    revision: int
    file_count: int
    file_ids: Tuple[int, ...]
    file_name_hashes: Tuple[int, ...]


@dataclasses.dataclass(frozen=True)
class FullReferenceTable:
    protocol: int
    revision: int
    flags: int
    named: bool
    has_whirlpool: bool
    has_sizes: bool
    has_hashes: bool
    groups: Dict[int, JS5GroupEntry]
    by_name_hash: Dict[int, int]

    def group_id_for_name(self, name: str) -> Optional[int]:
        return self.by_name_hash.get(djb2_hash(name))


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


def decode_full_reference_table(payload: bytes) -> FullReferenceTable:
    """Decode a decompressed Index 255 reference table including file IDs and name hashes."""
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

    group_name_hashes: List[Optional[int]]
    if named:
        group_name_hashes = []
        for _ in range(group_count):
            group_name_hashes.append(struct.unpack_from(">i", payload, off)[0])
            off += 4
    else:
        group_name_hashes = [None] * group_count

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

    group_file_ids: List[Tuple[int, ...]] = []
    for fc in group_file_counts:
        fids: List[int] = []
        facc = 0
        for _ in range(fc):
            fdelta, off = _read_smart_uint(payload, off, proto)
            facc += fdelta
            fids.append(facc)
        group_file_ids.append(tuple(fids))

    group_file_name_hashes: List[Tuple[int, ...]] = []
    if named:
        for fc in group_file_counts:
            nh: List[int] = []
            for _ in range(fc):
                nh.append(struct.unpack_from(">i", payload, off)[0])
                off += 4
            group_file_name_hashes.append(tuple(nh))
    else:
        group_file_name_hashes = [() for _ in range(group_count)]

    groups: Dict[int, JS5GroupEntry] = {}
    by_name_hash: Dict[int, int] = {}
    for idx, gid in enumerate(group_ids):
        nhash = group_name_hashes[idx]
        entry = JS5GroupEntry(
            group_id=gid,
            name_hash=nhash,
            crc32=group_crcs[idx],
            revision=group_revisions[idx],
            file_count=group_file_counts[idx],
            file_ids=group_file_ids[idx],
            file_name_hashes=group_file_name_hashes[idx],
        )
        groups[gid] = entry
        if nhash is not None and nhash != -1:
            by_name_hash[nhash] = gid

    return FullReferenceTable(
        protocol=proto,
        revision=revision,
        flags=flags,
        named=named,
        has_whirlpool=has_whirlpool,
        has_sizes=has_sizes,
        has_hashes=has_hashes,
        groups=groups,
        by_name_hash=by_name_hash,
    )


# ---------------------------------------------------------------------------
# JS5 Multi-File Group Splitter / Packer
# ---------------------------------------------------------------------------


def split_js5_group_files(
    payload: bytes, file_ids: Sequence[int]
) -> Dict[int, bytes]:
    """Split a decompressed JS5 group payload into its constituent files."""
    file_count = len(file_ids)
    if file_count == 0:
        return {}
    if file_count == 1:
        return {file_ids[0]: payload}
    if len(payload) < 1:
        raise JS5FormatError("Multi-file group payload is empty")

    chunks = payload[-1]
    if chunks <= 0:
        raise JS5FormatError(f"Invalid JS5 multi-file chunk count: {chunks}")

    table_size = chunks * file_count * 4
    table_start = len(payload) - 1 - table_size
    if table_start < 0:
        raise JS5FormatError(
            f"Truncated JS5 multi-file chunk table: need {table_size + 1}, got {len(payload)}"
        )

    chunk_sizes: List[List[int]] = []
    off = table_start
    for _ in range(chunks):
        acc = 0
        row: List[int] = []
        for _ in range(file_count):
            delta = struct.unpack_from(">i", payload, off)[0]
            off += 4
            acc += delta
            if acc < 0:
                raise JS5FormatError(f"Negative chunk size {acc} in multi-file group")
            row.append(acc)
        chunk_sizes.append(row)

    buffers = [bytearray() for _ in range(file_count)]
    pos = 0
    for row in chunk_sizes:
        for fidx, sz in enumerate(row):
            if pos + sz > table_start:
                raise JS5FormatError(
                    f"Multi-file chunk overflows payload ({pos + sz} > {table_start})"
                )
            buffers[fidx].extend(payload[pos : pos + sz])
            pos += sz

    return {fid: bytes(buffers[i]) for i, fid in enumerate(file_ids)}


def pack_js5_group_files(files: Sequence[Tuple[int, bytes]]) -> bytes:
    """Pack one or more (file_id, data) pairs into a JS5 multi-file group payload."""
    if not files:
        return b""
    if len(files) == 1:
        return files[0][1]

    out = bytearray()
    for _, data in files:
        out.extend(data)

    prev = 0
    for _, data in files:
        delta = len(data) - prev
        out.extend(struct.pack(">i", delta))
        prev = len(data)

    out.append(1)  # 1 chunk
    return bytes(out)


# ---------------------------------------------------------------------------
# Standard 32-round XTEA (Big-Endian 64-bit blocks, JS5 container body)
# ---------------------------------------------------------------------------

_XTEA_DELTA = 0x9E3779B9
_XTEA_ROUNDS = 32


def xtea_decrypt_blocks(data: bytes, key: Sequence[int]) -> bytes:
    """Decrypt complete 8-byte blocks in `data` with 128-bit XTEA key; trailing <8 bytes unchanged."""
    if len(key) != 4:
        raise ValueError("XTEA key must have 4 uint32 words")
    k = [w & 0xFFFFFFFF for w in key]
    if k == [0, 0, 0, 0]:
        return data

    n_blocks = len(data) // 8
    out = bytearray(data)
    for b in range(n_blocks):
        off = b * 8
        v0, v1 = struct.unpack_from(">II", out, off)
        total = (_XTEA_DELTA * _XTEA_ROUNDS) & 0xFFFFFFFF
        for _ in range(_XTEA_ROUNDS):
            v1 = (
                v1
                - ((((v0 << 4) ^ (v0 >> 5)) + v0) ^ (total + k[(total >> 11) & 3]))
            ) & 0xFFFFFFFF
            total = (total - _XTEA_DELTA) & 0xFFFFFFFF
            v0 = (
                v0
                - ((((v1 << 4) ^ (v1 >> 5)) + v1) ^ (total + k[total & 3]))
            ) & 0xFFFFFFFF
        struct.pack_into(">II", out, off, v0, v1)
    return bytes(out)


def xtea_encrypt_blocks(data: bytes, key: Sequence[int]) -> bytes:
    """Encrypt complete 8-byte blocks in `data` with 128-bit XTEA key; trailing <8 bytes unchanged."""
    if len(key) != 4:
        raise ValueError("XTEA key must have 4 uint32 words")
    k = [w & 0xFFFFFFFF for w in key]
    if k == [0, 0, 0, 0]:
        return data

    n_blocks = len(data) // 8
    out = bytearray(data)
    for b in range(n_blocks):
        off = b * 8
        v0, v1 = struct.unpack_from(">II", out, off)
        total = 0
        for _ in range(_XTEA_ROUNDS):
            v0 = (
                v0
                + ((((v1 << 4) ^ (v1 >> 5)) + v1) ^ (total + k[total & 3]))
            ) & 0xFFFFFFFF
            total = (total + _XTEA_DELTA) & 0xFFFFFFFF
            v1 = (
                v1
                + ((((v0 << 4) ^ (v0 >> 5)) + v0) ^ (total + k[(total >> 11) & 3]))
            ) & 0xFFFFFFFF
        struct.pack_into(">II", out, off, v0, v1)
    return bytes(out)


def decode_js5_container_xtea(
    raw: bytes, key: Optional[Sequence[int]] = None
) -> JS5Container:
    """Decode a JS5 container, applying XTEA decryption to bytes [5 : body_end] if key is non-zero."""
    if key is None or list(key) == [0, 0, 0, 0]:
        return decode_js5_container(raw)
    if len(raw) < 5:
        raise JS5FormatError(f"Container too short ({len(raw)} bytes < 5)")
    ctype, clen = struct.unpack_from(">BI", raw, 0)
    header_len = 5 if ctype == COMPRESSION_NONE else 9
    body_end = header_len + clen
    if body_end > len(raw):
        raise JS5FormatError(
            f"Truncated encrypted container: need {body_end}, got {len(raw)}"
        )
    decrypted_body = xtea_decrypt_blocks(raw[5:body_end], key)
    rebuilt = raw[:5] + decrypted_body + raw[body_end:]
    return decode_js5_container(rebuilt)


# ---------------------------------------------------------------------------
# Big-Endian Binary Cursor (OSRS Config & Map Stream Primitives)
# ---------------------------------------------------------------------------


class ByteReader:
    """Big-endian binary reader with OSRS smart integer and CP1252 string helpers."""

    __slots__ = ("buf", "pos", "end")

    def __init__(self, buf: bytes, pos: int = 0, end: Optional[int] = None) -> None:
        self.buf = buf
        self.pos = pos
        self.end = len(buf) if end is None else end

    @property
    def remaining(self) -> int:
        return self.end - self.pos

    def _check(self, n: int) -> None:
        if self.pos + n > self.end:
            raise ValueError(
                f"Unexpected EOF: need {n} bytes at pos={self.pos}, end={self.end}"
            )

    def read_u8(self) -> int:
        self._check(1)
        val = self.buf[self.pos]
        self.pos += 1
        return val

    def read_s8(self) -> int:
        val = self.read_u8()
        return val - 256 if val >= 128 else val

    def read_u16(self) -> int:
        self._check(2)
        val = struct.unpack_from(">H", self.buf, self.pos)[0]
        self.pos += 2
        return val

    def read_s16(self) -> int:
        self._check(2)
        val = struct.unpack_from(">h", self.buf, self.pos)[0]
        self.pos += 2
        return val

    def read_u24(self) -> int:
        self._check(3)
        b0, b1, b2 = self.buf[self.pos : self.pos + 3]
        self.pos += 3
        return (b0 << 16) | (b1 << 8) | b2

    def read_u32(self) -> int:
        self._check(4)
        val = struct.unpack_from(">I", self.buf, self.pos)[0]
        self.pos += 4
        return val

    def read_s32(self) -> int:
        self._check(4)
        val = struct.unpack_from(">i", self.buf, self.pos)[0]
        self.pos += 4
        return val

    def read_u_smart(self) -> int:
        """Unsigned 1-or-2 byte smart: <128 -> 1 byte, else 2 bytes & 0x7FFF."""
        self._check(1)
        peek = self.buf[self.pos]
        if peek < 128:
            self.pos += 1
            return peek
        return self.read_u16() - 32768

    def read_s_smart(self) -> int:
        """Signed 1-or-2 byte smart: <128 -> b - 64, else u16 - 49152."""
        self._check(1)
        peek = self.buf[self.pos]
        if peek < 128:
            self.pos += 1
            return peek - 64
        return self.read_u16() - 49152

    def read_big_smart_or_null(self) -> int:
        """BigSmart2: 4-byte masked int if high bit set, else u16 (65535 -> -1)."""
        self._check(1)
        if self.buf[self.pos] & 0x80:
            return self.read_u32() & 0x7FFFFFFF
        val = self.read_u16()
        return -1 if val == 0xFFFF else val

    def read_varint_sum(self) -> int:
        """Read OSRS incrementing unsigned smart sum (used for map loc delta IDs)."""
        total = 0
        while True:
            chunk = self.read_u_smart()
            total += chunk
            if chunk != 32767:
                return total

    def read_string(self) -> str:
        """Read null-terminated CP1252 string."""
        nul = self.buf.find(b"\x00", self.pos, self.end)
        if nul == -1:
            raise ValueError(f"Unterminated string at pos={self.pos}")
        raw = self.buf[self.pos : nul]
        self.pos = nul + 1
        return raw.decode("cp1252", errors="replace")

    def read_bytes(self, n: int) -> bytes:
        self._check(n)
        out = self.buf[self.pos : self.pos + n]
        self.pos += n
        return out

    def skip(self, n: int) -> None:
        self._check(n)
        self.pos += n


# ---------------------------------------------------------------------------
# OpenRS2 Disk Store Reader (main_file_cache.dat2 + main_file_cache.idx*)
# ---------------------------------------------------------------------------

_SECTOR_SIZE = 520


class DiskStoreReader:
    """Read raw JS5 group containers directly from an extracted OpenRS2 disk store."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.dat2_path = self.cache_dir / "main_file_cache.dat2"
        if not self.dat2_path.is_file():
            raise FileNotFoundError(f"Missing dat2 store: {self.dat2_path}")
        self._dat2 = open(self.dat2_path, "rb")
        self._idx_cache: Dict[int, bytes] = {}

    def close(self) -> None:
        self._dat2.close()

    def __enter__(self) -> "DiskStoreReader":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _load_idx(self, archive_id: int) -> bytes:
        if archive_id not in self._idx_cache:
            idx_path = self.cache_dir / f"main_file_cache.idx{archive_id}"
            self._idx_cache[archive_id] = idx_path.read_bytes()
        return self._idx_cache[archive_id]

    def group_count(self, archive_id: int) -> int:
        return len(self._load_idx(archive_id)) // 6

    def read_group(self, archive_id: int, group_id: int) -> Optional[bytes]:
        idx = self._load_idx(archive_id)
        entry_off = group_id * 6
        if entry_off + 6 > len(idx):
            return None
        b = idx[entry_off : entry_off + 6]
        size = (b[0] << 16) | (b[1] << 8) | b[2]
        sector = (b[3] << 16) | (b[4] << 8) | b[5]
        if size == 0 or sector == 0:
            return None

        extended = group_id > 0xFFFF
        hdr_len = 10 if extended else 8
        data_per_sector = _SECTOR_SIZE - hdr_len

        out = bytearray()
        remaining = size
        chunk = 0
        while remaining > 0:
            if sector == 0:
                raise JS5FormatError(
                    f"Unexpected sector 0 in archive={archive_id} group={group_id}"
                )
            self._dat2.seek(sector * _SECTOR_SIZE)
            sec = self._dat2.read(_SECTOR_SIZE)
            if len(sec) < hdr_len:
                raise JS5FormatError(f"Truncated sector {sector} in dat2")
            if extended:
                sec_gid, sec_chunk = struct.unpack_from(">IH", sec, 0)
                next_sector = (sec[6] << 16) | (sec[7] << 8) | sec[8]
                sec_idx = sec[9]
            else:
                sec_gid, sec_chunk = struct.unpack_from(">HH", sec, 0)
                next_sector = (sec[4] << 16) | (sec[5] << 8) | sec[6]
                sec_idx = sec[7]

            if sec_gid != group_id or sec_chunk != chunk or sec_idx != (archive_id & 0xFF):
                raise JS5FormatError(
                    f"Sector mismatch at {sector}: got (gid={sec_gid}, chunk={sec_chunk}, idx={sec_idx}), "
                    f"expected ({group_id}, {chunk}, {archive_id & 0xFF})"
                )

            take = min(remaining, data_per_sector)
            out.extend(sec[hdr_len : hdr_len + take])
            remaining -= take
            sector = next_sector
            chunk += 1

        return bytes(out)


def extract_disk_zip(
    zip_path: Path, dest_dir: Path, archives: Optional[Sequence[int]] = None
) -> Path:
    """Extract dat2 and selected idx files from an OpenRS2 disk.zip into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    wanted = None
    if archives is not None:
        wanted = {"main_file_cache.dat2"} | {
            f"main_file_cache.idx{a}" for a in archives
        }

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            base = os.path.basename(member.filename)
            if not base.startswith("main_file_cache."):
                continue
            if wanted is not None and base not in wanted:
                continue
            target = dest_dir / base
            if target.is_file() and target.stat().st_size == member.file_size:
                continue
            with zf.open(member, "r") as src, open(target, "wb") as dst:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    dst.write(chunk)
    return dest_dir


# ---------------------------------------------------------------------------
# Cookie-Free Public OpenRS2 HTTP Client (with local /tmp caching)
# ---------------------------------------------------------------------------


class OpenRS2Client:
    """Cookie-free public OpenRS2 archive fetcher with optional local /tmp disk cache."""

    def __init__(
        self,
        cache_id: int = DEFAULT_CACHE_ID,
        cache_dir: Optional[Path] = None,
        timeout: float = 30.0,
    ) -> None:
        self.cache_id = cache_id
        self.cache_dir = Path(cache_dir) if cache_dir is not None else (
            DEFAULT_RUN_DIR / f"cache_{cache_id}"
        )
        self.timeout = timeout
        self._headers = {"User-Agent": OPENRS2_UA}

    def _http_get(self, path: str) -> bytes:
        url = f"{OPENRS2_BASE}{path}"
        req = urllib.request.Request(url, headers=self._headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return resp.read()

    def fetch_group(self, archive_id: int, group_id: int) -> bytes:
        local = self.cache_dir / "groups" / str(archive_id) / f"{group_id}.dat"
        if local.is_file():
            return local.read_bytes()
        data = self._http_get(
            f"/caches/runescape/{self.cache_id}/archives/{archive_id}/groups/{group_id}.dat"
        )
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(data)
        return data

    def fetch_master_index(self) -> List[JS5MasterEntry]:
        raw = self.fetch_group(255, 255)
        ctr = decode_js5_container(raw)
        return decode_master_index(ctr.payload)

    def fetch_reference_table(self, archive_id: int) -> FullReferenceTable:
        raw = self.fetch_group(255, archive_id)
        ctr = decode_js5_container(raw)
        return decode_full_reference_table(ctr.payload)

    def fetch_keys(self) -> Dict[int, Tuple[int, int, int, int]]:
        local = self.cache_dir / "keys.json"
        if local.is_file():
            entries = json.loads(local.read_text(encoding="utf-8"))
        else:
            raw = self._http_get(f"/caches/runescape/{self.cache_id}/keys.json")
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(raw)
            entries = json.loads(raw.decode("utf-8"))
        out: Dict[int, Tuple[int, int, int, int]] = {}
        for item in entries:
            if item.get("archive") == 5 and "group" in item and "key" in item:
                k = item["key"]
                if len(k) == 4:
                    out[int(item["group"])] = (int(k[0]), int(k[1]), int(k[2]), int(k[3]))
        return out

    def download_disk_zip(self) -> Path:
        dest = self.cache_dir / "disk.zip"
        if dest.is_file() and dest.stat().st_size > 0:
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".zip.part")
        url = f"{OPENRS2_BASE}/caches/runescape/{self.cache_id}/disk.zip"
        req = urllib.request.Request(url, headers=self._headers)
        with urllib.request.urlopen(req, timeout=max(self.timeout, 120.0)) as resp, open(
            tmp, "wb"
        ) as fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
        tmp.replace(dest)
        return dest
