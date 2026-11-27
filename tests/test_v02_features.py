"""Offline unit tests for freerunescape-twin v0.2 features (eval-rl, parity-live, render-viewer).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TWIN_CLI = REPO_ROOT / "twin" / "freerunescape-twin"
REWARD_SCHEMA_PATH = REPO_ROOT / "twin" / "REWARD-SCHEMA.json"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _run_twin(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TWIN_CLI), *args],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def _validate_verdict_cli(verdict_json_str: str) -> dict:
    proc = subprocess.run(
        [sys.executable, str(TWIN_CLI), "validate-verdict", "-"],
        cwd=str(REPO_ROOT),
        input=verdict_json_str,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"validate-verdict failed:\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout)


class TestV02Features(unittest.TestCase):
    def test_reward_schema_includes_v02_domains(self) -> None:
        schema = json.loads(REWARD_SCHEMA_PATH.read_text(encoding="utf-8"))
        domains = set(schema["properties"]["domain"]["enum"])
        for dom in ("eval-rl", "parity-live", "render-viewer"):
            self.assertIn(dom, domains, f"REWARD-SCHEMA.json missing v0.2 domain {dom}")

    def test_eval_rl_cli_json_and_invariants(self) -> None:
        proc = _run_twin("eval-rl", "--ticks", "180", "--agents", "2", "--seed", "42", "--json")
        self.assertEqual(proc.returncode, 0, f"eval-rl failed:\n{proc.stdout}\n{proc.stderr}")

        val = _validate_verdict_cli(proc.stdout)
        self.assertTrue(val["valid"], f"eval-rl verdict invalid: {val}")

        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "eval-rl")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])
        self.assertGreater(verdict["reward"], 0.0)
        self.assertLessEqual(verdict["reward"], 1.0)

        policies = verdict["metrics"]["policies"]
        for name in ("random", "nearest_greedy", "los_kiter", "scripted_optimal"):
            self.assertIn(name, policies)
            pm = policies[name]
            for key in (
                "kills",
                "xp_total",
                "kills_per_hour",
                "xp_per_hour",
                "steps_taken",
                "wall_bumps",
                "los_clear_ratio",
                "scalar_reward",
                "ticks_per_sec",
                "realtime_speedup_x",
            ):
                self.assertIn(key, pm, f"policy {name} missing {key}")
            self.assertGreaterEqual(pm["scalar_reward"], -1.0)
            self.assertLessEqual(pm["scalar_reward"], 1.0)

        # Policy ordering invariants
        self.assertGreater(policies["scripted_optimal"]["xp_total"], policies["random"]["xp_total"])
        self.assertGreater(policies["scripted_optimal"]["scalar_reward"], policies["random"]["scalar_reward"])
        self.assertGreater(policies["nearest_greedy"]["xp_total"], policies["random"]["xp_total"])
        self.assertGreater(policies["nearest_greedy"]["scalar_reward"], policies["random"]["scalar_reward"])

        # Copilot MCP eval + 2,000-swing Monte Carlo check
        copilot = verdict["metrics"]["copilot_eval"]
        self.assertTrue(copilot["pass"])
        self.assertGreaterEqual(copilot["flips_checked"], 3)
        self.assertTrue(copilot["mcp_tools_verified"])
        mc = copilot["monte_carlo"]
        self.assertEqual(mc["swings"], 2000)
        self.assertTrue(mc["hit_chance_within_3sigma"])
        self.assertTrue(mc["avg_damage_within_3sigma"])
        if (REPO_ROOT / "build" / "libfreerunescape.frslib").is_file():
            self.assertEqual(verdict["checks"]["backend"], "c11_ctypes")
            self.assertEqual(mc["backend"], "c11_ctypes")

    def test_eval_rl_python_fallback_and_determinism(self) -> None:
        from sim.rl_eval import run_rl_eval

        r1 = run_rl_eval(ticks=120, agents=1, seed=77, copilot_swings=2000, force_python=True)
        r2 = run_rl_eval(ticks=120, agents=1, seed=77, copilot_swings=2000, force_python=True)
        self.assertTrue(r1["pass"])
        self.assertEqual(r1["checks"]["backend"], "python_fallback")
        self.assertEqual(
            r1["metrics"]["policies"]["scripted_optimal"]["xp_total"],
            r2["metrics"]["policies"]["scripted_optimal"]["xp_total"],
        )
        self.assertEqual(
            r1["metrics"]["policies"]["scripted_optimal"]["kills"],
            r2["metrics"]["policies"]["scripted_optimal"]["kills"],
        )

    def test_parity_live_mock_cli_json(self) -> None:
        proc = _run_twin("parity-live", "--mock", "--json")
        self.assertEqual(proc.returncode, 0, f"parity-live --mock failed:\n{proc.stdout}\n{proc.stderr}")

        val = _validate_verdict_cli(proc.stdout)
        self.assertTrue(val["valid"], f"parity-live verdict invalid: {val}")

        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "parity-live")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])

    def test_render_viewer_cli_bundle_and_payload(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frs_test_viewer_") as tmpdir:
            out_file = Path(tmpdir) / "index.html"
            proc = _run_twin(
                "render-viewer",
                "--ticks",
                "60",
                "--agents",
                "3",
                "--out",
                str(out_file),
                "--seed",
                "42",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, f"render-viewer failed:\n{proc.stdout}\n{proc.stderr}")

            val = _validate_verdict_cli(proc.stdout)
            self.assertTrue(val["valid"], f"render-viewer verdict invalid: {val}")

            verdict = json.loads(proc.stdout)
            self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
            self.assertEqual(verdict["domain"], "render-viewer")
            self.assertTrue(verdict["mock_mode"])
            self.assertTrue(verdict["pass"])
            self.assertIsNone(verdict["fault_reason"])

            self.assertTrue(out_file.is_file(), "viewer index.html must be written")
            html = out_file.read_text(encoding="utf-8")
            self.assertIn("<canvas", html)
            self.assertIn("Hover Tile Inspector", html)

            # Strict zero-external-URLs check
            self.assertIsNone(
                re.search(r"(?:https?://|//cdn\.|//fonts\.)", html, re.IGNORECASE),
                "HTML viewer must have zero external URLs or CDN references",
            )

            # Extract and validate embedded JSON payload
            m = re.search(
                r'<script id="frs-viewer-data" type="application/json">(.*?)</script>',
                html,
                re.DOTALL,
            )
            self.assertIsNotNone(m, "missing embedded frs-viewer-data JSON script")
            raw_json = m.group(1).replace("<\\/", "</")
            payload = json.loads(raw_json)
            self.assertEqual(payload["schema_version"], "freerunescape.viewer.v1")
            grid = payload["grid"]
            self.assertEqual(len(grid["flags"]), grid["width"] * grid["height"])
            frames = payload["frames"]
            self.assertEqual(len(frames), 60)
            self.assertEqual(len(frames[0]["agents"]), 3)
            self.assertGreater(len(frames[0]["npcs"]), 0)

            # Verify XP-before-hitsplat popups occurred during the recorded episode
            has_xp_popup = any(
                p["kind"] == "xp" for f in frames for p in f.get("popups", [])
            )
            has_hitsplat_popup = any(
                p["kind"] == "hitsplat" for f in frames for p in f.get("popups", [])
            )
            self.assertTrue(has_xp_popup, "expected XP drop popup in viewer episode")
            self.assertTrue(has_hitsplat_popup, "expected hitsplat popup in viewer episode")

    def test_viewer_flag_decoder(self) -> None:
        from twin.viewer import decode_collision_flags

        self.assertEqual(decode_collision_flags(0), ["NONE"])
        names = decode_collision_flags((1 << 1) | (1 << 8) | (1 << 20) | (1 << 21))
        self.assertEqual(names, ["W_N", "LOC", "ROOF", "WR_GRND"])

    def test_eval_rl_on_64x64_region_data(self) -> None:
        from sim.region_loader import build_mock_lumbridge_region
        from sim.rl_eval import run_rl_eval

        region = build_mock_lumbridge_region()
        res = run_rl_eval(ticks=180, agents=2, region_data=region, seed=42, copilot_swings=2000)
        self.assertTrue(res["pass"], f"64x64 RegionData eval-rl failed: {res}")
        self.assertEqual(res["metrics"]["map"]["width"], 64)
        self.assertEqual(res["metrics"]["map"]["height"], 64)
        self.assertEqual(res["metrics"]["map"]["region_key"], region.region_key)
        pol = res["metrics"]["policies"]
        self.assertGreater(pol["scripted_optimal"]["xp_total"], pol["random"]["xp_total"])
        self.assertGreater(pol["scripted_optimal"]["scalar_reward"], pol["random"]["scalar_reward"])


if __name__ == "__main__":
    unittest.main()
