#!/usr/bin/env python3
"""Clean-room OSRS Archive 7 (3D Models) binary decoder, encoder & OBJ exporter.

Pure Python 3 stdlib only. Supports all four OSRS Archive 7 container formats:
  - legacy      (18-byte footer, no trailing magic)
  - new_v1      (23-byte footer, trailing 0xFF 0xFF)
  - extended_v2 (23-byte footer, trailing 0xFF 0xFE, build 210+/243)
  - skeletal_v3 (26-byte footer, trailing 0xFF 0xFD, build 220+/243 Maya skeletal)

Usage:
    python3 model_decoder.py --mock
    python3 model_decoder.py --smoke --cache-id 2777
    python3 model_decoder.py --smoke --cache-id 2777 --limit 0   # full 63k scan
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from . import openrs2_io
except ImportError:
    _THIS_DIR = str(Path(__file__).resolve().parent)
    if _THIS_DIR not in sys.path:
        sys.path.insert(0, _THIS_DIR)
    import openrs2_io  # type: ignore[no-redef]

DiskStoreReader = openrs2_io.DiskStoreReader
OpenRS2Client = openrs2_io.OpenRS2Client
DEFAULT_CACHE_ID = openrs2_io.DEFAULT_CACHE_ID
DEFAULT_RUN_DIR = openrs2_io.DEFAULT_RUN_DIR
decode_full_reference_table = openrs2_io.decode_full_reference_table
decode_js5_container = openrs2_io.decode_js5_container
extract_disk_zip = openrs2_io.extract_disk_zip

# ---------------------------------------------------------------------------
# Constants & Errors
# ---------------------------------------------------------------------------

ARCHIVE_MODELS = 7
DEFAULT_SMOKE_LIMIT = 2000
DEFAULT_HTTP_SMOKE_MODELS: Tuple[int, ...] = (0, 6, 151, 158, 281, 500, 1052, 1156, 3854, 10466)

FORMAT_LEGACY = "legacy"
FORMAT_NEW_V1 = "new_v1"
FORMAT_EXTENDED_V2 = "extended_v2"
FORMAT_SKELETAL_V3 = "skeletal_v3"


class ModelFormatError(ValueError):
    """Raised when an Archive 7 3D model binary stream is malformed."""


# ---------------------------------------------------------------------------
# Color Conversion (16-bit Jagex HSL -> 24-bit RGB)
# ---------------------------------------------------------------------------


def jagex_hsl_to_rgb(hsl: int, brightness: float = 0.8) -> Tuple[int, int, int]:
    """Convert OSRS 16-bit packed HSL (`6b hue | 3b sat | 7b lum`) to `(r, g, b)` 0..255."""
    hsl &= 0xFFFF
    hue = ((hsl >> 10) & 0x3F) / 64.0 + 0.0078125
    sat = ((hsl >> 7) & 0x07) / 8.0 + 0.0625
    lum = (hsl & 0x7F) / 128.0

    r = lum
    g = lum
    b = lum
    if sat != 0.0:
        q = lum * (1.0 + sat) if lum < 0.5 else (lum + sat - lum * sat)
        p = 2.0 * lum - q

        def _hue_to_channel(t: float) -> float:
            if t < 0.0:
                t += 1.0
            elif t > 1.0:
                t -= 1.0
            if 6.0 * t < 1.0:
                return p + (q - p) * 6.0 * t
            if 2.0 * t < 1.0:
                return q
            if 3.0 * t < 2.0:
                return p + (q - p) * (2.0 / 3.0 - t) * 6.0
            return p

        r = _hue_to_channel(hue + 1.0 / 3.0)
        g = _hue_to_channel(hue)
        b = _hue_to_channel(hue - 1.0 / 3.0)

    def _gamma(c: float) -> int:
        c = max(0.0, min(1.0, c))
        if brightness != 1.0:
            c = c ** brightness
        return max(0, min(255, int(c * 256.0)))

    return (_gamma(r), _gamma(g), _gamma(b))


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ModelBounds:
    """Axis-aligned bounding box of model vertices."""

    min_x: int
    min_y: int
    min_z: int
    max_x: int
    max_y: int
    max_z: int

    def to_dict(self) -> Dict[str, int]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class ModelData:
    """Decoded OSRS Archive 7 3D mesh."""

    model_id: int
    format_version: str
    vertex_count: int
    face_count: int
    tex_face_count: int
    vertices: List[Tuple[int, int, int]]
    faces: List[Tuple[int, int, int]]
    face_colors: List[int]
    face_alphas: Optional[List[int]] = None
    face_priorities: Optional[List[int]] = None
    global_priority: int = 0
    face_render_types: Optional[List[int]] = None
    vertex_labels: Optional[List[int]] = None
    face_labels: Optional[List[int]] = None
    face_textures: Optional[List[int]] = None
    face_bias: Optional[List[int]] = None
    has_skeletal: bool = False
    bounds: ModelBounds = dataclasses.field(
        default_factory=lambda: ModelBounds(0, 0, 0, 0, 0, 0)
    )

    def to_wavefront_obj(
        self,
        object_name: Optional[str] = None,
        flip_y: bool = False,
        include_vertex_colors: bool = False,
    ) -> str:
        """Export mesh geometry to clean-room Wavefront OBJ text.

        Parameters:
          - `object_name`: optional `o <name>` header (defaults to `model_<id>`)
          - `flip_y`: negate Y coordinates for +Y-up 3D viewers (OSRS uses +Y-down)
          - `include_vertex_colors`: emit per-face average RGB on `v` lines (OBJ extension)
        """
        name = object_name or f"model_{self.model_id}"
        lines: List[str] = [
            f"# Clean-room Wavefront OBJ export ({self.format_version})",
            f"o {name}",
        ]

        v_rgb: Optional[List[Tuple[float, float, float]]] = None
        if include_vertex_colors and self.vertices and self.faces:
            acc = [[0.0, 0.0, 0.0, 0] for _ in range(len(self.vertices))]
            for fi, (a, b, c) in enumerate(self.faces):
                r, g, bl = jagex_hsl_to_rgb(self.face_colors[fi])
                for vi in (a, b, c):
                    if 0 <= vi < len(acc):
                        acc[vi][0] += r / 255.0
                        acc[vi][1] += g / 255.0
                        acc[vi][2] += bl / 255.0
                        acc[vi][3] += 1
            v_rgb = [
                (
                    (row[0] / row[3], row[1] / row[3], row[2] / row[3])
                    if row[3] > 0
                    else (1.0, 1.0, 1.0)
                )
                for row in acc
            ]

        for idx, (x, y, z) in enumerate(self.vertices):
            vy = -y if flip_y else y
            if v_rgb is not None:
                cr, cg, cb = v_rgb[idx]
                lines.append(f"v {x} {vy} {z} {cr:.4f} {cg:.4f} {cb:.4f}")
            else:
                lines.append(f"v {x} {vy} {z}")

        for a, b, c in self.faces:
            lines.append(f"f {a + 1} {b + 1} {c + 1}")

        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Smart-Int Stream Primitives
# ---------------------------------------------------------------------------


def _read_s_smart(buf: bytes, pos: int, end: int) -> Tuple[int, int]:
    if pos >= end:
        raise ModelFormatError(f"Unexpected EOF reading signed smart at pos={pos}, end={end}")
    b = buf[pos]
    if b < 128:
        return b - 64, pos + 1
    if pos + 2 > end:
        raise ModelFormatError(f"Truncated 2-byte signed smart at pos={pos}, end={end}")
    return struct.unpack_from(">H", buf, pos)[0] - 49152, pos + 2


def _write_s_smart(out: bytearray, val: int) -> None:
    if -64 <= val <= 63:
        out.append((val + 64) & 0xFF)
    elif -16384 <= val <= 16383:
        out.extend(struct.pack(">H", (val + 49152) & 0xFFFF))
    else:
        raise ModelFormatError(f"Signed smart delta out of range [-16384, 16383]: {val}")


def _compute_bounds(vertices: Sequence[Tuple[int, int, int]]) -> ModelBounds:
    if not vertices:
        return ModelBounds(0, 0, 0, 0, 0, 0)
    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    zs = [v[2] for v in vertices]
    return ModelBounds(min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def _decode_vertices(
    buf: bytes,
    vc: int,
    vf_off: int,
    vx_off: int,
    x_len: int,
    vy_off: int,
    y_len: int,
    vz_off: int,
    z_len: int,
) -> List[Tuple[int, int, int]]:
    xp, x_end = vx_off, vx_off + x_len
    yp, y_end = vy_off, vy_off + y_len
    zp, z_end = vz_off, vz_off + z_len
    vx = vy = vz = 0
    verts: List[Tuple[int, int, int]] = []
    for i in range(vc):
        flags = buf[vf_off + i]
        if flags & 0x01:
            dx, xp = _read_s_smart(buf, xp, x_end)
            vx += dx
        if flags & 0x02:
            dy, yp = _read_s_smart(buf, yp, y_end)
            vy += dy
        if flags & 0x04:
            dz, zp = _read_s_smart(buf, zp, z_end)
            vz += dz
        verts.append((vx, vy, vz))
    if xp != x_end or yp != y_end or zp != z_end:
        raise ModelFormatError(
            f"Vertex delta length mismatch: dx={xp - x_end}, dy={yp - y_end}, dz={zp - z_end}"
        )
    return verts


def _decode_faces(
    buf: bytes,
    vc: int,
    fc: int,
    fct_off: int,
    fidx_off: int,
    fidx_len: int,
) -> List[Tuple[int, int, int]]:
    fp = fidx_off
    f_end = fidx_off + fidx_len
    v1 = v2 = v3 = 0
    faces: List[Tuple[int, int, int]] = []
    for i in range(fc):
        ft = buf[fct_off + i]
        if ft == 1:
            delta, fp = _read_s_smart(buf, fp, f_end)
            v1 = delta + v3
            delta, fp = _read_s_smart(buf, fp, f_end)
            v2 = delta + v1
            delta, fp = _read_s_smart(buf, fp, f_end)
            v3 = delta + v2
        elif ft == 2:
            v2 = v3
            delta, fp = _read_s_smart(buf, fp, f_end)
            v3 = delta + v3
        elif ft == 3:
            v1 = v3
            delta, fp = _read_s_smart(buf, fp, f_end)
            v3 = delta + v3
        elif ft == 4:
            v1, v2 = v2, v1
            delta, fp = _read_s_smart(buf, fp, f_end)
            v3 = delta + v3
        else:
            raise ModelFormatError(f"Invalid face compression type {ft} at face {i}")
        if vc > 0 and not (0 <= v1 < vc and 0 <= v2 < vc and 0 <= v3 < vc):
            raise ModelFormatError(
                f"Face {i} vertex index out of range ({v1}, {v2}, {v3}) for vc={vc}"
            )
        faces.append((v1, v2, v3))
    if fp != f_end:
        raise ModelFormatError(f"Face index stream mismatch: delta={fp - f_end}")
    return faces


def _tex_face_section_bytes(tex_render_types: bytes) -> int:
    total = 0
    for b in tex_render_types:
        t = b & 0x03
        if t == 0:
            total += 6
        elif t == 2:
            total += 19
        else:
            # Type 1 (planar) and type 3 (spherical): 6B triangle + 11B mapping params
            total += 17
    return total


# ---------------------------------------------------------------------------
# Format-Specific Decoders
# ---------------------------------------------------------------------------


def detect_model_format(data: bytes) -> str:
    """Detect OSRS Archive 7 model format from trailing magic bytes."""
    if len(data) < 18:
        raise ModelFormatError(f"Model payload too short ({len(data)} bytes < 18)")
    t2 = (data[-2], data[-1])
    if t2 == (0xFF, 0xFD):
        return FORMAT_SKELETAL_V3
    if t2 == (0xFF, 0xFE):
        return FORMAT_EXTENDED_V2
    if t2 == (0xFF, 0xFF):
        return FORMAT_NEW_V1
    return FORMAT_LEGACY


def decode_model_legacy(data: bytes, model_id: int = 0) -> ModelData:
    """Decode legacy OSRS Archive 7 model (18-byte footer)."""
    n = len(data)
    if n < 18:
        raise ModelFormatError(f"Legacy model too short ({n} < 18)")
    pos = n - 18
    vc, fc, tfc = struct.unpack_from(">HHB", data, pos)
    f_rt, prio, f_alpha, f_flab, f_vlab = data[pos + 5 : pos + 10]
    x_len, y_len, z_len, fidx_len = struct.unpack_from(">HHHH", data, pos + 10)

    off = 0
    vf_off = off; off += vc
    fct_off = off; off += fc
    prio_off = off
    if prio == 255:
        off += fc
    flab_off = off
    if f_flab == 1:
        off += fc
    rt_off = off
    if f_rt == 1:
        off += fc
    vlab_off = off
    if f_vlab == 1:
        off += vc
    alpha_off = off
    if f_alpha == 1:
        off += fc
    fidx_off = off; off += fidx_len
    fcol_off = off; off += fc * 2
    off += tfc * 6  # simple texture triangles
    vx_off = off; off += x_len
    vy_off = off; off += y_len
    vz_off = off; off += z_len

    if off != pos:
        raise ModelFormatError(f"Legacy model stream size mismatch: off={off}, footer={pos}")

    vertices = _decode_vertices(data, vc, vf_off, vx_off, x_len, vy_off, y_len, vz_off, z_len)
    faces = _decode_faces(data, vc, fc, fct_off, fidx_off, fidx_len)
    face_colors = [struct.unpack_from(">H", data, fcol_off + i * 2)[0] for i in range(fc)]
    face_alphas = list(data[alpha_off : alpha_off + fc]) if f_alpha == 1 else None
    face_priorities = list(data[prio_off : prio_off + fc]) if prio == 255 else None
    face_render_types = list(data[rt_off : rt_off + fc]) if f_rt == 1 else None
    vertex_labels = list(data[vlab_off : vlab_off + vc]) if f_vlab == 1 else None
    face_labels = list(data[flab_off : flab_off + fc]) if f_flab == 1 else None

    return ModelData(
        model_id=model_id,
        format_version=FORMAT_LEGACY,
        vertex_count=vc,
        face_count=fc,
        tex_face_count=tfc,
        vertices=vertices,
        faces=faces,
        face_colors=face_colors,
        face_alphas=face_alphas,
        face_priorities=face_priorities,
        global_priority=0 if prio == 255 else prio,
        face_render_types=face_render_types,
        vertex_labels=vertex_labels,
        face_labels=face_labels,
        bounds=_compute_bounds(vertices),
    )


def decode_model_new_v1(data: bytes, model_id: int = 0) -> ModelData:
    """Decode OSRS new v1 model (23-byte footer ending in 0xFF 0xFF)."""
    n = len(data)
    if n < 23 or data[-2:] != b"\xFF\xFF":
        raise ModelFormatError("Invalid new_v1 model footer (expected 0xFFFF)")
    pos = n - 23
    vc, fc, tfc = struct.unpack_from(">HHB", data, pos)
    f_rt, prio, f_alpha, f_flab, f_tex, f_vlab = data[pos + 5 : pos + 11]
    x_len, y_len, z_len, fidx_len, tidx_len = struct.unpack_from(">HHHHH", data, pos + 11)

    off = 0
    tex_rt = data[off : off + tfc]; off += tfc
    vf_off = off; off += vc
    rt_off = off
    if f_rt == 1:
        off += fc
    fct_off = off; off += fc
    prio_off = off
    if prio == 255:
        off += fc
    flab_off = off
    if f_flab == 1:
        off += fc
    alpha_off = off
    if f_alpha == 1:
        off += fc
    vlab_off = off
    if f_vlab == 1:
        off += vc
    fidx_off = off; off += fidx_len
    ftex_off = off
    if f_tex == 1:
        off += fc * 2
    off += tidx_len
    fcol_off = off; off += fc * 2
    vx_off = off; off += x_len
    vy_off = off; off += y_len
    vz_off = off; off += z_len
    off += _tex_face_section_bytes(tex_rt)

    if off != pos:
        raise ModelFormatError(f"new_v1 model stream size mismatch: off={off}, footer={pos}")

    vertices = _decode_vertices(data, vc, vf_off, vx_off, x_len, vy_off, y_len, vz_off, z_len)
    faces = _decode_faces(data, vc, fc, fct_off, fidx_off, fidx_len)
    face_colors = [struct.unpack_from(">H", data, fcol_off + i * 2)[0] for i in range(fc)]
    face_alphas = list(data[alpha_off : alpha_off + fc]) if f_alpha == 1 else None
    face_priorities = list(data[prio_off : prio_off + fc]) if prio == 255 else None
    face_render_types = list(data[rt_off : rt_off + fc]) if f_rt == 1 else None
    vertex_labels = list(data[vlab_off : vlab_off + vc]) if f_vlab == 1 else None
    face_labels = list(data[flab_off : flab_off + fc]) if f_flab == 1 else None
    face_textures = (
        [struct.unpack_from(">h", data, ftex_off + i * 2)[0] for i in range(fc)]
        if f_tex == 1
        else None
    )

    return ModelData(
        model_id=model_id,
        format_version=FORMAT_NEW_V1,
        vertex_count=vc,
        face_count=fc,
        tex_face_count=tfc,
        vertices=vertices,
        faces=faces,
        face_colors=face_colors,
        face_alphas=face_alphas,
        face_priorities=face_priorities,
        global_priority=0 if prio == 255 else prio,
        face_render_types=face_render_types,
        vertex_labels=vertex_labels,
        face_labels=face_labels,
        face_textures=face_textures,
        bounds=_compute_bounds(vertices),
    )


def decode_model_extended_v2(data: bytes, model_id: int = 0) -> ModelData:
    """Decode OSRS build-210+/243 extended v2 model (23-byte footer ending in 0xFF 0xFE)."""
    n = len(data)
    if n < 24 or data[-2:] != b"\xFF\xFE":
        raise ModelFormatError("Invalid extended_v2 model footer (expected 0xFFFE)")
    pos = n - 23
    vc, fc, tfc = struct.unpack_from(">HHB", data, pos)
    f_rt, prio, f_alpha, f_flab, f_vlab, f_skel = data[pos + 5 : pos + 11]
    x_len, y_len, z_len, fidx_len, skel_len = struct.unpack_from(">HHHHH", data, pos + 11)

    off = 0
    vf_off = off; off += vc
    fct_off = off; off += fc
    prio_off = off
    if prio == 255:
        off += fc
    flab_off = off
    if f_flab == 1:
        off += fc
    rt_off = off
    if f_rt == 1:
        off += fc
    vlab_off = off
    if f_vlab == 1:
        off += vc
    alpha_off = off
    if f_alpha == 1:
        off += fc
    if f_skel == 1:
        off += skel_len
    fidx_off = off; off += fidx_len
    fcol_off = off; off += fc * 2
    off += tfc * 6
    vx_off = off; off += x_len
    vy_off = off; off += y_len
    vz_off = off; off += z_len

    if off >= pos:
        raise ModelFormatError(f"extended_v2 truncated before face_bias flag: off={off}, footer={pos}")
    has_bias = data[off]
    off += 1
    face_bias: Optional[List[int]] = None
    if has_bias == 1:
        if off + fc > pos:
            raise ModelFormatError("extended_v2 truncated in face_bias array")
        face_bias = list(data[off : off + fc])
        off += fc
    elif has_bias != 0:
        raise ModelFormatError(f"extended_v2 unexpected face_bias flag: {has_bias}")

    if off != pos:
        raise ModelFormatError(f"extended_v2 stream size mismatch: off={off}, footer={pos}")

    vertices = _decode_vertices(data, vc, vf_off, vx_off, x_len, vy_off, y_len, vz_off, z_len)
    faces = _decode_faces(data, vc, fc, fct_off, fidx_off, fidx_len)
    face_colors = [struct.unpack_from(">H", data, fcol_off + i * 2)[0] for i in range(fc)]
    face_alphas = list(data[alpha_off : alpha_off + fc]) if f_alpha == 1 else None
    face_priorities = list(data[prio_off : prio_off + fc]) if prio == 255 else None
    face_render_types = list(data[rt_off : rt_off + fc]) if f_rt == 1 else None
    vertex_labels = list(data[vlab_off : vlab_off + vc]) if f_vlab == 1 else None
    face_labels = list(data[flab_off : flab_off + fc]) if f_flab == 1 else None

    return ModelData(
        model_id=model_id,
        format_version=FORMAT_EXTENDED_V2,
        vertex_count=vc,
        face_count=fc,
        tex_face_count=tfc,
        vertices=vertices,
        faces=faces,
        face_colors=face_colors,
        face_alphas=face_alphas,
        face_priorities=face_priorities,
        global_priority=0 if prio == 255 else prio,
        face_render_types=face_render_types,
        vertex_labels=vertex_labels,
        face_labels=face_labels,
        face_bias=face_bias,
        has_skeletal=bool(f_skel == 1),
        bounds=_compute_bounds(vertices),
    )


def decode_model_skeletal_v3(data: bytes, model_id: int = 0) -> ModelData:
    """Decode OSRS build-220+/243 Maya skeletal v3 model (26-byte footer ending in 0xFF 0xFD)."""
    n = len(data)
    if n < 28 or data[-2:] != b"\xFF\xFD":
        raise ModelFormatError("Invalid skeletal_v3 model footer (expected 0xFFFD)")
    pos = n - 26
    vc, fc, tfc = struct.unpack_from(">HHB", data, pos)
    f_rt, prio, f_alpha, f_flab, f_tex, f_vlab, f_skel = data[pos + 5 : pos + 12]
    x_len, y_len, z_len, fidx_len, tidx_len, skel_len = struct.unpack_from(">HHHHHH", data, pos + 12)

    off = 0
    tex_rt = data[off : off + tfc]; off += tfc
    vf_off = off; off += vc
    rt_off = off
    if f_rt == 1:
        off += fc
    fct_off = off; off += fc
    prio_off = off
    if prio == 255:
        off += fc
    flab_off = off
    if f_flab == 1:
        off += fc
    alpha_off = off
    if f_alpha == 1:
        off += fc
    vlab_off = off
    if f_vlab == 1 or f_skel == 1:
        # In skeletal_v3, skel_len is the combined length of vertex_labels (vc bytes if f_vlab)
        # plus Maya skeletal vertex-weight stream (if f_skel).
        off += skel_len
    fidx_off = off; off += fidx_len
    ftex_off = off
    if f_tex == 1:
        off += fc * 2
    off += tidx_len
    fcol_off = off; off += fc * 2
    vx_off = off; off += x_len
    vy_off = off; off += y_len
    vz_off = off; off += z_len
    off += _tex_face_section_bytes(tex_rt)

    # Build-243 trailing extension tag (0 -> none; 4 or 5 -> 10-byte record) + face_bias flag
    if off >= pos:
        raise ModelFormatError(f"skeletal_v3 truncated before ext_tag: off={off}, footer={pos}")
    ext_tag = data[off]
    off += 1
    if ext_tag == 0:
        pass
    elif ext_tag in (4, 5):
        off += 10
    else:
        raise ModelFormatError(f"skeletal_v3 unsupported trailing ext_tag: {ext_tag}")

    if off >= pos:
        raise ModelFormatError(f"skeletal_v3 truncated before face_bias flag: off={off}, footer={pos}")
    has_bias = data[off]
    off += 1
    face_bias: Optional[List[int]] = None
    if has_bias == 1:
        if off + fc > pos:
            raise ModelFormatError("skeletal_v3 truncated in face_bias array")
        face_bias = list(data[off : off + fc])
        off += fc
    elif has_bias != 0:
        raise ModelFormatError(f"skeletal_v3 unexpected face_bias flag: {has_bias}")

    if off != pos:
        raise ModelFormatError(f"skeletal_v3 stream size mismatch: off={off}, footer={pos}")

    vertices = _decode_vertices(data, vc, vf_off, vx_off, x_len, vy_off, y_len, vz_off, z_len)
    faces = _decode_faces(data, vc, fc, fct_off, fidx_off, fidx_len)
    face_colors = [struct.unpack_from(">H", data, fcol_off + i * 2)[0] for i in range(fc)]
    face_alphas = list(data[alpha_off : alpha_off + fc]) if f_alpha == 1 else None
    face_priorities = list(data[prio_off : prio_off + fc]) if prio == 255 else None
    face_render_types = list(data[rt_off : rt_off + fc]) if f_rt == 1 else None
    vertex_labels = list(data[vlab_off : vlab_off + vc]) if f_vlab == 1 else None
    face_labels = list(data[flab_off : flab_off + fc]) if f_flab == 1 else None
    face_textures = (
        [struct.unpack_from(">h", data, ftex_off + i * 2)[0] for i in range(fc)]
        if f_tex == 1
        else None
    )

    return ModelData(
        model_id=model_id,
        format_version=FORMAT_SKELETAL_V3,
        vertex_count=vc,
        face_count=fc,
        tex_face_count=tfc,
        vertices=vertices,
        faces=faces,
        face_colors=face_colors,
        face_alphas=face_alphas,
        face_priorities=face_priorities,
        global_priority=0 if prio == 255 else prio,
        face_render_types=face_render_types,
        vertex_labels=vertex_labels,
        face_labels=face_labels,
        face_textures=face_textures,
        face_bias=face_bias,
        has_skeletal=bool(f_skel == 1),
        bounds=_compute_bounds(vertices),
    )


def decode_model(data: bytes, model_id: int = 0) -> ModelData:
    """Auto-detect format and decode any OSRS Archive 7 model binary payload."""
    fmt = detect_model_format(data)
    if fmt == FORMAT_SKELETAL_V3:
        return decode_model_skeletal_v3(data, model_id=model_id)
    if fmt == FORMAT_EXTENDED_V2:
        return decode_model_extended_v2(data, model_id=model_id)
    if fmt == FORMAT_NEW_V1:
        return decode_model_new_v1(data, model_id=model_id)
    return decode_model_legacy(data, model_id=model_id)


# ---------------------------------------------------------------------------
# Synthetic Encoders (All 4 Formats, for Clean-Room Round-Trip Verification)
# ---------------------------------------------------------------------------


def _encode_geometry_streams(
    vertices: Sequence[Tuple[int, int, int]],
    faces: Sequence[Tuple[int, int, int]],
) -> Tuple[bytes, bytes, bytes, bytes, bytes, bytes]:
    vf = bytearray()
    vx_buf = bytearray()
    vy_buf = bytearray()
    vz_buf = bytearray()
    lx = ly = lz = 0
    for x, y, z in vertices:
        fl = 0
        dx, dy, dz = x - lx, y - ly, z - lz
        if dx != 0:
            fl |= 0x01
            _write_s_smart(vx_buf, dx)
        if dy != 0:
            fl |= 0x02
            _write_s_smart(vy_buf, dy)
        if dz != 0:
            fl |= 0x04
            _write_s_smart(vz_buf, dz)
        vf.append(fl)
        lx, ly, lz = x, y, z

    fct = bytearray()
    fidx = bytearray()
    v1 = v2 = v3 = 0
    for a, b, c in faces:
        # Use strip compression types 2, 3, 4 when adjacent, else type 1
        if a == v1 and b == v3:
            fct.append(2)
            _write_s_smart(fidx, c - v3)
            v2 = v3
            v3 = c
        elif a == v3 and b == v2:
            fct.append(3)
            _write_s_smart(fidx, c - v3)
            v1 = v3
            v3 = c
        elif a == v2 and b == v1:
            fct.append(4)
            _write_s_smart(fidx, c - v3)
            v1, v2 = v2, v1
            v3 = c
        else:
            fct.append(1)
            _write_s_smart(fidx, a - v3)
            _write_s_smart(fidx, b - a)
            _write_s_smart(fidx, c - b)
            v1, v2, v3 = a, b, c
    return bytes(vf), bytes(vx_buf), bytes(vy_buf), bytes(vz_buf), bytes(fct), bytes(fidx)


def encode_model(model: ModelData, format_version: Optional[str] = None) -> bytes:
    """Encode a ModelData into binary Archive 7 bytes in the requested container format."""
    fmt = format_version or model.format_version
    vc = len(model.vertices)
    fc = len(model.faces)
    tfc = model.tex_face_count
    if len(model.face_colors) != fc:
        raise ModelFormatError("face_colors length must equal face count")

    vf, vx_b, vy_b, vz_b, fct, fidx = _encode_geometry_streams(model.vertices, model.faces)
    f_rt = 1 if model.face_render_types is not None else 0
    prio = 255 if model.face_priorities is not None else (model.global_priority & 0xFF)
    f_alpha = 1 if model.face_alphas is not None else 0
    f_flab = 1 if model.face_labels is not None else 0
    f_vlab = 1 if model.vertex_labels is not None else 0
    f_tex = 1 if model.face_textures is not None else 0
    f_skel = 1 if model.has_skeletal else 0

    colors_b = bytearray()
    for c in model.face_colors:
        colors_b.extend(struct.pack(">H", c & 0xFFFF))

    out = bytearray()
    if fmt == FORMAT_LEGACY:
        out.extend(vf)
        out.extend(fct)
        if prio == 255:
            out.extend(bytes(p & 0xFF for p in model.face_priorities or ()))
        if f_flab:
            out.extend(bytes(x & 0xFF for x in model.face_labels or ()))
        if f_rt:
            out.extend(bytes(x & 0xFF for x in model.face_render_types or ()))
        if f_vlab:
            out.extend(bytes(x & 0xFF for x in model.vertex_labels or ()))
        if f_alpha:
            out.extend(bytes(x & 0xFF for x in model.face_alphas or ()))
        out.extend(fidx)
        out.extend(colors_b)
        out.extend(b"\x00" * (tfc * 6))
        out.extend(vx_b)
        out.extend(vy_b)
        out.extend(vz_b)
        out.extend(
            struct.pack(
                ">HHBBBBBBHHHH",
                vc,
                fc,
                tfc,
                f_rt,
                prio,
                f_alpha,
                f_flab,
                f_vlab,
                len(vx_b),
                len(vy_b),
                len(vz_b),
                len(fidx),
            )
        )
        return bytes(out)

    if fmt == FORMAT_NEW_V1:
        out.extend(b"\x00" * tfc)
        out.extend(vf)
        if f_rt:
            out.extend(bytes(x & 0xFF for x in model.face_render_types or ()))
        out.extend(fct)
        if prio == 255:
            out.extend(bytes(p & 0xFF for p in model.face_priorities or ()))
        if f_flab:
            out.extend(bytes(x & 0xFF for x in model.face_labels or ()))
        if f_alpha:
            out.extend(bytes(x & 0xFF for x in model.face_alphas or ()))
        if f_vlab:
            out.extend(bytes(x & 0xFF for x in model.vertex_labels or ()))
        out.extend(fidx)
        if f_tex:
            for t in model.face_textures or ():
                out.extend(struct.pack(">h", t))
        out.extend(colors_b)
        out.extend(vx_b)
        out.extend(vy_b)
        out.extend(vz_b)
        out.extend(b"\x00" * (tfc * 6))
        out.extend(
            struct.pack(
                ">HHBBBBBBBHHHHHBB",
                vc,
                fc,
                tfc,
                f_rt,
                prio,
                f_alpha,
                f_flab,
                f_tex,
                f_vlab,
                len(vx_b),
                len(vy_b),
                len(vz_b),
                len(fidx),
                0,
                0xFF,
                0xFF,
            )
        )
        return bytes(out)

    if fmt == FORMAT_EXTENDED_V2:
        skel_payload = b"\x00" * (vc if f_skel else 0)
        out.extend(vf)
        out.extend(fct)
        if prio == 255:
            out.extend(bytes(p & 0xFF for p in model.face_priorities or ()))
        if f_flab:
            out.extend(bytes(x & 0xFF for x in model.face_labels or ()))
        if f_rt:
            out.extend(bytes(x & 0xFF for x in model.face_render_types or ()))
        if f_vlab:
            out.extend(bytes(x & 0xFF for x in model.vertex_labels or ()))
        if f_alpha:
            out.extend(bytes(x & 0xFF for x in model.face_alphas or ()))
        if f_skel:
            out.extend(skel_payload)
        out.extend(fidx)
        out.extend(colors_b)
        out.extend(b"\x00" * (tfc * 6))
        out.extend(vx_b)
        out.extend(vy_b)
        out.extend(vz_b)
        if model.face_bias is not None:
            out.append(1)
            out.extend(bytes(x & 0xFF for x in model.face_bias))
        else:
            out.append(0)
        out.extend(
            struct.pack(
                ">HHBBBBBBBHHHHHBB",
                vc,
                fc,
                tfc,
                f_rt,
                prio,
                f_alpha,
                f_flab,
                f_vlab,
                f_skel,
                len(vx_b),
                len(vy_b),
                len(vz_b),
                len(fidx),
                len(skel_payload) if f_skel else (vc if f_vlab else 0),
                0xFF,
                0xFE,
            )
        )
        return bytes(out)

    if fmt == FORMAT_SKELETAL_V3:
        skel_payload = b"\x00" * (vc * 2 if f_skel else 0)
        out.extend(b"\x00" * tfc)
        out.extend(vf)
        if f_rt:
            out.extend(bytes(x & 0xFF for x in model.face_render_types or ()))
        out.extend(fct)
        if prio == 255:
            out.extend(bytes(p & 0xFF for p in model.face_priorities or ()))
        if f_flab:
            out.extend(bytes(x & 0xFF for x in model.face_labels or ()))
        if f_alpha:
            out.extend(bytes(x & 0xFF for x in model.face_alphas or ()))
        if f_vlab:
            out.extend(bytes(x & 0xFF for x in model.vertex_labels or ()))
        if f_skel:
            out.extend(skel_payload)
        out.extend(fidx)
        if f_tex:
            for t in model.face_textures or ():
                out.extend(struct.pack(">h", t))
        out.extend(colors_b)
        out.extend(vx_b)
        out.extend(vy_b)
        out.extend(vz_b)
        out.extend(b"\x00" * (tfc * 6))
        out.append(0)  # ext_tag = 0
        if model.face_bias is not None:
            out.append(1)
            out.extend(bytes(x & 0xFF for x in model.face_bias))
        else:
            out.append(0)
        out.extend(
            struct.pack(
                ">HHBBBBBBBBHHHHHHBB",
                vc,
                fc,
                tfc,
                f_rt,
                prio,
                f_alpha,
                f_flab,
                f_tex,
                f_vlab,
                f_skel,
                len(vx_b),
                len(vy_b),
                len(vz_b),
                len(fidx),
                0,
                (vc if f_vlab else 0) + (len(skel_payload) if f_skel else 0),
                0xFF,
                0xFD,
            )
        )
        return bytes(out)

    raise ModelFormatError(f"Unsupported model format_version: {fmt}")


# ---------------------------------------------------------------------------
# Mock & Live Smoke Runners
# ---------------------------------------------------------------------------


def build_mock_cube(model_id: int, format_version: str) -> ModelData:
    """Build a synthetic 8-vertex, 12-triangle cube mesh with full attributes."""
    vertices = [
        (-64, -128, -64),
        (64, -128, -64),
        (64, 0, -64),
        (-64, 0, -64),
        (-64, -128, 64),
        (64, -128, 64),
        (64, 0, 64),
        (-64, 0, 64),
    ]
    faces = [
        (0, 1, 2), (0, 2, 3),
        (4, 6, 5), (4, 7, 6),
        (0, 4, 5), (0, 5, 1),
        (2, 6, 7), (2, 7, 3),
        (0, 3, 7), (0, 7, 4),
        (1, 5, 6), (1, 6, 2),
    ]
    face_colors = [6798, 6798, 9152, 9152, 22410, 22410, 38119, 38119, 43968, 43968, 127, 127]
    has_ext_tex = format_version in (FORMAT_NEW_V1, FORMAT_SKELETAL_V3)
    has_bias = format_version in (FORMAT_EXTENDED_V2, FORMAT_SKELETAL_V3)
    has_skel = format_version == FORMAT_SKELETAL_V3
    return ModelData(
        model_id=model_id,
        format_version=format_version,
        vertex_count=len(vertices),
        face_count=len(faces),
        tex_face_count=1,
        vertices=vertices,
        faces=faces,
        face_colors=face_colors,
        face_alphas=[0, 0, 32, 32, 0, 0, 64, 64, 0, 0, 128, 128],
        face_priorities=[1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6],
        global_priority=0,
        face_render_types=[0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 0, 0],
        vertex_labels=[1, 1, 2, 2, 3, 3, 4, 4],
        face_labels=[10, 10, 11, 11, 12, 12, 13, 13, 14, 14, 15, 15],
        face_textures=[-1, -1, 25, 25, -1, -1, -1, -1, -1, -1, -1, -1] if has_ext_tex else None,
        face_bias=[0, 0, 1, 1, 0, 0, 2, 2, 0, 0, 0, 0] if has_bias else None,
        has_skeletal=has_skel,
        bounds=_compute_bounds(vertices),
    )


def run_mock() -> Dict[str, Any]:
    """Run offline round-trip checks across all 4 model formats, HSL->RGB, bounds & OBJ."""
    formats = (FORMAT_LEGACY, FORMAT_NEW_V1, FORMAT_EXTENDED_V2, FORMAT_SKELETAL_V3)
    format_results: Dict[str, Dict[str, Any]] = {}
    for idx, fmt in enumerate(formats):
        src = build_mock_cube(model_id=9000 + idx, format_version=fmt)
        raw = encode_model(src, format_version=fmt)
        dec = decode_model(raw, model_id=src.model_id)
        assert dec == src, f"Model round-trip mismatch for format={fmt}"
        obj_txt = dec.to_wavefront_obj()
        v_lines = sum(1 for ln in obj_txt.splitlines() if ln.startswith("v "))
        f_lines = sum(1 for ln in obj_txt.splitlines() if ln.startswith("f "))
        assert v_lines == src.vertex_count and f_lines == src.face_count
        format_results[fmt] = {
            "encoded_bytes": len(raw),
            "vertices": dec.vertex_count,
            "faces": dec.face_count,
            "bounds": dec.bounds.to_dict(),
            "obj_lines": len(obj_txt.splitlines()),
        }

    # Verify HSL->RGB boundary colors (pure white 127, pure black 0, saturated mid-hue)
    hsl_samples = {
        "hsl_0_black": jagex_hsl_to_rgb(0),
        "hsl_127_white": jagex_hsl_to_rgb(127),
        "hsl_6798_brown": jagex_hsl_to_rgb(6798),
        "hsl_22410_green": jagex_hsl_to_rgb(22410),
    }
    return {
        "mode": "mock",
        "formats_tested": len(formats),
        "errors": 0,
        "format_results": format_results,
        "hsl_samples": hsl_samples,
    }


def _find_or_extract_disk_dir(cache_id: int, cache_dir: Optional[Path] = None) -> Optional[Path]:
    base = Path(cache_dir) if cache_dir is not None else (DEFAULT_RUN_DIR / f"cache_{cache_id}")
    for candidate in (base, base / "disk"):
        idx7 = candidate / "main_file_cache.idx7"
        idx255 = candidate / "main_file_cache.idx255"
        dat2 = candidate / "main_file_cache.dat2"
        if dat2.is_file() and idx7.is_file() and idx255.is_file():
            return candidate
    disk_dir = base / "disk"
    idx7 = disk_dir / "main_file_cache.idx7"
    idx255 = disk_dir / "main_file_cache.idx255"
    dat2 = disk_dir / "main_file_cache.dat2"
    zip_path = base / "disk.zip"
    if zip_path.is_file() and zip_path.stat().st_size > 0:
        extract_disk_zip(zip_path, disk_dir, archives=[ARCHIVE_MODELS, 255])
        if dat2.is_file() and idx7.is_file() and idx255.is_file():
            return disk_dir
    return None


def run_smoke(
    cache_id: int = DEFAULT_CACHE_ID,
    cache_dir: Optional[Path] = None,
    limit: int = DEFAULT_SMOKE_LIMIT,
    http_only: bool = False,
) -> Dict[str, Any]:
    """Decode live Archive 7 models from OpenRS2 cache and return sanitized aggregate stats."""
    disk_dir = None if http_only else _find_or_extract_disk_dir(cache_id, cache_dir)
    source_mode = "disk_store" if disk_dir is not None else "http"

    fmt_counts: collections.Counter[str] = collections.Counter()
    models_decoded = 0
    total_vertices = 0
    total_faces = 0
    total_tex_faces = 0
    skeletal_models = 0
    face_bias_models = 0
    max_vertices = 0
    max_faces = 0
    errors = 0
    error_samples: List[str] = []
    sample_bounds: Dict[str, Dict[str, Any]] = {}

    if disk_dir is not None:
        with DiskStoreReader(disk_dir) as ds:
            raw_rt = ds.read_group(255, ARCHIVE_MODELS)
            if raw_rt is None:
                raise ModelFormatError("Missing Index 255/7 reference table in disk store")
            rt = decode_full_reference_table(decode_js5_container(raw_rt).payload)
            all_gids = sorted(rt.groups.keys())
            if limit > 0 and limit < len(all_gids):
                # Deterministic stride across full model range to sample both v2 & v3 formats
                step = max(1, len(all_gids) // limit)
                target_gids = all_gids[::step][:limit]
            else:
                target_gids = all_gids

            for gid in target_gids:
                raw = ds.read_group(ARCHIVE_MODELS, gid)
                if raw is None:
                    continue
                try:
                    payload = decode_js5_container(raw).payload
                    m = decode_model(payload, model_id=gid)
                except Exception as exc:  # pragma: no cover
                    errors += 1
                    if len(error_samples) < 5:
                        error_samples.append(f"model={gid}: {type(exc).__name__}: {exc}")
                    continue
                models_decoded += 1
                fmt_counts[m.format_version] += 1
                total_vertices += m.vertex_count
                total_faces += m.face_count
                total_tex_faces += m.tex_face_count
                if m.has_skeletal:
                    skeletal_models += 1
                if m.face_bias is not None:
                    face_bias_models += 1
                if m.vertex_count > max_vertices:
                    max_vertices = m.vertex_count
                if m.face_count > max_faces:
                    max_faces = m.face_count
                if m.format_version not in sample_bounds:
                    sample_bounds[m.format_version] = {
                        "sample_model_id": gid,
                        "vertices": m.vertex_count,
                        "faces": m.face_count,
                        "bounds": m.bounds.to_dict(),
                    }
            ref_rev = rt.revision
            ref_groups = len(rt.groups)
    else:
        client = OpenRS2Client(cache_id=cache_id, cache_dir=cache_dir)
        rt = client.fetch_reference_table(ARCHIVE_MODELS)
        target_gids = [gid for gid in DEFAULT_HTTP_SMOKE_MODELS if gid in rt.groups]
        for gid in target_gids:
            raw = client.fetch_group(ARCHIVE_MODELS, gid)
            try:
                payload = decode_js5_container(raw).payload
                m = decode_model(payload, model_id=gid)
            except Exception as exc:  # pragma: no cover
                errors += 1
                if len(error_samples) < 5:
                    error_samples.append(f"model={gid}: {type(exc).__name__}: {exc}")
                continue
            models_decoded += 1
            fmt_counts[m.format_version] += 1
            total_vertices += m.vertex_count
            total_faces += m.face_count
            total_tex_faces += m.tex_face_count
            if m.has_skeletal:
                skeletal_models += 1
            if m.face_bias is not None:
                face_bias_models += 1
            if m.vertex_count > max_vertices:
                max_vertices = m.vertex_count
            if m.face_count > max_faces:
                max_faces = m.face_count
            if m.format_version not in sample_bounds:
                sample_bounds[m.format_version] = {
                    "sample_model_id": gid,
                    "vertices": m.vertex_count,
                    "faces": m.face_count,
                    "bounds": m.bounds.to_dict(),
                }
        ref_rev = rt.revision
        ref_groups = len(rt.groups)

    summary: Dict[str, Any] = {
        "mode": "smoke",
        "source": source_mode,
        "cache_id": cache_id,
        "archive_id": ARCHIVE_MODELS,
        "ref_table_revision": ref_rev,
        "ref_table_groups": ref_groups,
        "models_decoded": models_decoded,
        "errors": errors,
        "format_distribution": dict(sorted(fmt_counts.items())),
        "total_vertices": total_vertices,
        "total_faces": total_faces,
        "total_tex_faces": total_tex_faces,
        "skeletal_models": skeletal_models,
        "face_bias_models": face_bias_models,
        "max_vertices": max_vertices,
        "max_faces": max_faces,
        "sample_mesh_stats": sample_bounds,
    }
    if error_samples:
        summary["error_samples"] = error_samples
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean-room OSRS Archive 7 (3D Models) decoder & OBJ exporter."
    )
    parser.add_argument("--mock", action="store_true", help="Run offline synthetic round-trip check (default)")
    parser.add_argument("--smoke", action="store_true", help="Decode live OpenRS2 Archive 7 models")
    parser.add_argument("--cache-id", type=int, default=DEFAULT_CACHE_ID, help="OpenRS2 cache ID (default: 2777)")
    parser.add_argument(
        "--openrs2",
        "--cache-dir",
        dest="cache_dir",
        type=Path,
        default=None,
        help="Optional local OpenRS2 disk store directory (e.g. /tmp/openrs2-cache)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SMOKE_LIMIT,
        help="Max models to decode in disk-store --smoke mode (0 = decode ALL models)",
    )
    parser.add_argument("--http-only", action="store_true", help="Force HTTP fetch instead of local disk store")
    args = parser.parse_args(argv)

    if not args.mock and not args.smoke and args.cache_dir is None:
        args.mock = True

    if args.mock:
        res = run_mock()
        print(json.dumps(res, indent=2, sort_keys=False))
        return 0 if res["errors"] == 0 else 1

    res = run_smoke(
        cache_id=args.cache_id,
        cache_dir=args.cache_dir,
        limit=args.limit,
        http_only=args.http_only,
    )
    print(json.dumps(res, indent=2, sort_keys=False))
    return 0 if res["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
