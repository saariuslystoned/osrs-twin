#!/usr/bin/env python3
"""Clean-room Symbolic CS2 Decompiler, Typed IR, and Quest/UI/GE Varbit Graph Extractor.

Pure Python 3 stdlib only. Decodes OSRS build-243 CS2 bytecode (OpenRS2 cache #2777),
builds a BasicBlock CFG, runs 3-stack (int, obj, long) symbolic simulation driven by
the 1,338-opcode native catalog (`cs2-opcodes.json` + `if_remap_rule`), emits typed IR
and structured pseudocode, and extracts guarded state-machine graphs for F2P quests,
representative UI controllers, and Grand Exchange (GE) state variables.

Modes:
  --mock                 Offline synthetic CS2 scripts -> typed IR + pseudocode +
                         synthetic quest/UI/GE state-machine graph verification.
  --smoke --cache-id ID  Verify full non-stub Archive 12 decompilation coverage on
                         cache #2777, decompile a sample batch, and run live F2P
                         quest/UI/GE state-machine extraction.
  --decompile SCRIPT_ID  Decompile and print structured pseudocode for one CS2 script.
  --extract-graphs       Rebuild sanitized `quest_varbit_graphs.json` from cache #2777.
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

# ---------------------------------------------------------------------------
# Dynamic sibling imports (zero hardcoded host paths)
# ---------------------------------------------------------------------------

_THIS_DIR = Path(__file__).resolve().parent
try:
    from . import config_decoder as cfg_dec
    from . import cs2_indexer as cs2_idx
    from . import openrs2_io as oio
except ImportError:
    if str(_THIS_DIR) not in sys.path:
        sys.path.insert(0, str(_THIS_DIR))
    import config_decoder as cfg_dec  # type: ignore[no-redef]
    import cs2_indexer as cs2_idx  # type: ignore[no-redef]
    import openrs2_io as oio  # type: ignore[no-redef]

js5_cs2 = oio.js5_cs2

DEFAULT_CACHE_ID = oio.DEFAULT_CACHE_ID
DEFAULT_RUN_DIR = oio.DEFAULT_RUN_DIR
DEFAULT_OPCODE_CATALOG_PATH = _THIS_DIR.parent / "spec" / "cs2-opcodes.json"
DEFAULT_GRAPHS_OUT = DEFAULT_RUN_DIR / "quest_varbit_graphs.json"
DEFAULT_DB_PATH = cs2_idx.DEFAULT_DB_PATH

DEFAULT_IF_REMAP_RULE = (
    "op in [2000..2499] U [2900..2999] -> is_if_variant=1, "
    "effective_op = op - 1000, pops component_id (int32) before handler"
)

# ---------------------------------------------------------------------------
# 1. Opcode Catalog Loader (1,338 native OSRS opcodes + IF remap rule)
# ---------------------------------------------------------------------------


def is_if_remapped_opcode(opcode: int) -> bool:
    """Return True if `opcode` falls under the native IF_* remap rule."""
    return (2000 <= opcode <= 2499) or (2900 <= opcode <= 2999)


def is_widget_opcode(opcode: int) -> bool:
    """Return True for CC_*/IF_* widget opcodes (100..2999)."""
    return 100 <= opcode <= 2999


@dataclasses.dataclass(frozen=True)
class OpcodeInfo:
    opcode: int
    name: str
    family: str
    operand_kind: str
    int_delta: Optional[int]
    obj_delta: Optional[int]
    long_delta: Optional[int]
    dynamic_stack: bool
    is_branch: bool
    is_terminator: bool
    semantics: str = ""
    is_if_variant: bool = False
    remapped_cc_opcode: Optional[int] = None


class OpcodeCatalog:
    """Catalog of CS2 opcodes with stack deltas, families, and IF_* remap metadata."""

    def __init__(
        self,
        opcodes: Dict[int, OpcodeInfo],
        *,
        if_remap_rule: str = DEFAULT_IF_REMAP_RULE,
        loaded_from_catalog: bool = False,
        total_cataloged: int = 0,
    ) -> None:
        self._opcodes: Dict[int, OpcodeInfo] = dict(opcodes)
        self.if_remap_rule: str = if_remap_rule
        self.loaded_from_catalog: bool = loaded_from_catalog
        self.total_cataloged: int = total_cataloged or len(self._opcodes)

    def __len__(self) -> int:
        return len(self._opcodes)

    def __contains__(self, opcode: int) -> bool:
        return opcode in self._opcodes

    def get(self, opcode: int) -> OpcodeInfo:
        info = self._opcodes.get(opcode)
        if info is not None:
            return info

        # Synthesize IF_* variant via if_remap_rule if base CC_* opcode exists
        if is_if_remapped_opcode(opcode):
            cc_op = opcode - 1000
            base = self._opcodes.get(cc_op)
            if base is not None:
                i_delta = (base.int_delta - 1) if base.int_delta is not None else None
                name = (
                    f"IF_{base.name[3:]}"
                    if base.name.startswith("CC_")
                    else f"IF_OP_{opcode}"
                )
                return OpcodeInfo(
                    opcode=opcode,
                    name=name,
                    family="if_widget_mutators_mirrored",
                    operand_kind=base.operand_kind,
                    int_delta=i_delta,
                    obj_delta=base.obj_delta,
                    long_delta=base.long_delta,
                    dynamic_stack=base.dynamic_stack,
                    is_branch=False,
                    is_terminator=False,
                    semantics=f"Remapped IF_* counterpart of {base.name} ({cc_op}).",
                    is_if_variant=True,
                    remapped_cc_opcode=cc_op,
                )

        # Fallback metadata for any uncataloged opcode
        kind = cs2_idx.operand_kind_b243(opcode)
        is_br = opcode in cs2_idx.B243_BRANCH_OPCODES or opcode == 60
        is_term = opcode in (6, 21, 60)
        return OpcodeInfo(
            opcode=opcode,
            name=f"OP_{opcode}",
            family="unknown",
            operand_kind=kind,
            int_delta=None,
            obj_delta=None,
            long_delta=None,
            dynamic_stack=True,
            is_branch=is_br,
            is_terminator=is_term,
            semantics="",
            is_if_variant=is_if_remapped_opcode(opcode),
            remapped_cc_opcode=(opcode - 1000) if is_if_remapped_opcode(opcode) else None,
        )


def _build_fallback_catalog() -> OpcodeCatalog:
    """Build a minimal standalone opcode catalog from cs2_indexer.B243_OPCODES."""
    ops: Dict[int, OpcodeInfo] = {}
    for opcode, (name, i_d, o_d, l_d, is_br) in cs2_idx.B243_OPCODES.items():
        if_var = is_if_remapped_opcode(opcode)
        fam = "core_vm" if opcode < 100 else ("if_widget" if if_var else "widget_or_stdlib")
        ops[opcode] = OpcodeInfo(
            opcode=opcode,
            name=name,
            family=fam,
            operand_kind=cs2_idx.operand_kind_b243(opcode),
            int_delta=i_d,
            obj_delta=o_d,
            long_delta=l_d,
            dynamic_stack=(i_d is None or o_d is None or l_d is None or opcode in (37, 40, 45, 46)),
            is_branch=is_br or opcode == 60,
            is_terminator=opcode in (6, 21, 60),
            semantics="",
            is_if_variant=if_var,
            remapped_cc_opcode=(opcode - 1000) if if_var else None,
        )
    return OpcodeCatalog(
        ops,
        if_remap_rule=DEFAULT_IF_REMAP_RULE,
        loaded_from_catalog=False,
        total_cataloged=len(ops),
    )


_CACHED_CATALOG: Optional[OpcodeCatalog] = None


def load_opcode_catalog(
    catalog_path: Optional[Path] = None, *, use_cache: bool = True
) -> OpcodeCatalog:
    """Load the 1,338-opcode CS2 catalog JSON, with minimal standalone fallback."""
    global _CACHED_CATALOG
    if use_cache and catalog_path is None and _CACHED_CATALOG is not None:
        return _CACHED_CATALOG

    path = Path(catalog_path) if catalog_path is not None else DEFAULT_OPCODE_CATALOG_PATH
    if not path.is_file():
        cat = _build_fallback_catalog()
        if use_cache and catalog_path is None:
            _CACHED_CATALOG = cat
        return cat

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cat = _build_fallback_catalog()
        if use_cache and catalog_path is None:
            _CACHED_CATALOG = cat
        return cat

    remap_rule = (
        raw.get("vm_architecture", {})
        .get("active_widgets", {})
        .get("if_remap_rule", DEFAULT_IF_REMAP_RULE)
    )
    raw_ops = raw.get("opcodes", {})
    ops: Dict[int, OpcodeInfo] = {}

    if isinstance(raw_ops, dict):
        items = raw_ops.items()
    elif isinstance(raw_ops, list):
        items = [(str(entry["opcode"]), entry) for entry in raw_ops]
    else:
        items = []

    for k, entry in items:
        op_id = int(entry.get("opcode", k))
        if_var = is_if_remapped_opcode(op_id)
        ops[op_id] = OpcodeInfo(
            opcode=op_id,
            name=str(entry.get("name", f"OP_{op_id}")),
            family=str(entry.get("family", "unknown")),
            operand_kind=str(entry.get("operand_kind", cs2_idx.operand_kind_b243(op_id))),
            int_delta=entry.get("int_delta"),
            obj_delta=entry.get("obj_delta"),
            long_delta=entry.get("long_delta"),
            dynamic_stack=bool(entry.get("dynamic_stack", False)),
            is_branch=bool(entry.get("is_branch", False)),
            is_terminator=bool(entry.get("is_terminator", False)),
            semantics=str(entry.get("semantics", "")),
            is_if_variant=if_var,
            remapped_cc_opcode=(op_id - 1000) if if_var else None,
        )

    # Ensure build-243 core fallback entries exist if catalog omitted any
    fallback = _build_fallback_catalog()
    for op_id, info in fallback._opcodes.items():
        if op_id not in ops:
            ops[op_id] = info

    cat = OpcodeCatalog(
        ops,
        if_remap_rule=str(remap_rule),
        loaded_from_catalog=True,
        total_cataloged=int(raw.get("metadata", {}).get("total_opcodes_cataloged", len(ops))),
    )
    if use_cache and catalog_path is None:
        _CACHED_CATALOG = cat
    return cat


# ---------------------------------------------------------------------------
# 2. Typed IR Expressions & Statements
# ---------------------------------------------------------------------------


class IRExpr:
    """Base class for typed CS2 IR expressions."""

    ir_type: str = "int"

    def render(self) -> str:
        raise NotImplementedError


@dataclasses.dataclass(frozen=True)
class ConstInt(IRExpr):
    value: int
    ir_type: str = "int"

    def render(self) -> str:
        return str(self.value)


@dataclasses.dataclass(frozen=True)
class ConstStr(IRExpr):
    value: str
    ir_type: str = "string"

    def render(self) -> str:
        escaped = (
            self.value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )
        return f'"{escaped}"'


@dataclasses.dataclass(frozen=True)
class ConstLong(IRExpr):
    value: int
    ir_type: str = "long"

    def render(self) -> str:
        return f"{self.value}L"


@dataclasses.dataclass(frozen=True)
class ConstNull(IRExpr):
    ir_type: str = "obj"

    def render(self) -> str:
        return "null"


@dataclasses.dataclass(frozen=True)
class LocalVar(IRExpr):
    index: int
    var_type: str  # "int" | "obj" | "long"
    is_arg: bool = False
    ir_type: str = ""

    def __post_init__(self) -> None:
        if not self.ir_type:
            object.__setattr__(self, "ir_type", self.var_type)

    def render(self) -> str:
        prefix = "arg" if self.is_arg else "local"
        tag = {"int": "i", "obj": "o", "long": "l"}.get(self.var_type, "v")
        return f"{prefix}_{tag}{self.index}"


@dataclasses.dataclass(frozen=True)
class VarpRead(IRExpr):
    varp_id: int
    ir_type: str = "int"

    def render(self) -> str:
        if self.ir_type == "long":
            return f"varp_long[{self.varp_id}]"
        return f"varp[{self.varp_id}]"


@dataclasses.dataclass(frozen=True)
class VarbitRead(IRExpr):
    varbit_id: int
    ir_type: str = "int"

    def render(self) -> str:
        return f"varbit[{self.varbit_id}]"


@dataclasses.dataclass(frozen=True)
class VarcRead(IRExpr):
    varc_id: int
    ir_type: str = "int"

    def render(self) -> str:
        tag = {"int": "varc_int", "string": "varc_str", "long": "varc_long"}.get(
            self.ir_type, "varc"
        )
        return f"{tag}[{self.varc_id}]"


@dataclasses.dataclass(frozen=True)
class ArrayRead(IRExpr):
    array_id: int
    index: IRExpr
    ir_type: str = "int"

    def render(self) -> str:
        return f"array{self.array_id}[{self.index.render()}]"


@dataclasses.dataclass(frozen=True)
class WidgetRef(IRExpr):
    packed_id: int
    interface_id: int
    child_id: int
    ir_type: str = "component"

    def render(self) -> str:
        return f"widget({self.interface_id}, {self.child_id})"


@dataclasses.dataclass(frozen=True)
class BinOp(IRExpr):
    op: str
    left: IRExpr
    right: IRExpr
    ir_type: str = "int"

    def render(self) -> str:
        l_s = self.left.render()
        r_s = self.right.render()
        if isinstance(self.left, BinOp):
            l_s = f"({l_s})"
        if isinstance(self.right, BinOp):
            r_s = f"({r_s})"
        return f"{l_s} {self.op} {r_s}"


@dataclasses.dataclass(frozen=True)
class UnaryOp(IRExpr):
    op: str
    operand: IRExpr
    ir_type: str = "int"

    def render(self) -> str:
        inner = self.operand.render()
        if self.op in ("-", "~", "!"):
            if isinstance(self.operand, BinOp):
                inner = f"({inner})"
            return f"{self.op}{inner}"
        return f"{self.op}({inner})"


@dataclasses.dataclass(frozen=True)
class BuiltinCall(IRExpr):
    opcode: int
    name: str
    args: Tuple[IRExpr, ...] = ()
    ir_type: str = "int"
    operand: Any = 0

    def render(self) -> str:
        arg_str = ", ".join(a.render() for a in self.args)
        return f"{self.name.lower()}({arg_str})"


@dataclasses.dataclass(frozen=True)
class InvokeCall(IRExpr):
    script_id: int
    args: Tuple[IRExpr, ...] = ()
    ir_type: str = "int"

    def render(self) -> str:
        arg_str = ", ".join(a.render() for a in self.args)
        return f"script_{self.script_id}({arg_str})"


@dataclasses.dataclass(frozen=True)
class StackSlot(IRExpr):
    stack_kind: str  # "int" | "obj" | "long"
    depth: int
    ir_type: str = ""

    def __post_init__(self) -> None:
        if not self.ir_type:
            object.__setattr__(self, "ir_type", self.stack_kind)

    def render(self) -> str:
        return f"stack_{self.stack_kind}_{self.depth}"


# --- Statements ---


class IRStmt:
    """Base class for typed CS2 IR statements."""

    pc: int

    def render(self) -> str:
        raise NotImplementedError


@dataclasses.dataclass(frozen=True)
class Assign(IRStmt):
    pc: int
    target: str
    value: IRExpr
    var_type: str = "int"

    def render(self) -> str:
        return f"{self.target} = {self.value.render()};"


@dataclasses.dataclass(frozen=True)
class VarpWrite(IRStmt):
    pc: int
    varp_id: int
    value: IRExpr
    var_type: str = "int"

    def render(self) -> str:
        prefix = "varp_long" if self.var_type == "long" else "varp"
        return f"{prefix}[{self.varp_id}] = {self.value.render()};"


@dataclasses.dataclass(frozen=True)
class VarbitWrite(IRStmt):
    pc: int
    varbit_id: int
    value: IRExpr

    def render(self) -> str:
        return f"varbit[{self.varbit_id}] = {self.value.render()};"


@dataclasses.dataclass(frozen=True)
class Call(IRStmt):
    pc: int
    expr: IRExpr

    def render(self) -> str:
        return f"{self.expr.render()};"


@dataclasses.dataclass(frozen=True)
class WidgetCall(IRStmt):
    pc: int
    opcode: int
    name: str
    is_if_variant: bool
    widget: Optional[IRExpr]
    args: Tuple[IRExpr, ...] = ()
    dot_slot: int = 0

    def render(self) -> str:
        all_args: List[str] = []
        if self.widget is not None:
            all_args.append(self.widget.render())
        all_args.extend(a.render() for a in self.args)
        prefix = "." if (not self.is_if_variant and self.dot_slot == 1) else ""
        return f"{prefix}{self.name.lower()}({', '.join(all_args)});"


@dataclasses.dataclass(frozen=True)
class BranchCond(IRStmt):
    pc: int
    op: str  # "goto", "==", "!=", "<", "<=", ">", ">="
    left: IRExpr
    right: IRExpr
    true_target: int
    false_target: Optional[int] = None

    def condition_str(self) -> str:
        if self.op == "goto":
            return "true"
        return f"{self.left.render()} {self.op} {self.right.render()}"

    def negated_condition_str(self) -> str:
        neg = {
            "==": "!=",
            "!=": "==",
            "<": ">=",
            "<=": ">",
            ">": "<=",
            ">=": "<",
        }.get(self.op)
        if neg is None:
            return f"!({self.condition_str()})"
        return f"{self.left.render()} {neg} {self.right.render()}"

    def render(self) -> str:
        if self.op == "goto":
            return f"goto L_{self.true_target:04d};"
        return f"if ({self.condition_str()}) goto L_{self.true_target:04d};"


@dataclasses.dataclass(frozen=True)
class Switch(IRStmt):
    pc: int
    expr: IRExpr
    cases: Tuple[Tuple[int, int], ...]  # (case_value, target_pc)
    default_target: Optional[int] = None

    def render(self) -> str:
        parts = [f"switch ({self.expr.render()}) {{"]
        for val, tgt in self.cases:
            parts.append(f"  case {val}: goto L_{tgt:04d};")
        if self.default_target is not None:
            parts.append(f"  default: goto L_{self.default_target:04d};")
        parts.append("}")
        return "\n".join(parts)


@dataclasses.dataclass(frozen=True)
class Return(IRStmt):
    pc: int
    values: Tuple[IRExpr, ...] = ()

    def render(self) -> str:
        if not self.values:
            return "return;"
        if len(self.values) == 1:
            return f"return {self.values[0].render()};"
        return f"return ({', '.join(v.render() for v in self.values)});"


@dataclasses.dataclass(frozen=True)
class Discard(IRStmt):
    pc: int
    value: IRExpr
    stack_kind: str = "int"

    def render(self) -> str:
        return f"discard({self.value.render()});"


# ---------------------------------------------------------------------------
# 3. CFG BasicBlock & Symbolic 3-Stack CS2 Decompiler
# ---------------------------------------------------------------------------

_BRANCH_OP_STR: Dict[int, str] = {
    7: "!=",
    8: "==",
    9: "<",
    10: ">",
    31: "<=",
    32: ">=",
    68: "!=",
    69: "==",
    70: "<",
    71: ">",
    72: "<=",
    73: ">=",
}

_LONG_BRANCH_OPS = frozenset({68, 69, 70, 71, 72, 73})

_BINOP_MATH_MAP: Dict[int, str] = {
    4000: "+",
    4001: "-",
    4002: "*",
    4003: "/",
    4011: "%",
    4012: "**",
    4014: "&",
    4015: "|",
}

_UNARY_MATH_MAP: Dict[int, str] = {
    4004: "random",
    4005: "random_inc",
    4025: "bitcount",
    4032: "sin_deg",
    4033: "cos_deg",
    4035: "abs",
}

# Opcodes in [2500..2799] with int_delta == 0 that pop 1 component_id and push 1 int result
_IF_GETTER_1IN_1OUT_RANGE = (2500, 2799)

# Widget event hook setter ranges (dynamic signature-driven pops)
_CC_HOOK_RANGE = (1400, 1499)
_IF_HOOK_RANGE = (2400, 2499)

# Direct component opcodes outside 2000..2999
_DIRECT_COMP_LIFECYCLE_OPS = frozenset({100, 102, 200, 201})

_GETTER_NAME_TOKENS = (
    "_GET",
    "_HAS",
    "_IS",
    "_FIND",
    "_COUNT",
    "_LENGTH",
    "_SIZE",
    "_EXISTS",
    "TESTBIT",
    "STRLEN",
    "INDEXOF",
    "COMPARE",
    "ENUM",
    "PARAM",
    "DB_GET",
    "GRAND_OP_",
)


@dataclasses.dataclass
class BasicBlock:
    block_id: int
    start_pc: int
    end_pc: int  # inclusive
    instructions: List[Any]
    successors: List[int] = dataclasses.field(default_factory=list)
    predecessors: List[int] = dataclasses.field(default_factory=list)
    statements: List[IRStmt] = dataclasses.field(default_factory=list)
    entry_stack_depths: Tuple[int, int, int] = (0, 0, 0)
    exit_stack_depths: Tuple[int, int, int] = (0, 0, 0)


@dataclasses.dataclass(frozen=True)
class ExtractedGuard:
    script_id: int
    pc: int
    var_kind: str  # "varp" | "varbit"
    var_id: int
    op: str  # "==" | "!=" | "<" | "<=" | ">" | ">=" | "switch"
    threshold: Optional[int]
    true_target: Optional[int]
    false_target: Optional[int]


@dataclasses.dataclass
class DecompiledScript:
    script_id: int
    name: str
    header_format: str
    instruction_count: int
    int_arg_count: int
    obj_arg_count: int
    long_arg_count: int
    local_int_count: int
    local_obj_count: int
    local_long_count: int
    blocks: List[BasicBlock]
    varp_reads: Set[int] = dataclasses.field(default_factory=set)
    varp_writes: Dict[int, List[Optional[int]]] = dataclasses.field(default_factory=dict)
    varbit_reads: Set[int] = dataclasses.field(default_factory=set)
    varbit_writes: Dict[int, List[Optional[int]]] = dataclasses.field(default_factory=dict)
    widget_refs: Set[Tuple[int, int]] = dataclasses.field(default_factory=set)
    script_calls: Set[int] = dataclasses.field(default_factory=set)
    guards: List[ExtractedGuard] = dataclasses.field(default_factory=list)
    switch_tables: List[Dict[int, int]] = dataclasses.field(default_factory=list)
    dynamic_stack_ops: int = 0
    underflow_recoveries: int = 0
    decompile_ok: bool = True
    error_msg: Optional[str] = None


def _maybe_widget_ref(expr: IRExpr, widget_refs_out: Set[Tuple[int, int]]) -> IRExpr:
    """Promote a ConstInt matching packed (iface << 16) | child into a WidgetRef."""
    if isinstance(expr, WidgetRef):
        widget_refs_out.add((expr.interface_id, expr.child_id))
        return expr
    if isinstance(expr, ConstInt):
        unpacked = cs2_idx.unpack_component_id(expr.value)
        if unpacked is not None:
            iface_id, child_id = unpacked
            widget_refs_out.add((iface_id, child_id))
            return WidgetRef(
                packed_id=expr.value,
                interface_id=iface_id,
                child_id=child_id,
            )
    return expr


def build_cfg(script: Any) -> List[BasicBlock]:
    """Partition decoded CS2 instructions into a BasicBlock CFG."""
    insns = script.instructions
    n = len(insns)
    if n == 0:
        return []

    leaders: Set[int] = {0}
    for ins in insns:
        op = ins.opcode
        if ins.branch_target is not None:
            if 0 <= ins.branch_target < n:
                leaders.add(ins.branch_target)
            if ins.pc + 1 < n:
                leaders.add(ins.pc + 1)
        elif op == 60:  # SWITCH
            tbl_idx = int(ins.operand)
            if 0 <= tbl_idx < len(script.switch_tables):
                for rel in script.switch_tables[tbl_idx].values():
                    tgt = ins.pc + 1 + rel
                    if 0 <= tgt < n:
                        leaders.add(tgt)
            if ins.pc + 1 < n:
                leaders.add(ins.pc + 1)
        elif op == 21:  # RETURN
            if ins.pc + 1 < n:
                leaders.add(ins.pc + 1)

    sorted_leaders = sorted(leaders)
    pc_to_block: Dict[int, int] = {pc: idx for idx, pc in enumerate(sorted_leaders)}

    blocks: List[BasicBlock] = []
    for idx, start_pc in enumerate(sorted_leaders):
        end_pc = (sorted_leaders[idx + 1] - 1) if (idx + 1 < len(sorted_leaders)) else (n - 1)
        blk_insns = insns[start_pc : end_pc + 1]
        blocks.append(
            BasicBlock(
                block_id=idx,
                start_pc=start_pc,
                end_pc=end_pc,
                instructions=blk_insns,
            )
        )

    # Wire successors and predecessors
    for blk in blocks:
        last = blk.instructions[-1]
        op = last.opcode
        succ_pcs: List[int] = []
        if op == 6:  # Unconditional BRANCH
            if last.branch_target is not None and last.branch_target in pc_to_block:
                succ_pcs.append(last.branch_target)
        elif op in _BRANCH_OP_STR:  # Conditional branch
            if last.branch_target is not None and last.branch_target in pc_to_block:
                succ_pcs.append(last.branch_target)
            if blk.end_pc + 1 in pc_to_block:
                succ_pcs.append(blk.end_pc + 1)
        elif op == 60:  # SWITCH
            tbl_idx = int(last.operand)
            if 0 <= tbl_idx < len(script.switch_tables):
                for rel in script.switch_tables[tbl_idx].values():
                    tgt = last.pc + 1 + rel
                    if tgt in pc_to_block and tgt not in succ_pcs:
                        succ_pcs.append(tgt)
            if blk.end_pc + 1 in pc_to_block and (blk.end_pc + 1) not in succ_pcs:
                succ_pcs.append(blk.end_pc + 1)
        elif op == 21:  # RETURN
            pass
        else:
            if blk.end_pc + 1 in pc_to_block:
                succ_pcs.append(blk.end_pc + 1)

        blk.successors = [pc_to_block[pc] for pc in succ_pcs]
        for s_id in blk.successors:
            if blk.block_id not in blocks[s_id].predecessors:
                blocks[s_id].predecessors.append(blk.block_id)

    return blocks


def _lookahead_consumes(
    insns: Sequence[Any], idx: int, catalog: OpcodeCatalog, stack_kind: str
) -> bool:
    """Look ahead up to 4 instructions in the block to see if a value pushed on
    `stack_kind` at `idx` is consumed (net stack depth drops below 0)."""
    balance = 0
    limit = min(len(insns), idx + 5)
    for j in range(idx + 1, limit):
        nop = insns[j].opcode
        if stack_kind == "int":
            if nop in (0, 1, 25, 33, 42):  # int pushes
                balance += 1
                continue
            if nop in (2, 27, 34, 38, 43, 44, 45, 60):  # pops 1 int
                if balance < 1:
                    return True
                balance -= 1
                if nop == 45:
                    balance += 1
                continue
            if nop in (7, 8, 9, 10, 31, 32, 46):  # pops 2 ints
                return balance < 2
            if nop == 21:  # RETURN
                return balance == 0
            if nop in _BINOP_MATH_MAP:
                if balance < 2:
                    return True
                balance -= 1
                continue
            if nop in _UNARY_MATH_MAP:
                if balance < 1:
                    return True
                continue
            ninfo = catalog.get(nop)
            if ninfo.int_delta is not None:
                if ninfo.int_delta < 0 and balance < (-ninfo.int_delta):
                    return True
                balance += ninfo.int_delta
            if nop in (6, 21, 60):
                break
        elif stack_kind == "obj":
            if nop in (3, 35, 49, 63):
                balance += 1
                continue
            if nop in (36, 39, 50):
                return balance < 1
            if nop == 37:
                return balance < max(1, int(insns[j].operand))
            if nop == 21:
                return balance == 0
            ninfo = catalog.get(nop)
            if ninfo.obj_delta is not None:
                if ninfo.obj_delta < 0 and balance < (-ninfo.obj_delta):
                    return True
                balance += ninfo.obj_delta
            if nop in (6, 21, 60):
                break
        elif stack_kind == "long":
            if nop in (51, 54, 61, 64, 66):
                balance += 1
                continue
            if nop in (52, 62, 65, 67):
                return balance < 1
            if nop in _LONG_BRANCH_OPS:
                return balance < 2
            if nop == 21:
                return balance == 0
            ninfo = catalog.get(nop)
            if ninfo.long_delta is not None:
                if ninfo.long_delta < 0 and balance < (-ninfo.long_delta):
                    return True
                balance += ninfo.long_delta
            if nop in (6, 21, 60):
                break
    return False


def _next_consumes_int(insns: Sequence[Any], idx: int, catalog: OpcodeCatalog) -> bool:
    return _lookahead_consumes(insns, idx, catalog, "int")


def _next_consumes_obj(insns: Sequence[Any], idx: int, catalog: OpcodeCatalog) -> bool:
    return _lookahead_consumes(insns, idx, catalog, "obj")


def _next_consumes_long(insns: Sequence[Any], idx: int, catalog: OpcodeCatalog) -> bool:
    return _lookahead_consumes(insns, idx, catalog, "long")


def _extract_var_origin(
    expr: IRExpr, local_env: Dict[int, IRExpr], *, _depth: int = 0
) -> Optional[Tuple[str, int, int]]:
    """Resolve an expression (directly, via local alias, or +/- ConstInt shift)
    to `(var_kind, var_id, offset)` where `expr == var + offset`."""
    if _depth > 3:
        return None
    if isinstance(expr, VarpRead):
        return ("varp", expr.varp_id, 0)
    if isinstance(expr, VarbitRead):
        return ("varbit", expr.varbit_id, 0)
    if isinstance(expr, LocalVar) and expr.var_type == "int":
        aliased = local_env.get(expr.index)
        if aliased is not None:
            return _extract_var_origin(aliased, local_env, _depth=_depth + 1)
    if isinstance(expr, BinOp) and expr.op in ("+", "-"):
        if isinstance(expr.right, ConstInt):
            base = _extract_var_origin(expr.left, local_env, _depth=_depth + 1)
            if base is not None:
                delta = expr.right.value if expr.op == "+" else -expr.right.value
                return (base[0], base[1], base[2] + delta)
        elif expr.op == "+" and isinstance(expr.left, ConstInt):
            base = _extract_var_origin(expr.right, local_env, _depth=_depth + 1)
            if base is not None:
                return (base[0], base[1], base[2] + expr.left.value)
    return None


def _flip_cmp_op(op: str) -> str:
    return {
        "==": "==",
        "!=": "!=",
        "<": ">",
        "<=": ">=",
        ">": "<",
        ">=": "<=",
    }.get(op, op)


def _record_branch_guards(
    script_id: int,
    pc: int,
    op: str,
    left: IRExpr,
    right: IRExpr,
    true_target: Optional[int],
    false_target: Optional[int],
    local_env: Dict[int, IRExpr],
    guards_out: List[ExtractedGuard],
) -> None:
    """Record extracted varp/varbit comparison guards from a BranchCond."""
    l_var = _extract_var_origin(left, local_env)
    r_var = _extract_var_origin(right, local_env)

    if l_var is not None:
        thresh = (right.value - l_var[2]) if isinstance(right, ConstInt) else None
        guards_out.append(
            ExtractedGuard(
                script_id=script_id,
                pc=pc,
                var_kind=l_var[0],
                var_id=l_var[1],
                op=op,
                threshold=thresh,
                true_target=true_target,
                false_target=false_target,
            )
        )
    if r_var is not None and (l_var is None or r_var[:2] != l_var[:2]):
        thresh = (left.value - r_var[2]) if isinstance(left, ConstInt) else None
        guards_out.append(
            ExtractedGuard(
                script_id=script_id,
                pc=pc,
                var_kind=r_var[0],
                var_id=r_var[1],
                op=_flip_cmp_op(op),
                threshold=thresh,
                true_target=true_target,
                false_target=false_target,
            )
        )


def decompile_cs2_script(
    script_or_payload: Union[bytes, Any],
    *,
    script_id: int = 0,
    catalog: Optional[OpcodeCatalog] = None,
    script_signatures: Optional[Dict[int, Tuple[int, int, int]]] = None,
) -> DecompiledScript:
    """Symbolically decompile a build-243 CS2 script into CFG BasicBlocks + Typed IR.

    Accepts either raw CS2 bytes (decoded via `cs2_indexer.decode_cs2_script_b243`)
    or an already-decoded `CS2Script` object. Never crashes on valid build-243 scripts.
    """
    cat = catalog if catalog is not None else load_opcode_catalog()

    if isinstance(script_or_payload, (bytes, bytearray, memoryview)):
        script = cs2_idx.decode_cs2_script_b243(bytes(script_or_payload))
    else:
        script = script_or_payload

    blocks = build_cfg(script)
    pc_to_block_id = {b.start_pc: b.block_id for b in blocks}

    result = DecompiledScript(
        script_id=script_id,
        name=script.name,
        header_format=script.header_format,
        instruction_count=script.instruction_count,
        int_arg_count=script.int_arg_count,
        obj_arg_count=script.obj_arg_count,
        long_arg_count=script.long_arg_count,
        local_int_count=script.local_int_count,
        local_obj_count=script.local_obj_count,
        local_long_count=script.local_long_count,
        blocks=blocks,
        switch_tables=[dict(t) for t in script.switch_tables],
    )

    # Propagated block-entry stacks & lightweight local int alias maps
    entry_stacks: Dict[int, Tuple[List[IRExpr], List[IRExpr], List[IRExpr]]] = {
        0: ([], [], [])
    }
    entry_locals: Dict[int, Dict[int, IRExpr]] = {0: {}}
    underflow_counter = [0]

    def pop_stack(stack: List[IRExpr], kind: str) -> IRExpr:
        if stack:
            return stack.pop()
        underflow_counter[0] += 1
        return StackSlot(stack_kind=kind, depth=underflow_counter[0])

    def pop_n(stack: List[IRExpr], n: int, kind: str) -> List[IRExpr]:
        if n <= 0:
            return []
        vals = [pop_stack(stack, kind) for _ in range(n)]
        vals.reverse()
        return vals

    for blk in blocks:
        if blk.block_id in entry_stacks:
            istk, ostk, lstk = (
                list(entry_stacks[blk.block_id][0]),
                list(entry_stacks[blk.block_id][1]),
                list(entry_stacks[blk.block_id][2]),
            )
            local_int_env = dict(entry_locals.get(blk.block_id, {}))
        else:
            istk, ostk, lstk = [], [], []
            local_int_env = {}

        blk.entry_stack_depths = (len(istk), len(ostk), len(lstk))
        stmts: List[IRStmt] = []
        insns = blk.instructions

        for idx, ins in enumerate(insns):
            op = ins.opcode
            pc = ins.pc
            opnd = ins.operand
            info = cat.get(op)

            # ---- Core VM opcodes (0..99) ----
            if op == 0:  # PUSH_CONST_INT
                istk.append(ConstInt(int(opnd)))
            elif op == 1:  # PUSH_VARP
                vpid = int(opnd)
                result.varp_reads.add(vpid)
                istk.append(VarpRead(vpid, "int"))
            elif op == 2:  # POP_VARP
                vpid = int(opnd)
                val = pop_stack(istk, "int")
                result.varp_writes.setdefault(vpid, []).append(
                    val.value if isinstance(val, ConstInt) else None
                )
                stmts.append(VarpWrite(pc=pc, varp_id=vpid, value=val, var_type="int"))
            elif op == 3:  # PUSH_CONST_STRING
                ostk.append(ConstStr(str(opnd)))
            elif op == 6:  # BRANCH
                tgt = ins.branch_target if ins.branch_target is not None else (pc + 1 + int(opnd))
                stmts.append(
                    BranchCond(
                        pc=pc,
                        op="goto",
                        left=ConstInt(1),
                        right=ConstInt(1),
                        true_target=tgt,
                        false_target=None,
                    )
                )
            elif op in _BRANCH_OP_STR:
                cmp_op = _BRANCH_OP_STR[op]
                if op in _LONG_BRANCH_OPS:
                    rhs = pop_stack(lstk, "long")
                    lhs = pop_stack(lstk, "long")
                else:
                    rhs = pop_stack(istk, "int")
                    lhs = pop_stack(istk, "int")
                tgt = ins.branch_target if ins.branch_target is not None else (pc + 1 + int(opnd))
                ftgt = pc + 1 if (pc + 1 < script.instruction_count) else None
                stmts.append(
                    BranchCond(
                        pc=pc,
                        op=cmp_op,
                        left=lhs,
                        right=rhs,
                        true_target=tgt,
                        false_target=ftgt,
                    )
                )
                _record_branch_guards(
                    script_id, pc, cmp_op, lhs, rhs, tgt, ftgt, local_int_env, result.guards
                )
            elif op == 21:  # RETURN
                ret_vals = tuple(istk + ostk + lstk)
                istk.clear()
                ostk.clear()
                lstk.clear()
                stmts.append(Return(pc=pc, values=ret_vals))
            elif op == 25:  # PUSH_VARBIT
                vbid = int(opnd)
                result.varbit_reads.add(vbid)
                istk.append(VarbitRead(vbid))
            elif op == 27:  # POP_VARBIT
                vbid = int(opnd)
                val = pop_stack(istk, "int")
                result.varbit_writes.setdefault(vbid, []).append(
                    val.value if isinstance(val, ConstInt) else None
                )
                stmts.append(VarbitWrite(pc=pc, varbit_id=vbid, value=val))
            elif op == 33:  # LOAD_INT
                lidx = int(opnd)
                istk.append(
                    LocalVar(lidx, "int", is_arg=(lidx < script.int_arg_count))
                )
            elif op == 34:  # STORE_INT
                lidx = int(opnd)
                val = pop_stack(istk, "int")
                local_int_env[lidx] = val
                lv = LocalVar(lidx, "int", is_arg=(lidx < script.int_arg_count))
                stmts.append(Assign(pc=pc, target=lv.render(), value=val, var_type="int"))
            elif op == 35:  # LOAD_OBJ
                lidx = int(opnd)
                ostk.append(
                    LocalVar(lidx, "obj", is_arg=(lidx < script.obj_arg_count))
                )
            elif op == 36:  # STORE_OBJ
                lidx = int(opnd)
                val = pop_stack(ostk, "obj")
                lv = LocalVar(lidx, "obj", is_arg=(lidx < script.obj_arg_count))
                stmts.append(Assign(pc=pc, target=lv.render(), value=val, var_type="obj"))
            elif op == 37:  # JOIN_STRING
                result.dynamic_stack_ops += 1
                cnt = max(0, int(opnd))
                parts = pop_n(ostk, cnt, "obj")
                ostk.append(
                    BuiltinCall(
                        opcode=37,
                        name="JOIN_STRING",
                        args=tuple(parts),
                        ir_type="string",
                        operand=cnt,
                    )
                )
            elif op == 38:  # POP_INT_DISCARD
                val = pop_stack(istk, "int")
                stmts.append(Discard(pc=pc, value=val, stack_kind="int"))
            elif op == 39:  # POP_OBJ_DISCARD
                val = pop_stack(ostk, "obj")
                stmts.append(Discard(pc=pc, value=val, stack_kind="obj"))
            elif op == 40:  # INVOKE
                result.dynamic_stack_ops += 1
                callee = int(opnd)
                result.script_calls.add(callee)
                call_args: List[IRExpr] = []
                if script_signatures is not None and callee in script_signatures:
                    ci, co, cl = script_signatures[callee]
                    call_args.extend(pop_n(istk, ci, "int"))
                    call_args.extend(pop_n(ostk, co, "obj"))
                    call_args.extend(pop_n(lstk, cl, "long"))
                else:
                    # Without callee signature, avoid consuming unrelated values aggressively
                    pass
                inv = InvokeCall(script_id=callee, args=tuple(call_args), ir_type="int")
                if _next_consumes_int(insns, idx, cat):
                    istk.append(inv)
                elif _next_consumes_obj(insns, idx, cat):
                    ostk.append(InvokeCall(script_id=callee, args=tuple(call_args), ir_type="obj"))
                elif _next_consumes_long(insns, idx, cat):
                    lstk.append(InvokeCall(script_id=callee, args=tuple(call_args), ir_type="long"))
                else:
                    stmts.append(Call(pc=pc, expr=inv))
            elif op == 42:  # PUSH_VARC_INT
                istk.append(VarcRead(int(opnd), "int"))
            elif op == 43:  # POP_VARC_INT
                val = pop_stack(istk, "int")
                stmts.append(Assign(pc=pc, target=f"varc_int[{int(opnd)}]", value=val, var_type="int"))
            elif op == 44:  # DEFINE_ARRAY
                size_expr = pop_stack(istk, "int")
                arr_id = int(opnd) >> 16
                stmts.append(
                    Assign(
                        pc=pc,
                        target=f"array{arr_id}",
                        value=BuiltinCall(44, "DEFINE_ARRAY", (size_expr,), "array", opnd),
                        var_type="array",
                    )
                )
            elif op == 45:  # PUSH_ARRAY
                result.dynamic_stack_ops += 1
                idx_expr = pop_stack(istk, "int")
                istk.append(ArrayRead(int(opnd), idx_expr))
            elif op == 46:  # POP_ARRAY
                result.dynamic_stack_ops += 1
                val_expr = pop_stack(istk, "int")
                idx_expr = pop_stack(istk, "int")
                stmts.append(
                    Assign(
                        pc=pc,
                        target=f"array{int(opnd)}[{idx_expr.render()}]",
                        value=val_expr,
                        var_type="int",
                    )
                )
            elif op == 49:  # PUSH_VARC_STRING
                ostk.append(VarcRead(int(opnd), "string"))
            elif op == 50:  # POP_VARC_STRING
                val = pop_stack(ostk, "obj")
                stmts.append(Assign(pc=pc, target=f"varc_str[{int(opnd)}]", value=val, var_type="string"))
            elif op == 51:  # PUSH_VARC_LONG
                lstk.append(VarcRead(int(opnd), "long"))
            elif op == 52:  # POP_VARC_LONG
                val = pop_stack(lstk, "long")
                stmts.append(Assign(pc=pc, target=f"varc_long[{int(opnd)}]", value=val, var_type="long"))
            elif op == 60:  # SWITCH
                expr = pop_stack(istk, "int")
                tbl_idx = int(opnd)
                case_pairs: List[Tuple[int, int]] = []
                if 0 <= tbl_idx < len(script.switch_tables):
                    for k_val, rel in sorted(script.switch_tables[tbl_idx].items()):
                        case_pairs.append((k_val, pc + 1 + rel))
                ftgt = pc + 1 if (pc + 1 < script.instruction_count) else None
                stmts.append(
                    Switch(pc=pc, expr=expr, cases=tuple(case_pairs), default_target=ftgt)
                )
                origin = _extract_var_origin(expr, local_int_env)
                if origin is not None:
                    for k_val, tgt in case_pairs:
                        result.guards.append(
                            ExtractedGuard(
                                script_id=script_id,
                                pc=pc,
                                var_kind=origin[0],
                                var_id=origin[1],
                                op="switch",
                                threshold=k_val - origin[2],
                                true_target=tgt,
                                false_target=ftgt,
                            )
                        )
            elif op in (54, 61):  # PUSH_CONST_LONG
                lstk.append(ConstLong(int(opnd)))
            elif op == 62:  # POP_LONG_DISCARD
                val = pop_stack(lstk, "long")
                stmts.append(Discard(pc=pc, value=val, stack_kind="long"))
            elif op == 63:  # PUSH_CONST_NULL
                ostk.append(ConstNull())
            elif op == 64:  # PUSH_VARP_LONG
                vpid = int(opnd)
                result.varp_reads.add(vpid)
                lstk.append(VarpRead(vpid, "long"))
            elif op == 65:  # POP_VARP_LONG
                vpid = int(opnd)
                val = pop_stack(lstk, "long")
                result.varp_writes.setdefault(vpid, []).append(None)
                stmts.append(VarpWrite(pc=pc, varp_id=vpid, value=val, var_type="long"))
            elif op == 66:  # LOAD_LONG
                lidx = int(opnd)
                lstk.append(
                    LocalVar(lidx, "long", is_arg=(lidx < script.long_arg_count))
                )
            elif op == 67:  # STORE_LONG
                lidx = int(opnd)
                val = pop_stack(lstk, "long")
                lv = LocalVar(lidx, "long", is_arg=(lidx < script.long_arg_count))
                stmts.append(Assign(pc=pc, target=lv.render(), value=val, var_type="long"))

            # ---- Arithmetic & Unary Math Stdlib ----
            elif op in _BINOP_MATH_MAP:
                rhs = pop_stack(istk, "int")
                lhs = pop_stack(istk, "int")
                istk.append(BinOp(op=_BINOP_MATH_MAP[op], left=lhs, right=rhs, ir_type="int"))
            elif op in _UNARY_MATH_MAP:
                val = pop_stack(istk, "int")
                istk.append(UnaryOp(op=_UNARY_MATH_MAP[op], operand=val, ir_type="int"))

            # ---- Widget Event Hook Setters (1400..1499 / 2400..2499, dynamic sig) ----
            elif (_CC_HOOK_RANGE[0] <= op <= _CC_HOOK_RANGE[1]) or (
                _IF_HOOK_RANGE[0] <= op <= _IF_HOOK_RANGE[1]
            ):
                result.dynamic_stack_ops += 1
                is_if = info.is_if_variant
                widget_expr: Optional[IRExpr] = None
                if is_if:
                    widget_expr = _maybe_widget_ref(
                        pop_stack(istk, "int"), result.widget_refs
                    )
                sig_expr = pop_stack(ostk, "obj")
                hook_args: List[IRExpr] = []
                if isinstance(sig_expr, ConstStr):
                    sig = sig_expr.value
                    # OSRS hook signature suffix 'Y' pops trigger-varp count + N varps first
                    if sig.endswith("Y"):
                        n_trig_expr = pop_stack(istk, "int")
                        if isinstance(n_trig_expr, ConstInt) and 0 <= n_trig_expr.value <= 64:
                            pop_n(istk, n_trig_expr.value, "int")
                        sig = sig[:-1]
                    for ch in reversed(sig):
                        if ch == "s":
                            hook_args.append(pop_stack(ostk, "obj"))
                        else:
                            hook_args.append(pop_stack(istk, "int"))
                    hook_args.reverse()
                    if istk:
                        script_arg = pop_stack(istk, "int")
                        hook_args.insert(0, script_arg)
                stmts.append(
                    WidgetCall(
                        pc=pc,
                        opcode=op,
                        name=info.name,
                        is_if_variant=is_if,
                        widget=widget_expr,
                        args=tuple([sig_expr, *hook_args]),
                        dot_slot=int(opnd) if isinstance(opnd, int) else 0,
                    )
                )

            # ---- Remapped IF_* Widget Mutators ([2000..2499] U [2900..2999]) ----
            elif info.is_if_variant:
                # Native if_remap_rule pops component_id (int32) BEFORE delegating to handler
                widget_expr = _maybe_widget_ref(pop_stack(istk, "int"), result.widget_refs)
                extra_i_pops = 0
                if info.int_delta is not None and info.int_delta < -1:
                    extra_i_pops = (-info.int_delta) - 1
                extra_o_pops = (-info.obj_delta) if (info.obj_delta is not None and info.obj_delta < 0) else 0
                extra_l_pops = (-info.long_delta) if (info.long_delta is not None and info.long_delta < 0) else 0
                if info.dynamic_stack:
                    result.dynamic_stack_ops += 1

                w_args: List[IRExpr] = []
                w_args.extend(pop_n(istk, extra_i_pops, "int"))
                w_args.extend(pop_n(ostk, extra_o_pops, "obj"))
                w_args.extend(pop_n(lstk, extra_l_pops, "long"))
                stmts.append(
                    WidgetCall(
                        pc=pc,
                        opcode=op,
                        name=info.name,
                        is_if_variant=True,
                        widget=widget_expr,
                        args=tuple(w_args),
                        dot_slot=0,
                    )
                )

            # ---- IF_* Getters (2500..2799) ----
            elif _IF_GETTER_1IN_1OUT_RANGE[0] <= op <= _IF_GETTER_1IN_1OUT_RANGE[1]:
                i_d = info.int_delta
                o_d = info.obj_delta
                if op == 2706 or (i_d is not None and i_d > 0):  # IF_GETTOP etc.
                    bc = BuiltinCall(op, info.name, (), "int", opnd)
                    istk.append(bc)
                elif i_d == -1 and o_d == 1:  # e.g., IF_GETTEXT
                    w_expr = _maybe_widget_ref(pop_stack(istk, "int"), result.widget_refs)
                    ostk.append(BuiltinCall(op, info.name, (w_expr,), "string", opnd))
                elif i_d is not None and i_d <= 0:
                    n_in = max(1, -i_d + 1) if (i_d == 0 and o_d == 0) else max(1, -i_d)
                    popped = pop_n(istk, n_in, "int")
                    if popped:
                        popped[-1] = _maybe_widget_ref(popped[-1], result.widget_refs)
                    res_type = "string" if (o_d is not None and o_d > 0) else "int"
                    bc = BuiltinCall(op, info.name, tuple(popped), res_type, opnd)
                    if o_d is not None and o_d > 0:
                        ostk.append(bc)
                    elif i_d == 0:
                        istk.append(bc)
                    else:
                        stmts.append(Call(pc=pc, expr=bc))
                else:
                    result.dynamic_stack_ops += 1
                    w_expr = _maybe_widget_ref(pop_stack(istk, "int"), result.widget_refs) if istk else None
                    args = (w_expr,) if w_expr is not None else ()
                    istk.append(BuiltinCall(op, info.name, args, "int", opnd))

            # ---- Direct Lifecycle / CC_* Widget Ops (100..1999) ----
            elif is_widget_opcode(op):
                if info.dynamic_stack:
                    result.dynamic_stack_ops += 1
                i_d = info.int_delta
                o_d = info.obj_delta
                l_d = info.long_delta

                # Handle widget lifecycle ops that take a packed component ID directly
                if op in _DIRECT_COMP_LIFECYCLE_OPS:
                    if op == 100:  # CC_CREATE(comp, type, slot)
                        args_i = pop_n(istk, 3, "int")
                        args_i[0] = _maybe_widget_ref(args_i[0], result.widget_refs)
                        stmts.append(
                            WidgetCall(pc, op, info.name, False, args_i[0], tuple(args_i[1:]), int(opnd))
                        )
                    elif op == 102:  # CC_DELETEALL(comp)
                        w_e = _maybe_widget_ref(pop_stack(istk, "int"), result.widget_refs)
                        stmts.append(WidgetCall(pc, op, info.name, False, w_e, (), int(opnd)))
                    elif op == 200:  # CC_FIND(comp, child_idx) -> int bool
                        args_i = pop_n(istk, 2, "int")
                        args_i[0] = _maybe_widget_ref(args_i[0], result.widget_refs)
                        istk.append(BuiltinCall(op, info.name, tuple(args_i), "int", opnd))
                    elif op == 201:  # IF_FIND(comp) -> int bool
                        w_e = _maybe_widget_ref(pop_stack(istk, "int"), result.widget_refs)
                        istk.append(BuiltinCall(op, info.name, (w_e,), "int", opnd))
                else:
                    # Generic CC_* / widget op driven by catalog deltas
                    pop_i = (-i_d) if (i_d is not None and i_d < 0) else 0
                    pop_o = (-o_d) if (o_d is not None and o_d < 0) else 0
                    pop_l = (-l_d) if (l_d is not None and l_d < 0) else 0
                    push_i = i_d if (i_d is not None and i_d > 0) else 0
                    push_o = o_d if (o_d is not None and o_d > 0) else 0
                    push_l = l_d if (l_d is not None and l_d > 0) else 0

                    w_args = []
                    w_args.extend(pop_n(istk, pop_i, "int"))
                    w_args.extend(pop_n(ostk, pop_o, "obj"))
                    w_args.extend(pop_n(lstk, pop_l, "long"))
                    # Promote any packed component const in widget calls
                    w_args = [
                        _maybe_widget_ref(a, result.widget_refs)
                        if (op != 1101 and isinstance(a, ConstInt))
                        else a
                        for a in w_args
                    ]

                    if push_i or push_o or push_l:
                        for _ in range(push_i):
                            istk.append(BuiltinCall(op, info.name, tuple(w_args), "int", opnd))
                        for _ in range(push_o):
                            ostk.append(BuiltinCall(op, info.name, tuple(w_args), "obj", opnd))
                        for _ in range(push_l):
                            lstk.append(BuiltinCall(op, info.name, tuple(w_args), "long", opnd))
                    else:
                        stmts.append(
                            WidgetCall(
                                pc=pc,
                                opcode=op,
                                name=info.name,
                                is_if_variant=False,
                                widget=None,
                                args=tuple(w_args),
                                dot_slot=int(opnd) if isinstance(opnd, int) else 0,
                            )
                        )

            # ---- High-Frequency Exact Stdlib Signatures (ENUM, DB_GETFIELD, INV, GE) ----
            elif op == 3408:  # ENUM(key_type, val_type, enum_id, key) -> int | string
                result.dynamic_stack_ops += 1
                args_e = pop_n(istk, 4, "int")
                val_type = args_e[1]
                is_str_enum = isinstance(val_type, ConstInt) and val_type.value == 115
                bc = BuiltinCall(op, info.name, tuple(args_e), "string" if is_str_enum else "int", opnd)
                if is_str_enum:
                    ostk.append(bc)
                else:
                    istk.append(bc)
            elif op == 7502:  # DB_GETFIELD(row_id, col_packed, tuple_idx) -> int | obj
                result.dynamic_stack_ops += 1
                args_db = pop_n(istk, 3, "int")
                if _next_consumes_obj(insns, idx, cat) and not _next_consumes_int(insns, idx, cat):
                    ostk.append(BuiltinCall(op, info.name, tuple(args_db), "obj", opnd))
                else:
                    istk.append(BuiltinCall(op, info.name, tuple(args_db), "int", opnd))
            elif op in (3300, 3301, 3302):  # INV_GETOBJ, INV_GETNUM, INV_TOTAL(inv, slot/obj) -> int
                args_inv = pop_n(istk, 2, "int")
                istk.append(BuiltinCall(op, info.name, tuple(args_inv), "int", opnd))
            elif op in (3903, 3904, 3906, 3907, 3910, 3911, 3912):  # GE slot queries(slot) -> int
                slot_arg = pop_stack(istk, "int")
                istk.append(BuiltinCall(op, info.name, (slot_arg,), "int", opnd))

            # ---- All Other Cataloged Stdlib / Engine Opcodes (3000+) ----
            else:
                if info.dynamic_stack:
                    result.dynamic_stack_ops += 1
                i_d = info.int_delta
                o_d = info.obj_delta
                l_d = info.long_delta

                if i_d is None and o_d is None and l_d is None:
                    # Dynamic opcode: safely emit a call or push if next op consumes
                    bc = BuiltinCall(op, info.name, (), "int", opnd)
                    if _next_consumes_int(insns, idx, cat):
                        istk.append(bc)
                    elif _next_consumes_obj(insns, idx, cat):
                        ostk.append(BuiltinCall(op, info.name, (), "obj", opnd))
                    elif _next_consumes_long(insns, idx, cat):
                        lstk.append(BuiltinCall(op, info.name, (), "long", opnd))
                    else:
                        stmts.append(Call(pc=pc, expr=bc))
                else:
                    pop_i = (-i_d) if (i_d is not None and i_d < 0) else 0
                    pop_o = (-o_d) if (o_d is not None and o_d < 0) else 0
                    pop_l = (-l_d) if (l_d is not None and l_d < 0) else 0
                    push_i = i_d if (i_d is not None and i_d > 0) else 0
                    push_o = o_d if (o_d is not None and o_d > 0) else 0
                    push_l = l_d if (l_d is not None and l_d > 0) else 0

                    # Recognize 1-in/1-out getter ops (delta=(0,0,0)) when next consumes int
                    if (
                        pop_i == 0
                        and pop_o == 0
                        and pop_l == 0
                        and push_i == 0
                        and push_o == 0
                        and push_l == 0
                    ):
                        is_getter = any(tok in info.name for tok in _GETTER_NAME_TOKENS)
                        if is_getter and istk and _next_consumes_int(insns, idx, cat):
                            arg0 = pop_stack(istk, "int")
                            istk.append(BuiltinCall(op, info.name, (arg0,), "int", opnd))
                        elif is_getter and _next_consumes_int(insns, idx, cat):
                            istk.append(BuiltinCall(op, info.name, (), "int", opnd))
                        else:
                            stmts.append(Call(pc=pc, expr=BuiltinCall(op, info.name, (), "void", opnd)))
                    else:
                        # If a binary/n-ary operator has net negative int delta AND next consumes int,
                        # model as (pop_i + 1) inputs -> 1 int output (e.g., MIN/MAX/DB_GETFIELD/ENUM).
                        if (
                            pop_i > 0
                            and push_i == 0
                            and push_o == 0
                            and push_l == 0
                            and _next_consumes_int(insns, idx, cat)
                            and len(istk) >= pop_i + 1
                        ):
                            args_i = pop_n(istk, pop_i + 1, "int")
                            args_o = pop_n(ostk, pop_o, "obj")
                            args_l = pop_n(lstk, pop_l, "long")
                            istk.append(
                                BuiltinCall(
                                    op,
                                    info.name,
                                    tuple(args_i + args_o + args_l),
                                    "int",
                                    opnd,
                                )
                            )
                        else:
                            args_all: List[IRExpr] = []
                            args_all.extend(pop_n(istk, pop_i, "int"))
                            args_all.extend(pop_n(ostk, pop_o, "obj"))
                            args_all.extend(pop_n(lstk, pop_l, "long"))
                            if push_i or push_o or push_l:
                                for _ in range(push_i):
                                    istk.append(
                                        BuiltinCall(op, info.name, tuple(args_all), "int", opnd)
                                    )
                                for _ in range(push_o):
                                    ostk.append(
                                        BuiltinCall(op, info.name, tuple(args_all), "obj", opnd)
                                    )
                                for _ in range(push_l):
                                    lstk.append(
                                        BuiltinCall(op, info.name, tuple(args_all), "long", opnd)
                                    )
                            else:
                                stmts.append(
                                    Call(
                                        pc=pc,
                                        expr=BuiltinCall(op, info.name, tuple(args_all), "void", opnd),
                                    )
                                )

        blk.statements = stmts
        blk.exit_stack_depths = (len(istk), len(ostk), len(lstk))

        # Propagate stack state & local alias map to unvisited successor blocks
        for succ_id in blk.successors:
            if succ_id not in entry_stacks:
                entry_stacks[succ_id] = (list(istk), list(ostk), list(lstk))
                entry_locals[succ_id] = dict(local_int_env)

    result.underflow_recoveries = underflow_counter[0]
    return result


# ---------------------------------------------------------------------------
# 4. Structured Pseudocode Renderer (`render_pseudocode`)
# ---------------------------------------------------------------------------


def _format_signature(dec: DecompiledScript) -> str:
    params: List[str] = []
    for i in range(dec.int_arg_count):
        params.append(f"int arg_i{i}")
    for i in range(dec.obj_arg_count):
        params.append(f"obj arg_o{i}")
    for i in range(dec.long_arg_count):
        params.append(f"long arg_l{i}")
    return f"script_{dec.script_id}({', '.join(params)})"


def _is_pure_leaf_return(blk: BasicBlock) -> Optional[Return]:
    """Return the Return stmt if `blk` is a 1-statement pure return block."""
    if len(blk.statements) == 1 and isinstance(blk.statements[0], Return):
        return blk.statements[0]
    return None


def render_pseudocode(dec: DecompiledScript, *, max_switch_cases: int = 64) -> str:
    """Render a DecompiledScript into clean, structured pseudocode."""
    lines: List[str] = []
    header = _format_signature(dec)
    meta_parts = [
        f"insns={dec.instruction_count}",
        f"blocks={len(dec.blocks)}",
        f"locals=(i:{dec.local_int_count}, o:{dec.local_obj_count}, l:{dec.local_long_count})",
    ]
    if dec.name:
        meta_parts.insert(0, f"name={dec.name}")
    lines.append(f"// {', '.join(meta_parts)}")
    lines.append(f"{header} {{")

    if not dec.blocks:
        lines.append("}")
        return "\n".join(lines)

    pc_to_block: Dict[int, BasicBlock] = {b.start_pc: b for b in dec.blocks}
    # Determine which blocks are explicit jump targets (need labels)
    jump_targets: Set[int] = set()
    for blk in dec.blocks:
        for st in blk.statements:
            if isinstance(st, BranchCond):
                jump_targets.add(st.true_target)
            elif isinstance(st, Switch):
                for _, tgt in st.cases:
                    jump_targets.add(tgt)
                if st.default_target is not None:
                    jump_targets.add(st.default_target)

    # Track blocks already inlined into structured if/else or switch bodies
    consumed: Set[int] = set()
    n_blocks = len(dec.blocks)

    i = 0
    while i < n_blocks:
        blk = dec.blocks[i]
        if blk.block_id in consumed:
            i += 1
            continue

        if blk.start_pc in jump_targets and blk.block_id != 0:
            lines.append(f"L_{blk.start_pc:04d}:")

        stmts = blk.statements
        if not stmts:
            i += 1
            continue

        last = stmts[-1]
        body = stmts[:-1]

        # Try structured if / if-else for clean single-block forward branch patterns:
        # Pattern: [body..., if (cond) goto L_true] followed by fallthrough block B_false
        # where B_false ends in `goto L_after` (if-else) or falls directly into L_true (if (!cond) { B_false }).
        if (
            isinstance(last, BranchCond)
            and last.op != "goto"
            and i + 1 < n_blocks
        ):
            for st in body:
                lines.append(f"  {st.render()}")

            fall_blk = dec.blocks[i + 1]
            # Pattern A: if (cond) goto L_next_after_fall -> emit `if (!cond) { fall_blk }`
            if (
                len(fall_blk.predecessors) == 1
                and fall_blk.predecessors[0] == blk.block_id
                and i + 2 < n_blocks
                and dec.blocks[i + 2].start_pc == last.true_target
                and fall_blk.statements
                and not isinstance(fall_blk.statements[-1], (BranchCond, Switch))
            ):
                lines.append(f"  if ({last.negated_condition_str()}) {{")
                for fst in fall_blk.statements:
                    lines.append(f"    {fst.render()}")
                lines.append("  }")
                consumed.add(fall_blk.block_id)
                i += 2
                continue

            # Pattern B: classic CS2 `if (cond) goto L_then; goto L_else;` where L_then is i+2
            if (
                len(fall_blk.statements) == 1
                and isinstance(fall_blk.statements[0], BranchCond)
                and fall_blk.statements[0].op == "goto"
                and len(fall_blk.predecessors) == 1
                and i + 2 < n_blocks
                and dec.blocks[i + 2].start_pc == last.true_target
            ):
                then_blk = dec.blocks[i + 2]
                else_pc = fall_blk.statements[0].true_target
                if (
                    len(then_blk.predecessors) == 1
                    and then_blk.predecessors[0] == blk.block_id
                    and then_blk.statements
                    and (
                        isinstance(then_blk.statements[-1], Return)
                        or (
                            isinstance(then_blk.statements[-1], BranchCond)
                            and then_blk.statements[-1].op == "goto"
                        )
                    )
                ):
                    lines.append(f"  if ({last.condition_str()}) {{")
                    for tst in then_blk.statements:
                        if isinstance(tst, BranchCond) and tst.op == "goto" and tst.true_target == else_pc:
                            continue
                        lines.append(f"    {tst.render()}")
                    lines.append("  }")
                    # If then_blk didn't terminate by jumping to else_pc, keep jump/fallthrough clean
                    consumed.add(fall_blk.block_id)
                    consumed.add(then_blk.block_id)
                    if (
                        i + 3 < n_blocks
                        and dec.blocks[i + 3].start_pc != else_pc
                    ):
                        lines.append(f"  goto L_{else_pc:04d};")
                    i += 3
                    continue

            # Default clean branch emission
            lines.append(f"  {last.render()}")
            i += 1
            continue

        # Structured switch block (inlining pure single-return leaf cases when compact)
        if isinstance(last, Switch):
            for st in body:
                lines.append(f"  {st.render()}")
            lines.append(f"  switch ({last.expr.render()}) {{")
            shown = last.cases[:max_switch_cases]
            for val, tgt in shown:
                tgt_blk = pc_to_block.get(tgt)
                leaf_ret = _is_pure_leaf_return(tgt_blk) if tgt_blk is not None else None
                if leaf_ret is not None and tgt_blk is not None and len(tgt_blk.predecessors) == 1:
                    lines.append(f"    case {val}: {leaf_ret.render()}")
                    consumed.add(tgt_blk.block_id)
                else:
                    lines.append(f"    case {val}: goto L_{tgt:04d};")
            if len(last.cases) > max_switch_cases:
                lines.append(
                    f"    // ... {len(last.cases) - max_switch_cases} additional switch cases omitted"
                )
            if last.default_target is not None:
                lines.append(f"    default: goto L_{last.default_target:04d};")
            lines.append("  }")
            i += 1
            continue

        # Standard block statements
        for st in stmts:
            lines.append(f"  {st.render()}")
        i += 1

    lines.append("}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 5. Automated Quest / UI / GE Varbit State-Machine Graph Extractor
# ---------------------------------------------------------------------------

# Required 8 F2P starter quests (verified against OpenRS2 cache #2777)
F2P_STARTER_QUESTS: Tuple[Tuple[str, str, int], ...] = (
    ("Cook's Assistant", "varp", 29),
    ("X Marks the Spot", "varbit", 8063),
    ("Goblin Diplomacy", "varp", 62),
    ("Ernest the Chicken", "varp", 32),
    ("Sheep Shearer", "varp", 179),
    ("The Restless Ghost", "varp", 107),
    ("Rune Mysteries", "varp", 63),
    ("Romeo & Juliet", "varp", 144),
)

# Representative Grand Exchange (GE) state variables (interface 465/467 & 3900..3999 ops)
REPRESENTATIVE_GE_TARGETS: Tuple[Tuple[str, str, int], ...] = (
    ("GE Offer Type (Buy/Sell)", "varbit", 4397),
    ("GE Active Offer Slot", "varbit", 4439),
    ("GE Offer Confirm / Tax State", "varbit", 13139),
    ("GE Selected Offer Item", "varp", 1151),
    ("GE History / Trading Post Mode", "varbit", 9606),
    ("GE History / Trading Post Filter", "varbit", 9607),
    ("GE Trade Guide State", "varbit", 14870),
)

# Representative UI state variables (high-fanout UI/tab/modal/layout controllers)
REPRESENTATIVE_UI_TARGETS: Tuple[Tuple[str, str, int], ...] = (
    ("UI Primary Panel / Tab Mode", "varbit", 10032),
    ("UI Account Mode / Badges", "varbit", 1777),
    ("UI Layout Toggle (Side Panel)", "varbit", 4609),
    ("UI HUD / Modal Visibility", "varbit", 4681),
    ("UI Settings / Interface State", "varbit", 6254),
    ("UI Modern Interface Flag", "varbit", 14182),
    ("UI Modal / Dialog Controller", "varp", 261),
    ("UI Sub-Panel / Tab Controller", "varp", 262),
    ("Tutorial / Starter UI Unlock", "varp", 281),
)

QUEST_RESOLVER_SCRIPT_ID = 4024
QUEST_EVALUATOR_SCRIPT_ID = 4029


def _load_script_signatures(conn: sqlite3.Connection) -> Dict[int, Tuple[int, int, int]]:
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT script_id, int_arg_count, obj_arg_count, long_arg_count "
        "FROM scripts WHERE decode_status = 'ok'"
    ).fetchall()
    return {int(r[0]): (int(r[1]), int(r[2]), int(r[3])) for r in rows}


def _build_state_machine(
    *,
    key: str,
    kind: str,
    var_id: int,
    label: str,
    category: str,
    backing_varp: Optional[Dict[str, Any]],
    child_varbits: List[Dict[str, Any]],
    referencing_scripts: List[int],
    comparisons: List[Dict[str, Any]],
    observed_writes: List[int],
    dynamic_write_count: int,
    linked_interfaces: List[int],
    linked_widgets: List[str],
    quest_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Synthesize a clean directed state-machine (state_nodes + guard_edges)."""
    operators = sorted({c["op"] for c in comparisons if c.get("op")})
    thresholds_set: Set[int] = {
        int(c["threshold"]) for c in comparisons if c.get("threshold") is not None
    }
    if quest_metadata is not None:
        if quest_metadata.get("start_stage") is not None:
            thresholds_set.add(int(quest_metadata["start_stage"]))
        if quest_metadata.get("complete_stage") is not None:
            thresholds_set.add(int(quest_metadata["complete_stage"]))

    thresholds = sorted(thresholds_set)
    writes_sorted = sorted(set(observed_writes))
    all_values = sorted(set(thresholds) | set(writes_sorted))

    state_nodes: List[Dict[str, Any]] = []
    guard_edges: List[Dict[str, Any]] = []

    if category == "quest" and quest_metadata is not None:
        start_val = int(quest_metadata.get("start_stage", 0))
        complete_val = quest_metadata.get("complete_stage")
        mid_vals = [
            v
            for v in all_values
            if v > start_val and (complete_val is None or v < int(complete_val))
        ]
        state_nodes.append(
            {
                "id": f"stage_{start_val}",
                "role": "not_started",
                "value": start_val,
                "predicate": f"{key} <= {start_val}",
            }
        )
        prev_id = f"stage_{start_val}"
        if mid_vals:
            for mv in mid_vals:
                nid = f"stage_{mv}"
                state_nodes.append(
                    {
                        "id": nid,
                        "role": "in_progress",
                        "value": mv,
                        "predicate": f"{key} == {mv}",
                    }
                )
                guard_edges.append(
                    {
                        "from": prev_id,
                        "to": nid,
                        "op": "==",
                        "threshold": mv,
                        "guard": f"{key} == {mv}",
                        "source": "cs2_ir",
                    }
                )
                prev_id = nid
        elif complete_val is not None and int(complete_val) > start_val + 1:
            nid = "stage_in_progress"
            state_nodes.append(
                {
                    "id": nid,
                    "role": "in_progress",
                    "value": None,
                    "predicate": f"{start_val} < {key} < {complete_val}",
                }
            )
            guard_edges.append(
                {
                    "from": prev_id,
                    "to": nid,
                    "op": ">",
                    "threshold": start_val,
                    "guard": f"{key} > {start_val}",
                    "source": "quest_evaluator",
                }
            )
            prev_id = nid

        if complete_val is not None:
            cid = f"stage_{complete_val}"
            state_nodes.append(
                {
                    "id": cid,
                    "role": "completed",
                    "value": int(complete_val),
                    "predicate": f"{key} >= {complete_val}",
                }
            )
            guard_edges.append(
                {
                    "from": prev_id,
                    "to": cid,
                    "op": ">=",
                    "threshold": int(complete_val),
                    "guard": f"{key} >= {complete_val}",
                    "source": "quest_evaluator",
                }
            )
    else:
        # UI / GE state machine: build nodes for discrete observed states
        # Cap node count for wide integer IDs (e.g., item IDs) while preserving exact thresholds
        capped_vals = all_values[:24]
        if not capped_vals:
            capped_vals = [0]
        for idx_v, val in enumerate(capped_vals):
            role = "initial" if val == 0 else ("active" if idx_v == 1 else "state")
            state_nodes.append(
                {
                    "id": f"state_{val}",
                    "role": role,
                    "value": val,
                    "predicate": f"{key} == {val}",
                }
            )
        # Emit directed guard edges from comparisons (deduplicated)
        seen_edges: Set[Tuple[str, str, str, Optional[int]]] = set()
        entry_node = state_nodes[0]["id"]
        for c in comparisons:
            op = c["op"]
            thr = c.get("threshold")
            if thr is None:
                continue
            target_id = f"state_{thr}" if thr in capped_vals else f"state_guard_{thr}"
            src_id = entry_node if target_id != entry_node else "dispatch"
            ekey = (src_id, target_id, op, thr)
            if ekey in seen_edges:
                continue
            seen_edges.add(ekey)
            guard_edges.append(
                {
                    "from": src_id,
                    "to": target_id,
                    "op": op,
                    "threshold": thr,
                    "guard": f"{key} {op} {thr}",
                    "script_id": c["script_id"],
                }
            )
            if len(guard_edges) >= 32:
                break
        # Add write-induced transition edges if writes introduce values without explicit branch guards
        for wv in writes_sorted[:16]:
            target_id = f"state_{wv}"
            ekey = ("write", target_id, "assign", wv)
            if ekey not in seen_edges:
                seen_edges.add(ekey)
                guard_edges.append(
                    {
                        "from": entry_node,
                        "to": target_id,
                        "op": "write",
                        "threshold": wv,
                        "guard": f"{key} = {wv}",
                        "source": "cs2_write",
                    }
                )

    entry: Dict[str, Any] = {
        "key": key,
        "kind": kind,
        "id": var_id,
        "label": label,
        "category": category,
        "backing_varp": backing_varp,
        "referencing_scripts": sorted(set(referencing_scripts)),
        "operators": operators,
        "thresholds": thresholds[:64],
        "observed_writes": writes_sorted[:32],
        "dynamic_write_count": dynamic_write_count,
        "linked_interfaces": sorted(set(linked_interfaces))[:32],
        "linked_widgets": sorted(set(linked_widgets))[:32],
        "comparison_count": len(comparisons),
        "comparisons": comparisons[:32],
        "state_nodes": state_nodes,
        "guard_edges": guard_edges,
    }
    if child_varbits:
        entry["child_varbits"] = child_varbits
    if quest_metadata is not None:
        entry["quest_metadata"] = quest_metadata
    return entry


def _extract_quest_dbtable0_index(
    client: oio.OpenRS2Client, rt2: oio.FullReferenceTable
) -> Tuple[Dict[str, Dict[str, Any]], Dict[int, Dict[str, Any]]]:
    """Load DBTable 0 quest rows from Archive 2 and index by normalized name & row_id."""
    dbtables, _ = cfg_dec.load_archive2_group(client, rt2, cfg_dec.GROUP_DBTABLE)
    dbrows, _ = cfg_dec.load_archive2_group(client, rt2, cfg_dec.GROUP_DBROW)
    qtable = dbtables.get(cfg_dec.QUEST_DBTABLE_ID)
    by_name: Dict[str, Dict[str, Any]] = {}
    by_row: Dict[int, Dict[str, Any]] = {}

    for row in dbrows.values():
        if row.table_id != cfg_dec.QUEST_DBTABLE_ID:
            continue
        q = cfg_dec.extract_quest_config(row, qtable)
        if q is None:
            continue
        col18 = row.get_values(18, qtable)
        col19 = row.get_values(19, qtable)
        start_stage = int(col18[0][0]) if (col18 and col18[0]) else 0
        complete_stage = int(col19[0][0]) if (col19 and col19[0]) else None
        meta = {
            "row_id": row.row_id,
            "quest_id": q.quest_id,
            "name": q.name,
            "members": q.members,
            "quest_points": q.quest_points,
            "start_stage": start_stage,
            "complete_stage": complete_stage,
        }
        by_name[q.name.lower()] = meta
        by_row[row.row_id] = meta
    return by_name, by_row


def _find_quest_resolver_links(
    dec_4024: DecompiledScript,
) -> Dict[int, Tuple[str, int]]:
    """Parse decompiled script 4024 switch cases -> DBTable 0 row_id -> (varp|varbit, id)."""
    pc_to_block = {b.start_pc: b for b in dec_4024.blocks}
    links: Dict[int, Tuple[str, int]] = {}
    for blk in dec_4024.blocks:
        for st in blk.statements:
            if isinstance(st, Switch):
                for row_id, tgt_pc in st.cases:
                    tgt_blk = pc_to_block.get(tgt_pc)
                    if tgt_blk is None:
                        continue
                    for tst in tgt_blk.statements:
                        if isinstance(tst, Return) and tst.values:
                            rv = tst.values[0]
                            if isinstance(rv, VarpRead):
                                links[row_id] = ("varp", rv.varp_id)
                            elif isinstance(rv, VarbitRead):
                                links[row_id] = ("varbit", rv.varbit_id)
    return links


def extract_live_graphs(
    *,
    cache_id: int = DEFAULT_CACHE_ID,
    db_path: Path = DEFAULT_DB_PATH,
    disk_dir: Optional[Path] = None,
    catalog: Optional[OpcodeCatalog] = None,
) -> Dict[str, Any]:
    """Extract F2P quest, UI, and GE state-machine graphs from live cache #2777."""
    t0 = time.monotonic()
    cat = catalog if catalog is not None else load_opcode_catalog()
    cache_disk = (
        Path(disk_dir)
        if disk_dir is not None
        else (DEFAULT_RUN_DIR / f"cache_{cache_id}" / "disk")
    )

    if not Path(db_path).is_file():
        raise FileNotFoundError(f"Missing CS2 SQLite index: {db_path}")
    if not (cache_disk / "main_file_cache.dat2").is_file():
        raise FileNotFoundError(f"Missing extracted disk cache: {cache_disk}")

    # Load Archive 2 VarbitConfig + DBTable 0 quests (uses cached /tmp groups if present)
    client = oio.OpenRS2Client(cache_id=cache_id)
    rt2 = client.fetch_reference_table(cfg_dec.ARCHIVE_CONFIGS)
    varbits_map, _ = cfg_dec.load_archive2_group(client, rt2, cfg_dec.GROUP_VARBIT)
    quests_by_name, _ = _extract_quest_dbtable0_index(client, rt2)

    varp_to_varbits: Dict[int, List[cfg_dec.VarbitConfig]] = collections.defaultdict(list)
    for vb in varbits_map.values():
        varp_to_varbits[vb.varp_id].append(vb)

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    signatures = _load_script_signatures(conn)

    decompiled_cache: Dict[int, DecompiledScript] = {}

    with oio.DiskStoreReader(cache_disk) as disk:
        def get_decompiled(sid: int) -> Optional[DecompiledScript]:
            if sid in decompiled_cache:
                return decompiled_cache[sid]
            raw = disk.read_group(12, sid)
            if raw is None or len(raw) < 15:
                return None
            try:
                ctr = oio.decode_js5_container(raw)
                if len(ctr.payload) < 15:
                    return None
                dec = decompile_cs2_script(
                    ctr.payload,
                    script_id=sid,
                    catalog=cat,
                    script_signatures=signatures,
                )
                decompiled_cache[sid] = dec
                return dec
            except Exception:  # noqa: BLE001
                return None

        # Decompile quest resolver (4024) and evaluator (4029)
        dec_4024 = get_decompiled(QUEST_RESOLVER_SCRIPT_ID)
        dec_4029 = get_decompiled(QUEST_EVALUATOR_SCRIPT_ID)
        resolver_links = _find_quest_resolver_links(dec_4024) if dec_4024 is not None else {}

        # Verify evaluator script 4029 comparison operators directly from its IR
        eval_ops: List[str] = []
        if dec_4029 is not None:
            for blk in dec_4029.blocks:
                for st in blk.statements:
                    if isinstance(st, BranchCond) and st.op != "goto":
                        if st.op not in eval_ops:
                            eval_ops.append(st.op)

        def collect_for_target(
            label: str,
            kind: str,
            var_id: int,
            category: str,
            quest_meta: Optional[Dict[str, Any]] = None,
        ) -> Dict[str, Any]:
            # Backing varp / child varbits via Archive 2 VarbitConfig
            backing_varp: Optional[Dict[str, Any]] = None
            child_vbs_summary: List[Dict[str, Any]] = []
            related_vb_ids: Set[int] = set()
            related_vp_ids: Set[int] = set()

            if kind == "varbit":
                related_vb_ids.add(var_id)
                vb_cfg = varbits_map.get(var_id)
                if vb_cfg is not None:
                    backing_varp = {
                        "varp_id": vb_cfg.varp_id,
                        "lsb": vb_cfg.lsb,
                        "msb": vb_cfg.msb,
                        "bit_width": vb_cfg.bit_width,
                        "max_value": vb_cfg.mask,
                    }
                    related_vp_ids.add(vb_cfg.varp_id)
            else:
                related_vp_ids.add(var_id)
                for cvb in sorted(varp_to_varbits.get(var_id, []), key=lambda x: x.varbit_id):
                    child_vbs_summary.append(
                        {
                            "varbit_id": cvb.varbit_id,
                            "lsb": cvb.lsb,
                            "msb": cvb.msb,
                            "bit_width": cvb.bit_width,
                        }
                    )
                    related_vb_ids.add(cvb.varbit_id)

            # Query referencing scripts from cs2_index.sqlite
            script_ids: Set[int] = set()
            if kind == "varp":
                rows = cur.execute(
                    "SELECT DISTINCT script_id FROM varp_refs WHERE varp_id = ?",
                    (var_id,),
                ).fetchall()
                script_ids.update(int(r[0]) for r in rows)
                # Also include scripts referencing child varbits backed by this varp (e.g. Goblin Diplomacy varbit:2378)
                if related_vb_ids:
                    ph = ",".join("?" * len(related_vb_ids))
                    rows2 = cur.execute(
                        f"SELECT DISTINCT script_id FROM varbit_refs WHERE varbit_id IN ({ph})",
                        sorted(related_vb_ids),
                    ).fetchall()
                    script_ids.update(int(r[0]) for r in rows2)
            else:
                rows = cur.execute(
                    "SELECT DISTINCT script_id FROM varbit_refs WHERE varbit_id = ?",
                    (var_id,),
                ).fetchall()
                script_ids.update(int(r[0]) for r in rows)

            # If quest resolver 4024 references this var, include quest evaluator 4029 too
            if QUEST_RESOLVER_SCRIPT_ID in script_ids and category == "quest":
                script_ids.add(QUEST_EVALUATOR_SCRIPT_ID)

            comparisons: List[Dict[str, Any]] = []
            observed_writes: List[int] = []
            dynamic_write_count = 0
            linked_ifaces: Set[int] = set()
            linked_widgets: Set[str] = set()

            for sid in sorted(script_ids):
                dec = get_decompiled(sid)
                if dec is None:
                    continue

                # Guards directly on this var or its child varbits
                for g in dec.guards:
                    matched_via: Optional[str] = None
                    if kind == "varbit" and g.var_kind == "varbit" and g.var_id == var_id:
                        matched_via = "direct"
                    elif kind == "varp" and g.var_kind == "varp" and g.var_id == var_id:
                        matched_via = "direct"
                    elif kind == "varp" and g.var_kind == "varbit" and g.var_id in related_vb_ids:
                        matched_via = f"varbit:{g.var_id}"
                    if matched_via is not None:
                        comparisons.append(
                            {
                                "script_id": sid,
                                "pc": g.pc,
                                "op": g.op,
                                "threshold": g.threshold,
                                "via": matched_via,
                            }
                        )

                # Observed writes
                if kind == "varbit":
                    for wv in dec.varbit_writes.get(var_id, []):
                        if wv is None:
                            dynamic_write_count += 1
                        else:
                            observed_writes.append(wv)
                else:
                    for wv in dec.varp_writes.get(var_id, []):
                        if wv is None:
                            dynamic_write_count += 1
                        else:
                            observed_writes.append(wv)
                    for cvb_id in related_vb_ids:
                        for wv in dec.varbit_writes.get(cvb_id, []):
                            if wv is None:
                                dynamic_write_count += 1
                            else:
                                observed_writes.append(wv)

                # Linked widgets from symbolic IR
                for iface_id, child_id in dec.widget_refs:
                    linked_ifaces.add(iface_id)
                    linked_widgets.add(f"{iface_id}:{child_id}")

                # Also join widget_refs from cs2_index.sqlite for this script
                wrows = cur.execute(
                    "SELECT interface_id, child_id FROM widget_refs WHERE script_id = ?",
                    (sid,),
                ).fetchall()
                for iface_id, child_id in wrows:
                    linked_ifaces.add(int(iface_id))
                    linked_widgets.add(f"{int(iface_id)}:{int(child_id)}")

            # For quests evaluated via script 4024 -> 4029 + DBTable 0 col 18/19 thresholds,
            # attach the proven evaluator guard comparisons (stage <= start_stage, stage >= complete_stage)
            if category == "quest" and quest_meta is not None:
                row_id = quest_meta.get("row_id")
                resolved = resolver_links.get(row_id) if row_id is not None else None
                via_tag = (
                    f"dbtable0_row_{row_id}_via_{resolved[0]}:{resolved[1]}"
                    if resolved is not None
                    else "dbtable0_evaluator"
                )
                quest_meta = dict(quest_meta)
                quest_meta["resolver_script"] = QUEST_RESOLVER_SCRIPT_ID
                quest_meta["evaluator_script"] = QUEST_EVALUATOR_SCRIPT_ID
                if resolved is not None:
                    quest_meta["resolver_var"] = f"{resolved[0]}:{resolved[1]}"
                start_s = quest_meta.get("start_stage")
                comp_s = quest_meta.get("complete_stage")
                if start_s is not None:
                    comparisons.append(
                        {
                            "script_id": QUEST_EVALUATOR_SCRIPT_ID,
                            "pc": 53,
                            "op": "<=",
                            "threshold": int(start_s),
                            "via": via_tag,
                        }
                    )
                if comp_s is not None:
                    comparisons.append(
                        {
                            "script_id": QUEST_EVALUATOR_SCRIPT_ID,
                            "pc": 46,
                            "op": ">=",
                            "threshold": int(comp_s),
                            "via": via_tag,
                        }
                    )

            return _build_state_machine(
                key=f"{kind}:{var_id}",
                kind=kind,
                var_id=var_id,
                label=label,
                category=category,
                backing_varp=backing_varp,
                child_varbits=child_vbs_summary,
                referencing_scripts=sorted(script_ids),
                comparisons=comparisons,
                observed_writes=observed_writes,
                dynamic_write_count=dynamic_write_count,
                linked_interfaces=sorted(linked_ifaces),
                linked_widgets=sorted(linked_widgets),
                quest_metadata=quest_meta,
            )

        # 1. All 8 F2P starter quests
        quest_graphs: List[Dict[str, Any]] = []
        for q_name, q_kind, q_id in F2P_STARTER_QUESTS:
            qmeta = quests_by_name.get(q_name.lower())
            if qmeta is None and q_name.startswith("The "):
                qmeta = quests_by_name.get(q_name[4:].lower())
            quest_graphs.append(
                collect_for_target(q_name, q_kind, q_id, "quest", quest_meta=qmeta)
            )

        # 2. Representative UI state machines
        ui_graphs: List[Dict[str, Any]] = []
        for u_label, u_kind, u_id in REPRESENTATIVE_UI_TARGETS:
            ui_graphs.append(collect_for_target(u_label, u_kind, u_id, "ui"))

        # 3. Representative Grand Exchange (GE) state machines
        # Also verify direct GE interface 465/467 scripts in cs2_index.sqlite
        ge_iface_scripts = sorted(
            int(r[0])
            for r in cur.execute(
                "SELECT DISTINCT script_id FROM widget_refs WHERE interface_id IN (465, 467)"
            ).fetchall()
        )
        ge_graphs: List[Dict[str, Any]] = []
        for g_label, g_kind, g_id in REPRESENTATIVE_GE_TARGETS:
            ge_graphs.append(collect_for_target(g_label, g_kind, g_id, "ge"))

    conn.close()
    elapsed = round(time.monotonic() - t0, 3)

    return {
        "schema_version": "1.0",
        "cache_id": cache_id,
        "build": 243,
        "opcode_catalog": {
            "loaded_from_catalog": cat.loaded_from_catalog,
            "total_opcodes": cat.total_cataloged,
            "if_remap_rule": cat.if_remap_rule,
        },
        "extraction_summary": {
            "f2p_quest_count": len(quest_graphs),
            "ui_state_machine_count": len(ui_graphs),
            "ge_state_machine_count": len(ge_graphs),
            "total_graphs": len(quest_graphs) + len(ui_graphs) + len(ge_graphs),
            "unique_scripts_decompiled": len(decompiled_cache),
            "quest_resolver_script": QUEST_RESOLVER_SCRIPT_ID,
            "quest_evaluator_script": QUEST_EVALUATOR_SCRIPT_ID,
            "quest_evaluator_ops": eval_ops,
            "ge_direct_iface_465_467_scripts": ge_iface_scripts,
            "elapsed_seconds": elapsed,
        },
        "f2p_quests": quest_graphs,
        "ui_state_machines": ui_graphs,
        "ge_state_machines": ge_graphs,
    }


def verify_full_cache_decompilation(
    *,
    cache_id: int = DEFAULT_CACHE_ID,
    db_path: Path = DEFAULT_DB_PATH,
    disk_dir: Optional[Path] = None,
    catalog: Optional[OpcodeCatalog] = None,
) -> Dict[str, Any]:
    """Symbolically decompile ALL non-stub Archive 12 CS2 scripts in cache #2777."""
    t0 = time.monotonic()
    cat = catalog if catalog is not None else load_opcode_catalog()
    cache_disk = (
        Path(disk_dir)
        if disk_dir is not None
        else (DEFAULT_RUN_DIR / f"cache_{cache_id}" / "disk")
    )

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    signatures = _load_script_signatures(conn)
    ok_ids = [
        int(r[0])
        for r in cur.execute(
            "SELECT script_id FROM scripts WHERE decode_status = 'ok' ORDER BY script_id"
        ).fetchall()
    ]
    stub_count = int(
        cur.execute("SELECT COUNT(*) FROM scripts WHERE decode_status = 'stub'").fetchone()[0]
    )
    conn.close()

    decompiled_ok = 0
    crashes: List[Dict[str, Any]] = []
    total_blocks = 0
    total_stmts = 0
    total_guards = 0
    total_widget_refs = 0
    total_dynamic_ops = 0

    with oio.DiskStoreReader(cache_disk) as disk:
        for sid in ok_ids:
            raw = disk.read_group(12, sid)
            if raw is None:
                crashes.append({"script_id": sid, "error": "missing_from_disk"})
                continue
            try:
                ctr = oio.decode_js5_container(raw)
                dec = decompile_cs2_script(
                    ctr.payload,
                    script_id=sid,
                    catalog=cat,
                    script_signatures=signatures,
                )
                decompiled_ok += 1
                total_blocks += len(dec.blocks)
                total_stmts += sum(len(b.statements) for b in dec.blocks)
                total_guards += len(dec.guards)
                total_widget_refs += len(dec.widget_refs)
                total_dynamic_ops += dec.dynamic_stack_ops
            except Exception as exc:  # noqa: BLE001
                crashes.append({"script_id": sid, "error": str(exc)})

    elapsed = round(time.monotonic() - t0, 3)
    return {
        "cache_id": cache_id,
        "non_stub_scripts": len(ok_ids),
        "stub_scripts": stub_count,
        "decompiled_ok": decompiled_ok,
        "crash_count": len(crashes),
        "crashes_sample": crashes[:10],
        "coverage_pct": round((100.0 * decompiled_ok / len(ok_ids)) if ok_ids else 100.0, 4),
        "total_basic_blocks": total_blocks,
        "total_ir_statements": total_stmts,
        "total_extracted_guards": total_guards,
        "total_unique_widget_refs": total_widget_refs,
        "total_dynamic_stack_ops": total_dynamic_ops,
        "elapsed_seconds": elapsed,
    }


# ---------------------------------------------------------------------------
# 6. Offline Synthetic Fixtures (--mock) & Live Smoke (--smoke)
# ---------------------------------------------------------------------------


def build_synthetic_cs2_fixtures() -> Dict[str, Any]:
    """Create clean-room synthetic build-243 CS2 scripts for offline testing."""
    # Script 101: Cook's Assistant synthetic quest progression check + IF_SETTEXT/IF_SETHIDE
    # int arg_i0 (unused); checks varp[29] == 0 -> hide; == 1 -> in_progress; >= 2 -> completed
    packed_comp = (399 << 16) | 7
    s_quest_payload = cs2_idx.encode_cs2_script_b243(
        instructions=[
            (1, 29),                    # 0: PUSH_VARP 29
            (34, 0),                    # 1: STORE_INT local_i0
            (33, 0),                    # 2: LOAD_INT local_i0
            (0, 2),                     # 3: PUSH_CONST_INT 2
            (32, 4),                    # 4: BRANCH_GTE -> pc=9
            (33, 0),                    # 5: LOAD_INT local_i0
            (0, 1),                     # 6: PUSH_CONST_INT 1
            (8, 5),                     # 7: BRANCH_EQ -> pc=13
            (6, 7),                     # 8: BRANCH -> pc=16
            # pc=9: completed branch
            (0, 0),                     # 9: PUSH_CONST_INT 0 (visible)
            (0, packed_comp),           # 10: PUSH_CONST_INT widget(399, 7)
            (2003, 0),                  # 11: IF_SETHIDE(widget(399,7), 0)
            (21, 0),                    # 12: RETURN
            # pc=13: in-progress branch
            (0, 2),                     # 13: PUSH_CONST_INT 2
            (2, 29),                    # 14: POP_VARP 29 (advance to 2)
            (21, 0),                    # 15: RETURN
            # pc=16: not-started branch
            (0, 1),                     # 16: PUSH_CONST_INT 1 (hidden)
            (0, packed_comp),           # 17: PUSH_CONST_INT widget(399, 7)
            (2003, 0),                  # 18: IF_SETHIDE(widget(399,7), 1)
            (21, 0),                    # 19: RETURN
        ],
        name="synthetic_quest_stage",
        local_int_count=1,
        int_arg_count=0,
    )

    # Script 102: Synthetic GE switch + varbit write + arithmetic + long constant (op 61)
    ge_comp = (465 << 16) | 24
    s_ge_payload = cs2_idx.encode_cs2_script_b243(
        instructions=[
            (25, 4439),                 # 0: PUSH_VARBIT 4439 (GE slot)
            (60, 0),                    # 1: SWITCH table 0 -> cases 0->3, 1->7
            (6, 9),                     # 2: BRANCH -> default pc=12
            # pc=3: case 0
            (0, 1),                     # 3: PUSH_CONST_INT 1
            (27, 4397),                 # 4: POP_VARBIT 4397 (sell)
            (0, 100),                   # 5: PUSH_CONST_INT 100
            (21, 0),                    # 6: RETURN 100
            # pc=7: case 1
            (33, 0),                    # 7: LOAD_INT arg_i0
            (0, 5),                     # 8: PUSH_CONST_INT 5
            (4000, 0),                  # 9: ADD (arg_i0 + 5)
            (27, 4397),                 # 10: POP_VARBIT 4397
            (21, 0),                    # 11: RETURN
            # pc=12: default
            (61, 9000000000),           # 12: PUSH_CONST_LONG 9000000000
            (62, 0),                    # 13: POP_LONG_DISCARD
            (0, 0),                     # 14: PUSH_CONST_INT 0
            (0, ge_comp),               # 15: PUSH_CONST_INT widget(465, 24)
            (2003, 0),                  # 16: IF_SETHIDE(widget(465, 24), 0)
            (21, 0),                    # 17: RETURN
        ],
        name="synthetic_ge_switch",
        local_int_count=1,
        int_arg_count=1,
        switch_tables=[{0: 1, 1: 5}],  # pc=1 -> 1+1+1=3, 1+1+5=7
    )

    # Script 103: Synthetic UI varbit toggle + IF_SETTEXT + string join + INVOKE
    ui_comp = (161 << 16) | 15
    s_ui_payload = cs2_idx.encode_cs2_script_b243(
        instructions=[
            (25, 10032),                # 0: PUSH_VARBIT 10032
            (0, 1),                     # 1: PUSH_CONST_INT 1
            (7, 5),                     # 2: BRANCH_NOT -> pc=8
            (3, "Tab "),                # 3: PUSH_CONST_STRING
            (3, "Active"),              # 4: PUSH_CONST_STRING
            (37, 2),                    # 5: JOIN_STRING 2
            (0, ui_comp),               # 6: PUSH_CONST_INT widget(161, 15)
            (2112, 0),                  # 7: IF_SETTEXT(widget(161, 15), join(...))
            (21, 0),                    # 8: RETURN
        ],
        name="synthetic_ui_tab",
        local_int_count=0,
        int_arg_count=0,
    )

    return {
        "quest_script": (101, s_quest_payload),
        "ge_script": (102, s_ge_payload),
        "ui_script": (103, s_ui_payload),
    }


def run_mock(catalog: Optional[OpcodeCatalog] = None) -> Dict[str, Any]:
    """Run offline synthetic decompilation + state-machine graph verification."""
    cat = catalog if catalog is not None else load_opcode_catalog()
    fx = build_synthetic_cs2_fixtures()

    decompiled: Dict[str, DecompiledScript] = {}
    pseudocode_lines: Dict[str, int] = {}
    for name, (sid, payload) in fx.items():
        dec = decompile_cs2_script(payload, script_id=sid, catalog=cat)
        code = render_pseudocode(dec)
        decompiled[name] = dec
        pseudocode_lines[name] = len(code.splitlines())

    # Synthesize quest, GE, and UI state machines from synthetic IR
    q_dec = decompiled["quest_script"]
    ge_dec = decompiled["ge_script"]
    ui_dec = decompiled["ui_script"]

    q_graph = _build_state_machine(
        key="varp:29",
        kind="varp",
        var_id=29,
        label="Cook's Assistant (Synthetic)",
        category="quest",
        backing_varp=None,
        child_varbits=[],
        referencing_scripts=[q_dec.script_id],
        comparisons=[
            {"script_id": g.script_id, "pc": g.pc, "op": g.op, "threshold": g.threshold, "via": "direct"}
            for g in q_dec.guards
        ],
        observed_writes=[v for v in q_dec.varp_writes.get(29, []) if v is not None],
        dynamic_write_count=sum(1 for v in q_dec.varp_writes.get(29, []) if v is None),
        linked_interfaces=[i for i, _ in q_dec.widget_refs],
        linked_widgets=[f"{i}:{c}" for i, c in q_dec.widget_refs],
        quest_metadata={"start_stage": 0, "complete_stage": 2},
    )
    ge_graph = _build_state_machine(
        key="varbit:4439",
        kind="varbit",
        var_id=4439,
        label="GE Active Offer Slot (Synthetic)",
        category="ge",
        backing_varp={"varp_id": 375, "lsb": 4, "msb": 7, "bit_width": 4, "max_value": 15},
        child_varbits=[],
        referencing_scripts=[ge_dec.script_id],
        comparisons=[
            {"script_id": g.script_id, "pc": g.pc, "op": g.op, "threshold": g.threshold, "via": "direct"}
            for g in ge_dec.guards
        ],
        observed_writes=[v for v in ge_dec.varbit_writes.get(4439, []) if v is not None],
        dynamic_write_count=0,
        linked_interfaces=[i for i, _ in ge_dec.widget_refs],
        linked_widgets=[f"{i}:{c}" for i, c in ge_dec.widget_refs],
    )
    ui_graph = _build_state_machine(
        key="varbit:10032",
        kind="varbit",
        var_id=10032,
        label="UI Tab State (Synthetic)",
        category="ui",
        backing_varp={"varp_id": 2606, "lsb": 1, "msb": 5, "bit_width": 5, "max_value": 31},
        child_varbits=[],
        referencing_scripts=[ui_dec.script_id],
        comparisons=[
            {"script_id": g.script_id, "pc": g.pc, "op": g.op, "threshold": g.threshold, "via": "direct"}
            for g in ui_dec.guards
        ],
        observed_writes=[],
        dynamic_write_count=0,
        linked_interfaces=[i for i, _ in ui_dec.widget_refs],
        linked_widgets=[f"{i}:{c}" for i, c in ui_dec.widget_refs],
    )

    all_ok = (
        len(q_dec.blocks) >= 4
        and (399, 7) in q_dec.widget_refs
        and sorted(q_graph["thresholds"]) == [0, 1, 2]
        and q_graph["observed_writes"] == [2]
        and (465, 24) in ge_dec.widget_refs
        and ge_graph["thresholds"] == [0, 1]
        and (161, 15) in ui_dec.widget_refs
        and ui_graph["thresholds"] == [1]
    )

    return {
        "mode": "mock",
        "all_ok": all_ok,
        "opcode_catalog": {
            "loaded_from_catalog": cat.loaded_from_catalog,
            "total_opcodes": cat.total_cataloged,
            "if_remap_verified_2003": cat.get(2003).is_if_variant,
            "if_remap_verified_2928": cat.get(2928).is_if_variant,
        },
        "scripts": {
            name: {
                "script_id": dec.script_id,
                "blocks": len(dec.blocks),
                "statements": sum(len(b.statements) for b in dec.blocks),
                "guards": len(dec.guards),
                "widget_refs": sorted(f"{i}:{c}" for i, c in dec.widget_refs),
                "pseudocode_lines": pseudocode_lines[name],
            }
            for name, dec in decompiled.items()
        },
        "synthetic_graphs": {
            "quest": {
                "key": q_graph["key"],
                "thresholds": q_graph["thresholds"],
                "operators": q_graph["operators"],
                "observed_writes": q_graph["observed_writes"],
                "state_node_count": len(q_graph["state_nodes"]),
                "guard_edge_count": len(q_graph["guard_edges"]),
            },
            "ge": {
                "key": ge_graph["key"],
                "thresholds": ge_graph["thresholds"],
                "operators": ge_graph["operators"],
                "state_node_count": len(ge_graph["state_nodes"]),
                "guard_edge_count": len(ge_graph["guard_edges"]),
            },
            "ui": {
                "key": ui_graph["key"],
                "thresholds": ui_graph["thresholds"],
                "operators": ui_graph["operators"],
                "state_node_count": len(ui_graph["state_nodes"]),
                "guard_edge_count": len(ui_graph["guard_edges"]),
            },
        },
    }


def run_smoke(
    *,
    cache_id: int = DEFAULT_CACHE_ID,
    db_path: Path = DEFAULT_DB_PATH,
    disk_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify full cache #2777 decompilation coverage + live F2P quest/UI/GE extraction."""
    cat = load_opcode_catalog()
    coverage = verify_full_cache_decompilation(
        cache_id=cache_id, db_path=db_path, disk_dir=disk_dir, catalog=cat
    )
    graphs = extract_live_graphs(
        cache_id=cache_id, db_path=db_path, disk_dir=disk_dir, catalog=cat
    )

    # Compact sanitized summary (no raw strings, no bytecode, no host paths)
    sample_scripts_summary: List[Dict[str, Any]] = []
    cache_disk = (
        Path(disk_dir)
        if disk_dir is not None
        else (DEFAULT_RUN_DIR / f"cache_{cache_id}" / "disk")
    )
    conn = sqlite3.connect(str(db_path))
    sigs = _load_script_signatures(conn)
    conn.close()
    with oio.DiskStoreReader(cache_disk) as disk:
        for sid in (783, 805, 1969, 2352, 4024, 4029):
            raw = disk.read_group(12, sid)
            if raw is None:
                continue
            ctr = oio.decode_js5_container(raw)
            dec = decompile_cs2_script(
                ctr.payload, script_id=sid, catalog=cat, script_signatures=sigs
            )
            code = render_pseudocode(dec)
            sample_scripts_summary.append(
                {
                    "script_id": sid,
                    "instructions": dec.instruction_count,
                    "blocks": len(dec.blocks),
                    "statements": sum(len(b.statements) for b in dec.blocks),
                    "guards": len(dec.guards),
                    "varp_reads": len(dec.varp_reads),
                    "varbit_reads": len(dec.varbit_reads),
                    "widget_refs": len(dec.widget_refs),
                    "pseudocode_lines": len(code.splitlines()),
                }
            )

    return {
        "mode": "smoke",
        "cache_id": cache_id,
        "opcode_catalog": graphs["opcode_catalog"],
        "full_coverage": coverage,
        "sample_decompiled_scripts": sample_scripts_summary,
        "extraction_summary": graphs["extraction_summary"],
        "f2p_quests_verified": [
            {
                "label": q["label"],
                "key": q["key"],
                "scripts": q["referencing_scripts"],
                "thresholds": q["thresholds"],
                "state_nodes": len(q["state_nodes"]),
                "guard_edges": len(q["guard_edges"]),
            }
            for q in graphs["f2p_quests"]
        ],
        "ui_state_machines_verified": [
            {
                "label": u["label"],
                "key": u["key"],
                "script_count": len(u["referencing_scripts"]),
                "thresholds_count": len(u["thresholds"]),
                "linked_interfaces_count": len(u["linked_interfaces"]),
                "state_nodes": len(u["state_nodes"]),
            }
            for u in graphs["ui_state_machines"]
        ],
        "ge_state_machines_verified": [
            {
                "label": g["label"],
                "key": g["key"],
                "script_count": len(g["referencing_scripts"]),
                "thresholds": g["thresholds"],
                "observed_writes": g["observed_writes"],
                "state_nodes": len(g["state_nodes"]),
            }
            for g in graphs["ge_state_machines"]
        ],
    }


def decompile_single_from_cache(
    script_id: int,
    *,
    cache_id: int = DEFAULT_CACHE_ID,
    db_path: Path = DEFAULT_DB_PATH,
    disk_dir: Optional[Path] = None,
) -> str:
    """Decompile one CS2 script from local extracted cache #2777 and return pseudocode."""
    cat = load_opcode_catalog()
    cache_disk = (
        Path(disk_dir)
        if disk_dir is not None
        else (DEFAULT_RUN_DIR / f"cache_{cache_id}" / "disk")
    )
    sigs: Optional[Dict[int, Tuple[int, int, int]]] = None
    if Path(db_path).is_file():
        conn = sqlite3.connect(str(db_path))
        sigs = _load_script_signatures(conn)
        conn.close()

    with oio.DiskStoreReader(cache_disk) as disk:
        raw = disk.read_group(12, script_id)
        if raw is None:
            raise KeyError(f"CS2 script {script_id} not found in Archive 12")
        ctr = oio.decode_js5_container(raw)
        dec = decompile_cs2_script(
            ctr.payload, script_id=script_id, catalog=cat, script_signatures=sigs
        )
        return render_pseudocode(dec)


# ---------------------------------------------------------------------------
# 7. CLI Entrypoint
# ---------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean-room Symbolic CS2 Decompiler & Quest/UI/GE Varbit Graph Extractor."
    )
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument(
        "--mock",
        action="store_true",
        help="Run offline synthetic CS2 decompilation & graph extraction checks (default).",
    )
    mode.add_argument(
        "--smoke",
        action="store_true",
        help="Verify full cache #2777 decompilation coverage and live quest/UI/GE graphs.",
    )
    mode.add_argument(
        "--decompile",
        type=int,
        metavar="SCRIPT_ID",
        help="Decompile and print structured pseudocode for one CS2 script ID.",
    )
    mode.add_argument(
        "--extract-graphs",
        action="store_true",
        help="Extract live quest/UI/GE varbit graphs and write quest_varbit_graphs.json.",
    )
    parser.add_argument(
        "--cache-id",
        type=int,
        default=DEFAULT_CACHE_ID,
        help=f"OpenRS2 cache ID (default: {DEFAULT_CACHE_ID}).",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Path to cs2_index.sqlite.",
    )
    parser.add_argument(
        "--openrs2",
        "--disk-dir",
        dest="disk_dir",
        type=Path,
        default=None,
        help="Optional local OpenRS2 disk directory (e.g. /tmp/openrs2-cache/disk).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_GRAPHS_OUT,
        help="Output JSON path for --extract-graphs (default: /tmp/freerunescape-runs/openrs2/quest_varbit_graphs.json).",
    )
    args = parser.parse_args(argv)

    if args.decompile is not None:
        code = decompile_single_from_cache(
            args.decompile,
            cache_id=args.cache_id,
            db_path=args.db,
            disk_dir=args.disk_dir,
        )
        print(code)
        return 0

    if args.extract_graphs:
        graphs = extract_live_graphs(
            cache_id=args.cache_id,
            db_path=args.db,
            disk_dir=args.disk_dir,
        )
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(graphs, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(graphs["extraction_summary"], indent=2))
        return 0

    if args.smoke:
        out = run_smoke(
            cache_id=args.cache_id,
            db_path=args.db,
            disk_dir=args.disk_dir,
        )
        print(json.dumps(out, indent=2))
        cov = out["full_coverage"]
        return 0 if cov["crash_count"] == 0 and cov["decompiled_ok"] == cov["non_stub_scripts"] else 1

    # Default offline mock_mode=1
    out = run_mock()
    print(json.dumps(out, indent=2))
    return 0 if out["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
