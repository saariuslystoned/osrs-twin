#!/usr/bin/env python3
"""Clean-room Archive 12 (CS2 Scripts) batch decoder and SQLite cross-reference indexer.

Pure Python 3 stdlib only. Builds a normalized SQLite cross-reference index
linking CS2 scripts, varbits, varps, interface widgets, script call graphs,
and opcode histograms from OpenRS2 public caches (default: cache #2777,
OSRS build 243).

Modes:
  --full              Download/extract disk.zip (archives 12 & 255) into /tmp and
                      index every Archive 12 script into SQLite.
  --smoke             Fetch only Index 255/12 + a small sample of groups via HTTP
                      (without downloading disk.zip) and build a smoke index.
  --mock              Run fully offline synthetic clean-room fixtures & queries.
  --query-varbit ID   Query scripts, widgets, and call links for a varbit ID.
  --query-varp ID     Query scripts, widgets, and call links for a varp ID.
  --query-interface ID Query scripts, components, varbits, and varps for an interface.
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import os
import sqlite3
import struct
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    from . import openrs2_io as oio
except ImportError:
    _THIS_DIR = Path(__file__).resolve().parent
    if str(_THIS_DIR) not in sys.path:
        sys.path.insert(0, str(_THIS_DIR))
    import openrs2_io as oio  # type: ignore[no-redef]

js5_cs2 = oio.js5_cs2

# ---------------------------------------------------------------------------
# Build-243-aware CS2 Opcode Metadata & Decoder Extension
# ---------------------------------------------------------------------------

OP_INT = js5_cs2.OP_INT
OP_STRING = js5_cs2.OP_STRING
OP_LONG = js5_cs2.OP_LONG
OP_BYTE = js5_cs2.OP_BYTE

# Exact build-243 CS2 wire operand width classes:
#   {21, 38, 39, 62, 63} -> uint8, 3 -> string, 61 -> int64, <100 -> int32, >=100 -> uint8
B243_LONG_OPCODES = js5_cs2.LONG_OPERAND_OPCODES
B243_STRING_OPCODES = js5_cs2.STRING_OPERAND_OPCODES
B243_BYTE_LOW_OPCODES = js5_cs2.BYTE_OPERAND_LOW_OPCODES
B243_BRANCH_OPCODES = js5_cs2.BRANCH_OPCODES
B243_CONTROL_BARRIER_OPCODES = B243_BRANCH_OPCODES | frozenset({21, 40, 60})

# Additional build-243 core + common widget/stdlib mnemonics beyond js5_cs2.CS2_OPCODES.
B243_EXTRA_OPCODES: Dict[
    int, Tuple[str, Optional[int], Optional[int], Optional[int], bool]
] = {
    51: ("PUSH_VARC_LONG", 0, 0, +1, False),
    52: ("POP_VARC_LONG", 0, 0, -1, False),
    61: ("PUSH_CONST_LONG", 0, 0, +1, False),
    62: ("POP_LONG_DISCARD", 0, 0, -1, False),
    63: ("PUSH_CONST_NULL", 0, +1, 0, False),
    64: ("PUSH_VARP_LONG", 0, 0, +1, False),
    65: ("POP_VARP_LONG", 0, 0, -1, False),
    68: ("BRANCH_LONG_NOT", 0, 0, -2, True),
    69: ("BRANCH_LONG_EQUALS", 0, 0, -2, True),
    70: ("BRANCH_LONG_LESS_THAN", 0, 0, -2, True),
    71: ("BRANCH_LONG_GREATER_THAN", 0, 0, -2, True),
    72: ("BRANCH_LONG_LESS_THAN_OR_EQUALS", 0, 0, -2, True),
    73: ("BRANCH_LONG_GREATER_THAN_OR_EQUALS", 0, 0, -2, True),
    # Common CC_* / IF_* widget opcodes (100..2999)
    100: ("CC_CREATE", -3, 0, 0, False),
    101: ("CC_DELETE", 0, 0, 0, False),
    102: ("CC_DELETEALL", -1, 0, 0, False),
    1000: ("CC_SETPOSITION", -4, 0, 0, False),
    1001: ("CC_SETSIZE", -4, 0, 0, False),
    1003: ("CC_SETHIDE", -1, 0, 0, False),
    1101: ("CC_SETCOLOUR", -1, 0, 0, False),
    1103: ("CC_SETTRANS", -1, 0, 0, False),
    1105: ("CC_SETGRAPHIC", -1, 0, 0, False),
    1112: ("CC_SETTEXT", 0, -1, 0, False),
    1113: ("CC_SETTEXTFONT", -1, 0, 0, False),
    1114: ("CC_SETTEXTALIGN", -3, 0, 0, False),
    1115: ("CC_SETTEXTSHADOW", -1, 0, 0, False),
    1300: ("CC_SETOP", -1, -1, 0, False),
    1409: ("CC_SETONOP", None, None, None, False),
    2000: ("IF_SETPOSITION", -5, 0, 0, False),
    2001: ("IF_SETSIZE", -5, 0, 0, False),
    2003: ("IF_SETHIDE", -2, 0, 0, False),
    2101: ("IF_SETCOLOUR", -2, 0, 0, False),
    2103: ("IF_SETTRANS", -2, 0, 0, False),
    2105: ("IF_SETGRAPHIC", -2, 0, 0, False),
    2112: ("IF_SETTEXT", -1, -1, 0, False),
    2300: ("IF_SETOP", -2, -1, 0, False),
    2409: ("IF_SETONOP", None, None, None, False),
    2500: ("IF_GETX", 0, 0, 0, False),
    2501: ("IF_GETY", 0, 0, 0, False),
    2502: ("IF_GETWIDTH", 0, 0, 0, False),
    2503: ("IF_GETHEIGHT", 0, 0, 0, False),
    2504: ("IF_GETHIDE", 0, 0, 0, False),
    2505: ("IF_GETLAYER", 0, 0, 0, False),
    2600: ("IF_GETSCROLLX", 0, 0, 0, False),
    2601: ("IF_GETSCROLLY", 0, 0, 0, False),
    2602: ("IF_GETTEXT", -1, +1, 0, False),
    2700: ("IF_GETINVOBJECT", 0, 0, 0, False),
    2701: ("IF_GETINVCOUNT", 0, 0, 0, False),
    2702: ("IF_HASSUB", 0, 0, 0, False),
    2706: ("IF_GETTOP", +1, 0, 0, False),
}

B243_OPCODES: Dict[
    int, Tuple[str, Optional[int], Optional[int], Optional[int], bool]
] = {**js5_cs2.CS2_OPCODES, **B243_EXTRA_OPCODES}

# Widget opcodes that directly accept a packed component ID on the int stack.
DIRECT_COMPONENT_OPCODES = frozenset({100, 102, 200, 201})

# Packed component heuristic bounds: (interface_id << 16) | child_id
MIN_INTERFACE_ID = 1
MAX_INTERFACE_ID = 1024
MIN_CHILD_ID = 0
MAX_CHILD_ID = 4096
DIRECT_IF_LOOKAHEAD = 5

DEFAULT_DB_PATH = oio.DEFAULT_RUN_DIR / "cs2_index.sqlite"
DEFAULT_SMOKE_DB_PATH = oio.DEFAULT_RUN_DIR / "cs2_index_smoke.sqlite"


def operand_kind_b243(opcode: int) -> str:
    """Return wire operand class for an OSRS build-243 CS2 opcode."""
    if opcode in B243_STRING_OPCODES:
        return OP_STRING
    if opcode in B243_LONG_OPCODES:
        return OP_LONG
    if opcode >= 100 or opcode in B243_BYTE_LOW_OPCODES:
        return OP_BYTE
    return OP_INT


def mnemonic_for_opcode(opcode: int) -> str:
    meta = B243_OPCODES.get(opcode)
    return meta[0] if meta is not None else f"OP_{opcode}"


def _try_decode_body_b243(
    buf: bytes, body_end: int, expected_count: int
) -> Optional[Tuple[str, List[js5_cs2.CS2Instruction]]]:
    null_pos = buf.find(b"\x00", 0, body_end)
    if null_pos == -1:
        return None
    name = buf[:null_pos].decode("latin-1")
    off = null_pos + 1
    instructions: List[js5_cs2.CS2Instruction] = []

    for pc in range(expected_count):
        if off + 2 > body_end:
            return None
        ins_off = off
        opcode = struct.unpack_from(">H", buf, off)[0]
        off += 2
        kind = operand_kind_b243(opcode)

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

        meta = B243_OPCODES.get(opcode)
        if meta is not None:
            mnemonic, i_delta, o_delta, l_delta, _ = meta
        else:
            mnemonic = f"OP_{opcode}"
            i_delta = o_delta = l_delta = None

        if opcode == 37:
            o_delta = 1 - int(operand)

        branch_target: Optional[int] = None
        if opcode in B243_BRANCH_OPCODES:
            branch_target = pc + 1 + int(operand)

        instructions.append(
            js5_cs2.CS2Instruction(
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


def decode_cs2_script_b243(
    payload: bytes, header_format: str = "auto"
) -> js5_cs2.CS2Script:
    """Decode a CS2 script payload with full OSRS build-243 opcode support."""
    if len(payload) < 15:
        raise js5_cs2.CS2FormatError(f"CS2 payload too short ({len(payload)} bytes)")

    switch_block_size = struct.unpack_from(">H", payload, len(payload) - 2)[0]
    switch_start = len(payload) - 2 - switch_block_size
    if switch_start < 12:
        raise js5_cs2.CS2FormatError(
            f"Invalid switch_block_size={switch_block_size} for {len(payload)}-byte payload"
        )
    switch_tables = js5_cs2._parse_switch_tables(payload, switch_start, len(payload) - 2)

    if header_format == "auto":
        candidates = ("modern_16", "classic_12")
    elif header_format in ("modern_16", "classic_12"):
        candidates = (header_format,)
    else:
        raise js5_cs2.CS2FormatError(f"Unknown header_format: {header_format}")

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

        decoded = _try_decode_body_b243(payload, meta_start, icount)
        if decoded is None:
            continue

        name, instructions = decoded
        targets: Set[int] = set()
        for ins in instructions:
            if ins.branch_target is not None:
                targets.add(ins.branch_target)
            elif ins.opcode == 60:
                tbl_idx = int(ins.operand)
                if 0 <= tbl_idx < len(switch_tables):
                    for rel in switch_tables[tbl_idx].values():
                        targets.add(ins.pc + 1 + rel)

        return js5_cs2.CS2Script(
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
            stack_summary=js5_cs2._compute_stack_summary(instructions),
        )

    raise js5_cs2.CS2FormatError(
        "Failed to decode CS2 script with build-243 modern_16 or classic_12 trailer layout"
    )


def encode_cs2_script_b243(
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
    """Assemble a build-243 CS2 script payload (supports opcode 61 int64 constants)."""
    buf = bytearray()
    buf.extend(name.encode("latin-1"))
    buf.append(0)

    for opcode, operand in instructions:
        buf.extend(struct.pack(">H", opcode))
        kind = operand_kind_b243(opcode)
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
        raise js5_cs2.CS2FormatError(f"Unsupported header_format: {header_format}")

    sw_buf = bytearray()
    sw_buf.append(len(switch_tables))
    for tbl in switch_tables:
        sw_buf.extend(struct.pack(">H", len(tbl)))
        for case_val, rel_off in tbl.items():
            sw_buf.extend(struct.pack(">ii", int(case_val), int(rel_off)))

    buf.extend(sw_buf)
    buf.extend(struct.pack(">H", len(sw_buf)))
    return bytes(buf)


# ---------------------------------------------------------------------------
# Cross-Reference Extraction (Varbits, Varps, Widgets, Calls, Opcodes)
# ---------------------------------------------------------------------------


def unpack_component_id(value: int) -> Optional[Tuple[int, int]]:
    """Return (interface_id, child_id) if `value` matches packed component layout."""
    if not isinstance(value, int) or value <= 0 or value > 0x7FFFFFFF:
        return None
    interface_id = (value >> 16) & 0xFFFF
    child_id = value & 0xFFFF
    if (
        MIN_INTERFACE_ID <= interface_id <= MAX_INTERFACE_ID
        and MIN_CHILD_ID <= child_id <= MAX_CHILD_ID
    ):
        return interface_id, child_id
    return None


def _is_direct_component_op(opcode: int) -> bool:
    return opcode in DIRECT_COMPONENT_OPCODES or (2000 <= opcode <= 2999)


def _is_widget_op(opcode: int) -> bool:
    return 100 <= opcode <= 2999


@dataclasses.dataclass
class ScriptExtraction:
    script_id: int
    name: str
    header_format: str
    instruction_count: int
    local_int_count: int
    local_obj_count: int
    local_long_count: int
    int_arg_count: int
    obj_arg_count: int
    long_arg_count: int
    branch_count: int
    switch_count: int
    decode_status: str
    error_msg: Optional[str]
    varbit_refs: Dict[Tuple[int, str], int]
    varp_refs: Dict[Tuple[int, str], int]
    widget_refs: Dict[Tuple[int, int, int, str], int]
    script_calls: Dict[int, int]
    opcode_counts: Dict[int, int]


def extract_script_refs(script_id: int, payload: bytes) -> ScriptExtraction:
    """Decode one CS2 script payload and extract all cross-references."""
    if len(payload) < 15:
        return ScriptExtraction(
            script_id=script_id,
            name="",
            header_format="",
            instruction_count=0,
            local_int_count=0,
            local_obj_count=0,
            local_long_count=0,
            int_arg_count=0,
            obj_arg_count=0,
            long_arg_count=0,
            branch_count=0,
            switch_count=0,
            decode_status="stub",
            error_msg=f"Stub/placeholder payload ({len(payload)} bytes)",
            varbit_refs={},
            varp_refs={},
            widget_refs={},
            script_calls={},
            opcode_counts={},
        )

    try:
        script = decode_cs2_script_b243(payload)
    except Exception as exc:  # noqa: BLE001
        return ScriptExtraction(
            script_id=script_id,
            name="",
            header_format="",
            instruction_count=0,
            local_int_count=0,
            local_obj_count=0,
            local_long_count=0,
            int_arg_count=0,
            obj_arg_count=0,
            long_arg_count=0,
            branch_count=0,
            switch_count=0,
            decode_status="error",
            error_msg=str(exc),
            varbit_refs={},
            varp_refs={},
            widget_refs={},
            script_calls={},
            opcode_counts={},
        )

    varbit_refs: Dict[Tuple[int, str], int] = collections.Counter()
    varp_refs: Dict[Tuple[int, str], int] = collections.Counter()
    widget_refs: Dict[Tuple[int, int, int, str], int] = collections.Counter()
    script_calls: Dict[int, int] = collections.Counter()
    opcode_counts: Dict[int, int] = collections.Counter()

    insns = script.instructions
    n_insns = len(insns)
    branch_count = 0
    switch_count = 0
    has_widget_ops = any(_is_widget_op(ins.opcode) for ins in insns)

    for idx, ins in enumerate(insns):
        op = ins.opcode
        opcode_counts[op] += 1

        if op in B243_BRANCH_OPCODES:
            branch_count += 1
        elif op == 60:
            switch_count += 1
        elif op == 25:
            varbit_refs[(int(ins.operand), "read")] += 1
        elif op == 27:
            varbit_refs[(int(ins.operand), "write")] += 1
        elif op == 1:
            varp_refs[(int(ins.operand), "read")] += 1
        elif op == 2:
            varp_refs[(int(ins.operand), "write")] += 1
        elif op == 40:
            script_calls[int(ins.operand)] += 1
        elif op == 0:
            unpacked = unpack_component_id(int(ins.operand))
            if unpacked is None:
                continue
            iface_id, child_id = unpacked
            # Avoid false positives on color literals immediately fed to CC_SETCOLOUR (1101)
            next_op = insns[idx + 1].opcode if idx + 1 < n_insns else -1
            if next_op == 1101:
                continue

            is_direct = False
            is_color_arg = False
            limit = min(n_insns, idx + 1 + DIRECT_IF_LOOKAHEAD)
            for j in range(idx + 1, limit):
                wop = insns[j].opcode
                if wop in B243_CONTROL_BARRIER_OPCODES:
                    break
                if _is_direct_component_op(wop):
                    # For IF_SETCOLOUR (2101), stack order is (color, component):
                    # only treat the last int push immediately before 2101 as component.
                    if wop == 2101 and j > idx + 1:
                        is_color_arg = True
                        break
                    is_direct = True
                    break

            if is_color_arg:
                continue
            if is_direct:
                widget_refs[(int(ins.operand), iface_id, child_id, "direct_if_arg")] += 1
            elif has_widget_ops:
                widget_refs[
                    (int(ins.operand), iface_id, child_id, "script_const_with_widget_ops")
                ] += 1

    return ScriptExtraction(
        script_id=script_id,
        name=script.name,
        header_format=script.header_format,
        instruction_count=script.instruction_count,
        local_int_count=script.local_int_count,
        local_obj_count=script.local_obj_count,
        local_long_count=script.local_long_count,
        int_arg_count=script.int_arg_count,
        obj_arg_count=script.obj_arg_count,
        long_arg_count=script.long_arg_count,
        branch_count=branch_count,
        switch_count=switch_count,
        decode_status="ok",
        error_msg=None,
        varbit_refs=dict(varbit_refs),
        varp_refs=dict(varp_refs),
        widget_refs=dict(widget_refs),
        script_calls=dict(script_calls),
        opcode_counts=dict(opcode_counts),
    )


# ---------------------------------------------------------------------------
# SQLite Schema Creation & Indexing
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE scripts (
    script_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    header_format TEXT NOT NULL,
    instruction_count INTEGER NOT NULL,
    local_int_count INTEGER NOT NULL,
    local_obj_count INTEGER NOT NULL,
    local_long_count INTEGER NOT NULL,
    int_arg_count INTEGER NOT NULL,
    obj_arg_count INTEGER NOT NULL,
    long_arg_count INTEGER NOT NULL,
    branch_count INTEGER NOT NULL,
    switch_count INTEGER NOT NULL,
    decode_status TEXT NOT NULL,
    error_msg TEXT
);

CREATE TABLE varbit_refs (
    script_id INTEGER NOT NULL,
    varbit_id INTEGER NOT NULL,
    access_kind TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (script_id, varbit_id, access_kind)
);

CREATE TABLE varp_refs (
    script_id INTEGER NOT NULL,
    varp_id INTEGER NOT NULL,
    access_kind TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (script_id, varp_id, access_kind)
);

CREATE TABLE widget_refs (
    script_id INTEGER NOT NULL,
    packed_component INTEGER NOT NULL,
    interface_id INTEGER NOT NULL,
    child_id INTEGER NOT NULL,
    source_kind TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (script_id, packed_component, source_kind)
);

CREATE TABLE script_calls (
    caller_id INTEGER NOT NULL,
    callee_id INTEGER NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (caller_id, callee_id)
);

CREATE TABLE opcode_hist (
    opcode INTEGER PRIMARY KEY,
    mnemonic TEXT NOT NULL,
    total_count INTEGER NOT NULL,
    script_count INTEGER NOT NULL
);

CREATE INDEX idx_varbit_refs_varbit_id ON varbit_refs(varbit_id);
CREATE INDEX idx_varp_refs_varp_id ON varp_refs(varp_id);
CREATE INDEX idx_widget_refs_interface_id ON widget_refs(interface_id);
CREATE INDEX idx_widget_refs_packed_component ON widget_refs(packed_component);
CREATE INDEX idx_script_calls_callee_id ON script_calls(callee_id);
"""


def build_sqlite_index(
    script_payloads: Iterable[Tuple[int, bytes]],
    db_path: Path,
    *,
    cache_id: int,
    mode: str,
    archive_revision: Optional[int] = None,
) -> Dict[str, Any]:
    """Decode all `(script_id, payload)` items into a fresh SQLite DB and return stats."""
    t0 = time.monotonic()
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = db_path.with_name(f".{db_path.name}.{os.getpid()}.tmp")
    if tmp_db.exists():
        tmp_db.unlink()

    conn = sqlite3.connect(str(tmp_db))
    try:
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = MEMORY")
        conn.executescript(SCHEMA_SQL)

        script_rows: List[Tuple[Any, ...]] = []
        varbit_rows: List[Tuple[int, int, str, int]] = []
        varp_rows: List[Tuple[int, int, str, int]] = []
        widget_rows: List[Tuple[int, int, int, int, str, int]] = []
        call_rows: List[Tuple[int, int, int]] = []

        opcode_totals: Dict[int, int] = collections.Counter()
        opcode_script_counts: Dict[int, int] = collections.Counter()

        for script_id, payload in script_payloads:
            ext = extract_script_refs(script_id, payload)
            script_rows.append(
                (
                    ext.script_id,
                    ext.name,
                    ext.header_format,
                    ext.instruction_count,
                    ext.local_int_count,
                    ext.local_obj_count,
                    ext.local_long_count,
                    ext.int_arg_count,
                    ext.obj_arg_count,
                    ext.long_arg_count,
                    ext.branch_count,
                    ext.switch_count,
                    ext.decode_status,
                    ext.error_msg,
                )
            )
            for (vbid, kind), cnt in ext.varbit_refs.items():
                varbit_rows.append((ext.script_id, vbid, kind, cnt))
            for (vpid, kind), cnt in ext.varp_refs.items():
                varp_rows.append((ext.script_id, vpid, kind, cnt))
            for (packed, iface_id, child_id, skind), cnt in ext.widget_refs.items():
                widget_rows.append((ext.script_id, packed, iface_id, child_id, skind, cnt))
            for callee_id, cnt in ext.script_calls.items():
                call_rows.append((ext.script_id, callee_id, cnt))
            for op, cnt in ext.opcode_counts.items():
                opcode_totals[op] += cnt
                opcode_script_counts[op] += 1

        with conn:
            conn.executemany(
                """
                INSERT INTO scripts (
                    script_id, name, header_format, instruction_count,
                    local_int_count, local_obj_count, local_long_count,
                    int_arg_count, obj_arg_count, long_arg_count,
                    branch_count, switch_count, decode_status, error_msg
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                script_rows,
            )
            conn.executemany(
                "INSERT INTO varbit_refs (script_id, varbit_id, access_kind, count) VALUES (?, ?, ?, ?)",
                varbit_rows,
            )
            conn.executemany(
                "INSERT INTO varp_refs (script_id, varp_id, access_kind, count) VALUES (?, ?, ?, ?)",
                varp_rows,
            )
            conn.executemany(
                """
                INSERT INTO widget_refs (
                    script_id, packed_component, interface_id, child_id, source_kind, count
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                widget_rows,
            )
            conn.executemany(
                "INSERT INTO script_calls (caller_id, callee_id, count) VALUES (?, ?, ?)",
                call_rows,
            )
            conn.executemany(
                "INSERT INTO opcode_hist (opcode, mnemonic, total_count, script_count) VALUES (?, ?, ?, ?)",
                [
                    (op, mnemonic_for_opcode(op), opcode_totals[op], opcode_script_counts[op])
                    for op in sorted(opcode_totals)
                ],
            )

        elapsed = round(time.monotonic() - t0, 3)
        stats = compute_sanitized_stats(
            conn,
            cache_id=cache_id,
            mode=mode,
            archive_revision=archive_revision,
            elapsed_seconds=elapsed,
        )
        conn.close()
        tmp_db.replace(db_path)
        return stats
    except Exception:
        conn.close()
        if tmp_db.exists():
            tmp_db.unlink()
        raise


def compute_sanitized_stats(
    conn: sqlite3.Connection,
    *,
    cache_id: int,
    mode: str,
    archive_revision: Optional[int] = None,
    elapsed_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute compact sanitized aggregate statistics from an indexed SQLite DB.

    Never includes host user paths, raw bytecode, or script string literals.
    """
    cur = conn.cursor()

    total_scripts = cur.execute("SELECT COUNT(*) FROM scripts").fetchone()[0]
    status_counts = dict(
        cur.execute(
            "SELECT decode_status, COUNT(*) FROM scripts GROUP BY decode_status ORDER BY decode_status"
        ).fetchall()
    )
    decoded_ok = status_counts.get("ok", 0)
    stub_scripts = status_counts.get("stub", 0)
    decode_errors = status_counts.get("error", 0)
    non_stub = max(total_scripts - stub_scripts, 0)

    header_formats = dict(
        cur.execute(
            "SELECT header_format, COUNT(*) FROM scripts WHERE decode_status = 'ok' "
            "GROUP BY header_format ORDER BY header_format"
        ).fetchall()
    )

    agg_row = cur.execute(
        """
        SELECT
            COALESCE(SUM(instruction_count), 0),
            COALESCE(MAX(instruction_count), 0),
            COALESCE(SUM(branch_count), 0),
            COALESCE(SUM(switch_count), 0)
        FROM scripts WHERE decode_status = 'ok'
        """
    ).fetchone()

    varbit_rows = cur.execute("SELECT COUNT(*) FROM varbit_refs").fetchone()[0]
    distinct_varbits = cur.execute("SELECT COUNT(DISTINCT varbit_id) FROM varbit_refs").fetchone()[0]
    varbit_by_kind = dict(
        cur.execute(
            "SELECT access_kind, COUNT(*) FROM varbit_refs GROUP BY access_kind ORDER BY access_kind"
        ).fetchall()
    )
    varbit_scripts = cur.execute("SELECT COUNT(DISTINCT script_id) FROM varbit_refs").fetchone()[0]

    varp_rows = cur.execute("SELECT COUNT(*) FROM varp_refs").fetchone()[0]
    distinct_varps = cur.execute("SELECT COUNT(DISTINCT varp_id) FROM varp_refs").fetchone()[0]
    varp_by_kind = dict(
        cur.execute(
            "SELECT access_kind, COUNT(*) FROM varp_refs GROUP BY access_kind ORDER BY access_kind"
        ).fetchall()
    )
    varp_scripts = cur.execute("SELECT COUNT(DISTINCT script_id) FROM varp_refs").fetchone()[0]

    widget_rows = cur.execute("SELECT COUNT(*) FROM widget_refs").fetchone()[0]
    distinct_components = cur.execute(
        "SELECT COUNT(DISTINCT packed_component) FROM widget_refs"
    ).fetchone()[0]
    distinct_interfaces = cur.execute(
        "SELECT COUNT(DISTINCT interface_id) FROM widget_refs"
    ).fetchone()[0]
    widget_by_source = dict(
        cur.execute(
            "SELECT source_kind, COUNT(*) FROM widget_refs GROUP BY source_kind ORDER BY source_kind"
        ).fetchall()
    )
    widget_scripts = cur.execute("SELECT COUNT(DISTINCT script_id) FROM widget_refs").fetchone()[0]

    call_edges = cur.execute("SELECT COUNT(*) FROM script_calls").fetchone()[0]
    call_invocations = cur.execute("SELECT COALESCE(SUM(count), 0) FROM script_calls").fetchone()[0]
    distinct_callers = cur.execute("SELECT COUNT(DISTINCT caller_id) FROM script_calls").fetchone()[0]
    distinct_callees = cur.execute("SELECT COUNT(DISTINCT callee_id) FROM script_calls").fetchone()[0]

    distinct_opcodes = cur.execute("SELECT COUNT(*) FROM opcode_hist").fetchone()[0]

    top_opcodes = [
        {
            "opcode": op,
            "mnemonic": mn,
            "total_count": tc,
            "script_count": sc,
        }
        for op, mn, tc, sc in cur.execute(
            "SELECT opcode, mnemonic, total_count, script_count "
            "FROM opcode_hist ORDER BY total_count DESC LIMIT 20"
        ).fetchall()
    ]

    top_varbits = [
        {"varbit_id": vbid, "script_count": sc, "total_refs": tr}
        for vbid, sc, tr in cur.execute(
            "SELECT varbit_id, COUNT(DISTINCT script_id) AS sc, SUM(count) AS tr "
            "FROM varbit_refs GROUP BY varbit_id ORDER BY sc DESC, tr DESC LIMIT 15"
        ).fetchall()
    ]

    top_varps = [
        {"varp_id": vpid, "script_count": sc, "total_refs": tr}
        for vpid, sc, tr in cur.execute(
            "SELECT varp_id, COUNT(DISTINCT script_id) AS sc, SUM(count) AS tr "
            "FROM varp_refs GROUP BY varp_id ORDER BY sc DESC, tr DESC LIMIT 15"
        ).fetchall()
    ]

    top_interfaces = [
        {"interface_id": iid, "script_count": sc, "distinct_components": dc, "total_refs": tr}
        for iid, sc, dc, tr in cur.execute(
            "SELECT interface_id, COUNT(DISTINCT script_id) AS sc, "
            "COUNT(DISTINCT packed_component) AS dc, SUM(count) AS tr "
            "FROM widget_refs GROUP BY interface_id ORDER BY sc DESC, tr DESC LIMIT 15"
        ).fetchall()
    ]

    top_callees = [
        {"callee_id": cid, "caller_count": cc, "total_calls": tc}
        for cid, cc, tc in cur.execute(
            "SELECT callee_id, COUNT(DISTINCT caller_id) AS cc, SUM(count) AS tc "
            "FROM script_calls GROUP BY callee_id ORDER BY cc DESC, tc DESC LIMIT 15"
        ).fetchall()
    ]

    return {
        "schema_version": 1,
        "cache_id": cache_id,
        "archive_id": 12,
        "archive_revision": archive_revision,
        "mode": mode,
        "elapsed_seconds": elapsed_seconds,
        "scripts": {
            "total": total_scripts,
            "decoded_ok": decoded_ok,
            "stub_placeholder": stub_scripts,
            "decode_errors": decode_errors,
            "decode_success_rate": round(decoded_ok / total_scripts, 6) if total_scripts else 0.0,
            "non_stub_decode_success_rate": round(decoded_ok / non_stub, 6) if non_stub else 0.0,
            "header_formats": header_formats,
            "total_instructions": agg_row[0],
            "max_instructions_per_script": agg_row[1],
            "total_branches": agg_row[2],
            "total_switches": agg_row[3],
        },
        "varbit_refs": {
            "row_count": varbit_rows,
            "distinct_varbits": distinct_varbits,
            "scripts_with_varbits": varbit_scripts,
            "by_access_kind": varbit_by_kind,
            "top_varbits": top_varbits,
        },
        "varp_refs": {
            "row_count": varp_rows,
            "distinct_varps": distinct_varps,
            "scripts_with_varps": varp_scripts,
            "by_access_kind": varp_by_kind,
            "top_varps": top_varps,
        },
        "widget_refs": {
            "row_count": widget_rows,
            "distinct_components": distinct_components,
            "distinct_interfaces": distinct_interfaces,
            "scripts_with_widgets": widget_scripts,
            "by_source_kind": widget_by_source,
            "top_interfaces": top_interfaces,
        },
        "script_calls": {
            "edge_count": call_edges,
            "total_invocations": call_invocations,
            "distinct_callers": distinct_callers,
            "distinct_callees": distinct_callees,
            "top_callees": top_callees,
        },
        "opcodes": {
            "distinct_opcodes": distinct_opcodes,
            "top_opcodes": top_opcodes,
        },
    }


# ---------------------------------------------------------------------------
# Cross-Reference Query Helpers
# ---------------------------------------------------------------------------


def query_varbit(db_path: Path, varbit_id: int) -> Dict[str, Any]:
    """Query scripts referencing a varbit ID along with linked widgets and script calls."""
    with sqlite3.connect(str(db_path)) as conn:
        cur = conn.cursor()
        rows = cur.execute(
            """
            SELECT vr.script_id, vr.access_kind, vr.count, s.instruction_count, s.header_format
            FROM varbit_refs vr
            JOIN scripts s ON s.script_id = vr.script_id
            WHERE vr.varbit_id = ?
            ORDER BY vr.script_id, vr.access_kind
            """,
            (varbit_id,),
        ).fetchall()
        script_ids = sorted({r[0] for r in rows})
        widgets: List[Dict[str, Any]] = []
        callees: List[Dict[str, Any]] = []
        callers: List[Dict[str, Any]] = []
        if script_ids:
            placeholders = ",".join("?" for _ in script_ids)
            widgets = [
                {
                    "script_id": sid,
                    "packed_component": pc,
                    "interface_id": iid,
                    "child_id": cid,
                    "source_kind": sk,
                    "count": cnt,
                }
                for sid, pc, iid, cid, sk, cnt in cur.execute(
                    f"SELECT script_id, packed_component, interface_id, child_id, source_kind, count "
                    f"FROM widget_refs WHERE script_id IN ({placeholders}) "
                    f"ORDER BY script_id, interface_id, child_id",
                    script_ids,
                ).fetchall()
            ]
            callees = [
                {"caller_id": a, "callee_id": b, "count": c}
                for a, b, c in cur.execute(
                    f"SELECT caller_id, callee_id, count FROM script_calls "
                    f"WHERE caller_id IN ({placeholders}) ORDER BY caller_id, callee_id",
                    script_ids,
                ).fetchall()
            ]
            callers = [
                {"caller_id": a, "callee_id": b, "count": c}
                for a, b, c in cur.execute(
                    f"SELECT caller_id, callee_id, count FROM script_calls "
                    f"WHERE callee_id IN ({placeholders}) ORDER BY caller_id, callee_id",
                    script_ids,
                ).fetchall()
            ]
        return {
            "query": "varbit",
            "varbit_id": varbit_id,
            "script_count": len(script_ids),
            "refs": [
                {
                    "script_id": r[0],
                    "access_kind": r[1],
                    "count": r[2],
                    "instruction_count": r[3],
                    "header_format": r[4],
                }
                for r in rows
            ],
            "linked_widgets": widgets,
            "outbound_calls": callees,
            "inbound_calls": callers,
        }


def query_varp(db_path: Path, varp_id: int) -> Dict[str, Any]:
    """Query scripts referencing a varp ID along with linked widgets and script calls."""
    with sqlite3.connect(str(db_path)) as conn:
        cur = conn.cursor()
        rows = cur.execute(
            """
            SELECT vr.script_id, vr.access_kind, vr.count, s.instruction_count, s.header_format
            FROM varp_refs vr
            JOIN scripts s ON s.script_id = vr.script_id
            WHERE vr.varp_id = ?
            ORDER BY vr.script_id, vr.access_kind
            """,
            (varp_id,),
        ).fetchall()
        script_ids = sorted({r[0] for r in rows})
        widgets: List[Dict[str, Any]] = []
        callees: List[Dict[str, Any]] = []
        callers: List[Dict[str, Any]] = []
        if script_ids:
            placeholders = ",".join("?" for _ in script_ids)
            widgets = [
                {
                    "script_id": sid,
                    "packed_component": pc,
                    "interface_id": iid,
                    "child_id": cid,
                    "source_kind": sk,
                    "count": cnt,
                }
                for sid, pc, iid, cid, sk, cnt in cur.execute(
                    f"SELECT script_id, packed_component, interface_id, child_id, source_kind, count "
                    f"FROM widget_refs WHERE script_id IN ({placeholders}) "
                    f"ORDER BY script_id, interface_id, child_id",
                    script_ids,
                ).fetchall()
            ]
            callees = [
                {"caller_id": a, "callee_id": b, "count": c}
                for a, b, c in cur.execute(
                    f"SELECT caller_id, callee_id, count FROM script_calls "
                    f"WHERE caller_id IN ({placeholders}) ORDER BY caller_id, callee_id",
                    script_ids,
                ).fetchall()
            ]
            callers = [
                {"caller_id": a, "callee_id": b, "count": c}
                for a, b, c in cur.execute(
                    f"SELECT caller_id, callee_id, count FROM script_calls "
                    f"WHERE callee_id IN ({placeholders}) ORDER BY caller_id, callee_id",
                    script_ids,
                ).fetchall()
            ]
        return {
            "query": "varp",
            "varp_id": varp_id,
            "script_count": len(script_ids),
            "refs": [
                {
                    "script_id": r[0],
                    "access_kind": r[1],
                    "count": r[2],
                    "instruction_count": r[3],
                    "header_format": r[4],
                }
                for r in rows
            ],
            "linked_widgets": widgets,
            "outbound_calls": callees,
            "inbound_calls": callers,
        }


def query_interface(db_path: Path, interface_id: int) -> Dict[str, Any]:
    """Query scripts referencing an interface ID along with linked varbits and varps."""
    with sqlite3.connect(str(db_path)) as conn:
        cur = conn.cursor()
        rows = cur.execute(
            """
            SELECT wr.script_id, wr.packed_component, wr.child_id, wr.source_kind, wr.count
            FROM widget_refs wr
            WHERE wr.interface_id = ?
            ORDER BY wr.script_id, wr.child_id, wr.source_kind
            """,
            (interface_id,),
        ).fetchall()
        script_ids = sorted({r[0] for r in rows})
        varbits: List[Dict[str, Any]] = []
        varps: List[Dict[str, Any]] = []
        if script_ids:
            placeholders = ",".join("?" for _ in script_ids)
            varbits = [
                {"script_id": sid, "varbit_id": vbid, "access_kind": ak, "count": cnt}
                for sid, vbid, ak, cnt in cur.execute(
                    f"SELECT script_id, varbit_id, access_kind, count FROM varbit_refs "
                    f"WHERE script_id IN ({placeholders}) ORDER BY varbit_id, script_id",
                    script_ids,
                ).fetchall()
            ]
            varps = [
                {"script_id": sid, "varp_id": vpid, "access_kind": ak, "count": cnt}
                for sid, vpid, ak, cnt in cur.execute(
                    f"SELECT script_id, varp_id, access_kind, count FROM varp_refs "
                    f"WHERE script_id IN ({placeholders}) ORDER BY varp_id, script_id",
                    script_ids,
                ).fetchall()
            ]
        return {
            "query": "interface",
            "interface_id": interface_id,
            "script_count": len(script_ids),
            "distinct_components": len({r[1] for r in rows}),
            "widget_refs": [
                {
                    "script_id": r[0],
                    "packed_component": r[1],
                    "child_id": r[2],
                    "source_kind": r[3],
                    "count": r[4],
                }
                for r in rows
            ],
            "linked_varbits": varbits,
            "linked_varps": varps,
        }


# ---------------------------------------------------------------------------
# Ingestion Modes: Full (disk.zip), Smoke (HTTP sample), Mock (Offline)
# ---------------------------------------------------------------------------


def iter_disk_archive12(
    client: oio.OpenRS2Client,
) -> Tuple[int, Iterable[Tuple[int, bytes]]]:
    """Download/extract disk.zip (archives 12 & 255) and stream Archive 12 scripts."""
    zip_path = client.download_disk_zip()
    disk_dir = oio.extract_disk_zip(
        zip_path, client.cache_dir / "disk", archives=[12, 255]
    )
    ds = oio.DiskStoreReader(disk_dir)
    raw_ref = ds.read_group(255, 12)
    if raw_ref is None:
        ds.close()
        raise oio.JS5FormatError("Missing Index 255 group 12 reference table in disk store")
    ref = oio.decode_full_reference_table(oio.decode_js5_container(raw_ref).payload)

    def _gen() -> Iterable[Tuple[int, bytes]]:
        try:
            for gid, entry in sorted(ref.groups.items()):
                raw_group = ds.read_group(12, gid)
                if raw_group is None:
                    continue
                ctr = oio.decode_js5_container(raw_group)
                files = oio.split_js5_group_files(ctr.payload, entry.file_ids)
                if len(files) == 1:
                    yield gid, next(iter(files.values()))
                else:
                    for fid, payload in sorted(files.items()):
                        yield (gid << 16) | fid, payload
        finally:
            ds.close()

    return ref.revision, _gen()


def run_full_index(
    *,
    cache_id: int = oio.DEFAULT_CACHE_ID,
    db_path: Path = DEFAULT_DB_PATH,
    cache_dir: Optional[Path] = None,
    stats_out: Optional[Path] = None,
) -> Dict[str, Any]:
    """Batch-decode all Archive 12 CS2 scripts via disk.zip into SQLite."""
    client = oio.OpenRS2Client(cache_id=cache_id, cache_dir=cache_dir)
    rev, payload_iter = iter_disk_archive12(client)
    stats = build_sqlite_index(
        payload_iter,
        db_path,
        cache_id=cache_id,
        mode="full",
        archive_revision=rev,
    )
    if stats_out is not None:
        Path(stats_out).write_text(
            json.dumps(stats, indent=2, sort_keys=False) + "\n", encoding="utf-8"
        )
    return stats


def run_smoke_index(
    *,
    cache_id: int = oio.DEFAULT_CACHE_ID,
    db_path: Path = DEFAULT_SMOKE_DB_PATH,
    cache_dir: Optional[Path] = None,
    limit: int = 25,
) -> Dict[str, Any]:
    """Fetch Index 255/12 + a bounded sample of groups via HTTP without disk.zip."""
    client = oio.OpenRS2Client(cache_id=cache_id, cache_dir=cache_dir)
    ref = client.fetch_reference_table(12)
    all_gids = sorted(ref.groups.keys())
    # Include group 0 plus evenly spaced sample across Archive 12 (including higher IDs)
    if len(all_gids) <= limit:
        sample_gids = all_gids
    else:
        step = max(1, len(all_gids) // max(limit - 1, 1))
        sample_gids = [all_gids[i] for i in range(0, len(all_gids), step)][:limit]

    payloads: List[Tuple[int, bytes]] = []
    for gid in sample_gids:
        entry = ref.groups[gid]
        raw = client.fetch_group(12, gid)
        ctr = oio.decode_js5_container(raw)
        files = oio.split_js5_group_files(ctr.payload, entry.file_ids)
        if len(files) == 1:
            payloads.append((gid, next(iter(files.values()))))
        else:
            for fid, data in sorted(files.items()):
                payloads.append(((gid << 16) | fid, data))

    stats = build_sqlite_index(
        payloads,
        db_path,
        cache_id=cache_id,
        mode="smoke",
        archive_revision=ref.revision,
    )
    stats["archive_total_groups"] = len(all_gids)
    stats["sampled_groups"] = len(sample_gids)
    return stats


def build_mock_fixtures() -> List[Tuple[int, bytes]]:
    """Generate clean-room synthetic CS2 scripts exercising all indexed features."""
    # Interface 161 (toplevel), Interface 541 (prayer), Interface 12 (bank)
    comp_prayer_slot = (541 << 16) | 9
    comp_prayer_icon = (541 << 16) | 12
    comp_bank_title = (12 << 16) | 3
    comp_bank_helper = (12 << 16) | 42
    red_color = 0xFF0000  # (255 << 16) | 0 - color literal, NOT a widget ref when feeding CC/IF_SETCOLOUR!

    # Script 0: 2-byte placeholder stub (mirrors live cache #2777 group 0)
    stub_0 = b"\x00\x0a"

    # Script 100: Prayer toggle UI script (reads varbit 4104, writes varbit 4105,
    # reads varp 83, sets IF_SETHIDE directly on comp_prayer_slot, sets IF_SETCOLOUR
    # on comp_prayer_icon, invokes helper script 101).
    script_100 = encode_cs2_script_b243(
        [
            (25, 4104),  # PUSH_VARBIT 4104 (read)
            (0, 1),  # PUSH_CONST_INT 1
            (8, 2),  # BRANCH_EQUALS +2
            (0, 0),  # PUSH_CONST_INT 0
            (27, 4105),  # POP_VARBIT 4105 (write)
            (1, 83),  # PUSH_VARP 83 (read)
            (0, comp_prayer_slot),  # PUSH_CONST_INT (541<<16)|9 -> direct_if_arg
            (2003, 0),  # IF_SETHIDE
            (0, red_color),  # PUSH_CONST_INT 0xFF0000 (color arg to IF_SETCOLOUR)
            (0, comp_prayer_icon),  # PUSH_CONST_INT (541<<16)|12 -> direct_if_arg
            (2101, 0),  # IF_SETCOLOUR
            (40, 101),  # INVOKE 101
            (21, 0),  # RETURN
        ],
        name="mock_prayer_toggle",
        local_int_count=2,
        int_arg_count=1,
        header_format="modern_16",
    )

    # Script 101: Helper with build-243 PUSH_CONST_LONG (opcode 61), long branch (70),
    # varp write (2), switch table (60), CC_FIND (200), and script_const_with_widget_ops.
    script_101 = encode_cs2_script_b243(
        [
            (61, 0x000001F400000001),  # PUSH_CONST_LONG (build-243 opcode 61)
            (67, 0),  # STORE_LONG 0
            (66, 0),  # LOAD_LONG 0
            (61, 100),  # PUSH_CONST_LONG 100
            (70, 1),  # BRANCH_LONG_LESS_THAN +1
            (0, 42),  # PUSH_CONST_INT 42
            (2, 83),  # POP_VARP 83 (write)
            (25, 4104),  # PUSH_VARBIT 4104 (read)
            (60, 0),  # SWITCH table 0
            (0, comp_bank_helper),  # stored to local -> script_const_with_widget_ops
            (34, 0),  # STORE_INT 0
            (6, 0),  # BRANCH +0 (control barrier)
            (0, comp_bank_title),  # direct_if_arg for CC_FIND
            (0, 0),  # subindex 0
            (200, 0),  # CC_FIND
            (0, red_color),  # color for CC_SETCOLOUR (must NOT be flagged as widget)
            (1101, 0),  # CC_SETCOLOUR
            (3, "Bank"),  # PUSH_CONST_STRING
            (1112, 0),  # CC_SETTEXT
            (21, 0),  # RETURN
        ],
        name="mock_bank_long_helper",
        local_int_count=1,
        local_long_count=1,
        switch_tables=[{0: 0, 1: 2}],
        header_format="modern_16",
    )

    # Script 102: Pure arithmetic script (NO widget ops) with a packed-looking int constant
    # that must NOT be indexed in widget_refs because it has no widget opcodes.
    script_102 = encode_cs2_script_b243(
        [
            (0, (541 << 16) | 9),  # plain arithmetic constant in non-widget script
            (0, 10),
            (4000, 0),  # ADD
            (38, 0),  # POP_INT_DISCARD
            (21, 0),  # RETURN
        ],
        name="mock_pure_math",
        header_format="classic_12",
    )

    return [
        (0, stub_0),
        (100, script_100),
        (101, script_101),
        (102, script_102),
    ]


def run_mock_mode(db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Run offline synthetic fixture build + cross-reference query verification."""
    cleanup_dir: Optional[tempfile.TemporaryDirectory[str]] = None
    if db_path is None:
        cleanup_dir = tempfile.TemporaryDirectory(prefix="cs2_mock_")
        target_db = Path(cleanup_dir.name) / "mock_cs2.sqlite"
    else:
        target_db = Path(db_path)

    try:
        fixtures = build_mock_fixtures()
        stats = build_sqlite_index(
            fixtures,
            target_db,
            cache_id=0,
            mode="mock",
            archive_revision=1,
        )
        return {
            "stats": stats,
            "sample_queries": {
                "varbit_4104": query_varbit(target_db, 4104),
                "varp_83": query_varp(target_db, 83),
                "interface_541": query_interface(target_db, 541),
                "interface_12": query_interface(target_db, 12),
            },
        }
    finally:
        if cleanup_dir is not None:
            cleanup_dir.cleanup()


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Clean-room OpenRS2 Archive 12 (CS2) batch decoder & SQLite indexer"
    )
    mode_grp = p.add_mutually_exclusive_group()
    mode_grp.add_argument(
        "--full",
        action="store_true",
        help="Download/extract disk.zip (archives 12 & 255) and index all scripts into SQLite",
    )
    mode_grp.add_argument(
        "--smoke",
        action="store_true",
        help="Fetch Index 255/12 + small HTTP sample (no disk.zip) and build a smoke index",
    )
    mode_grp.add_argument(
        "--mock",
        action="store_true",
        help="Run offline synthetic clean-room fixture build and sample queries",
    )
    mode_grp.add_argument(
        "--query-varbit",
        type=int,
        default=None,
        help="Query an existing SQLite index for varbit ID cross-references",
    )
    mode_grp.add_argument(
        "--query-varp",
        type=int,
        default=None,
        help="Query an existing SQLite index for varp ID cross-references",
    )
    mode_grp.add_argument(
        "--query-interface",
        type=int,
        default=None,
        help="Query an existing SQLite index for interface ID cross-references",
    )

    p.add_argument(
        "--cache-id",
        type=int,
        default=oio.DEFAULT_CACHE_ID,
        help=f"OpenRS2 cache ID (default: {oio.DEFAULT_CACHE_ID})",
    )
    p.add_argument(
        "--openrs2",
        "--cache-dir",
        dest="cache_dir",
        type=Path,
        default=None,
        help="Optional local OpenRS2 cache/disk directory (e.g. /tmp/openrs2-cache)",
    )
    p.add_argument(
        "--db",
        type=Path,
        default=None,
        help=f"SQLite output/query path (default: {DEFAULT_DB_PATH})",
    )
    p.add_argument(
        "--stats-out",
        type=Path,
        default=None,
        help="Optional output path for compact sanitized aggregate stats JSON",
    )
    p.add_argument(
        "--smoke-limit",
        type=int,
        default=25,
        help="Number of Archive 12 groups to sample in --smoke mode (default: 25)",
    )
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.query_varbit is not None:
        db = args.db or DEFAULT_DB_PATH
        print(json.dumps(query_varbit(db, args.query_varbit), indent=2))
        return 0
    if args.query_varp is not None:
        db = args.db or DEFAULT_DB_PATH
        print(json.dumps(query_varp(db, args.query_varp), indent=2))
        return 0
    if args.query_interface is not None:
        db = args.db or DEFAULT_DB_PATH
        print(json.dumps(query_interface(db, args.query_interface), indent=2))
        return 0
    if args.full:
        db = args.db or DEFAULT_DB_PATH
        stats = run_full_index(
            cache_id=args.cache_id,
            db_path=db,
            cache_dir=args.cache_dir,
            stats_out=args.stats_out,
        )
        print(json.dumps(stats, indent=2))
        return 0
    if args.smoke:
        db = args.db or DEFAULT_SMOKE_DB_PATH
        stats = run_smoke_index(
            cache_id=args.cache_id,
            db_path=db,
            cache_dir=args.cache_dir,
            limit=args.smoke_limit,
        )
        print(json.dumps(stats, indent=2))
        return 0

    # Default offline mock_mode=1
    res = run_mock_mode(db_path=args.db)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
