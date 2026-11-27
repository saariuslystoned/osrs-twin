"""Offline unit test suite for twin/freerunescape-twin CLI and REWARD-SCHEMA.json.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TWIN_CLI = REPO_ROOT / "twin" / "freerunescape-twin"
REWARD_SCHEMA_PATH = REPO_ROOT / "twin" / "REWARD-SCHEMA.json"


def _run_twin(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TWIN_CLI), *args],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


class TestTwinCLI(unittest.TestCase):
    def test_cli_executable_and_schema_present(self) -> None:
        self.assertTrue(TWIN_CLI.is_file(), "twin/freerunescape-twin must exist")
        self.assertTrue(os.access(TWIN_CLI, os.X_OK), "twin/freerunescape-twin must be executable (+x)")
        self.assertTrue(REWARD_SCHEMA_PATH.is_file(), "twin/REWARD-SCHEMA.json must exist")
        schema = json.loads(REWARD_SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["schema_version"]["const"], "freerunescape.twin.v1")
        for req in ("schema_version", "domain", "target", "workload", "mock_mode", "pass", "reward", "fault_reason", "eval_ms", "checks"):
            self.assertIn(req, schema["required"])

    def test_hal_check_json(self) -> None:
        proc = _run_twin("hal-check", "--json")
        self.assertEqual(proc.returncode, 0, f"hal-check failed: {proc.stdout}\n{proc.stderr}")
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "hal-check")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])
        self.assertEqual(verdict["checks"]["rt7_functor_0xc0"]["size_bytes"], 192)
        ubos = verdict["checks"]["core_5_ubos"]
        self.assertEqual(ubos["ViewTransforms"]["size_bytes"], 400)
        self.assertEqual(ubos["ViewTransforms"]["fnv1_hash_hex"], "0x376F8FC1")
        self.assertEqual(ubos["ModelConsts"]["size_bytes"], 96)
        self.assertEqual(ubos["ModelConsts"]["fnv1_hash_hex"], "0x013430AC")
        self.assertEqual(ubos["TerrainConsts"]["size_bytes"], 128)
        self.assertEqual(ubos["TerrainConsts"]["fnv1_hash_hex"], "0x9A1F3608")
        self.assertEqual(ubos["WaterShaderConsts"]["size_bytes"], 64)
        self.assertEqual(ubos["WaterShaderConsts"]["fnv1_hash_hex"], "0x88F8D181")
        self.assertEqual(ubos["SunlightShadows"]["size_bytes"], 720)
        self.assertEqual(ubos["SunlightShadows"]["fnv1_hash_hex"], "0x36F51266")

        # Validate verdict via validate-verdict subcommand
        val_proc = subprocess.run(
            [sys.executable, str(TWIN_CLI), "validate-verdict", "-"],
            input=proc.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(val_proc.returncode, 0, val_proc.stdout + val_proc.stderr)
        val_res = json.loads(val_proc.stdout)
        self.assertTrue(val_res["valid"])

    def test_bench_json(self) -> None:
        proc = _run_twin("bench", "--ticks", "250", "--agents", "20", "--json")
        self.assertEqual(proc.returncode, 0, f"bench failed: {proc.stdout}\n{proc.stderr}")
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "bench")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertGreater(verdict["metrics"]["single_agent"]["ticks_per_sec"], 0.0)
        self.assertGreater(verdict["metrics"]["multi_agent"]["agent_ticks_per_sec"], 0.0)

    def test_emit_trace_and_determinism(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frs_test_trace_a_") as dir_a, tempfile.TemporaryDirectory(
            prefix="frs_test_trace_b_"
        ) as dir_b:
            pa = _run_twin("emit-trace", "--ticks", "40", "--out-dir", dir_a, "--seed", "1337", "--player", "UnitTestHero", "--json")
            pb = _run_twin("emit-trace", "--ticks", "40", "--out-dir", dir_b, "--seed", "1337", "--player", "UnitTestHero", "--json")
            self.assertEqual(pa.returncode, 0, pa.stdout + pa.stderr)
            self.assertEqual(pb.returncode, 0, pb.stdout + pb.stderr)

            va = json.loads(pa.stdout)
            self.assertEqual(va["schema_version"], "freerunescape.twin.v1")
            self.assertEqual(va["domain"], "emit-trace")
            self.assertTrue(va["pass"])

            path_a = Path(dir_a)
            path_b = Path(dir_b)
            for fname in ("dink_events.jsonl", "wikisync_snapshot.json", "observer_trace.jsonl"):
                fa = path_a / fname
                fb = path_b / fname
                self.assertTrue(fa.is_file(), f"missing {fname}")
                self.assertEqual(fa.read_text(encoding="utf-8"), fb.read_text(encoding="utf-8"), f"{fname} not deterministic")

            # Verify Dink JSONL structure
            dink_records = [json.loads(ln) for ln in (path_a / "dink_events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertGreaterEqual(len(dink_records), 2)
            for rec in dink_records:
                for key in ("type", "playerName", "extra", "received_at"):
                    self.assertIn(key, rec)
                self.assertNotIn("UnitTestHero", rec["playerName"], "playerName must be pseudonymized")

            # Verify WikiSync JSON structure
            ws = json.loads((path_a / "wikisync_snapshot.json").read_text(encoding="utf-8"))
            for key in ("username", "levels", "quests", "varbits", "varps", "timestamp"):
                self.assertIn(key, ws)
            self.assertIn("Attack", ws["levels"])

            # Verify observer_trace.jsonl structure & XP-before-hitsplat ordering
            obs = [json.loads(ln) for ln in (path_a / "observer_trace.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(obs), 40)
            xp_ticks = set()
            dmg_hitsplats = []
            for idx, rec in enumerate(obs, start=1):
                self.assertEqual(rec["schema_version"], "freerunescape.observer.v1")
                self.assertEqual(rec["tick"], idx)
                self.assertEqual(rec["sim_time_ms"], idx * 600)
                self.assertIn("player", rec)
                self.assertIn("npcs", rec)
                self.assertIn("events", rec)
                for ev in rec["events"]:
                    if ev["type"] == "XP_DROP":
                        xp_ticks.add(ev["tick"])
                    elif ev["type"] == "HITSPLAT" and ev["value_a"] > 0:
                        dmg_hitsplats.append((ev["tick"], ev["value_a"]))
            self.assertTrue(dmg_hitsplats, "expected at least one damaging hitsplat in 40-tick combat trace")
            for hs_tick, _ in dmg_hitsplats:
                self.assertIn(hs_tick - 1, xp_ticks, f"hitsplat at tick {hs_tick} missing XP_DROP on tick {hs_tick - 1}")

    def test_validate_verdict_rejects_malformed(self) -> None:
        bad = json.dumps({"schema_version": "freerunescape.twin.v1", "domain": "self-test", "pass": False})
        proc = subprocess.run(
            [sys.executable, str(TWIN_CLI), "validate-verdict", "-"],
            input=bad,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        res = json.loads(proc.stdout)
        self.assertFalse(res["valid"])
        self.assertGreater(len(res["failures"]), 0)

    def test_self_test_json_all_7_pillars(self) -> None:
        proc = _run_twin("self-test", "--json")
        self.assertEqual(proc.returncode, 0, f"self-test failed:\n{proc.stdout}\n{proc.stderr}")
        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "self-test")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])
        self.assertEqual(verdict["metrics"]["pillars_total"], 7)
        self.assertEqual(verdict["metrics"]["pillars_passed"], 7)
        for pillar_name, pdata in verdict["pillars"].items():
            self.assertTrue(pdata["pass"], f"pillar {pillar_name} failed: {pdata}")

    def test_python_fallback_pillars_bench_and_hitsplat_parity(self) -> None:
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader("freerunescape_twin_mod", str(TWIN_CLI))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        # Pillars 2 & 3 pass via sim/ fallback when lib is None
        p2 = mod._pillar_2_collision(None)
        self.assertTrue(p2["pass"], f"pillar 2 fallback failed: {p2}")
        self.assertEqual(p2["detail"]["backend"], "python_sim_fallback")

        p3 = mod._pillar_3_tick_combat_varstore(None)
        self.assertTrue(p3["pass"], f"pillar 3 fallback failed: {p3}")
        self.assertEqual(p3["detail"]["backend"], "python_sim_fallback")

        # Pure-Python bench runs real sim.env via sim.benchmark
        b = mod._bench_python_fallback(100, 10, 20)
        self.assertEqual(b["backend"], "python_sim_fallback")
        self.assertGreater(b["single_agent"]["ticks_per_sec"], 1000.0)
        self.assertGreater(b["multi_agent"]["agent_ticks_per_sec"], 1000.0)

        # Pure-Python emit-trace HITSPLAT.value_b matches C11 landed (0 or 1)
        obs, _, _, backend = mod._run_sim_for_trace(None, ticks=40, seed=42, player_name="FallbackHero")
        self.assertEqual(backend, "python_fallback")
        hitsplats = [ev for rec in obs for ev in rec["events"] if ev["type"] == "HITSPLAT"]
        self.assertTrue(hitsplats, "expected HITSPLAT events in python fallback trace")
        for hs in hitsplats:
            self.assertIn(hs["value_b"], (0, 1), f"HITSPLAT.value_b must be landed (0|1), got {hs}")
            if hs["value_a"] > 0:
                self.assertEqual(hs["value_b"], 1)


if __name__ == "__main__":
    unittest.main()
