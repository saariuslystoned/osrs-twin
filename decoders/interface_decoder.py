#!/usr/bin/env python3
"""Clean-room OSRS Archive 3 (Interfaces / IfType Widgets) decoder & encoder.

Pure Python 3 stdlib only. Supports both modern If3 (leading 0xFF, OSRS build 243)
and legacy If1 widget definitions, multi-file JS5 interface groups, and full CS2
hook + trigger array extraction for cross-linking with Archive 12 scripts.

Usage:
    python3 interface_decoder.py --mock
    python3 interface_decoder.py --smoke --cache-id 2777
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import struct
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

try:
    from . import openrs2_io
except ImportError:
    _THIS_DIR = str(Path(__file__).resolve().parent)
    if _THIS_DIR not in sys.path:
        sys.path.insert(0, _THIS_DIR)
    import openrs2_io  # type: ignore[no-redef]

ByteReader = openrs2_io.ByteReader
DiskStoreReader = openrs2_io.DiskStoreReader
OpenRS2Client = openrs2_io.OpenRS2Client
DEFAULT_CACHE_ID = openrs2_io.DEFAULT_CACHE_ID
DEFAULT_RUN_DIR = openrs2_io.DEFAULT_RUN_DIR
decode_full_reference_table = openrs2_io.decode_full_reference_table
decode_js5_container = openrs2_io.decode_js5_container
extract_disk_zip = openrs2_io.extract_disk_zip
pack_js5_group_files = openrs2_io.pack_js5_group_files
split_js5_group_files = openrs2_io.split_js5_group_files

# ---------------------------------------------------------------------------
# Constants & Errors
# ---------------------------------------------------------------------------

ARCHIVE_INTERFACES = 3

WIDGET_TYPE_NAMES: Dict[int, str] = {
    0: "layer",
    1: "model_list",
    2: "inventory",
    3: "rectangle",
    4: "text",
    5: "graphic",
    6: "model",
    7: "inventory_text",
    8: "tooltip",
    9: "line",
}

# Standard If3 CS2 hook stream order in OSRS Archive 3
IF3_HOOK_FIELDS: Tuple[str, ...] = (
    "on_load",
    "on_mouse_over",
    "on_mouse_leave",
    "on_target_leave",
    "on_target_enter",
    "on_var_transmit",
    "on_inv_transmit",
    "on_stat_transmit",
    "on_timer",
    "on_op",
    "on_mouse_repeat",
    "on_click",
    "on_click_repeat",
    "on_release",
    "on_hold",
    "on_drag",
    "on_drag_complete",
    "on_scroll",
)

# Optional/extended hook fields supported for synthetic/cross-link compatibility
ALL_HOOK_FIELDS: Tuple[str, ...] = IF3_HOOK_FIELDS + (
    "on_sub_change",
    "on_key",
)

# Key interfaces for lightweight HTTP smoke mode
DEFAULT_SMOKE_INTERFACES: Tuple[int, ...] = (161, 149, 399, 465)

HookArg = Union[int, str]


class InterfaceFormatError(ValueError):
    """Raised when an Archive 3 widget binary stream is malformed."""


# ---------------------------------------------------------------------------
# Data Model
# ---------------------------------------------------------------------------


def pack_widget_id(interface_id: int, child_id: int) -> int:
    """Pack (interface_id, child_id) into OSRS 32-bit component ID."""
    return ((interface_id & 0xFFFF) << 16) | (child_id & 0xFFFF)


def unpack_widget_id(packed_id: int) -> Tuple[int, int]:
    """Unpack OSRS 32-bit component ID into (interface_id, child_id)."""
    return (packed_id >> 16) & 0xFFFF, packed_id & 0xFFFF


@dataclasses.dataclass
class WidgetConfig:
    """Decoded OSRS Archive 3 IfType (If3 or If1) widget definition."""

    interface_id: int
    child_id: int
    packed_id: int
    is_if3: bool
    widget_type: int
    content_type: int = 0
    parent_id: int = -1
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    x_mode: int = 0
    y_mode: int = 0
    width_mode: int = 0
    height_mode: int = 0
    hidden: bool = False

    # Layer (type 0)
    scroll_width: int = 0
    scroll_height: int = 0
    no_click_through: bool = False

    # Visual / Rectangle / Line / Text
    color: int = 0
    color_active: int = 0
    mouse_over_color: int = 0
    mouse_over_color_active: int = 0
    filled: bool = False
    opacity: int = 0
    line_width: int = 1
    line_direction: bool = False

    # Graphic (type 5)
    sprite_id: int = -1
    sprite_id_active: int = -1
    sprite_angle: int = 0
    sprite_tiling: bool = False
    outline: int = 0
    sprite_shadow: int = 0
    vflip: bool = False
    hflip: bool = False

    # Model (type 6)
    model_type: int = 1
    model_id: int = -1
    model_id_active: int = -1
    model_offset_x: int = 0
    model_offset_y: int = 0
    model_angle_x: int = 0
    model_angle_y: int = 0
    model_angle_z: int = 0
    model_zoom: int = 100
    sequence_id: int = -1
    sequence_id_active: int = -1
    model_orthogonal: bool = False
    model_unk: int = 0
    model_width_override: int = 0
    model_height_override: int = 0

    # Text (type 4 / 7 / 8)
    font_id: int = -1
    text: str = ""
    text_active: str = ""
    line_height: int = 0
    x_text_align: int = 0
    y_text_align: int = 0
    text_shadowed: bool = False

    # Interaction / Actions
    click_mask: int = 0
    data_text: str = ""
    actions: Tuple[str, ...] = ()
    drag_dead_zone: int = 0
    drag_dead_time: int = 0
    drag_render: bool = False
    target_verb: str = ""

    # Legacy If1 fields
    action_type: int = 0
    mouse_over_redirect: int = -1
    cs1_comparisons: Tuple[Tuple[int, int], ...] = ()
    cs1_scripts: Tuple[Tuple[int, ...], ...] = ()
    spell_action_name: str = ""
    spell_name: str = ""
    spell_flags: int = 0
    tooltip: str = ""
    if1_inv_flags: Tuple[int, ...] = ()
    if1_inv_sprites: Tuple[Tuple[int, int, int, int], ...] = ()
    if1_inv_actions: Tuple[str, ...] = ()
    if1_type1_unk: Tuple[int, int] = (0, 0)

    # Modern If3 CS2 hooks (first int arg is Archive 12 CS2 script_id)
    on_load: Optional[Tuple[HookArg, ...]] = None
    on_mouse_over: Optional[Tuple[HookArg, ...]] = None
    on_mouse_leave: Optional[Tuple[HookArg, ...]] = None
    on_target_leave: Optional[Tuple[HookArg, ...]] = None
    on_target_enter: Optional[Tuple[HookArg, ...]] = None
    on_var_transmit: Optional[Tuple[HookArg, ...]] = None
    on_inv_transmit: Optional[Tuple[HookArg, ...]] = None
    on_stat_transmit: Optional[Tuple[HookArg, ...]] = None
    on_timer: Optional[Tuple[HookArg, ...]] = None
    on_op: Optional[Tuple[HookArg, ...]] = None
    on_mouse_repeat: Optional[Tuple[HookArg, ...]] = None
    on_click: Optional[Tuple[HookArg, ...]] = None
    on_click_repeat: Optional[Tuple[HookArg, ...]] = None
    on_release: Optional[Tuple[HookArg, ...]] = None
    on_hold: Optional[Tuple[HookArg, ...]] = None
    on_drag: Optional[Tuple[HookArg, ...]] = None
    on_drag_complete: Optional[Tuple[HookArg, ...]] = None
    on_scroll: Optional[Tuple[HookArg, ...]] = None
    on_sub_change: Optional[Tuple[HookArg, ...]] = None
    on_key: Optional[Tuple[HookArg, ...]] = None

    # Transmit trigger ID arrays
    var_transmit_triggers: Tuple[int, ...] = ()
    inv_transmit_triggers: Tuple[int, ...] = ()
    stat_transmit_triggers: Tuple[int, ...] = ()

    @property
    def widget_type_name(self) -> str:
        return WIDGET_TYPE_NAMES.get(self.widget_type, f"type_{self.widget_type}")


# ---------------------------------------------------------------------------
# Binary Helpers
# ---------------------------------------------------------------------------


def _read_hook(r: ByteReader) -> Optional[Tuple[HookArg, ...]]:
    count = r.read_u8()
    if count == 0:
        return None
    args: List[HookArg] = []
    for _ in range(count):
        arg_type = r.read_u8()
        if arg_type == 0:
            args.append(r.read_s32())
        elif arg_type == 1:
            args.append(r.read_string())
        elif arg_type == 2:
            # 64-bit signed integer extension
            hi = r.read_s32()
            lo = r.read_u32()
            args.append((hi << 32) | lo)
        else:
            raise InterfaceFormatError(f"Unsupported CS2 hook argument type: {arg_type}")
    return tuple(args)


def _write_hook(out: bytearray, hook: Optional[Sequence[HookArg]]) -> None:
    if not hook:
        out.append(0)
        return
    if len(hook) > 255:
        raise InterfaceFormatError(f"CS2 hook has too many args ({len(hook)} > 255)")
    out.append(len(hook))
    for arg in hook:
        if isinstance(arg, str):
            out.append(1)
            out.extend(arg.encode("cp1252", errors="replace"))
            out.append(0)
        elif isinstance(arg, int):
            if -0x80000000 <= arg <= 0x7FFFFFFF:
                out.append(0)
                out.extend(struct.pack(">i", arg))
            else:
                out.append(2)
                out.extend(struct.pack(">q", arg))
        else:
            raise InterfaceFormatError(f"Unsupported hook arg Python type: {type(arg).__name__}")


def _read_triggers(r: ByteReader) -> Tuple[int, ...]:
    count = r.read_u8()
    if count == 0:
        return ()
    return tuple(r.read_s32() for _ in range(count))


def _write_triggers(out: bytearray, triggers: Sequence[int]) -> None:
    if len(triggers) > 255:
        raise InterfaceFormatError(f"Trigger array too long ({len(triggers)} > 255)")
    out.append(len(triggers))
    for t in triggers:
        out.extend(struct.pack(">i", int(t)))


def _write_str(out: bytearray, s: str) -> None:
    out.extend(s.encode("cp1252", errors="replace"))
    out.append(0)


# ---------------------------------------------------------------------------
# If3 & If1 Binary Decoders
# ---------------------------------------------------------------------------


def decode_if3_widget(data: bytes, interface_id: int, child_id: int) -> WidgetConfig:
    """Decode a modern OSRS If3 widget (leading byte 0xFF, build 243 compatible)."""
    if not data or data[0] != 0xFF:
        raise InterfaceFormatError("If3 widget must start with 0xFF marker")

    r = ByteReader(data)
    r.read_u8()  # 0xFF marker
    wtype = r.read_u8()
    ctype = r.read_u16()
    raw_x = r.read_s16()
    raw_y = r.read_s16()
    raw_w = r.read_u16()
    raw_h = r.read_s16() if wtype == 9 else r.read_u16()
    width_mode = r.read_s8()
    height_mode = r.read_s8()
    x_mode = r.read_s8()
    y_mode = r.read_s8()
    parent_raw = r.read_u16()
    parent_id = -1 if parent_raw == 0xFFFF else pack_widget_id(interface_id, parent_raw)
    hidden = r.read_u8() == 1

    w = WidgetConfig(
        interface_id=interface_id,
        child_id=child_id,
        packed_id=pack_widget_id(interface_id, child_id),
        is_if3=True,
        widget_type=wtype,
        content_type=ctype,
        parent_id=parent_id,
        x=raw_x,
        y=raw_y,
        width=raw_w,
        height=raw_h,
        x_mode=x_mode,
        y_mode=y_mode,
        width_mode=width_mode,
        height_mode=height_mode,
        hidden=hidden,
    )

    if wtype == 0:
        w.scroll_width = r.read_u16()
        w.scroll_height = r.read_u16()
        w.no_click_through = r.read_u8() == 1
    elif wtype == 5:
        w.sprite_id = r.read_s32()
        w.sprite_angle = r.read_u16()
        w.sprite_tiling = r.read_u8() == 1
        w.opacity = r.read_u8()
        w.outline = r.read_u8()
        w.sprite_shadow = r.read_s32()
        w.vflip = r.read_u8() == 1
        w.hflip = r.read_u8() == 1
    elif wtype == 6:
        w.model_type = 1
        w.model_id = r.read_s32()
        w.model_offset_x = r.read_s16()
        w.model_offset_y = r.read_s16()
        w.model_angle_x = r.read_u16()
        w.model_angle_y = r.read_u16()
        w.model_angle_z = r.read_u16()
        w.model_zoom = r.read_u16()
        seq = r.read_u16()
        w.sequence_id = -1 if seq == 0xFFFF else seq
        w.model_orthogonal = r.read_u8() == 1
        w.model_unk = r.read_u16()
        # Build-243 OSRS invariant: when width_mode != 0, both model frame overrides are serialized
        if width_mode != 0:
            w.model_width_override = r.read_u16()
            w.model_height_override = r.read_u16()
        elif height_mode != 0:
            w.model_height_override = r.read_u16()
    elif wtype == 4:
        fid = r.read_u16()
        w.font_id = -1 if fid == 0xFFFF else fid
        w.text = r.read_string()
        w.line_height = r.read_u8()
        w.x_text_align = r.read_u8()
        w.y_text_align = r.read_u8()
        w.text_shadowed = r.read_u8() == 1
        w.color = r.read_s32()
    elif wtype == 3:
        w.color = r.read_s32()
        w.filled = r.read_u8() == 1
        w.opacity = r.read_u8()
    elif wtype == 9:
        w.line_width = r.read_u8()
        w.color = r.read_s32()
        w.line_direction = r.read_u8() == 1

    w.click_mask = r.read_u24()
    w.data_text = r.read_string()
    action_count = r.read_u8()
    w.actions = tuple(r.read_string() for _ in range(action_count))
    w.drag_dead_zone = r.read_u8()
    w.drag_dead_time = r.read_u8()
    w.drag_render = r.read_u8() == 1
    w.target_verb = r.read_string()

    # Standard 18 If3 CS2 hook arrays
    for field_name in IF3_HOOK_FIELDS:
        setattr(w, field_name, _read_hook(r))

    # Transmit trigger ID lists
    w.var_transmit_triggers = _read_triggers(r)
    w.inv_transmit_triggers = _read_triggers(r)
    w.stat_transmit_triggers = _read_triggers(r)

    # Optional extended trailing hooks if present (e.g., on_sub_change, on_key)
    if r.remaining > 0:
        w.on_sub_change = _read_hook(r)
    if r.remaining > 0:
        w.on_key = _read_hook(r)

    if r.remaining != 0:
        raise InterfaceFormatError(
            f"Trailing {r.remaining} unread bytes in If3 widget ({interface_id}:{child_id}, type={wtype})"
        )
    return w


def decode_if1_widget(data: bytes, interface_id: int, child_id: int) -> WidgetConfig:
    """Decode a legacy OSRS If1 widget (leading byte != 0xFF, build 243 compatible)."""
    if not data or data[0] == 0xFF:
        raise InterfaceFormatError("If1 widget must not start with 0xFF marker")

    r = ByteReader(data)
    wtype = r.read_u8()
    action_type = r.read_u8()
    ctype = r.read_u16()
    raw_x = r.read_s16()
    raw_y = r.read_s16()
    raw_w = r.read_u16()
    raw_h = r.read_u16()
    opacity = r.read_u8()
    parent_raw = r.read_u16()
    parent_id = -1 if parent_raw == 0xFFFF else pack_widget_id(interface_id, parent_raw)
    redirect_raw = r.read_u16()
    redirect_id = -1 if redirect_raw == 0xFFFF else redirect_raw

    cond_count = r.read_u8()
    comparisons: List[Tuple[int, int]] = []
    for _ in range(cond_count):
        comparisons.append((r.read_u8(), r.read_u16()))

    cs1_count = r.read_u8()
    cs1_scripts: List[Tuple[int, ...]] = []
    for _ in range(cs1_count):
        slen = r.read_u16()
        cs1_scripts.append(tuple(r.read_u16() for _ in range(slen)))

    w = WidgetConfig(
        interface_id=interface_id,
        child_id=child_id,
        packed_id=pack_widget_id(interface_id, child_id),
        is_if3=False,
        widget_type=wtype,
        content_type=ctype,
        parent_id=parent_id,
        x=raw_x,
        y=raw_y,
        width=raw_w,
        height=raw_h,
        opacity=opacity,
        action_type=action_type,
        mouse_over_redirect=redirect_id,
        cs1_comparisons=tuple(comparisons),
        cs1_scripts=tuple(cs1_scripts),
    )

    if wtype == 0:
        w.scroll_height = r.read_u16()
        w.hidden = r.read_u8() == 1

    if wtype == 1:
        w.if1_type1_unk = (r.read_u16(), r.read_u8())

    if wtype == 2:
        w.if1_inv_flags = tuple(r.read_u8() for _ in range(6))
        inv_sprites: List[Tuple[int, int, int, int]] = []
        for slot in range(20):
            if r.read_u8() == 1:
                sx = r.read_s16()
                sy = r.read_s16()
                sid = r.read_s32()
                inv_sprites.append((slot, sx, sy, sid))
        w.if1_inv_sprites = tuple(inv_sprites)
        w.if1_inv_actions = tuple(r.read_string() for _ in range(5))
        w.actions = tuple(a for a in w.if1_inv_actions if a)

    if wtype == 3:
        w.filled = r.read_u8() == 1

    if wtype in (1, 4):
        w.x_text_align = r.read_u8()
        w.font_id = r.read_s32()
        w.text_shadowed = r.read_u8() == 1

    if wtype == 4:
        w.text = r.read_string()
        w.text_active = r.read_string()

    if wtype in (1, 3, 4):
        w.color = r.read_s32()

    if wtype in (3, 4):
        w.color_active = r.read_s32()
        w.mouse_over_color = r.read_s32()
        w.mouse_over_color_active = r.read_s32()

    if wtype == 5:
        w.sprite_id = r.read_s32()
        w.sprite_id_active = r.read_s32()

    if wtype == 6:
        w.model_type = 1
        w.model_id = r.read_s32()
        w.model_id_active = r.read_s32()
        a1 = r.read_u16()
        a2 = r.read_u16()
        w.sequence_id = -1 if a1 == 0xFFFF else a1
        w.sequence_id_active = -1 if a2 == 0xFFFF else a2
        w.model_zoom = r.read_u16()
        w.model_angle_x = r.read_u16()
        w.model_angle_y = r.read_u16()

    if wtype == 7:
        w.x_text_align = r.read_u8()
        w.font_id = r.read_s32()
        w.text_shadowed = r.read_u8() == 1
        w.color = r.read_s32()
        pad_x = r.read_s16()
        pad_y = r.read_s16()
        is_inv = r.read_u8()
        w.if1_inv_flags = (pad_x, pad_y, is_inv)
        w.if1_inv_actions = tuple(r.read_string() for _ in range(5))
        w.actions = tuple(a for a in w.if1_inv_actions if a)

    if wtype == 8:
        w.text = r.read_string()

    if action_type == 2 or wtype == 2:
        w.spell_action_name = r.read_string()
        w.spell_name = r.read_string()
        w.spell_flags = r.read_u16()

    if action_type in (1, 4, 5, 6):
        w.tooltip = r.read_string()

    if r.remaining != 0:
        raise InterfaceFormatError(
            f"Trailing {r.remaining} unread bytes in If1 widget ({interface_id}:{child_id}, type={wtype})"
        )
    return w


def decode_widget(data: bytes, interface_id: int, child_id: int) -> WidgetConfig:
    """Decode either an If3 or If1 widget binary payload."""
    if not data:
        raise InterfaceFormatError(f"Empty widget payload ({interface_id}:{child_id})")
    if data[0] == 0xFF:
        return decode_if3_widget(data, interface_id, child_id)
    return decode_if1_widget(data, interface_id, child_id)


def decode_interface_group(
    group_payload: bytes,
    interface_id: int,
    file_ids: Sequence[int],
) -> List[WidgetConfig]:
    """Split a decompressed Archive 3 JS5 group payload and decode all child widgets."""
    files = split_js5_group_files(group_payload, file_ids)
    return [decode_widget(files[fid], interface_id, fid) for fid in file_ids]


# ---------------------------------------------------------------------------
# Synthetic Encoders (for clean-room offline round-trip tests)
# ---------------------------------------------------------------------------


def encode_if3_widget(w: WidgetConfig) -> bytes:
    """Encode a WidgetConfig as a modern If3 binary payload."""
    out = bytearray()
    out.append(0xFF)
    out.append(w.widget_type & 0xFF)
    out.extend(struct.pack(">Hhh", w.content_type & 0xFFFF, w.x, w.y))
    out.extend(struct.pack(">H", w.width & 0xFFFF))
    if w.widget_type == 9:
        out.extend(struct.pack(">h", w.height))
    else:
        out.extend(struct.pack(">H", w.height & 0xFFFF))
    out.extend(struct.pack(">bbbb", w.width_mode, w.height_mode, w.x_mode, w.y_mode))
    parent_child = 0xFFFF if w.parent_id < 0 else (w.parent_id & 0xFFFF)
    out.extend(struct.pack(">HB", parent_child, 1 if w.hidden else 0))

    if w.widget_type == 0:
        out.extend(
            struct.pack(">HHB", w.scroll_width & 0xFFFF, w.scroll_height & 0xFFFF, 1 if w.no_click_through else 0)
        )
    elif w.widget_type == 5:
        out.extend(
            struct.pack(
                ">iHBBBiBB",
                w.sprite_id,
                w.sprite_angle & 0xFFFF,
                1 if w.sprite_tiling else 0,
                w.opacity & 0xFF,
                w.outline & 0xFF,
                w.sprite_shadow,
                1 if w.vflip else 0,
                1 if w.hflip else 0,
            )
        )
    elif w.widget_type == 6:
        seq = 0xFFFF if w.sequence_id < 0 else (w.sequence_id & 0xFFFF)
        out.extend(
            struct.pack(
                ">ihhHHHHHBH",
                w.model_id,
                w.model_offset_x,
                w.model_offset_y,
                w.model_angle_x & 0xFFFF,
                w.model_angle_y & 0xFFFF,
                w.model_angle_z & 0xFFFF,
                w.model_zoom & 0xFFFF,
                seq,
                1 if w.model_orthogonal else 0,
                w.model_unk & 0xFFFF,
            )
        )
        if w.width_mode != 0:
            out.extend(struct.pack(">HH", w.model_width_override & 0xFFFF, w.model_height_override & 0xFFFF))
        elif w.height_mode != 0:
            out.extend(struct.pack(">H", w.model_height_override & 0xFFFF))
    elif w.widget_type == 4:
        fid = 0xFFFF if w.font_id < 0 else (w.font_id & 0xFFFF)
        out.extend(struct.pack(">H", fid))
        _write_str(out, w.text)
        out.extend(
            struct.pack(
                ">BBBBi",
                w.line_height & 0xFF,
                w.x_text_align & 0xFF,
                w.y_text_align & 0xFF,
                1 if w.text_shadowed else 0,
                w.color,
            )
        )
    elif w.widget_type == 3:
        out.extend(struct.pack(">iBB", w.color, 1 if w.filled else 0, w.opacity & 0xFF))
    elif w.widget_type == 9:
        out.extend(struct.pack(">BiB", w.line_width & 0xFF, w.color, 1 if w.line_direction else 0))

    cm = w.click_mask & 0xFFFFFF
    out.extend(bytes(((cm >> 16) & 0xFF, (cm >> 8) & 0xFF, cm & 0xFF)))
    _write_str(out, w.data_text)
    out.append(len(w.actions) & 0xFF)
    for act in w.actions:
        _write_str(out, act)
    out.extend(struct.pack(">BBB", w.drag_dead_zone & 0xFF, w.drag_dead_time & 0xFF, 1 if w.drag_render else 0))
    _write_str(out, w.target_verb)

    for field_name in IF3_HOOK_FIELDS:
        _write_hook(out, getattr(w, field_name))

    _write_triggers(out, w.var_transmit_triggers)
    _write_triggers(out, w.inv_transmit_triggers)
    _write_triggers(out, w.stat_transmit_triggers)

    if w.on_sub_change is not None or w.on_key is not None:
        _write_hook(out, w.on_sub_change)
        if w.on_key is not None:
            _write_hook(out, w.on_key)

    return bytes(out)


def encode_if1_widget(w: WidgetConfig) -> bytes:
    """Encode a WidgetConfig as a legacy If1 binary payload."""
    if w.widget_type == 0xFF:
        raise InterfaceFormatError("If1 widget_type cannot be 0xFF")
    out = bytearray()
    parent_child = 0xFFFF if w.parent_id < 0 else (w.parent_id & 0xFFFF)
    redirect = 0xFFFF if w.mouse_over_redirect < 0 else (w.mouse_over_redirect & 0xFFFF)
    out.extend(
        struct.pack(
            ">BBHhhHHBHH",
            w.widget_type & 0xFF,
            w.action_type & 0xFF,
            w.content_type & 0xFFFF,
            w.x,
            w.y,
            w.width & 0xFFFF,
            w.height & 0xFFFF,
            w.opacity & 0xFF,
            parent_child,
            redirect,
        )
    )
    out.append(len(w.cs1_comparisons) & 0xFF)
    for op, val in w.cs1_comparisons:
        out.extend(struct.pack(">BH", op & 0xFF, val & 0xFFFF))

    out.append(len(w.cs1_scripts) & 0xFF)
    for script in w.cs1_scripts:
        out.extend(struct.pack(">H", len(script) & 0xFFFF))
        for word in script:
            out.extend(struct.pack(">H", word & 0xFFFF))

    if w.widget_type == 0:
        out.extend(struct.pack(">HB", w.scroll_height & 0xFFFF, 1 if w.hidden else 0))

    if w.widget_type == 1:
        out.extend(struct.pack(">HB", w.if1_type1_unk[0] & 0xFFFF, w.if1_type1_unk[1] & 0xFF))

    if w.widget_type == 2:
        flags = list(w.if1_inv_flags) + [0] * max(0, 6 - len(w.if1_inv_flags))
        out.extend(bytes(f & 0xFF for f in flags[:6]))
        sprite_map = {slot: (sx, sy, sid) for slot, sx, sy, sid in w.if1_inv_sprites}
        for slot in range(20):
            if slot in sprite_map:
                sx, sy, sid = sprite_map[slot]
                out.extend(struct.pack(">Bhhi", 1, sx, sy, sid))
            else:
                out.append(0)
        acts = list(w.if1_inv_actions) + [""] * max(0, 5 - len(w.if1_inv_actions))
        for a in acts[:5]:
            _write_str(out, a)

    if w.widget_type == 3:
        out.append(1 if w.filled else 0)

    if w.widget_type in (1, 4):
        out.extend(struct.pack(">BiB", w.x_text_align & 0xFF, w.font_id, 1 if w.text_shadowed else 0))

    if w.widget_type == 4:
        _write_str(out, w.text)
        _write_str(out, w.text_active)

    if w.widget_type in (1, 3, 4):
        out.extend(struct.pack(">i", w.color))

    if w.widget_type in (3, 4):
        out.extend(struct.pack(">iii", w.color_active, w.mouse_over_color, w.mouse_over_color_active))

    if w.widget_type == 5:
        out.extend(struct.pack(">ii", w.sprite_id, w.sprite_id_active))

    if w.widget_type == 6:
        a1 = 0xFFFF if w.sequence_id < 0 else (w.sequence_id & 0xFFFF)
        a2 = 0xFFFF if w.sequence_id_active < 0 else (w.sequence_id_active & 0xFFFF)
        out.extend(
            struct.pack(
                ">iiHHHHH",
                w.model_id,
                w.model_id_active,
                a1,
                a2,
                w.model_zoom & 0xFFFF,
                w.model_angle_x & 0xFFFF,
                w.model_angle_y & 0xFFFF,
            )
        )

    if w.widget_type == 7:
        px = w.if1_inv_flags[0] if len(w.if1_inv_flags) > 0 else 0
        py = w.if1_inv_flags[1] if len(w.if1_inv_flags) > 1 else 0
        is_inv = w.if1_inv_flags[2] if len(w.if1_inv_flags) > 2 else 0
        out.extend(
            struct.pack(
                ">BiBihhB",
                w.x_text_align & 0xFF,
                w.font_id,
                1 if w.text_shadowed else 0,
                w.color,
                px,
                py,
                is_inv & 0xFF,
            )
        )
        acts = list(w.if1_inv_actions) + [""] * max(0, 5 - len(w.if1_inv_actions))
        for a in acts[:5]:
            _write_str(out, a)

    if w.widget_type == 8:
        _write_str(out, w.text)

    if w.action_type == 2 or w.widget_type == 2:
        _write_str(out, w.spell_action_name)
        _write_str(out, w.spell_name)
        out.extend(struct.pack(">H", w.spell_flags & 0xFFFF))

    if w.action_type in (1, 4, 5, 6):
        _write_str(out, w.tooltip)

    return bytes(out)


def encode_widget(w: WidgetConfig) -> bytes:
    """Encode a WidgetConfig using either If3 or If1 format based on w.is_if3."""
    return encode_if3_widget(w) if w.is_if3 else encode_if1_widget(w)


# ---------------------------------------------------------------------------
# CS2 Hook Cross-Linking Helper
# ---------------------------------------------------------------------------


def extract_widget_cs2_links(
    widgets: Iterable[WidgetConfig],
) -> List[Tuple[int, str, int, Tuple[int, ...]]]:
    """Extract all Archive 3 widget -> Archive 12 CS2 script hook links.

    Returns a list of `(packed_id, hook_name, script_id, triggers)` tuples where:
      - `packed_id`: `(interface_id << 16) | child_id`
      - `hook_name`: e.g. `"on_load"`, `"on_var_transmit"`, `"on_op"`, ...
      - `script_id`: first integer argument of the hook (Archive 12 CS2 script ID)
      - `triggers`: tuple of trigger IDs (`var_transmit_triggers`, `inv_transmit_triggers`,
        or `stat_transmit_triggers` for transmit hooks; `()` for all other hooks)
    """
    links: List[Tuple[int, str, int, Tuple[int, ...]]] = []
    for w in widgets:
        for hook_name in ALL_HOOK_FIELDS:
            args = getattr(w, hook_name, None)
            if not args:
                continue
            first = args[0]
            if not isinstance(first, int):
                continue
            if hook_name == "on_var_transmit":
                triggers = w.var_transmit_triggers
            elif hook_name == "on_inv_transmit":
                triggers = w.inv_transmit_triggers
            elif hook_name == "on_stat_transmit":
                triggers = w.stat_transmit_triggers
            else:
                triggers = ()
            links.append((w.packed_id, hook_name, first, triggers))
    return links


# ---------------------------------------------------------------------------
# Mock & Live Smoke Runners
# ---------------------------------------------------------------------------


def build_mock_widgets() -> List[WidgetConfig]:
    """Construct synthetic If3 + If1 widgets covering all major widget types & CS2 hooks."""
    w_layer = WidgetConfig(
        interface_id=900,
        child_id=0,
        packed_id=pack_widget_id(900, 0),
        is_if3=True,
        widget_type=0,
        content_type=0,
        parent_id=-1,
        x=0,
        y=0,
        width=512,
        height=334,
        width_mode=1,
        height_mode=1,
        x_mode=1,
        y_mode=1,
        hidden=False,
        scroll_width=512,
        scroll_height=600,
        no_click_through=True,
        click_mask=0x000002,
        on_load=(1001, -2147483645, "init"),
        on_var_transmit=(1002, -2147483645),
        on_inv_transmit=(1003, 93),
        on_stat_transmit=(1004, 0),
        var_transmit_triggers=(29, 62, 107),
        inv_transmit_triggers=(93,),
        stat_transmit_triggers=(0, 3),
    )
    w_rect = WidgetConfig(
        interface_id=900,
        child_id=1,
        packed_id=pack_widget_id(900, 1),
        is_if3=True,
        widget_type=3,
        parent_id=pack_widget_id(900, 0),
        x=10,
        y=10,
        width=200,
        height=30,
        color=0x3E3529,
        filled=True,
        opacity=64,
        on_click=(1005, 1),
    )
    w_text = WidgetConfig(
        interface_id=900,
        child_id=2,
        packed_id=pack_widget_id(900, 2),
        is_if3=True,
        widget_type=4,
        parent_id=pack_widget_id(900, 0),
        x=20,
        y=16,
        width=180,
        height=20,
        font_id=495,
        text="Synthetic HUD Label",
        line_height=14,
        x_text_align=1,
        y_text_align=1,
        text_shadowed=True,
        color=0xFF981F,
        click_mask=0x00001E,
        actions=("Inspect", "Toggle"),
        on_op=(1006, -2147483644, "toggle"),
        on_mouse_over=(1007, 1),
        on_mouse_leave=(1007, 0),
        on_timer=(1008,),
        on_scroll=(1009, -2147483641),
    )
    w_sprite = WidgetConfig(
        interface_id=900,
        child_id=3,
        packed_id=pack_widget_id(900, 3),
        is_if3=True,
        widget_type=5,
        parent_id=pack_widget_id(900, 0),
        x=220,
        y=10,
        width=32,
        height=32,
        sprite_id=297,
        sprite_angle=512,
        sprite_tiling=False,
        opacity=0,
        outline=1,
        sprite_shadow=0x333333,
        vflip=True,
        hflip=False,
        on_drag=(1010, -2147483645),
        on_drag_complete=(1011, -2147483645),
    )
    w_model = WidgetConfig(
        interface_id=900,
        child_id=4,
        packed_id=pack_widget_id(900, 4),
        is_if3=True,
        widget_type=6,
        parent_id=pack_widget_id(900, 0),
        x=260,
        y=10,
        width=64,
        height=64,
        width_mode=1,
        height_mode=0,
        model_id=13369,
        model_offset_x=-4,
        model_offset_y=8,
        model_angle_x=128,
        model_angle_y=256,
        model_angle_z=0,
        model_zoom=750,
        sequence_id=808,
        model_orthogonal=True,
        model_width_override=115,
        model_height_override=115,
    )
    w_line = WidgetConfig(
        interface_id=900,
        child_id=5,
        packed_id=pack_widget_id(900, 5),
        is_if3=True,
        widget_type=9,
        parent_id=pack_widget_id(900, 0),
        x=10,
        y=45,
        width=200,
        height=-12,
        line_width=2,
        color=0xFFFFFF,
        line_direction=True,
    )
    w_if1_text = WidgetConfig(
        interface_id=901,
        child_id=0,
        packed_id=pack_widget_id(901, 0),
        is_if3=False,
        widget_type=4,
        action_type=1,
        x=12,
        y=24,
        width=160,
        height=18,
        font_id=497,
        text="Legacy Text",
        text_active="Legacy Active",
        x_text_align=1,
        text_shadowed=True,
        color=0xFFFF00,
        color_active=0xFFFFFF,
        mouse_over_color=0x00FF00,
        mouse_over_color_active=0x00FFFF,
        tooltip="Continue",
    )
    w_if1_model = WidgetConfig(
        interface_id=901,
        child_id=1,
        packed_id=pack_widget_id(901, 1),
        is_if3=False,
        widget_type=6,
        x=180,
        y=24,
        width=32,
        height=32,
        model_id=4652,
        model_id_active=-1,
        sequence_id=591,
        sequence_id_active=-1,
        model_zoom=886,
        model_angle_x=416,
        model_angle_y=1023,
    )
    return [w_layer, w_rect, w_text, w_sprite, w_model, w_line, w_if1_text, w_if1_model]


def run_mock() -> Dict[str, Any]:
    """Run offline synthetic round-trip + JS5 group split/pack + CS2 hook extraction."""
    widgets = build_mock_widgets()
    by_iface: Dict[int, List[WidgetConfig]] = collections.defaultdict(list)
    for w in widgets:
        by_iface[w.interface_id].append(w)

    decoded_all: List[WidgetConfig] = []
    for iface_id, group_widgets in sorted(by_iface.items()):
        packed_files = [(w.child_id, encode_widget(w)) for w in group_widgets]
        group_payload = pack_js5_group_files(packed_files)
        file_ids = [w.child_id for w in group_widgets]
        roundtripped = decode_interface_group(group_payload, iface_id, file_ids)
        assert roundtripped == group_widgets, f"Round-trip mismatch on interface {iface_id}"
        decoded_all.extend(roundtripped)

    links = extract_widget_cs2_links(decoded_all)
    distinct_scripts = sorted({sid for _, _, sid, _ in links})
    hook_counts = dict(collections.Counter(h for _, h, _, _ in links))
    return {
        "mode": "mock",
        "interfaces_decoded": len(by_iface),
        "widgets_decoded": len(decoded_all),
        "if3_count": sum(1 for w in decoded_all if w.is_if3),
        "if1_count": sum(1 for w in decoded_all if not w.is_if3),
        "errors": 0,
        "cs2_hooks_total": len(links),
        "distinct_cs2_scripts": len(distinct_scripts),
        "hook_counts": hook_counts,
    }


def _find_or_extract_disk_dir(cache_id: int, cache_dir: Optional[Path] = None) -> Optional[Path]:
    base = Path(cache_dir) if cache_dir is not None else (DEFAULT_RUN_DIR / f"cache_{cache_id}")
    for candidate in (base, base / "disk"):
        idx3 = candidate / "main_file_cache.idx3"
        idx255 = candidate / "main_file_cache.idx255"
        dat2 = candidate / "main_file_cache.dat2"
        if dat2.is_file() and idx3.is_file() and idx255.is_file():
            return candidate
    disk_dir = base / "disk"
    idx3 = disk_dir / "main_file_cache.idx3"
    idx255 = disk_dir / "main_file_cache.idx255"
    dat2 = disk_dir / "main_file_cache.dat2"
    zip_path = base / "disk.zip"
    if zip_path.is_file() and zip_path.stat().st_size > 0:
        extract_disk_zip(zip_path, disk_dir, archives=[ARCHIVE_INTERFACES, 255])
        if dat2.is_file() and idx3.is_file() and idx255.is_file():
            return disk_dir
    return None


def run_smoke(
    cache_id: int = DEFAULT_CACHE_ID,
    cache_dir: Optional[Path] = None,
    interface_ids: Optional[Sequence[int]] = None,
    http_only: bool = False,
) -> Dict[str, Any]:
    """Decode live Archive 3 interfaces from OpenRS2 cache and return sanitized stats."""
    disk_dir = None if http_only else _find_or_extract_disk_dir(cache_id, cache_dir)
    source_mode = "disk_store" if disk_dir is not None else "http"

    if3_count = 0
    if1_count = 0
    errors = 0
    error_samples: List[str] = []
    widget_type_hist: collections.Counter[str] = collections.Counter()
    hook_hist: collections.Counter[str] = collections.Counter()
    distinct_scripts: set[int] = set()
    var_triggers: set[int] = set()
    inv_triggers: set[int] = set()
    stat_triggers: set[int] = set()
    total_hooks = 0
    interfaces_decoded = 0
    key_interfaces: Dict[str, Dict[str, int]] = {}
    key_set = set(DEFAULT_SMOKE_INTERFACES)

    if disk_dir is not None:
        with DiskStoreReader(disk_dir) as ds:
            raw_rt = ds.read_group(255, ARCHIVE_INTERFACES)
            if raw_rt is None:
                raise InterfaceFormatError("Missing Index 255/3 reference table in disk store")
            rt = decode_full_reference_table(decode_js5_container(raw_rt).payload)
            target_gids = (
                [gid for gid in interface_ids if gid in rt.groups]
                if interface_ids is not None
                else sorted(rt.groups.keys())
            )
            for gid in target_gids:
                entry = rt.groups[gid]
                raw = ds.read_group(ARCHIVE_INTERFACES, gid)
                if raw is None:
                    continue
                try:
                    payload = decode_js5_container(raw).payload
                    widgets = decode_interface_group(payload, gid, entry.file_ids)
                except Exception as exc:  # pragma: no cover
                    errors += 1
                    if len(error_samples) < 5:
                        error_samples.append(f"iface={gid}: {type(exc).__name__}: {exc}")
                    continue
                interfaces_decoded += 1
                links = extract_widget_cs2_links(widgets)
                for w in widgets:
                    if w.is_if3:
                        if3_count += 1
                    else:
                        if1_count += 1
                    widget_type_hist[w.widget_type_name] += 1
                    var_triggers.update(w.var_transmit_triggers)
                    inv_triggers.update(w.inv_transmit_triggers)
                    stat_triggers.update(w.stat_transmit_triggers)
                for _, hname, sid, _ in links:
                    total_hooks += 1
                    hook_hist[hname] += 1
                    distinct_scripts.add(sid)
                if gid in key_set:
                    key_interfaces[str(gid)] = {
                        "widgets": len(widgets),
                        "cs2_hooks": len(links),
                        "distinct_scripts": len({sid for _, _, sid, _ in links}),
                    }
            ref_rev = rt.revision
            ref_groups = len(rt.groups)
    else:
        client = OpenRS2Client(cache_id=cache_id, cache_dir=cache_dir)
        rt = client.fetch_reference_table(ARCHIVE_INTERFACES)
        target_gids = (
            [gid for gid in interface_ids if gid in rt.groups]
            if interface_ids is not None
            else [gid for gid in DEFAULT_SMOKE_INTERFACES if gid in rt.groups]
        )
        for gid in target_gids:
            entry = rt.groups[gid]
            raw = client.fetch_group(ARCHIVE_INTERFACES, gid)
            try:
                payload = decode_js5_container(raw).payload
                widgets = decode_interface_group(payload, gid, entry.file_ids)
            except Exception as exc:  # pragma: no cover
                errors += 1
                if len(error_samples) < 5:
                    error_samples.append(f"iface={gid}: {type(exc).__name__}: {exc}")
                continue
            interfaces_decoded += 1
            links = extract_widget_cs2_links(widgets)
            for w in widgets:
                if w.is_if3:
                    if3_count += 1
                else:
                    if1_count += 1
                widget_type_hist[w.widget_type_name] += 1
                var_triggers.update(w.var_transmit_triggers)
                inv_triggers.update(w.inv_transmit_triggers)
                stat_triggers.update(w.stat_transmit_triggers)
            for _, hname, sid, _ in links:
                total_hooks += 1
                hook_hist[hname] += 1
                distinct_scripts.add(sid)
            if gid in key_set:
                key_interfaces[str(gid)] = {
                    "widgets": len(widgets),
                    "cs2_hooks": len(links),
                    "distinct_scripts": len({sid for _, _, sid, _ in links}),
                }
        ref_rev = rt.revision
        ref_groups = len(rt.groups)

    summary: Dict[str, Any] = {
        "mode": "smoke",
        "source": source_mode,
        "cache_id": cache_id,
        "archive_id": ARCHIVE_INTERFACES,
        "ref_table_revision": ref_rev,
        "ref_table_groups": ref_groups,
        "interfaces_decoded": interfaces_decoded,
        "widgets_decoded": if3_count + if1_count,
        "if3_count": if3_count,
        "if1_count": if1_count,
        "errors": errors,
        "widget_types": dict(sorted(widget_type_hist.items())),
        "cs2_hooks_total": total_hooks,
        "distinct_cs2_scripts": len(distinct_scripts),
        "distinct_var_triggers": len(var_triggers),
        "distinct_inv_triggers": len(inv_triggers),
        "distinct_stat_triggers": len(stat_triggers),
        "hook_counts": dict(hook_hist.most_common()),
        "key_interfaces": key_interfaces,
    }
    if error_samples:
        summary["error_samples"] = error_samples
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean-room OSRS Archive 3 (Interfaces / IfType Widgets) decoder."
    )
    parser.add_argument("--mock", action="store_true", help="Run offline synthetic round-trip check (default)")
    parser.add_argument("--smoke", action="store_true", help="Decode live OpenRS2 Archive 3 interfaces")
    parser.add_argument("--cache-id", type=int, default=DEFAULT_CACHE_ID, help="OpenRS2 cache ID (default: 2777)")
    parser.add_argument(
        "--openrs2",
        "--cache-dir",
        dest="cache_dir",
        type=Path,
        default=None,
        help="Optional local OpenRS2 disk store directory (e.g. /tmp/openrs2-cache)",
    )
    parser.add_argument("--http-only", action="store_true", help="Force HTTP fetch instead of local disk store")
    parser.add_argument(
        "--interfaces",
        type=str,
        default=None,
        help="Optional comma-separated interface group IDs to decode in --smoke mode",
    )
    args = parser.parse_args(argv)

    if not args.mock and not args.smoke and args.cache_dir is None:
        args.mock = True

    if args.mock:
        res = run_mock()
        print(json.dumps(res, indent=2, sort_keys=False))
        return 0 if res["errors"] == 0 else 1

    iface_ids: Optional[List[int]] = None
    if args.interfaces:
        iface_ids = [int(x.strip()) for x in args.interfaces.split(",") if x.strip()]

    res = run_smoke(
        cache_id=args.cache_id,
        cache_dir=args.cache_dir,
        interface_ids=iface_ids,
        http_only=args.http_only,
    )
    print(json.dumps(res, indent=2, sort_keys=False))
    return 0 if res["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
