"""Clean-room Python binary decoders for JS5 containers, SQLCache, and Archives 2/3/5/7/12.

Pure Python 3 standard library only. Defaults to strictly offline synthetic
fixtures (`mock_mode=1`); optional local OpenRS2 disk stores may be supplied
explicitly via CLI flags (`--openrs2 /tmp/...`).
"""

from __future__ import annotations

import importlib
from typing import Any, Dict

__all__ = [
    "config_decoder",
    "cs2_decompiler",
    "cs2_indexer",
    "interface_decoder",
    "js5_cs2",
    "map_decoder",
    "model_decoder",
    "openrs2_io",
    "run_decoders_self_test",
]

_SUBMODULES = frozenset({
    "config_decoder",
    "cs2_decompiler",
    "cs2_indexer",
    "interface_decoder",
    "js5_cs2",
    "map_decoder",
    "model_decoder",
    "openrs2_io",
})


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        return importlib.import_module(f".{name}", __name__)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def run_decoders_self_test() -> Dict[str, Any]:
    """Run offline clean-room self-tests across JS5, SQLCache, and Archives 2/3/5/7/12.

    Returns:
        ``{"pass": bool, "checks": {...}}`` suitable for ``twin/freerunescape-twin self-test``.
    """
    from . import (
        config_decoder,
        cs2_decompiler,
        cs2_indexer,
        interface_decoder,
        js5_cs2,
        map_decoder,
        model_decoder,
    )

    js5_res = js5_cs2.run_mock()

    # Verify exact CS2 wire operand widths per clean-room specification
    wire_widths_ok = (
        all(
            js5_cs2.operand_kind_for_opcode(op) == js5_cs2.OP_BYTE
            for op in (21, 38, 39, 62, 63, 100, 200, 4000)
        )
        and js5_cs2.operand_kind_for_opcode(3) == js5_cs2.OP_STRING
        and js5_cs2.operand_kind_for_opcode(61) == js5_cs2.OP_LONG
        and all(
            js5_cs2.operand_kind_for_opcode(op) == js5_cs2.OP_INT
            for op in (0, 1, 2, 6, 25, 27, 40, 60)
        )
    )

    cfg_res = config_decoder.run_mock()
    iface_res = interface_decoder.run_mock()
    map_res = map_decoder.run_mock()
    model_res = model_decoder.run_mock()
    cs2_idx_res = cs2_indexer.run_mock_mode()
    cs2_dec_res = cs2_decompiler.run_mock()

    idx_scripts = cs2_idx_res["stats"]["scripts"]
    idx_varbits = cs2_idx_res["stats"]["varbit_refs"]

    checks: Dict[str, Dict[str, Any]] = {
        "js5_and_sqlcache": {
            "pass": bool(js5_res.get("ok")) and wire_widths_ok,
            "sqlcache_app_id": js5_res["sqlcache"]["application_id_hex"],
            "sqlcache_user_version": js5_res["sqlcache"]["user_version"],
            "wire_widths_ok": wire_widths_ok,
        },
        "archive_2_configs": {
            "pass": bool(cfg_res.get("all_roundtrips_ok"))
            and bool(cfg_res.get("quest_projection", {}).get("ok")),
            "config_types": len(cfg_res.get("types", {})),
        },
        "archive_3_interfaces": {
            "pass": iface_res.get("errors") == 0
            and iface_res.get("widgets_decoded", 0) > 0
            and iface_res.get("cs2_hooks_total", 0) > 0,
            "widgets_decoded": iface_res.get("widgets_decoded", 0),
            "cs2_hooks_total": iface_res.get("cs2_hooks_total", 0),
        },
        "archive_5_maps_and_collision": {
            "pass": bool(map_res.get("ok")),
            "locs_roundtrip_count": map_res.get("locs_roundtrip_count", 0),
            "bridge_shifted_tiles": map_res.get("collision_summary", {}).get(
                "bridge_shifted_tiles", 0
            ),
        },
        "archive_7_models": {
            "pass": model_res.get("errors") == 0
            and model_res.get("formats_tested") == 4,
            "formats_tested": model_res.get("formats_tested", 0),
        },
        "archive_12_cs2_index": {
            "pass": idx_scripts.get("decode_errors") == 0
            and idx_scripts.get("decoded_ok", 0) >= 3,
            "decoded_ok": idx_scripts.get("decoded_ok", 0),
            "varbit_refs": idx_varbits.get("row_count", 0),
        },
        "archive_12_cs2_decompile": {
            "pass": bool(cs2_dec_res.get("all_ok")),
            "scripts_decompiled": len(cs2_dec_res.get("scripts", {})),
        },
    }

    overall = all(entry["pass"] for entry in checks.values())
    return {
        "pass": overall,
        "mock_mode": 1,
        "checks": checks,
    }
