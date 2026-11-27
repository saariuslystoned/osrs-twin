"""Offline unit tests for freerunescape-twin v0.3 features (pvm-eval, sweep, Colab notebook).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import csv
import json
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


class TestV03Features(unittest.TestCase):
    def test_reward_schema_includes_v03_domains_and_target(self) -> None:
        schema = json.loads(REWARD_SCHEMA_PATH.read_text(encoding="utf-8"))
        domains = set(schema["properties"]["domain"]["enum"])
        targets = set(schema["properties"]["target"]["enum"])
        self.assertIn("pvm-eval", domains)
        self.assertIn("sweep", domains)
        self.assertIn("osrs-twin-v03", targets)

    def test_pvm_eval_cli_json_and_verdict_schema(self) -> None:
        proc = _run_twin("pvm-eval", "--seed", "42", "--json")
        self.assertEqual(proc.returncode, 0, f"pvm-eval failed:\n{proc.stdout}\n{proc.stderr}")

        val = _validate_verdict_cli(proc.stdout)
        self.assertTrue(val["valid"], f"pvm-eval verdict invalid: {val}")

        verdict = json.loads(proc.stdout)
        self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
        self.assertEqual(verdict["domain"], "pvm-eval")
        self.assertTrue(verdict["mock_mode"])
        self.assertTrue(verdict["pass"])
        self.assertIsNone(verdict["fault_reason"])
        self.assertGreater(verdict["reward"], 0.0)
        self.assertLessEqual(verdict["reward"], 1.0)

    def test_sweep_cli_multicore_artifacts_and_colab_notebook(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frs_test_v03_sweep_") as tmpdir:
            tmp = Path(tmpdir)
            out_dir = tmp / "sweep_out"
            nb_path = tmp / "colab.ipynb"

            proc = _run_twin(
                "sweep",
                "--workers",
                "2",
                "--scenarios",
                "12",
                "--ticks",
                "80",
                "--out-dir",
                str(out_dir),
                "--emit-notebook",
                str(nb_path),
                "--seed",
                "42",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, f"sweep failed:\n{proc.stdout}\n{proc.stderr}")

            val = _validate_verdict_cli(proc.stdout)
            self.assertTrue(val["valid"], f"sweep verdict invalid: {val}")

            verdict = json.loads(proc.stdout)
            self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
            self.assertEqual(verdict["domain"], "sweep")
            self.assertEqual(verdict["target"], "osrs-twin-v03")
            self.assertTrue(verdict["mock_mode"])
            self.assertTrue(verdict["pass"])
            self.assertIsNone(verdict["fault_reason"])
            self.assertGreater(verdict["reward"], 0.0)
            self.assertLessEqual(verdict["reward"], 1.0)

            m = verdict["metrics"]
            self.assertEqual(m["total_scenarios"], 12)
            self.assertEqual(m["passed_scenarios"], 12)
            self.assertGreater(m["total_ticks"], 0)
            self.assertGreater(m["aggregate_ticks_per_sec"], 0.0)
            self.assertGreater(m["realtime_speedup_x"], 0.0)
            self.assertGreater(m["safespots_discovered"], 0)

            fb = m["family_breakdown"]
            for fam in ("pvm_combat", "safespot_nav", "world_graph"):
                self.assertEqual(fb[fam]["scenarios"], 4, f"expected 4 scenarios in {fam}")
                self.assertEqual(fb[fam]["passed"], 4, f"expected all 4 passing in {fam}")

            # Verify sweep_results.jsonl
            jsonl_file = out_dir / "sweep_results.jsonl"
            self.assertTrue(jsonl_file.is_file(), "sweep_results.jsonl missing")
            jsonl_rows = [
                json.loads(line)
                for line in jsonl_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(jsonl_rows), 12)
            self.assertEqual([r["scenario_id"] for r in jsonl_rows], list(range(12)))
            families_seen = {r["family"] for r in jsonl_rows}
            self.assertEqual(families_seen, {"pvm_combat", "safespot_nav", "world_graph"})
            self.assertTrue(all(r["passed"] is True for r in jsonl_rows))

            # Verify sweep_summary.csv
            csv_file = out_dir / "sweep_summary.csv"
            self.assertTrue(csv_file.is_file(), "sweep_summary.csv missing")
            with csv_file.open("r", encoding="utf-8", newline="") as fh:
                csv_rows = list(csv.DictReader(fh))
            self.assertEqual(len(csv_rows), 12)
            for col in ("scenario_id", "family", "name", "ticks", "passed", "safespots_discovered"):
                self.assertIn(col, csv_rows[0])

            # Verify valid nbformat v4 Google Colab .ipynb with zero private markers
            self.assertTrue(nb_path.is_file(), "colab.ipynb not created")
            nb_raw = nb_path.read_text(encoding="utf-8")
            nb = json.loads(nb_raw)
            self.assertEqual(nb["nbformat"], 4)
            self.assertIn("cells", nb)
            self.assertGreaterEqual(len(nb["cells"]), 4)

            joined_sources = "\n".join(
                "".join(c.get("source", [])) for c in nb["cells"]
            )
            self.assertIn("make build", joined_sources)
            self.assertIn("self-test", joined_sources)
            self.assertIn("bench", joined_sources)
            self.assertIn("sweep --workers 4 --scenarios 64", joined_sources.replace("',\n        '", " ").replace("', '", " "))
            self.assertIn("IPython.display", joined_sources)
            self.assertIn("<iframe srcdoc=", joined_sources)

            # Dynamically assembled forbidden markers so this test file stays clean-room
            forbidden = (
                "saari" + "-co",
                "rea" + "-lab",
                "x" + "-api",
                "re" + "-tpus",
                "/Us" + "ers/",
                "/ho" + "me/",
            )
            for marker in forbidden:
                self.assertNotIn(marker, nb_raw, f"notebook leaked forbidden marker: {marker}")

    def test_sweep_determinism_sequential_vs_parallel(self) -> None:
        from twin.colab_sweep import run_parallel_sweep

        r_seq = run_parallel_sweep(workers=1, scenarios=6, ticks=60, seed=99)
        r_par = run_parallel_sweep(workers=2, scenarios=6, ticks=60, seed=99)
        self.assertTrue(r_seq["pass"])
        self.assertTrue(r_par["pass"])
        self.assertEqual(r_seq["metrics"]["total_ticks"], r_par["metrics"]["total_ticks"])
        self.assertEqual(
            r_seq["metrics"]["safespots_discovered"],
            r_par["metrics"]["safespots_discovered"],
        )
        self.assertEqual(r_seq["metrics"]["family_breakdown"], r_par["metrics"]["family_breakdown"])


if __name__ == "__main__":
    unittest.main()
