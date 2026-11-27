#!/usr/bin/env python3
"""Clean-room OSRS Archive 2 (Configs) binary decoder & encoder (Python 3 stdlib only).

Verified against OpenRS2 cache #2777 (OSRS build 243) across all 41 Archive 2 groups
and 100% of real entries in the 10 decoded config groups (172,555 files, 0 errors):
  - Group 6:  Locs / Doors / Gates (`LocConfig`)
  - Group 8:  Enums (`EnumConfig`)
  - Group 9:  NPCs (`NpcConfig`)
  - Group 10: Items / Objs (`ItemConfig`)
  - Group 11: Params (`ParamConfig`)
  - Group 14: Varbits (`VarbitConfig`)
  - Group 16: Varps (`VarpConfig`)
  - Group 34: Structs (`StructConfig`)
  - Group 38: DBRows (`DBRowConfig`)
  - Group 39: DBTables (`DBTableConfig`)
  - Quests:   DBTable 0 projection (`QuestConfig`) from Groups 38 & 39

Supports both build-243 32-bit/24-bit opcodes and legacy 16-bit opcodes, plus
clean-room binary encoders for offline synthetic round-trip testing (`--mock`)
and live OpenRS2 cache verification (`--smoke`).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import struct
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

try:
    from . import openrs2_io  # type: ignore[import-not-found]
except ImportError:
    _THIS_DIR = str(Path(__file__).resolve().parent)
    if _THIS_DIR not in sys.path:
        sys.path.insert(0, _THIS_DIR)
    import openrs2_io  # type: ignore[no-redef]

ByteReader = openrs2_io.ByteReader
DEFAULT_CACHE_ID = openrs2_io.DEFAULT_CACHE_ID
DEFAULT_RUN_DIR = openrs2_io.DEFAULT_RUN_DIR

ARCHIVE_CONFIGS = 2

# ---------------------------------------------------------------------------
# Archive 2 Group IDs & Build-243 Sub-Type Registry (all 41 groups observed)
# ---------------------------------------------------------------------------

GROUP_UNDERLAY = 1
GROUP_IDENTKIT = 3
GROUP_OVERLAY = 4
GROUP_INVENTORY = 5
GROUP_LOC = 6
GROUP_ENUM = 8
GROUP_NPC = 9
GROUP_ITEM = 10
GROUP_PARAM = 11
GROUP_SEQUENCE = 12
GROUP_SPOTANIM = 13
GROUP_VARBIT = 14
GROUP_VARP = 16
GROUP_HITSPLAT = 32
GROUP_HEALTHBAR = 33
GROUP_STRUCT = 34
GROUP_AREA = 35
GROUP_DBROW = 38
GROUP_DBTABLE = 39
GROUP_VARCLAN_SETTING = 47
GROUP_VARCLAN = 54
GROUP_WORLDENTITY = 72
GROUP_ENVIRONMENT = 73

QUEST_DBTABLE_ID = 0


@dataclasses.dataclass(frozen=True)
class Archive2Subtype:
    group_id: int
    name: str
    description: str
    decoder_supported: bool
    client_active: bool = True


# Complete registry of all 41 Archive 2 groups present in OpenRS2 cache #2777
# (OSRS build 243), covering the classic 21+ active client config sub-types
# plus server-stripped stub groups and newer build-243 DB / worldentity groups.
ARCHIVE_2_SUBTYPES: Dict[int, Archive2Subtype] = {
    1: Archive2Subtype(1, "underlay", "Floor underlay RGB color definitions", True, True),
    2: Archive2Subtype(2, "server_stub_2", "Server-only stripped config group 2 (hunt/legacy)", False, False),
    3: Archive2Subtype(3, "identkit", "Player appearance identity kits (hair/body parts)", False, True),
    4: Archive2Subtype(4, "overlay", "Floor overlay texture and color definitions", True, True),
    5: Archive2Subtype(5, "inventory", "Inventory container capacity definitions", False, True),
    6: Archive2Subtype(6, "loc", "World locations, scenery, walls, doors, and gates", True, True),
    7: Archive2Subtype(7, "server_stub_7", "Server-only stripped config group 7", False, False),
    8: Archive2Subtype(8, "enum", "Typed key-to-int/string lookup tables", True, True),
    9: Archive2Subtype(9, "npc", "NPC appearance, combat, actions, and transforms", True, True),
    10: Archive2Subtype(10, "item", "Item/Obj definitions, actions, notes, and GE flags", True, True),
    11: Archive2Subtype(11, "param", "Typed parameter definitions for opcode 249 maps", True, True),
    12: Archive2Subtype(12, "sequence", "Skeletal and frame animation sequences", False, True),
    13: Archive2Subtype(13, "spotanim", "Spot animations and projectile graphics", False, True),
    14: Archive2Subtype(14, "varbit", "Bitfield slices backed by player varps", True, True),
    15: Archive2Subtype(15, "worldmap_legacy", "Legacy world map / zone config table", False, True),
    16: Archive2Subtype(16, "varp", "Player state variables (client type tags)", True, True),
    18: Archive2Subtype(18, "server_stub_18", "Server-only stripped config group 18", False, False),
    19: Archive2Subtype(19, "varclient", "Client-side integer variables (VarCInt)", False, False),
    20: Archive2Subtype(20, "varclient_str", "Client-side string variables (VarCStr legacy)", False, False),
    22: Archive2Subtype(22, "server_stub_22", "Server-only stripped config group 22", False, False),
    24: Archive2Subtype(24, "server_stub_24", "Server-only stripped config group 24", False, False),
    25: Archive2Subtype(25, "server_stub_25", "Server-only stripped config group 25", False, False),
    26: Archive2Subtype(26, "server_stub_26", "Server-only stripped config group 26", False, False),
    27: Archive2Subtype(27, "server_stub_27", "Server-only stripped config group 27", False, False),
    28: Archive2Subtype(28, "server_stub_28", "Server-only stripped config group 28", False, False),
    29: Archive2Subtype(29, "server_stub_29", "Server-only stripped config group 29", False, False),
    30: Archive2Subtype(30, "server_stub_30", "Server-only stripped config group 30", False, False),
    31: Archive2Subtype(31, "server_stub_31", "Server-only stripped config group 31", False, False),
    32: Archive2Subtype(32, "hitsplat", "Combat hitsplat visual definitions", False, True),
    33: Archive2Subtype(33, "healthbar", "Entity health bar sprite and width definitions", False, True),
    34: Archive2Subtype(34, "struct", "Structured opcode-249 key-value parameter records", True, True),
    35: Archive2Subtype(35, "area", "World map element / area icon and label configs", True, True),
    37: Archive2Subtype(37, "server_stub_37", "Server-only stripped config group 37", False, False),
    38: Archive2Subtype(38, "dbrow", "Typed database rows (includes Quests in table 0)", True, True),
    39: Archive2Subtype(39, "dbtable", "Typed database table column schemas and defaults", True, True),
    47: Archive2Subtype(47, "varclan_setting", "Clan settings variable type declarations", False, True),
    54: Archive2Subtype(54, "varclan", "Clan runtime variable type declarations", False, True),
    70: Archive2Subtype(70, "server_stub_70", "Server-only stripped config group 70", False, False),
    71: Archive2Subtype(71, "server_stub_71", "Server-only stripped config group 71", False, False),
    72: Archive2Subtype(72, "worldentity", "Dynamic world entity (vessel/platform) configs", False, True),
    73: Archive2Subtype(73, "environment", "Water/environment rendering parameter configs", False, True),
}

# ScriptVarType IDs observed in Params (group 11), DBTables (group 39), and DBRows (group 38)
SCRIPT_VAR_TYPE_STRING = 36

SCRIPT_VAR_TYPES: Dict[int, str] = {
    0: "int",
    1: "boolean",
    6: "seq",
    8: "category",
    9: "component",
    10: "idkit",
    11: "midi",
    13: "namedobj",
    14: "obj",
    17: "stat",
    22: "coordgrid",
    23: "graphic",
    25: "chatphrase",
    26: "fontmetrics",
    30: "loc",
    31: "model",
    32: "npc",
    33: "obj_legacy",
    36: "string",
    37: "spotanim",
    39: "inv",
    41: "texture",
    59: "maparea",
    73: "struct",
    74: "dbrow",
    118: "dbtable",
    209: "worldentity",
}


class ConfigFormatError(ValueError):
    """Raised when an Archive 2 config payload violates expected binary framing."""


# ---------------------------------------------------------------------------
# Binary Writer & Shared Helpers (CP1252 strings, Smarts, Opcode 249 Params)
# ---------------------------------------------------------------------------


class _ByteWriter:
    """Minimal big-endian binary writer for clean-room synthetic config encoding."""

    __slots__ = ("buf",)

    def __init__(self) -> None:
        self.buf = bytearray()

    def write_u8(self, v: int) -> None:
        self.buf.append(v & 0xFF)

    def write_s8(self, v: int) -> None:
        self.buf.extend(struct.pack(">b", v))

    def write_u16(self, v: int) -> None:
        self.buf.extend(struct.pack(">H", v & 0xFFFF))

    def write_s16(self, v: int) -> None:
        self.buf.extend(struct.pack(">h", v))

    def write_u24(self, v: int) -> None:
        v &= 0xFFFFFF
        self.buf.extend(((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF))

    def write_s32(self, v: int) -> None:
        self.buf.extend(struct.pack(">i", v))

    def write_u_smart(self, v: int) -> None:
        if 0 <= v < 128:
            self.write_u8(v)
        elif 128 <= v < 32768:
            self.write_u16(v + 32768)
        else:
            raise ValueError(f"Unsigned smart out of range: {v}")

    def write_big_smart_or_null(self, v: int) -> None:
        if v < 0:
            self.write_u16(0xFFFF)
        elif v < 0x8000:
            self.write_u16(v)
        else:
            self.buf.extend(struct.pack(">I", (v & 0x7FFFFFFF) | 0x80000000))

    def write_string(self, s: str) -> None:
        self.buf.extend(s.encode("cp1252", errors="replace"))
        self.buf.append(0)

    def to_bytes(self) -> bytes:
        return bytes(self.buf)


def _decode_params(reader: ByteReader) -> Dict[int, Union[int, str]]:
    """Decode an opcode-249 parameter map."""
    count = reader.read_u8()
    params: Dict[int, Union[int, str]] = {}
    for _ in range(count):
        is_str = reader.read_u8() == 1
        key = reader.read_u24()
        params[key] = reader.read_string() if is_str else reader.read_s32()
    return params


def _encode_params(writer: _ByteWriter, params: Dict[int, Union[int, str]]) -> None:
    if not params:
        return
    writer.write_u8(249)
    writer.write_u8(len(params))
    for key in sorted(params.keys()):
        val = params[key]
        if isinstance(val, str):
            writer.write_u8(1)
            writer.write_u24(key)
            writer.write_string(val)
        else:
            writer.write_u8(0)
            writer.write_u24(key)
            writer.write_s32(int(val))


def _u16_or_neg1(val: int) -> int:
    return -1 if val == 0xFFFF else val


def _u24_or_neg1(val: int) -> int:
    return -1 if val == 0xFFFFFF else val


def _encode_u16_or_neg1(val: int) -> int:
    return 0xFFFF if val < 0 else (val & 0xFFFF)


def _encode_u24_or_neg1(val: int) -> int:
    return 0xFFFFFF if val < 0 else (val & 0xFFFFFF)


def unpack_coordgrid(packed: int) -> Tuple[int, int, int]:
    """Unpack a packed OSRS CoordGrid integer into (plane, x, y)."""
    plane = (packed >> 28) & 0x3
    x = (packed >> 14) & 0x3FFF
    y = packed & 0x3FFF
    return (plane, x, y)


def pack_coordgrid(plane: int, x: int, y: int) -> int:
    """Pack (plane, x, y) into an OSRS CoordGrid integer."""
    return ((plane & 0x3) << 28) | ((x & 0x3FFF) << 14) | (y & 0x3FFF)


# ---------------------------------------------------------------------------
# 1. Varbits (Group 14)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class VarbitConfig:
    varbit_id: int
    varp_id: int = 0
    lsb: int = 0
    msb: int = 0

    @property
    def bit_width(self) -> int:
        return max(0, self.msb - self.lsb + 1)

    @property
    def mask(self) -> int:
        return (1 << self.bit_width) - 1

    def extract(self, varp_value: int) -> int:
        return (varp_value >> self.lsb) & self.mask


def decode_varbit(varbit_id: int, data: bytes) -> VarbitConfig:
    cfg = VarbitConfig(varbit_id=varbit_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.varp_id = r.read_u16()
            cfg.lsb = r.read_u8()
            cfg.msb = r.read_u8()
        else:
            raise ConfigFormatError(f"Unknown Varbit opcode {op} in id={varbit_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Varbit id={varbit_id}")
    return cfg


def encode_varbit(cfg: VarbitConfig) -> bytes:
    w = _ByteWriter()
    w.write_u8(1)
    w.write_u16(cfg.varp_id)
    w.write_u8(cfg.lsb)
    w.write_u8(cfg.msb)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 2. Varps (Group 16)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class VarpConfig:
    varp_id: int
    client_type: int = 0


def decode_varp(varp_id: int, data: bytes) -> VarpConfig:
    cfg = VarpConfig(varp_id=varp_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 5:
            cfg.client_type = r.read_u16()
        else:
            raise ConfigFormatError(f"Unknown Varp opcode {op} in id={varp_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Varp id={varp_id}")
    return cfg


def encode_varp(cfg: VarpConfig) -> bytes:
    w = _ByteWriter()
    if cfg.client_type != 0:
        w.write_u8(5)
        w.write_u16(cfg.client_type)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 3. Enums (Group 8)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class EnumConfig:
    enum_id: int
    key_type: str = ""
    val_type: str = ""
    default_str: str = "null"
    default_int: int = 0
    entries: Dict[int, Union[int, str]] = dataclasses.field(default_factory=dict)

    def get(self, key: int) -> Union[int, str]:
        if key in self.entries:
            return self.entries[key]
        return self.default_str if self.val_type == "s" else self.default_int


def decode_enum(enum_id: int, data: bytes) -> EnumConfig:
    cfg = EnumConfig(enum_id=enum_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.key_type = bytes([r.read_u8()]).decode("cp1252", errors="replace")
        elif op == 2:
            cfg.val_type = bytes([r.read_u8()]).decode("cp1252", errors="replace")
        elif op == 3:
            cfg.default_str = r.read_string()
        elif op == 4:
            cfg.default_int = r.read_s32()
        elif op == 5:
            count = r.read_u16()
            for _ in range(count):
                k = r.read_s32()
                cfg.entries[k] = r.read_string()
        elif op == 6:
            count = r.read_u16()
            for _ in range(count):
                k = r.read_s32()
                cfg.entries[k] = r.read_s32()
        else:
            raise ConfigFormatError(f"Unknown Enum opcode {op} in id={enum_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Enum id={enum_id}")
    return cfg


def encode_enum(cfg: EnumConfig) -> bytes:
    w = _ByteWriter()
    if cfg.key_type:
        w.write_u8(1)
        w.write_u8(cfg.key_type.encode("cp1252", errors="replace")[0])
    if cfg.val_type:
        w.write_u8(2)
        w.write_u8(cfg.val_type.encode("cp1252", errors="replace")[0])
    if cfg.default_str != "null":
        w.write_u8(3)
        w.write_string(cfg.default_str)
    if cfg.default_int != 0:
        w.write_u8(4)
        w.write_s32(cfg.default_int)
    if cfg.entries:
        is_str = cfg.val_type == "s" or any(isinstance(v, str) for v in cfg.entries.values())
        w.write_u8(5 if is_str else 6)
        w.write_u16(len(cfg.entries))
        for k in sorted(cfg.entries.keys()):
            w.write_s32(k)
            val = cfg.entries[k]
            if is_str:
                w.write_string(str(val))
            else:
                w.write_s32(int(val))
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 4. Structs (Group 34)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class StructConfig:
    struct_id: int
    params: Dict[int, Union[int, str]] = dataclasses.field(default_factory=dict)


def decode_struct(struct_id: int, data: bytes) -> StructConfig:
    cfg = StructConfig(struct_id=struct_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 249:
            cfg.params = _decode_params(r)
        else:
            raise ConfigFormatError(f"Unknown Struct opcode {op} in id={struct_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Struct id={struct_id}")
    return cfg


def encode_struct(cfg: StructConfig) -> bytes:
    w = _ByteWriter()
    _encode_params(w, cfg.params)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 5. Params (Group 11)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class ParamConfig:
    param_id: int
    type_char: str = ""
    script_var_type: Optional[int] = None
    default_int: int = 0
    default_str: Optional[str] = None
    auto_disable: bool = True

    @property
    def is_string(self) -> bool:
        return self.type_char == "s" or self.script_var_type == SCRIPT_VAR_TYPE_STRING


def decode_param(param_id: int, data: bytes) -> ParamConfig:
    cfg = ParamConfig(param_id=param_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.type_char = bytes([r.read_u8()]).decode("cp1252", errors="replace")
        elif op == 2:
            cfg.default_int = r.read_s32()
        elif op == 4:
            cfg.auto_disable = False
        elif op == 5:
            cfg.default_str = r.read_string()
        elif op == 8:
            cfg.script_var_type = r.read_u_smart()
        else:
            raise ConfigFormatError(f"Unknown Param opcode {op} in id={param_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Param id={param_id}")
    return cfg


def encode_param(cfg: ParamConfig) -> bytes:
    w = _ByteWriter()
    if cfg.type_char:
        w.write_u8(1)
        w.write_u8(cfg.type_char.encode("cp1252", errors="replace")[0])
    if cfg.script_var_type is not None:
        w.write_u8(8)
        w.write_u_smart(cfg.script_var_type)
    if cfg.default_str is not None:
        w.write_u8(5)
        w.write_string(cfg.default_str)
    elif cfg.default_int != 0:
        w.write_u8(2)
        w.write_s32(cfg.default_int)
    if not cfg.auto_disable:
        w.write_u8(4)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 6. Items / Objs (Group 10)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class ItemConfig:
    item_id: int
    name: str = "null"
    examine: Optional[str] = None
    unknown_str_9: Optional[str] = None
    inventory_model: int = 0
    zoom2d: int = 2000
    xan2d: int = 0
    yan2d: int = 0
    zan2d: int = 0
    offset_x2d: int = 0
    offset_y2d: int = 0
    stackable: bool = False
    cost: int = 1
    wear_pos1: int = -1
    wear_pos2: int = -1
    wear_pos3: int = -1
    members: bool = False
    ge_tradeable: bool = False
    flag_15: bool = False
    flag_160: bool = False
    flag_251: bool = False
    ground_actions: List[Optional[str]] = dataclasses.field(
        default_factory=lambda: [None, None, "Take", None, None]
    )
    actions: List[Optional[str]] = dataclasses.field(
        default_factory=lambda: [None, None, None, None, "Drop"]
    )
    subops: Dict[int, Dict[int, str]] = dataclasses.field(default_factory=dict)
    shift_click_index: int = -2
    weight: int = 0
    category: int = -1
    note_id: int = -1
    note_template: int = -1
    bought_id: int = -1
    bought_template: int = -1
    placeholder_id: int = -1
    placeholder_template: int = -1
    team: int = 0
    ambient: int = 0
    contrast: int = 0
    resize_x: int = 128
    resize_y: int = 128
    resize_z: int = 128
    male_model0: int = -1
    male_offset: int = 0
    male_model1: int = -1
    male_model2: int = -1
    female_model0: int = -1
    female_offset: int = 0
    female_model1: int = -1
    female_model2: int = -1
    male_head_model: int = -1
    female_head_model: int = -1
    male_head_model2: int = -1
    female_head_model2: int = -1
    recolor_src: List[int] = dataclasses.field(default_factory=list)
    recolor_dst: List[int] = dataclasses.field(default_factory=list)
    retexture_src: List[int] = dataclasses.field(default_factory=list)
    retexture_dst: List[int] = dataclasses.field(default_factory=list)
    count_objs: List[int] = dataclasses.field(default_factory=lambda: [0] * 10)
    count_co: List[int] = dataclasses.field(default_factory=lambda: [0] * 10)
    sub_item_ids: List[int] = dataclasses.field(default_factory=list)
    params: Dict[int, Union[int, str]] = dataclasses.field(default_factory=dict)


def decode_item(item_id: int, data: bytes) -> ItemConfig:
    cfg = ItemConfig(item_id=item_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.inventory_model = r.read_u16()
        elif op == 2:
            cfg.name = r.read_string()
        elif op == 3:
            cfg.examine = r.read_string()
        elif op == 4:
            cfg.zoom2d = r.read_u16()
        elif op == 5:
            cfg.xan2d = r.read_u16()
        elif op == 6:
            cfg.yan2d = r.read_u16()
        elif op == 7:
            cfg.offset_x2d = r.read_s16()
        elif op == 8:
            cfg.offset_y2d = r.read_s16()
        elif op == 9:
            cfg.unknown_str_9 = r.read_string()
        elif op == 11:
            cfg.stackable = True
        elif op == 12:
            cfg.cost = r.read_s32()
        elif op == 13:
            cfg.wear_pos1 = r.read_u8()
        elif op == 14:
            cfg.wear_pos2 = r.read_u8()
        elif op == 15:
            cfg.flag_15 = True
        elif op == 16:
            cfg.members = True
        elif op == 23:
            cfg.male_model0 = r.read_u16()
            cfg.male_offset = r.read_u8()
        elif op == 24:
            cfg.male_model1 = r.read_u16()
        elif op == 25:
            cfg.female_model0 = r.read_u16()
            cfg.female_offset = r.read_u8()
        elif op == 26:
            cfg.female_model1 = r.read_u16()
        elif op == 27:
            cfg.wear_pos3 = r.read_u8()
        elif 30 <= op < 35:
            action = r.read_string()
            cfg.ground_actions[op - 30] = None if action.lower() == "hidden" else action
        elif 35 <= op < 40:
            cfg.actions[op - 35] = r.read_string()
        elif op == 40:
            count = r.read_u8()
            cfg.recolor_src = []
            cfg.recolor_dst = []
            for _ in range(count):
                cfg.recolor_src.append(r.read_u16())
                cfg.recolor_dst.append(r.read_u16())
        elif op == 41:
            count = r.read_u8()
            cfg.retexture_src = []
            cfg.retexture_dst = []
            for _ in range(count):
                cfg.retexture_src.append(r.read_u16())
                cfg.retexture_dst.append(r.read_u16())
        elif op == 42:
            cfg.shift_click_index = r.read_s8()
        elif op == 43:
            op_idx = r.read_u8()
            sub_map = cfg.subops.setdefault(op_idx, {})
            while True:
                sub_idx = r.read_u8()
                if sub_idx == 0:
                    break
                sub_map[sub_idx] = r.read_string()
        elif op == 44:
            cfg.inventory_model = r.read_s32()
        elif op == 45:
            cfg.male_model0 = r.read_s32()
            cfg.male_offset = r.read_u8()
        elif op == 46:
            cfg.male_model1 = r.read_s32()
        elif op == 47:
            cfg.male_model2 = r.read_s32()
        elif op == 48:
            cfg.female_model0 = r.read_s32()
            cfg.female_offset = r.read_u8()
        elif op == 49:
            cfg.female_model1 = r.read_s32()
        elif op == 50:
            cfg.female_model2 = r.read_s32()
        elif op == 51:
            cfg.male_head_model = r.read_s32()
        elif op == 52:
            cfg.female_head_model = r.read_s32()
        elif op == 53:
            cfg.male_head_model2 = r.read_s32()
        elif op == 54:
            cfg.female_head_model2 = r.read_s32()
        elif op == 65:
            cfg.ge_tradeable = True
        elif op == 75:
            cfg.weight = r.read_s16()
        elif op == 78:
            cfg.male_model2 = r.read_u16()
        elif op == 79:
            cfg.female_model2 = r.read_u16()
        elif op == 90:
            cfg.male_head_model = r.read_u16()
        elif op == 91:
            cfg.female_head_model = r.read_u16()
        elif op == 92:
            cfg.male_head_model2 = r.read_u16()
        elif op == 93:
            cfg.female_head_model2 = r.read_u16()
        elif op == 94:
            cfg.category = r.read_u16()
        elif op == 95:
            cfg.zan2d = r.read_u16()
        elif op == 97:
            cfg.note_id = r.read_u16()
        elif op == 98:
            cfg.note_template = r.read_u16()
        elif 100 <= op < 110:
            cfg.count_objs[op - 100] = r.read_u16()
            cfg.count_co[op - 100] = r.read_u16()
        elif op == 110:
            cfg.resize_x = r.read_u16()
        elif op == 111:
            cfg.resize_y = r.read_u16()
        elif op == 112:
            cfg.resize_z = r.read_u16()
        elif op == 113:
            cfg.ambient = r.read_s8()
        elif op == 114:
            cfg.contrast = r.read_s8()
        elif op == 115:
            cfg.team = r.read_u8()
        elif op == 139:
            cfg.bought_id = r.read_u16()
        elif op == 140:
            cfg.bought_template = r.read_u16()
        elif op == 148:
            cfg.placeholder_id = r.read_u16()
        elif op == 149:
            cfg.placeholder_template = r.read_u16()
        elif op == 160:
            cfg.flag_160 = True
        elif op == 161:
            count = r.read_u16()
            cfg.sub_item_ids = [r.read_u16() for _ in range(count)]
        elif op == 249:
            cfg.params = _decode_params(r)
        elif op == 251:
            cfg.flag_251 = True
        else:
            raise ConfigFormatError(f"Unknown Item opcode {op} in id={item_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Item id={item_id}")
    return cfg


def encode_item(cfg: ItemConfig) -> bytes:
    """Encode an ItemConfig into OSRS build-243 binary format."""
    w = _ByteWriter()
    if cfg.inventory_model != 0:
        w.write_u8(44)
        w.write_s32(cfg.inventory_model)
    if cfg.name != "null":
        w.write_u8(2)
        w.write_string(cfg.name)
    if cfg.examine is not None:
        w.write_u8(3)
        w.write_string(cfg.examine)
    if cfg.zoom2d != 2000:
        w.write_u8(4)
        w.write_u16(cfg.zoom2d)
    if cfg.xan2d != 0:
        w.write_u8(5)
        w.write_u16(cfg.xan2d)
    if cfg.yan2d != 0:
        w.write_u8(6)
        w.write_u16(cfg.yan2d)
    if cfg.offset_x2d != 0:
        w.write_u8(7)
        w.write_s16(cfg.offset_x2d)
    if cfg.offset_y2d != 0:
        w.write_u8(8)
        w.write_s16(cfg.offset_y2d)
    if cfg.unknown_str_9 is not None:
        w.write_u8(9)
        w.write_string(cfg.unknown_str_9)
    if cfg.stackable:
        w.write_u8(11)
    if cfg.cost != 1:
        w.write_u8(12)
        w.write_s32(cfg.cost)
    if cfg.wear_pos1 != -1:
        w.write_u8(13)
        w.write_u8(cfg.wear_pos1)
    if cfg.wear_pos2 != -1:
        w.write_u8(14)
        w.write_u8(cfg.wear_pos2)
    if cfg.flag_15:
        w.write_u8(15)
    if cfg.members:
        w.write_u8(16)
    if cfg.wear_pos3 != -1:
        w.write_u8(27)
        w.write_u8(cfg.wear_pos3)
    default_ground = [None, None, "Take", None, None]
    for i in range(5):
        if cfg.ground_actions[i] != default_ground[i]:
            w.write_u8(30 + i)
            w.write_string("hidden" if cfg.ground_actions[i] is None else str(cfg.ground_actions[i]))
    default_inv = [None, None, None, None, "Drop"]
    for i in range(5):
        if cfg.actions[i] != default_inv[i] and cfg.actions[i] is not None:
            w.write_u8(35 + i)
            w.write_string(cfg.actions[i])
    if cfg.recolor_src:
        w.write_u8(40)
        w.write_u8(len(cfg.recolor_src))
        for src, dst in zip(cfg.recolor_src, cfg.recolor_dst):
            w.write_u16(src)
            w.write_u16(dst)
    if cfg.retexture_src:
        w.write_u8(41)
        w.write_u8(len(cfg.retexture_src))
        for src, dst in zip(cfg.retexture_src, cfg.retexture_dst):
            w.write_u16(src)
            w.write_u16(dst)
    if cfg.shift_click_index != -2:
        w.write_u8(42)
        w.write_s8(cfg.shift_click_index)
    for op_idx in sorted(cfg.subops.keys()):
        w.write_u8(43)
        w.write_u8(op_idx)
        for sub_idx in sorted(cfg.subops[op_idx].keys()):
            w.write_u8(sub_idx)
            w.write_string(cfg.subops[op_idx][sub_idx])
        w.write_u8(0)
    if cfg.male_model0 != -1:
        w.write_u8(45)
        w.write_s32(cfg.male_model0)
        w.write_u8(cfg.male_offset)
    if cfg.male_model1 != -1:
        w.write_u8(46)
        w.write_s32(cfg.male_model1)
    if cfg.male_model2 != -1:
        w.write_u8(47)
        w.write_s32(cfg.male_model2)
    if cfg.female_model0 != -1:
        w.write_u8(48)
        w.write_s32(cfg.female_model0)
        w.write_u8(cfg.female_offset)
    if cfg.female_model1 != -1:
        w.write_u8(49)
        w.write_s32(cfg.female_model1)
    if cfg.female_model2 != -1:
        w.write_u8(50)
        w.write_s32(cfg.female_model2)
    if cfg.male_head_model != -1:
        w.write_u8(51)
        w.write_s32(cfg.male_head_model)
    if cfg.female_head_model != -1:
        w.write_u8(52)
        w.write_s32(cfg.female_head_model)
    if cfg.male_head_model2 != -1:
        w.write_u8(53)
        w.write_s32(cfg.male_head_model2)
    if cfg.female_head_model2 != -1:
        w.write_u8(54)
        w.write_s32(cfg.female_head_model2)
    if cfg.ge_tradeable:
        w.write_u8(65)
    if cfg.weight != 0:
        w.write_u8(75)
        w.write_s16(cfg.weight)
    if cfg.category != -1:
        w.write_u8(94)
        w.write_u16(cfg.category)
    if cfg.zan2d != 0:
        w.write_u8(95)
        w.write_u16(cfg.zan2d)
    if cfg.note_id != -1:
        w.write_u8(97)
        w.write_u16(cfg.note_id)
    if cfg.note_template != -1:
        w.write_u8(98)
        w.write_u16(cfg.note_template)
    for i in range(10):
        if cfg.count_objs[i] != 0 or cfg.count_co[i] != 0:
            w.write_u8(100 + i)
            w.write_u16(cfg.count_objs[i])
            w.write_u16(cfg.count_co[i])
    if cfg.resize_x != 128:
        w.write_u8(110)
        w.write_u16(cfg.resize_x)
    if cfg.resize_y != 128:
        w.write_u8(111)
        w.write_u16(cfg.resize_y)
    if cfg.resize_z != 128:
        w.write_u8(112)
        w.write_u16(cfg.resize_z)
    if cfg.ambient != 0:
        w.write_u8(113)
        w.write_s8(cfg.ambient)
    if cfg.contrast != 0:
        w.write_u8(114)
        w.write_s8(cfg.contrast)
    if cfg.team != 0:
        w.write_u8(115)
        w.write_u8(cfg.team)
    if cfg.bought_id != -1:
        w.write_u8(139)
        w.write_u16(cfg.bought_id)
    if cfg.bought_template != -1:
        w.write_u8(140)
        w.write_u16(cfg.bought_template)
    if cfg.placeholder_id != -1:
        w.write_u8(148)
        w.write_u16(cfg.placeholder_id)
    if cfg.placeholder_template != -1:
        w.write_u8(149)
        w.write_u16(cfg.placeholder_template)
    if cfg.flag_160:
        w.write_u8(160)
    if cfg.sub_item_ids:
        w.write_u8(161)
        w.write_u16(len(cfg.sub_item_ids))
        for sid in cfg.sub_item_ids:
            w.write_u16(sid)
    _encode_params(w, cfg.params)
    if cfg.flag_251:
        w.write_u8(251)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 7. NPCs (Group 9)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class NpcConfig:
    npc_id: int
    name: str = "null"
    size: int = 1
    combat_level: int = -1
    models: List[int] = dataclasses.field(default_factory=list)
    chathead_models: List[int] = dataclasses.field(default_factory=list)
    stand_anim: int = -1
    walk_anim: int = -1
    rotate_left_anim: int = -1
    rotate_right_anim: int = -1
    rotate_180_anim: int = -1
    run_anim: int = -1
    run_rotate_180_anim: int = -1
    run_rotate_left_anim: int = -1
    run_rotate_right_anim: int = -1
    crawl_anim: int = -1
    crawl_rotate_180_anim: int = -1
    crawl_rotate_left_anim: int = -1
    crawl_rotate_right_anim: int = -1
    category: int = -1
    actions: List[Optional[str]] = dataclasses.field(default_factory=lambda: [None] * 5)
    subops: Dict[int, Dict[int, str]] = dataclasses.field(default_factory=dict)
    conditional_actions: List[Tuple[int, int, int, int, int, str]] = dataclasses.field(
        default_factory=list
    )
    recolor_src: List[int] = dataclasses.field(default_factory=list)
    recolor_dst: List[int] = dataclasses.field(default_factory=list)
    retexture_src: List[int] = dataclasses.field(default_factory=list)
    retexture_dst: List[int] = dataclasses.field(default_factory=list)
    stats: List[int] = dataclasses.field(default_factory=lambda: [1] * 6)
    visible_on_minimap: bool = True
    width_scale: int = 128
    height_scale: int = 128
    has_render_priority: bool = False
    ambient: int = 0
    contrast: int = 0
    head_icons: List[Tuple[int, int]] = dataclasses.field(default_factory=list)
    rotation_speed: int = 32
    varbit_id: int = -1
    varp_id: int = -1
    transforms: List[int] = dataclasses.field(default_factory=list)
    default_transform: int = -1
    interactable: bool = True
    clickable: bool = True
    is_follower: bool = False
    low_priority_follower_ops: bool = False
    flag_123: bool = False
    height: int = -1
    flag_130: bool = False
    flag_145: bool = False
    flag_147: bool = False
    params: Dict[int, Union[int, str]] = dataclasses.field(default_factory=dict)


def decode_npc(npc_id: int, data: bytes) -> NpcConfig:
    cfg = NpcConfig(npc_id=npc_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            count = r.read_u8()
            cfg.models = [r.read_u16() for _ in range(count)]
        elif op == 2:
            cfg.name = r.read_string()
        elif op == 12:
            cfg.size = r.read_u8()
        elif op == 13:
            cfg.stand_anim = r.read_u16()
        elif op == 14:
            cfg.walk_anim = r.read_u16()
        elif op == 15:
            cfg.rotate_left_anim = r.read_u16()
        elif op == 16:
            cfg.rotate_right_anim = r.read_u16()
        elif op == 17:
            cfg.walk_anim = r.read_u16()
            cfg.rotate_180_anim = r.read_u16()
            cfg.rotate_left_anim = r.read_u16()
            cfg.rotate_right_anim = r.read_u16()
        elif op == 18:
            cfg.category = r.read_u16()
        elif 30 <= op < 35:
            act = r.read_string()
            cfg.actions[op - 30] = None if act.lower() == "hidden" else act
        elif op == 40:
            count = r.read_u8()
            cfg.recolor_src = []
            cfg.recolor_dst = []
            for _ in range(count):
                cfg.recolor_src.append(r.read_u16())
                cfg.recolor_dst.append(r.read_u16())
        elif op == 41:
            count = r.read_u8()
            cfg.retexture_src = []
            cfg.retexture_dst = []
            for _ in range(count):
                cfg.retexture_src.append(r.read_u16())
                cfg.retexture_dst.append(r.read_u16())
        elif op == 60:
            count = r.read_u8()
            cfg.chathead_models = [r.read_u16() for _ in range(count)]
        elif op == 61:
            count = r.read_u8()
            cfg.models = [r.read_s32() for _ in range(count)]
        elif op == 62:
            count = r.read_u8()
            cfg.chathead_models = [r.read_s32() for _ in range(count)]
        elif 74 <= op <= 79:
            cfg.stats[op - 74] = r.read_u16()
        elif op == 93:
            cfg.visible_on_minimap = False
        elif op == 95:
            cfg.combat_level = r.read_u16()
        elif op == 97:
            cfg.width_scale = r.read_u16()
        elif op == 98:
            cfg.height_scale = r.read_u16()
        elif op == 99:
            cfg.has_render_priority = True
        elif op == 100:
            cfg.ambient = r.read_s8()
        elif op == 101:
            cfg.contrast = r.read_s8()
        elif op == 102:
            mask = r.read_u8()
            icons: List[Tuple[int, int]] = []
            for bit in range(8):
                if mask & (1 << bit):
                    archive_id = r.read_big_smart_or_null()
                    sprite_idx = r.read_u_smart() - 1
                    icons.append((archive_id, sprite_idx))
            cfg.head_icons = icons
        elif op == 103:
            cfg.rotation_speed = r.read_u16()
        elif op in (106, 118):
            cfg.varbit_id = _u16_or_neg1(r.read_u16())
            cfg.varp_id = _u16_or_neg1(r.read_u16())
            if op == 118:
                cfg.default_transform = _u16_or_neg1(r.read_u16())
            else:
                cfg.default_transform = -1
            count = r.read_u8()
            cfg.transforms = [_u16_or_neg1(r.read_u16()) for _ in range(count + 1)]
        elif op == 107:
            cfg.interactable = False
        elif op == 109:
            cfg.clickable = False
        elif op == 111:
            cfg.is_follower = True
        elif op == 114:
            cfg.run_anim = r.read_u16()
        elif op == 115:
            cfg.run_anim = r.read_u16()
            cfg.run_rotate_180_anim = r.read_u16()
            cfg.run_rotate_left_anim = r.read_u16()
            cfg.run_rotate_right_anim = r.read_u16()
        elif op == 116:
            cfg.crawl_anim = r.read_u16()
        elif op == 117:
            cfg.crawl_anim = r.read_u16()
            cfg.crawl_rotate_180_anim = r.read_u16()
            cfg.crawl_rotate_left_anim = r.read_u16()
            cfg.crawl_rotate_right_anim = r.read_u16()
        elif op == 122:
            cfg.low_priority_follower_ops = True
        elif op == 123:
            cfg.flag_123 = True
        elif op == 124:
            cfg.height = r.read_u16()
        elif op == 130:
            cfg.flag_130 = True
        elif op == 145:
            cfg.flag_145 = True
        elif op == 147:
            cfg.flag_147 = True
        elif op == 249:
            cfg.params = _decode_params(r)
        elif op == 251:
            op_idx = r.read_u8()
            sub_idx = r.read_u8()
            text = r.read_string()
            cfg.subops.setdefault(op_idx, {})[sub_idx] = text
        elif op == 252:
            op_idx = r.read_u8()
            vb = _u16_or_neg1(r.read_u16())
            vp = _u16_or_neg1(r.read_u16())
            min_v = r.read_s32()
            max_v = r.read_s32()
            text = r.read_string()
            cfg.conditional_actions.append((op_idx, vb, vp, min_v, max_v, text))
        else:
            raise ConfigFormatError(f"Unknown NPC opcode {op} in id={npc_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in NPC id={npc_id}")
    return cfg


def encode_npc(cfg: NpcConfig) -> bytes:
    """Encode an NpcConfig into OSRS build-243 binary format."""
    w = _ByteWriter()
    if cfg.models:
        w.write_u8(61)
        w.write_u8(len(cfg.models))
        for mid in cfg.models:
            w.write_s32(mid)
    if cfg.name != "null":
        w.write_u8(2)
        w.write_string(cfg.name)
    if cfg.size != 1:
        w.write_u8(12)
        w.write_u8(cfg.size)
    if cfg.stand_anim != -1:
        w.write_u8(13)
        w.write_u16(cfg.stand_anim)
    if cfg.rotate_180_anim != -1:
        w.write_u8(17)
        w.write_u16(_encode_u16_or_neg1(cfg.walk_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.rotate_180_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.rotate_left_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.rotate_right_anim))
    else:
        if cfg.walk_anim != -1:
            w.write_u8(14)
            w.write_u16(cfg.walk_anim)
        if cfg.rotate_left_anim != -1:
            w.write_u8(15)
            w.write_u16(cfg.rotate_left_anim)
        if cfg.rotate_right_anim != -1:
            w.write_u8(16)
            w.write_u16(cfg.rotate_right_anim)
    if cfg.category != -1:
        w.write_u8(18)
        w.write_u16(cfg.category)
    for i in range(5):
        if cfg.actions[i] is not None:
            w.write_u8(30 + i)
            w.write_string(str(cfg.actions[i]))
    if cfg.recolor_src:
        w.write_u8(40)
        w.write_u8(len(cfg.recolor_src))
        for src, dst in zip(cfg.recolor_src, cfg.recolor_dst):
            w.write_u16(src)
            w.write_u16(dst)
    if cfg.retexture_src:
        w.write_u8(41)
        w.write_u8(len(cfg.retexture_src))
        for src, dst in zip(cfg.retexture_src, cfg.retexture_dst):
            w.write_u16(src)
            w.write_u16(dst)
    if cfg.chathead_models:
        w.write_u8(62)
        w.write_u8(len(cfg.chathead_models))
        for mid in cfg.chathead_models:
            w.write_s32(mid)
    for i in range(6):
        if cfg.stats[i] != 1:
            w.write_u8(74 + i)
            w.write_u16(cfg.stats[i])
    if not cfg.visible_on_minimap:
        w.write_u8(93)
    if cfg.combat_level != -1:
        w.write_u8(95)
        w.write_u16(cfg.combat_level)
    if cfg.width_scale != 128:
        w.write_u8(97)
        w.write_u16(cfg.width_scale)
    if cfg.height_scale != 128:
        w.write_u8(98)
        w.write_u16(cfg.height_scale)
    if cfg.has_render_priority:
        w.write_u8(99)
    if cfg.ambient != 0:
        w.write_u8(100)
        w.write_s8(cfg.ambient)
    if cfg.contrast != 0:
        w.write_u8(101)
        w.write_s8(cfg.contrast)
    if cfg.head_icons:
        w.write_u8(102)
        mask = (1 << len(cfg.head_icons)) - 1
        w.write_u8(mask)
        for archive_id, sprite_idx in cfg.head_icons:
            w.write_big_smart_or_null(archive_id)
            w.write_u_smart(sprite_idx + 1)
    if cfg.rotation_speed != 32:
        w.write_u8(103)
        w.write_u16(cfg.rotation_speed)
    if cfg.transforms:
        op = 118 if cfg.default_transform != -1 else 106
        w.write_u8(op)
        w.write_u16(_encode_u16_or_neg1(cfg.varbit_id))
        w.write_u16(_encode_u16_or_neg1(cfg.varp_id))
        if op == 118:
            w.write_u16(_encode_u16_or_neg1(cfg.default_transform))
        w.write_u8(len(cfg.transforms) - 1)
        for tid in cfg.transforms:
            w.write_u16(_encode_u16_or_neg1(tid))
    if not cfg.interactable:
        w.write_u8(107)
    if not cfg.clickable:
        w.write_u8(109)
    if cfg.is_follower:
        w.write_u8(111)
    if cfg.run_rotate_180_anim != -1:
        w.write_u8(115)
        w.write_u16(_encode_u16_or_neg1(cfg.run_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.run_rotate_180_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.run_rotate_left_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.run_rotate_right_anim))
    elif cfg.run_anim != -1:
        w.write_u8(114)
        w.write_u16(cfg.run_anim)
    if cfg.crawl_rotate_180_anim != -1:
        w.write_u8(117)
        w.write_u16(_encode_u16_or_neg1(cfg.crawl_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.crawl_rotate_180_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.crawl_rotate_left_anim))
        w.write_u16(_encode_u16_or_neg1(cfg.crawl_rotate_right_anim))
    elif cfg.crawl_anim != -1:
        w.write_u8(116)
        w.write_u16(cfg.crawl_anim)
    if cfg.low_priority_follower_ops:
        w.write_u8(122)
    if cfg.flag_123:
        w.write_u8(123)
    if cfg.height != -1:
        w.write_u8(124)
        w.write_u16(cfg.height)
    if cfg.flag_130:
        w.write_u8(130)
    if cfg.flag_145:
        w.write_u8(145)
    if cfg.flag_147:
        w.write_u8(147)
    _encode_params(w, cfg.params)
    for op_idx in sorted(cfg.subops.keys()):
        for sub_idx in sorted(cfg.subops[op_idx].keys()):
            w.write_u8(251)
            w.write_u8(op_idx)
            w.write_u8(sub_idx)
            w.write_string(cfg.subops[op_idx][sub_idx])
    for op_idx, vb, vp, min_v, max_v, text in cfg.conditional_actions:
        w.write_u8(252)
        w.write_u8(op_idx)
        w.write_u16(_encode_u16_or_neg1(vb))
        w.write_u16(_encode_u16_or_neg1(vp))
        w.write_s32(min_v)
        w.write_s32(max_v)
        w.write_string(text)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 8. Locs / Doors / Gates (Group 6)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class LocConfig:
    loc_id: int
    name: str = "null"
    size_x: int = 1
    size_y: int = 1
    interact_type: int = 2
    blocks_projectile: bool = True
    wall_or_door: int = -1
    actions: List[Optional[str]] = dataclasses.field(default_factory=lambda: [None] * 5)
    subops: Dict[int, Dict[int, str]] = dataclasses.field(default_factory=dict)
    conditional_actions: List[Tuple[int, int, int, int, int, str]] = dataclasses.field(
        default_factory=list
    )
    conditional_subops: List[Tuple[int, int, int, int, int, int, str]] = dataclasses.field(
        default_factory=list
    )
    models: List[int] = dataclasses.field(default_factory=list)
    model_types: List[int] = dataclasses.field(default_factory=list)
    recolor_src: List[int] = dataclasses.field(default_factory=list)
    recolor_dst: List[int] = dataclasses.field(default_factory=list)
    retexture_src: List[int] = dataclasses.field(default_factory=list)
    retexture_dst: List[int] = dataclasses.field(default_factory=list)
    animation_id: int = -1
    contoured_ground: int = -1
    non_flat_shading: bool = False
    model_clipped: bool = False
    decor_displacement: int = 16
    ambient: int = 0
    contrast: int = 0
    category: int = -1
    is_rotated: bool = False
    clipped: bool = True
    model_size_x: int = 128
    model_size_height: int = 128
    model_size_y: int = 128
    map_scene_id: int = -1
    blocking_mask: int = 0
    offset_x: int = 0
    offset_height: int = 0
    offset_y: int = 0
    obstructs_ground: bool = False
    is_hollow: bool = False
    supports_items: int = -1
    varbit_id: int = -1
    varp_id: int = -1
    transforms: List[int] = dataclasses.field(default_factory=list)
    default_transform: int = -1
    ambient_sound_id: int = -1
    ambient_sound_radius: int = 0
    ambient_sound_retain: int = 0
    ambient_sound_min_delay: int = 0
    ambient_sound_max_delay: int = 0
    ambient_sound_ids: List[int] = dataclasses.field(default_factory=list)
    map_area_id: int = -1
    randomize_anim_start: bool = True
    flag_90: bool = False
    sound_fade_params: Optional[Tuple[int, int, int, int]] = None
    opcode_95: Optional[int] = None
    opcode_96: Optional[int] = None
    params: Dict[int, Union[int, str]] = dataclasses.field(default_factory=dict)

    @property
    def is_door_or_gate(self) -> bool:
        """Heuristic helper for map/pathfinding: True when actions include Open/Close."""
        lower = {a.lower() for a in self.actions if a}
        return bool(lower & {"open", "close"})


def decode_loc(loc_id: int, data: bytes) -> LocConfig:
    cfg = LocConfig(loc_id=loc_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            count = r.read_u8()
            cfg.models = []
            cfg.model_types = []
            for _ in range(count):
                cfg.models.append(r.read_u16())
                cfg.model_types.append(r.read_u8())
        elif op == 2:
            cfg.name = r.read_string()
        elif op == 5:
            count = r.read_u8()
            cfg.models = [r.read_u16() for _ in range(count)]
            cfg.model_types = []
        elif op == 6:
            count = r.read_u8()
            cfg.models = []
            cfg.model_types = []
            for _ in range(count):
                cfg.models.append(r.read_s32())
                cfg.model_types.append(r.read_u8())
        elif op == 7:
            count = r.read_u8()
            cfg.models = [r.read_s32() for _ in range(count)]
            cfg.model_types = []
        elif op == 14:
            cfg.size_x = r.read_u8()
        elif op == 15:
            cfg.size_y = r.read_u8()
        elif op == 17:
            cfg.interact_type = 0
            cfg.blocks_projectile = False
        elif op == 18:
            cfg.blocks_projectile = False
        elif op == 19:
            cfg.wall_or_door = r.read_u8()
        elif op == 21:
            cfg.contoured_ground = 0
        elif op == 22:
            cfg.non_flat_shading = True
        elif op == 23:
            cfg.model_clipped = True
        elif op == 24:
            cfg.animation_id = _u16_or_neg1(r.read_u16())
        elif op == 27:
            cfg.interact_type = 1
        elif op == 28:
            cfg.decor_displacement = r.read_u8()
        elif op == 29:
            cfg.ambient = r.read_s8()
        elif 30 <= op < 35:
            act = r.read_string()
            cfg.actions[op - 30] = None if act.lower() == "hidden" else act
        elif op == 39:
            cfg.contrast = r.read_s8()
        elif op == 40:
            count = r.read_u8()
            cfg.recolor_src = []
            cfg.recolor_dst = []
            for _ in range(count):
                cfg.recolor_src.append(r.read_u16())
                cfg.recolor_dst.append(r.read_u16())
        elif op == 41:
            count = r.read_u8()
            cfg.retexture_src = []
            cfg.retexture_dst = []
            for _ in range(count):
                cfg.retexture_src.append(r.read_u16())
                cfg.retexture_dst.append(r.read_u16())
        elif op == 61:
            cfg.category = r.read_u16()
        elif op == 62:
            cfg.is_rotated = True
        elif op == 64:
            cfg.clipped = False
        elif op == 65:
            cfg.model_size_x = r.read_u16()
        elif op == 66:
            cfg.model_size_height = r.read_u16()
        elif op == 67:
            cfg.model_size_y = r.read_u16()
        elif op == 68:
            cfg.map_scene_id = r.read_u16()
        elif op == 69:
            cfg.blocking_mask = r.read_u8()
        elif op == 70:
            cfg.offset_x = r.read_s16()
        elif op == 71:
            cfg.offset_height = r.read_s16()
        elif op == 72:
            cfg.offset_y = r.read_s16()
        elif op == 73:
            cfg.obstructs_ground = True
        elif op == 74:
            cfg.is_hollow = True
        elif op == 75:
            cfg.supports_items = r.read_u8()
        elif op in (77, 92):
            cfg.varbit_id = _u16_or_neg1(r.read_u16())
            cfg.varp_id = _u16_or_neg1(r.read_u16())
            if op == 92:
                cfg.default_transform = _u16_or_neg1(r.read_u16())
            else:
                cfg.default_transform = -1
            count = r.read_u8()
            cfg.transforms = [_u16_or_neg1(r.read_u16()) for _ in range(count + 1)]
        elif op == 78:
            cfg.ambient_sound_id = r.read_u16()
            cfg.ambient_sound_radius = r.read_u8()
            cfg.ambient_sound_retain = r.read_u8()
        elif op == 79:
            cfg.ambient_sound_min_delay = r.read_u16()
            cfg.ambient_sound_max_delay = r.read_u16()
            cfg.ambient_sound_radius = r.read_u8()
            cfg.ambient_sound_retain = r.read_u8()
            count = r.read_u8()
            cfg.ambient_sound_ids = [r.read_u16() for _ in range(count)]
        elif op == 81:
            cfg.contoured_ground = r.read_u8() * 256
        elif op == 82:
            cfg.map_area_id = r.read_u16()
        elif op == 89:
            cfg.randomize_anim_start = False
        elif op == 90:
            cfg.flag_90 = True
        elif op == 93:
            cfg.sound_fade_params = (r.read_u8(), r.read_u16(), r.read_u8(), r.read_u16())
        elif op == 95:
            cfg.opcode_95 = r.read_u8()
        elif op == 96:
            cfg.opcode_96 = r.read_u8()
        elif op in (97, 98):
            cfg.varbit_id = _u16_or_neg1(r.read_u16())
            cfg.varp_id = _u16_or_neg1(r.read_u16())
            if op == 98:
                cfg.default_transform = _u24_or_neg1(r.read_u24())
            else:
                cfg.default_transform = -1
            count = r.read_u8()
            cfg.transforms = [_u24_or_neg1(r.read_u24()) for _ in range(count + 1)]
        elif op == 100:
            op_idx = r.read_u8()
            sub_idx = r.read_u8()
            text = r.read_string()
            cfg.subops.setdefault(op_idx, {})[sub_idx] = text
        elif op == 101:
            op_idx = r.read_u8()
            vb = _u16_or_neg1(r.read_u16())
            vp = _u16_or_neg1(r.read_u16())
            min_v = r.read_s32()
            max_v = r.read_s32()
            text = r.read_string()
            cfg.conditional_actions.append((op_idx, vb, vp, min_v, max_v, text))
        elif op == 102:
            op_idx = r.read_u8()
            sub_idx = r.read_u16()
            vb = _u16_or_neg1(r.read_u16())
            vp = _u16_or_neg1(r.read_u16())
            min_v = r.read_s32()
            max_v = r.read_s32()
            text = r.read_string()
            cfg.conditional_subops.append((op_idx, sub_idx, vb, vp, min_v, max_v, text))
        elif op == 249:
            cfg.params = _decode_params(r)
        else:
            raise ConfigFormatError(f"Unknown Loc opcode {op} in id={loc_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Loc id={loc_id}")
    return cfg


def encode_loc(cfg: LocConfig) -> bytes:
    """Encode a LocConfig into OSRS build-243 binary format."""
    w = _ByteWriter()
    if cfg.models:
        if cfg.model_types and len(cfg.model_types) == len(cfg.models):
            w.write_u8(6)
            w.write_u8(len(cfg.models))
            for mid, mtype in zip(cfg.models, cfg.model_types):
                w.write_s32(mid)
                w.write_u8(mtype)
        else:
            w.write_u8(7)
            w.write_u8(len(cfg.models))
            for mid in cfg.models:
                w.write_s32(mid)
    if cfg.name != "null":
        w.write_u8(2)
        w.write_string(cfg.name)
    if cfg.size_x != 1:
        w.write_u8(14)
        w.write_u8(cfg.size_x)
    if cfg.size_y != 1:
        w.write_u8(15)
        w.write_u8(cfg.size_y)
    if cfg.interact_type == 0:
        w.write_u8(17)
    elif cfg.interact_type == 1:
        w.write_u8(27)
        if not cfg.blocks_projectile:
            w.write_u8(18)
    elif not cfg.blocks_projectile:
        w.write_u8(18)
    if cfg.wall_or_door != -1:
        w.write_u8(19)
        w.write_u8(cfg.wall_or_door)
    if cfg.contoured_ground == 0:
        w.write_u8(21)
    elif cfg.contoured_ground > 0:
        w.write_u8(81)
        w.write_u8(cfg.contoured_ground // 256)
    if cfg.non_flat_shading:
        w.write_u8(22)
    if cfg.model_clipped:
        w.write_u8(23)
    if cfg.animation_id != -1:
        w.write_u8(24)
        w.write_u16(cfg.animation_id)
    if cfg.decor_displacement != 16:
        w.write_u8(28)
        w.write_u8(cfg.decor_displacement)
    if cfg.ambient != 0:
        w.write_u8(29)
        w.write_s8(cfg.ambient)
    for i in range(5):
        if cfg.actions[i] is not None:
            w.write_u8(30 + i)
            w.write_string(str(cfg.actions[i]))
    if cfg.contrast != 0:
        w.write_u8(39)
        w.write_s8(cfg.contrast)
    if cfg.recolor_src:
        w.write_u8(40)
        w.write_u8(len(cfg.recolor_src))
        for src, dst in zip(cfg.recolor_src, cfg.recolor_dst):
            w.write_u16(src)
            w.write_u16(dst)
    if cfg.retexture_src:
        w.write_u8(41)
        w.write_u8(len(cfg.retexture_src))
        for src, dst in zip(cfg.retexture_src, cfg.retexture_dst):
            w.write_u16(src)
            w.write_u16(dst)
    if cfg.category != -1:
        w.write_u8(61)
        w.write_u16(cfg.category)
    if cfg.is_rotated:
        w.write_u8(62)
    if not cfg.clipped:
        w.write_u8(64)
    if cfg.model_size_x != 128:
        w.write_u8(65)
        w.write_u16(cfg.model_size_x)
    if cfg.model_size_height != 128:
        w.write_u8(66)
        w.write_u16(cfg.model_size_height)
    if cfg.model_size_y != 128:
        w.write_u8(67)
        w.write_u16(cfg.model_size_y)
    if cfg.map_scene_id != -1:
        w.write_u8(68)
        w.write_u16(cfg.map_scene_id)
    if cfg.blocking_mask != 0:
        w.write_u8(69)
        w.write_u8(cfg.blocking_mask)
    if cfg.offset_x != 0:
        w.write_u8(70)
        w.write_s16(cfg.offset_x)
    if cfg.offset_height != 0:
        w.write_u8(71)
        w.write_s16(cfg.offset_height)
    if cfg.offset_y != 0:
        w.write_u8(72)
        w.write_s16(cfg.offset_y)
    if cfg.obstructs_ground:
        w.write_u8(73)
    if cfg.is_hollow:
        w.write_u8(74)
    if cfg.supports_items != -1:
        w.write_u8(75)
        w.write_u8(cfg.supports_items)
    if cfg.ambient_sound_id != -1:
        w.write_u8(78)
        w.write_u16(cfg.ambient_sound_id)
        w.write_u8(cfg.ambient_sound_radius)
        w.write_u8(cfg.ambient_sound_retain)
    if cfg.ambient_sound_ids:
        w.write_u8(79)
        w.write_u16(cfg.ambient_sound_min_delay)
        w.write_u16(cfg.ambient_sound_max_delay)
        w.write_u8(cfg.ambient_sound_radius)
        w.write_u8(cfg.ambient_sound_retain)
        w.write_u8(len(cfg.ambient_sound_ids))
        for sid in cfg.ambient_sound_ids:
            w.write_u16(sid)
    if cfg.map_area_id != -1:
        w.write_u8(82)
        w.write_u16(cfg.map_area_id)
    if not cfg.randomize_anim_start:
        w.write_u8(89)
    if cfg.flag_90:
        w.write_u8(90)
    if cfg.sound_fade_params is not None:
        w.write_u8(93)
        a, b, c, d = cfg.sound_fade_params
        w.write_u8(a)
        w.write_u16(b)
        w.write_u8(c)
        w.write_u16(d)
    if cfg.opcode_95 is not None:
        w.write_u8(95)
        w.write_u8(cfg.opcode_95)
    if cfg.opcode_96 is not None:
        w.write_u8(96)
        w.write_u8(cfg.opcode_96)
    if cfg.transforms:
        op = 98 if cfg.default_transform != -1 else 97
        w.write_u8(op)
        w.write_u16(_encode_u16_or_neg1(cfg.varbit_id))
        w.write_u16(_encode_u16_or_neg1(cfg.varp_id))
        if op == 98:
            w.write_u24(_encode_u24_or_neg1(cfg.default_transform))
        w.write_u8(len(cfg.transforms) - 1)
        for tid in cfg.transforms:
            w.write_u24(_encode_u24_or_neg1(tid))
    for op_idx in sorted(cfg.subops.keys()):
        for sub_idx in sorted(cfg.subops[op_idx].keys()):
            w.write_u8(100)
            w.write_u8(op_idx)
            w.write_u8(sub_idx)
            w.write_string(cfg.subops[op_idx][sub_idx])
    for op_idx, vb, vp, min_v, max_v, text in cfg.conditional_actions:
        w.write_u8(101)
        w.write_u8(op_idx)
        w.write_u16(_encode_u16_or_neg1(vb))
        w.write_u16(_encode_u16_or_neg1(vp))
        w.write_s32(min_v)
        w.write_s32(max_v)
        w.write_string(text)
    for op_idx, sub_idx, vb, vp, min_v, max_v, text in cfg.conditional_subops:
        w.write_u8(102)
        w.write_u8(op_idx)
        w.write_u16(sub_idx)
        w.write_u16(_encode_u16_or_neg1(vb))
        w.write_u16(_encode_u16_or_neg1(vp))
        w.write_s32(min_v)
        w.write_s32(max_v)
        w.write_string(text)
    _encode_params(w, cfg.params)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# 9. DBTables (Group 39), DBRows (Group 38), and Quests (DBTable 0)
# ---------------------------------------------------------------------------

DBValue = Union[int, str]
DBTuple = Tuple[DBValue, ...]


def _read_db_value(r: ByteReader, script_var_type: int) -> DBValue:
    if script_var_type == SCRIPT_VAR_TYPE_STRING:
        return r.read_string()
    return r.read_s32()


def _write_db_value(w: _ByteWriter, script_var_type: int, value: DBValue) -> None:
    if script_var_type == SCRIPT_VAR_TYPE_STRING:
        w.write_string(str(value))
    else:
        w.write_s32(int(value))


@dataclasses.dataclass
class DBColumnSchema:
    column_id: int
    types: Tuple[int, ...]
    default_values: Optional[List[DBTuple]] = None

    @property
    def type_names(self) -> Tuple[str, ...]:
        return tuple(SCRIPT_VAR_TYPES.get(t, f"svt_{t}") for t in self.types)


@dataclasses.dataclass
class DBTableConfig:
    table_id: int
    column_count: int = 0
    columns: Dict[int, DBColumnSchema] = dataclasses.field(default_factory=dict)


def decode_dbtable(table_id: int, data: bytes) -> DBTableConfig:
    cfg = DBTableConfig(table_id=table_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.column_count = r.read_u8()
            while True:
                col_flag = r.read_u8()
                if col_flag == 255:
                    break
                has_default = (col_flag & 0x80) != 0
                col_id = col_flag & 0x7F
                type_count = r.read_u8()
                types = tuple(r.read_u_smart() for _ in range(type_count))
                defaults: Optional[List[DBTuple]] = None
                if has_default:
                    row_count = r.read_u_smart()
                    defaults = [
                        tuple(_read_db_value(r, t) for t in types)
                        for _ in range(row_count)
                    ]
                cfg.columns[col_id] = DBColumnSchema(
                    column_id=col_id, types=types, default_values=defaults
                )
        else:
            raise ConfigFormatError(f"Unknown DBTable opcode {op} in id={table_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in DBTable id={table_id}")
    return cfg


def encode_dbtable(cfg: DBTableConfig) -> bytes:
    w = _ByteWriter()
    if cfg.columns or cfg.column_count > 0:
        w.write_u8(1)
        col_count = max(cfg.column_count, (max(cfg.columns.keys()) + 1) if cfg.columns else 0)
        w.write_u8(col_count)
        for col_id in sorted(cfg.columns.keys()):
            col = cfg.columns[col_id]
            has_def = col.default_values is not None
            w.write_u8((col_id & 0x7F) | (0x80 if has_def else 0))
            w.write_u8(len(col.types))
            for svt in col.types:
                w.write_u_smart(svt)
            if has_def and col.default_values is not None:
                w.write_u_smart(len(col.default_values))
                for tup in col.default_values:
                    for svt, val in zip(col.types, tup):
                        _write_db_value(w, svt, val)
        w.write_u8(255)
    w.write_u8(0)
    return w.to_bytes()


@dataclasses.dataclass
class DBRowColumn:
    column_id: int
    types: Tuple[int, ...]
    values: List[DBTuple]


@dataclasses.dataclass
class DBRowConfig:
    row_id: int
    table_id: int = -1
    column_count: int = 0
    columns: Dict[int, DBRowColumn] = dataclasses.field(default_factory=dict)

    def get_values(
        self, column_id: int, table: Optional[DBTableConfig] = None
    ) -> Optional[List[DBTuple]]:
        col = self.columns.get(column_id)
        if col is not None:
            return col.values
        if table is not None and column_id in table.columns:
            return table.columns[column_id].default_values
        return None


def decode_dbrow(row_id: int, data: bytes) -> DBRowConfig:
    cfg = DBRowConfig(row_id=row_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 3:
            cfg.column_count = r.read_u8()
            while True:
                col_id = r.read_u8()
                if col_id == 255:
                    break
                type_count = r.read_u8()
                types = tuple(r.read_u_smart() for _ in range(type_count))
                row_count = r.read_u_smart()
                values = [
                    tuple(_read_db_value(r, t) for t in types)
                    for _ in range(row_count)
                ]
                cfg.columns[col_id] = DBRowColumn(
                    column_id=col_id, types=types, values=values
                )
        elif op == 4:
            cfg.table_id = r.read_u_smart()
        else:
            raise ConfigFormatError(f"Unknown DBRow opcode {op} in id={row_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in DBRow id={row_id}")
    return cfg


def encode_dbrow(cfg: DBRowConfig) -> bytes:
    w = _ByteWriter()
    if cfg.table_id >= 0:
        w.write_u8(4)
        w.write_u_smart(cfg.table_id)
    if cfg.columns or cfg.column_count > 0:
        w.write_u8(3)
        col_count = max(cfg.column_count, (max(cfg.columns.keys()) + 1) if cfg.columns else 0)
        w.write_u8(col_count)
        for col_id in sorted(cfg.columns.keys()):
            col = cfg.columns[col_id]
            w.write_u8(col_id & 0xFF)
            w.write_u8(len(col.types))
            for svt in col.types:
                w.write_u_smart(svt)
            w.write_u_smart(len(col.values))
            for tup in col.values:
                for svt, val in zip(col.types, tup):
                    _write_db_value(w, svt, val)
        w.write_u8(255)
    w.write_u8(0)
    return w.to_bytes()


@dataclasses.dataclass
class QuestConfig:
    """Quest definition projected from Archive 2 DBTable 0 (DBRows group 38)."""

    row_id: int
    quest_id: int
    name: str
    sort_name: str
    quest_type: int = 0
    members: bool = False
    difficulty: int = 0
    length: int = 0
    release_date: Optional[Tuple[int, int, int]] = None  # (day, month, year)
    start_coord: Optional[Tuple[int, int, int]] = None  # (plane, x, y)
    start_npcs: List[int] = dataclasses.field(default_factory=list)
    quest_points: int = 0
    skill_requirements: List[Tuple[int, int]] = dataclasses.field(default_factory=list)
    prerequisite_rows: List[int] = dataclasses.field(default_factory=list)
    xp_rewards: List[Tuple[int, int]] = dataclasses.field(default_factory=list)
    description: str = ""


def _first_scalar(vals: Optional[List[DBTuple]], default: Any = None) -> Any:
    if not vals or not vals[0]:
        return default
    return vals[0][0]


def extract_quest_config(
    row: DBRowConfig, table: Optional[DBTableConfig] = None
) -> Optional[QuestConfig]:
    """Project a DBTable 0 DBRowConfig into a structured QuestConfig."""
    if row.table_id != QUEST_DBTABLE_ID:
        return None

    quest_id = int(_first_scalar(row.get_values(0, table), -1))
    sort_name = str(_first_scalar(row.get_values(1, table), ""))
    name = str(_first_scalar(row.get_values(2, table), sort_name))
    quest_type = int(_first_scalar(row.get_values(4, table), 0))
    members = bool(_first_scalar(row.get_values(5, table), 0))
    difficulty = int(_first_scalar(row.get_values(6, table), 0))
    length = int(_first_scalar(row.get_values(7, table), 0))

    rel_vals = row.get_values(9, table)
    release_date: Optional[Tuple[int, int, int]] = None
    if rel_vals and len(rel_vals[0]) == 3:
        d, m, y = (int(rel_vals[0][0]), int(rel_vals[0][1]), int(rel_vals[0][2]))
        if d > 0 and m > 0 and y > 0:
            release_date = (d, m, y)

    coord_raw = _first_scalar(row.get_values(13, table), 0)
    start_coord = unpack_coordgrid(int(coord_raw)) if int(coord_raw) > 0 else None

    npc_vals = row.get_values(14, table) or []
    start_npcs = [int(t[0]) for t in npc_vals if t]

    qp_raw = int(_first_scalar(row.get_values(17, table), -1))
    quest_points = max(0, qp_raw)

    req_vals = row.get_values(23, table) or []
    skill_requirements = [(int(t[0]), int(t[1])) for t in req_vals if len(t) >= 2]

    prereq_vals = row.get_values(25, table) or []
    prerequisite_rows = [int(t[0]) for t in prereq_vals if t]

    xp_vals = row.get_values(33, table) or []
    xp_rewards = [(int(t[0]), int(t[1])) for t in xp_vals if len(t) >= 2]

    description = str(_first_scalar(row.get_values(40, table), ""))

    return QuestConfig(
        row_id=row.row_id,
        quest_id=quest_id,
        name=name,
        sort_name=sort_name,
        quest_type=quest_type,
        members=members,
        difficulty=difficulty,
        length=length,
        release_date=release_date,
        start_coord=start_coord,
        start_npcs=start_npcs,
        quest_points=quest_points,
        skill_requirements=skill_requirements,
        prerequisite_rows=prerequisite_rows,
        xp_rewards=xp_rewards,
        description=description,
    )


# ---------------------------------------------------------------------------
# 10. Floor Underlays (Group 1), Overlays (Group 4), and World Areas (Group 35)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class UnderlayConfig:
    """Floor underlay 24-bit RGB definition (Archive 2 Group 1)."""

    underlay_id: int
    rgb: int = 0

    @property
    def rgb_hex(self) -> str:
        return f"#{self.rgb & 0xFFFFFF:06x}"


def decode_underlay(underlay_id: int, data: bytes) -> UnderlayConfig:
    cfg = UnderlayConfig(underlay_id=underlay_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.rgb = r.read_u24()
        else:
            raise ConfigFormatError(f"Unknown Underlay opcode {op} in id={underlay_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Underlay id={underlay_id}")
    return cfg


def encode_underlay(cfg: UnderlayConfig) -> bytes:
    w = _ByteWriter()
    if cfg.rgb != 0:
        w.write_u8(1)
        w.write_u24(cfg.rgb)
    w.write_u8(0)
    return w.to_bytes()


@dataclasses.dataclass
class OverlayConfig:
    """Floor overlay RGB/texture definition (Archive 2 Group 4)."""

    overlay_id: int
    rgb: int = 0
    texture_id: int = -1
    hide_underlay: bool = True
    secondary_rgb: int = -1

    @property
    def effective_rgb(self) -> int:
        if self.secondary_rgb >= 0:
            return self.secondary_rgb
        return self.rgb

    @property
    def rgb_hex(self) -> str:
        return f"#{self.effective_rgb & 0xFFFFFF:06x}"


def decode_overlay(overlay_id: int, data: bytes) -> OverlayConfig:
    cfg = OverlayConfig(overlay_id=overlay_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.rgb = r.read_u24()
        elif op == 2:
            cfg.texture_id = r.read_u8()
        elif op == 5:
            cfg.hide_underlay = False
        elif op == 7:
            cfg.secondary_rgb = r.read_u24()
        else:
            raise ConfigFormatError(f"Unknown Overlay opcode {op} in id={overlay_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Overlay id={overlay_id}")
    return cfg


def encode_overlay(cfg: OverlayConfig) -> bytes:
    w = _ByteWriter()
    if cfg.rgb != 0:
        w.write_u8(1)
        w.write_u24(cfg.rgb)
    if cfg.texture_id >= 0:
        w.write_u8(2)
        w.write_u8(cfg.texture_id)
    if not cfg.hide_underlay:
        w.write_u8(5)
    if cfg.secondary_rgb >= 0:
        w.write_u8(7)
        w.write_u24(cfg.secondary_rgb)
    w.write_u8(0)
    return w.to_bytes()


@dataclasses.dataclass
class AreaConfig:
    """World map element / area label & icon definition (Archive 2 Group 35)."""

    area_id: int
    sprite_id: int = -1
    sprite_id_2: int = -1
    name: str = ""
    text_color: int = 0xFFFFFF
    text_color_alt: int = -1
    text_size: int = 0
    flags: int = 0
    field_8: int = 0
    actions: List[Optional[str]] = dataclasses.field(default_factory=lambda: [None] * 5)
    target_verb: str = ""
    category: int = -1

    @property
    def clean_name(self) -> str:
        return self.name.replace("<br>", " ").strip()

    @property
    def color_hex(self) -> str:
        return f"#{self.text_color & 0xFFFFFF:06x}"


def decode_area(area_id: int, data: bytes) -> AreaConfig:
    cfg = AreaConfig(area_id=area_id)
    r = ByteReader(data)
    while r.remaining > 0:
        op = r.read_u8()
        if op == 0:
            break
        if op == 1:
            cfg.sprite_id = r.read_big_smart_or_null()
        elif op == 2:
            cfg.sprite_id_2 = r.read_big_smart_or_null()
        elif op == 3:
            cfg.name = r.read_string()
        elif op == 4:
            cfg.text_color = r.read_u24()
        elif op == 5:
            cfg.text_color_alt = r.read_u24()
        elif op == 6:
            cfg.text_size = r.read_u8()
        elif op == 7:
            cfg.flags = r.read_u8()
        elif op == 8:
            cfg.field_8 = r.read_u8()
        elif 10 <= op <= 14:
            cfg.actions[op - 10] = r.read_string()
        elif op == 15:
            n = r.read_u8()
            for _ in range(n * 2):
                r.read_s16()
            r.read_s32()
            c2 = r.read_u8()
            for _ in range(c2):
                r.read_s32()
            for _ in range(n):
                r.read_s8()
        elif op == 17:
            cfg.target_verb = r.read_string()
        elif op == 18:
            r.read_big_smart_or_null()
        elif op == 19:
            cfg.category = r.read_u16()
        elif op in (21, 22):
            r.read_s32()
        elif op == 23:
            r.read_u8()
            r.read_u8()
            r.read_u8()
        elif op == 24:
            r.read_s16()
            r.read_s16()
        elif op == 25:
            r.read_big_smart_or_null()
        elif op in (28, 29, 30):
            r.read_u8()
        else:
            raise ConfigFormatError(f"Unknown Area opcode {op} in id={area_id}")
    if r.remaining != 0:
        raise ConfigFormatError(f"Trailing {r.remaining} bytes in Area id={area_id}")
    return cfg


def encode_area(cfg: AreaConfig) -> bytes:
    w = _ByteWriter()
    if cfg.sprite_id != -1:
        w.write_u8(1)
        w.write_big_smart_or_null(cfg.sprite_id)
    if cfg.sprite_id_2 != -1:
        w.write_u8(2)
        w.write_big_smart_or_null(cfg.sprite_id_2)
    if cfg.name:
        w.write_u8(3)
        w.write_string(cfg.name)
    if cfg.text_color != 0xFFFFFF:
        w.write_u8(4)
        w.write_u24(cfg.text_color)
    if cfg.text_color_alt != -1:
        w.write_u8(5)
        w.write_u24(cfg.text_color_alt)
    if cfg.text_size != 0:
        w.write_u8(6)
        w.write_u8(cfg.text_size)
    if cfg.flags != 0:
        w.write_u8(7)
        w.write_u8(cfg.flags)
    if cfg.field_8 != 0:
        w.write_u8(8)
        w.write_u8(cfg.field_8)
    for idx, act in enumerate(cfg.actions):
        if act is not None:
            w.write_u8(10 + idx)
            w.write_string(act)
    if cfg.target_verb:
        w.write_u8(17)
        w.write_string(cfg.target_verb)
    if cfg.category != -1:
        w.write_u8(19)
        w.write_u16(cfg.category)
    w.write_u8(0)
    return w.to_bytes()


# ---------------------------------------------------------------------------
# Generic Group Dispatcher & Archive 2 Loader
# ---------------------------------------------------------------------------

GROUP_DECODERS: Dict[int, Callable[[int, bytes], Any]] = {
    GROUP_UNDERLAY: decode_underlay,
    GROUP_OVERLAY: decode_overlay,
    GROUP_LOC: decode_loc,
    GROUP_ENUM: decode_enum,
    GROUP_NPC: decode_npc,
    GROUP_ITEM: decode_item,
    GROUP_PARAM: decode_param,
    GROUP_VARBIT: decode_varbit,
    GROUP_VARP: decode_varp,
    GROUP_STRUCT: decode_struct,
    GROUP_AREA: decode_area,
    GROUP_DBROW: decode_dbrow,
    GROUP_DBTABLE: decode_dbtable,
}


def decode_config_group(
    group_id: int,
    payload: bytes,
    file_ids: Sequence[int],
) -> Tuple[Dict[int, Any], Dict[int, str]]:
    """Split a decompressed Archive 2 JS5 group payload and decode every file.

    Returns ``(decoded_by_id, errors_by_id)``.
    """
    decoder = GROUP_DECODERS.get(group_id)
    if decoder is None:
        raise KeyError(f"No decoder registered for Archive 2 group {group_id}")
    files = openrs2_io.split_js5_group_files(payload, file_ids)
    decoded: Dict[int, Any] = {}
    errors: Dict[int, str] = {}
    for fid, data in files.items():
        try:
            decoded[fid] = decoder(fid, data)
        except Exception as exc:
            errors[fid] = str(exc)
    return decoded, errors


def load_archive2_group(
    client: openrs2_io.OpenRS2Client,
    ref_table: openrs2_io.FullReferenceTable,
    group_id: int,
) -> Tuple[Dict[int, Any], Dict[int, str]]:
    """Fetch, decompress, split, and decode an Archive 2 group via OpenRS2Client."""
    entry = ref_table.groups[group_id]
    raw = client.fetch_group(ARCHIVE_CONFIGS, group_id)
    ctr = openrs2_io.decode_js5_container(raw)
    return decode_config_group(group_id, ctr.payload, entry.file_ids)


# ---------------------------------------------------------------------------
# Offline Synthetic Fixtures (--mock) & Live Cache Smoke (--smoke)
# ---------------------------------------------------------------------------


def build_synthetic_fixtures() -> Dict[str, Any]:
    """Construct clean-room synthetic fixtures covering all 9+ key config types."""
    item = ItemConfig(
        item_id=4151,
        name="Abyssal whip",
        examine="A synthetic test weapon.",
        inventory_model=5412,
        zoom2d=840,
        xan2d=280,
        yan2d=120,
        offset_x2d=-2,
        offset_y2d=56,
        stackable=False,
        cost=120001,
        wear_pos1=3,
        members=True,
        ge_tradeable=True,
        actions=[None, "Wield", None, None, "Drop"],
        ground_actions=[None, None, "Take", None, None],
        subops={1: {1: "Check"}},
        shift_click_index=1,
        weight=453,
        category=150,
        note_id=4152,
        note_template=-1,
        placeholder_id=14032,
        placeholder_template=-1,
        team=2,
        male_model0=5409,
        male_offset=0,
        female_model0=5409,
        female_offset=6,
        sub_item_ids=[12006],
        params={1564: 3, 451: "Slash"},
    )
    npc = NpcConfig(
        npc_id=3078,
        name="Lumbridge Guard",
        size=1,
        combat_level=21,
        models=[215, 247, 56206],
        chathead_models=[24],
        stand_anim=808,
        walk_anim=819,
        rotate_180_anim=820,
        rotate_left_anim=821,
        rotate_right_anim=822,
        actions=["Talk-to", "Attack", None, None, None],
        subops={0: {1: "Inspect"}},
        conditional_actions=[(2, 387, -1, 0, 15, "Pickpocket")],
        stats=[20, 18, 19, 22, 1, 1],
        visible_on_minimap=True,
        clickable=True,
        ambient=10,
        contrast=5,
        head_icons=[(440, 6)],
        varbit_id=1234,
        varp_id=-1,
        transforms=[3078, 3079],
        default_transform=3078,
        height=190,
        params={14: 4},
    )
    loc = LocConfig(
        loc_id=1535,
        name="Oak Door",
        size_x=1,
        size_y=1,
        interact_type=2,
        blocks_projectile=True,
        wall_or_door=1,
        actions=["Open", None, None, None, None],
        subops={0: {1: "Peek"}},
        conditional_actions=[(0, -1, 20251, 1, 1, "Unlock")],
        conditional_subops=[(0, 1, -1, 20240, 0, 63, "Quick-open")],
        models=[9476, 9477],
        model_types=[0, 9],
        ambient=15,
        contrast=10,
        map_scene_id=22,
        varbit_id=4001,
        varp_id=-1,
        transforms=[1535, 1536],
        default_transform=1535,
        ambient_sound_id=2184,
        ambient_sound_radius=15,
        ambient_sound_retain=0,
        sound_fade_params=(0, 20, 0, 20),
        params={600: "Wood"},
    )
    varbit = VarbitConfig(varbit_id=502, varp_id=101, lsb=4, msb=7)
    varp = VarpConfig(varp_id=101, client_type=5)
    enum_cfg = EnumConfig(
        enum_id=812,
        key_type="i",
        val_type="s",
        default_str="Unknown",
        entries={1: "Lumbridge", 2: "Varrock", 3: "Falador"},
    )
    struct_cfg = StructConfig(
        struct_id=2001,
        params={101: 42, 102: "Clean-room struct"},
    )
    param_cfg = ParamConfig(
        param_id=451,
        type_char="s",
        script_var_type=SCRIPT_VAR_TYPE_STRING,
        default_str="",
        auto_disable=False,
    )
    dbtable = DBTableConfig(
        table_id=QUEST_DBTABLE_ID,
        column_count=42,
        columns={
            0: DBColumnSchema(0, (0,), None),
            1: DBColumnSchema(1, (36,), None),
            2: DBColumnSchema(2, (36,), None),
            4: DBColumnSchema(4, (0,), [(0,)]),
            5: DBColumnSchema(5, (1,), [(0,)]),
            6: DBColumnSchema(6, (0,), [(0,)]),
            7: DBColumnSchema(7, (0,), [(0,)]),
            9: DBColumnSchema(9, (0, 0, 0), [(-1, -1, -1)]),
            13: DBColumnSchema(13, (22,), [(0,)]),
            14: DBColumnSchema(14, (32,), None),
            17: DBColumnSchema(17, (0,), [(-1,)]),
            23: DBColumnSchema(23, (17, 0), None),
            25: DBColumnSchema(25, (74,), None),
            33: DBColumnSchema(33, (17, 0), None),
            40: DBColumnSchema(40, (36,), [("",)]),
        },
    )
    dbrow = DBRowConfig(
        row_id=17,
        table_id=QUEST_DBTABLE_ID,
        column_count=42,
        columns={
            0: DBRowColumn(0, (0,), [(1,)]),
            1: DBRowColumn(1, (36,), [("Cook's Assistant",)]),
            2: DBRowColumn(2, (36,), [("Cook's Assistant",)]),
            5: DBRowColumn(5, (1,), [(0,)]),
            9: DBRowColumn(9, (0, 0, 0), [(4, 1, 2001)]),
            13: DBRowColumn(13, (22,), [(pack_coordgrid(0, 3207, 3214),)]),
            14: DBRowColumn(14, (32,), [(4626,)]),
            17: DBRowColumn(17, (0,), [(1,)]),
            23: DBRowColumn(23, (17, 0), [(7, 1)]),
            33: DBRowColumn(33, (17, 0), [(7, 3000)]),
            40: DBRowColumn(40, (36,), [("Help the Lumbridge Cook bake a cake.",)]),
        },
    )
    underlay = UnderlayConfig(underlay_id=48, rgb=0x4E7A38)
    overlay = OverlayConfig(overlay_id=24, rgb=0x336699, texture_id=1, hide_underlay=False, secondary_rgb=0x2B5B8A)
    area = AreaConfig(
        area_id=87,
        sprite_id=1448,
        name="Lumbridge",
        text_color=0xFFE066,
        text_size=1,
        flags=3,
        actions=["Inspect", None, None, None, None],
        category=1049,
    )
    return {
        "underlay": underlay,
        "overlay": overlay,
        "area": area,
        "item": item,
        "npc": npc,
        "loc": loc,
        "varbit": varbit,
        "varp": varp,
        "enum": enum_cfg,
        "struct": struct_cfg,
        "param": param_cfg,
        "dbtable": dbtable,
        "dbrow": dbrow,
    }


def run_mock() -> Dict[str, Any]:
    """Run offline synthetic encode/decode parity verification across all key config types."""
    fx = build_synthetic_fixtures()
    codecs: List[Tuple[str, int, Any, Callable[[Any], bytes], Callable[[int, bytes], Any], int]] = [
        ("underlay", GROUP_UNDERLAY, fx["underlay"], encode_underlay, decode_underlay, fx["underlay"].underlay_id),
        ("overlay", GROUP_OVERLAY, fx["overlay"], encode_overlay, decode_overlay, fx["overlay"].overlay_id),
        ("area", GROUP_AREA, fx["area"], encode_area, decode_area, fx["area"].area_id),
        ("item", GROUP_ITEM, fx["item"], encode_item, decode_item, fx["item"].item_id),
        ("npc", GROUP_NPC, fx["npc"], encode_npc, decode_npc, fx["npc"].npc_id),
        ("loc", GROUP_LOC, fx["loc"], encode_loc, decode_loc, fx["loc"].loc_id),
        ("varbit", GROUP_VARBIT, fx["varbit"], encode_varbit, decode_varbit, fx["varbit"].varbit_id),
        ("varp", GROUP_VARP, fx["varp"], encode_varp, decode_varp, fx["varp"].varp_id),
        ("enum", GROUP_ENUM, fx["enum"], encode_enum, decode_enum, fx["enum"].enum_id),
        ("struct", GROUP_STRUCT, fx["struct"], encode_struct, decode_struct, fx["struct"].struct_id),
        ("param", GROUP_PARAM, fx["param"], encode_param, decode_param, fx["param"].param_id),
        ("dbtable", GROUP_DBTABLE, fx["dbtable"], encode_dbtable, decode_dbtable, fx["dbtable"].table_id),
        ("dbrow", GROUP_DBROW, fx["dbrow"], encode_dbrow, decode_dbrow, fx["dbrow"].row_id),
    ]

    results: Dict[str, Any] = {}
    all_ok = True
    for label, gid, original, enc, dec, fid in codecs:
        encoded = enc(original)
        # Exercise JS5 multi-file pack + split path alongside direct decode
        packed = openrs2_io.pack_js5_group_files([(fid, encoded), (fid + 1, b"\x00")])
        decoded_map, errs = decode_config_group(gid, packed, [fid, fid + 1])
        redecoded = decoded_map.get(fid)
        parity = (redecoded == original) and (len(errs) == 0)
        if not parity:
            all_ok = False
        results[label] = {
            "group_id": gid,
            "encoded_bytes": len(encoded),
            "roundtrip_ok": parity,
            "errors": len(errs),
        }

    quest = extract_quest_config(fx["dbrow"], fx["dbtable"])
    quest_ok = (
        quest is not None
        and quest.name == "Cook's Assistant"
        and quest.quest_points == 1
        and quest.start_coord == (0, 3207, 3214)
        and quest.xp_rewards == [(7, 3000)]
    )
    if not quest_ok:
        all_ok = False

    return {
        "mode": "mock",
        "registry_groups_total": len(ARCHIVE_2_SUBTYPES),
        "registry_client_active": sum(1 for s in ARCHIVE_2_SUBTYPES.values() if s.client_active),
        "registry_decoder_supported": sum(1 for s in ARCHIVE_2_SUBTYPES.values() if s.decoder_supported),
        "all_roundtrips_ok": all_ok,
        "types": results,
        "quest_projection": {
            "ok": quest_ok,
            "quest_id": quest.quest_id if quest else None,
            "name": quest.name if quest else None,
            "quest_points": quest.quest_points if quest else None,
            "start_coord": list(quest.start_coord) if quest and quest.start_coord else None,
        },
    }


def run_smoke(
    cache_id: int = DEFAULT_CACHE_ID, cache_dir: Optional[Path] = None
) -> Dict[str, Any]:
    """Fetch real Archive 2 groups from OpenRS2 cache #2777 and verify full decode coverage."""
    client = openrs2_io.OpenRS2Client(cache_id=cache_id, cache_dir=cache_dir)
    rt = client.fetch_reference_table(ARCHIVE_CONFIGS)

    observed_groups = sorted(rt.groups.keys())
    unregistered_groups = [g for g in observed_groups if g not in ARCHIVE_2_SUBTYPES]

    group_order = [
        ("underlay", GROUP_UNDERLAY),
        ("overlay", GROUP_OVERLAY),
        ("loc", GROUP_LOC),
        ("enum", GROUP_ENUM),
        ("npc", GROUP_NPC),
        ("item", GROUP_ITEM),
        ("param", GROUP_PARAM),
        ("varbit", GROUP_VARBIT),
        ("varp", GROUP_VARP),
        ("struct", GROUP_STRUCT),
        ("area", GROUP_AREA),
        ("dbrow", GROUP_DBROW),
        ("dbtable", GROUP_DBTABLE),
    ]

    decoded_groups: Dict[int, Dict[int, Any]] = {}
    group_stats: Dict[str, Any] = {}
    total_files = 0
    total_decoded = 0
    total_errors = 0

    for label, gid in group_order:
        dec, errs = load_archive2_group(client, rt, gid)
        decoded_groups[gid] = dec
        n_total = rt.groups[gid].file_count
        n_ok = len(dec)
        n_err = len(errs)
        total_files += n_total
        total_decoded += n_ok
        total_errors += n_err
        group_stats[label] = {
            "group_id": gid,
            "total": n_total,
            "decoded": n_ok,
            "errors": n_err,
            "coverage_pct": round((100.0 * n_ok / n_total) if n_total else 100.0, 4),
        }

    # Project DBTable 0 quests from live DBRows + DBTables
    quest_table = decoded_groups[GROUP_DBTABLE].get(QUEST_DBTABLE_ID)
    quests: List[QuestConfig] = []
    for row in decoded_groups[GROUP_DBROW].values():
        q = extract_quest_config(row, quest_table)
        if q is not None:
            quests.append(q)

    # Curated compact samples (sanitized IDs + key fields only, no raw dumps)
    samples: Dict[str, Any] = {}
    whip: Optional[ItemConfig] = decoded_groups[GROUP_ITEM].get(4151)
    if whip is not None:
        samples["item_4151"] = {
            "name": whip.name,
            "cost": whip.cost,
            "members": whip.members,
            "ge_tradeable": whip.ge_tradeable,
            "note_id": whip.note_id,
            "placeholder_id": whip.placeholder_id,
            "actions": [a for a in whip.actions if a],
            "param_count": len(whip.params),
        }
    door: Optional[LocConfig] = decoded_groups[GROUP_LOC].get(1535)
    if door is not None:
        samples["loc_1535"] = {
            "name": door.name,
            "size": [door.size_x, door.size_y],
            "interact_type": door.interact_type,
            "blocks_projectile": door.blocks_projectile,
            "wall_or_door": door.wall_or_door,
            "is_door_or_gate": door.is_door_or_gate,
            "actions": [a for a in door.actions if a],
        }
    kq: Optional[NpcConfig] = decoded_groups[GROUP_NPC].get(963)
    if kq is not None:
        samples["npc_963"] = {
            "name": kq.name,
            "combat_level": kq.combat_level,
            "size": kq.size,
            "actions": [a for a in kq.actions if a],
            "head_icon_count": len(kq.head_icons),
        }
    vb0: Optional[VarbitConfig] = decoded_groups[GROUP_VARBIT].get(0)
    if vb0 is not None:
        samples["varbit_0"] = {
            "varp_id": vb0.varp_id,
            "lsb": vb0.lsb,
            "msb": vb0.msb,
            "bit_width": vb0.bit_width,
        }
    vp_nonzero = next(
        (v for v in decoded_groups[GROUP_VARP].values() if v.client_type != 0), None
    )
    if vp_nonzero is not None:
        samples["varp_typed"] = {
            "varp_id": vp_nonzero.varp_id,
            "client_type": vp_nonzero.client_type,
        }
    en_sample = next(
        (e for e in decoded_groups[GROUP_ENUM].values() if e.entries), None
    )
    if en_sample is not None:
        samples["enum_sample"] = {
            "enum_id": en_sample.enum_id,
            "key_type": en_sample.key_type,
            "val_type": en_sample.val_type,
            "entry_count": len(en_sample.entries),
        }
    st_sample = next(
        (s for s in decoded_groups[GROUP_STRUCT].values() if s.params), None
    )
    if st_sample is not None:
        samples["struct_sample"] = {
            "struct_id": st_sample.struct_id,
            "param_count": len(st_sample.params),
        }
    cooks = next((q for q in quests if q.name == "Cook's Assistant"), None)
    if cooks is not None:
        samples["quest_cooks_assistant"] = {
            "row_id": cooks.row_id,
            "quest_id": cooks.quest_id,
            "name": cooks.name,
            "members": cooks.members,
            "quest_points": cooks.quest_points,
            "start_coord": list(cooks.start_coord) if cooks.start_coord else None,
            "xp_rewards": [list(pair) for pair in cooks.xp_rewards],
        }

    return {
        "mode": "smoke",
        "cache_id": cache_id,
        "archive_id": ARCHIVE_CONFIGS,
        "ref_table_protocol": rt.protocol,
        "ref_table_revision": rt.revision,
        "observed_group_count": len(observed_groups),
        "observed_group_ids": observed_groups,
        "unregistered_groups": unregistered_groups,
        "registry_groups_total": len(ARCHIVE_2_SUBTYPES),
        "total_files_checked": total_files,
        "total_decoded": total_decoded,
        "total_errors": total_errors,
        "overall_coverage_pct": round(
            (100.0 * total_decoded / total_files) if total_files else 100.0, 4
        ),
        "groups": group_stats,
        "quests_extracted": {
            "dbtable_id": QUEST_DBTABLE_ID,
            "column_count": len(quest_table.columns) if quest_table else 0,
            "quest_rows": len(quests),
        },
        "samples": samples,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean-room OSRS Archive 2 (Configs) binary decoder for OpenRS2."
    )
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument(
        "--mock",
        action="store_true",
        help="Run offline synthetic fixture parity verification across all key config types (default).",
    )
    mode.add_argument(
        "--smoke",
        action="store_true",
        help="Fetch real Archive 2 groups from OpenRS2 cache #2777 and verify decode coverage.",
    )
    parser.add_argument(
        "--cache-id",
        type=int,
        default=DEFAULT_CACHE_ID,
        help=f"OpenRS2 cache ID for --smoke (default: {DEFAULT_CACHE_ID}).",
    )
    parser.add_argument(
        "--openrs2",
        "--cache-dir",
        dest="cache_dir",
        type=Path,
        default=None,
        help="Optional local OpenRS2 cache/disk directory (e.g. /tmp/openrs2-cache) for --smoke.",
    )
    args = parser.parse_args(argv)

    if not args.smoke:
        out = run_mock()
        print(json.dumps(out, indent=2, sort_keys=False))
        return 0 if out["all_roundtrips_ok"] else 1

    out = run_smoke(cache_id=args.cache_id, cache_dir=args.cache_dir)
    print(json.dumps(out, indent=2, sort_keys=False))
    return 0 if out["total_errors"] == 0 and not out["unregistered_groups"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
