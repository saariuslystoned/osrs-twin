"""Offline unit tests for freerunescape-twin v0.4 features (train-rl, replay-policy, sweep --vec-envs).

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
_EXTERNAL_URL_RE = re.compile(r"(?:https?://|//cdn\.|//fonts\.)", re.IGNORECASE)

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


def _forbidden_markers() -> tuple[str, ...]:
    return (
        "saari" + "-co",
        "rea" + "-lab",
        "x" + "-api",
        "re" + "-tpus",
        "/Us" + "ers/",
        "/ho" + "me/",
    )


class TestV04Features(unittest.TestCase):
    def test_reward_schema_includes_v04_domains_and_target(self) -> None:
        schema = json.loads(REWARD_SCHEMA_PATH.read_text(encoding="utf-8"))
        domains = set(schema["properties"]["domain"]["enum"])
        targets = set(schema["properties"]["target"]["enum"])
        self.assertIn("train-rl", domains)
        self.assertIn("replay-policy", domains)
        self.assertIn("osrs-twin-v04", targets)

    def test_train_rl_stdlib_ppo_save_and_replay_policy(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frs_test_v04_rl_") as tmpdir:
            tmp = Path(tmpdir)
            policy_path = tmp / "p.json"
            replay1_path = tmp / "r.html"
            replay2_path = tmp / "r2.html"
            replay_region_path = tmp / "r_region.html"

            # 1. train-rl (PPO, stdlib, save-policy + render-replay)
            proc = _run_twin(
                "train-rl",
                "--algo",
                "ppo",
                "--backend",
                "stdlib",
                "--envs",
                "32",
                "--updates",
                "15",
                "--horizon",
                "24",
                "--save-policy",
                str(policy_path),
                "--render-replay",
                str(replay1_path),
                "--seed",
                "42",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, f"train-rl failed:\n{proc.stdout}\n{proc.stderr}")
            val = _validate_verdict_cli(proc.stdout)
            self.assertTrue(val["valid"], f"train-rl verdict invalid: {val}")

            verdict = json.loads(proc.stdout)
            self.assertEqual(verdict["schema_version"], "freerunescape.twin.v1")
            self.assertEqual(verdict["domain"], "train-rl")
            self.assertEqual(verdict["target"], "osrs-twin-v04")
            self.assertTrue(verdict["mock_mode"])
            self.assertTrue(verdict["pass"])
            self.assertIsNone(verdict["fault_reason"])
            self.assertGreater(verdict["reward"], 0.0)
            self.assertLessEqual(verdict["reward"], 1.0)

            m = verdict["metrics"]
            self.assertEqual(m["algo"], "ppo")
            self.assertEqual(m["backend"], "stdlib")
            self.assertGreater(m["final_eval_reward"], m["initial_eval_reward"])
            self.assertGreater(m["env_steps_per_sec"], 0.0)
            self.assertTrue(policy_path.is_file(), "policy JSON checkpoint missing")
            self.assertTrue(replay1_path.is_file(), "rendered replay HTML missing")

            policy_doc = json.loads(policy_path.read_text(encoding="utf-8"))
            self.assertEqual(policy_doc.get("schema_version"), "freerunescape.policy.v1")

            html1 = replay1_path.read_text(encoding="utf-8")
            self.assertIn("<canvas", html1)
            self.assertIn('id="frs-viewer-data"', html1)
            self.assertIn('id="policy-telemetry-card"', html1)
            self.assertIn('id="policy-reward-sparkline"', html1)
            self.assertIn('"policy_meta":', html1)
            self.assertEqual(_EXTERNAL_URL_RE.findall(html1), [], "replay HTML must have zero external URLs")
            for marker in _forbidden_markers():
                self.assertNotIn(marker, html1, f"replay1 leaked forbidden marker: {marker}")

            # 2. replay-policy from saved JSON checkpoint (default arena)
            proc2 = _run_twin(
                "replay-policy",
                "--policy",
                str(policy_path),
                "--ticks",
                "40",
                "--out",
                str(replay2_path),
                "--seed",
                "42",
                "--json",
            )
            self.assertEqual(proc2.returncode, 0, f"replay-policy failed:\n{proc2.stdout}\n{proc2.stderr}")
            val2 = _validate_verdict_cli(proc2.stdout)
            self.assertTrue(val2["valid"], f"replay-policy verdict invalid: {val2}")

            verdict2 = json.loads(proc2.stdout)
            self.assertEqual(verdict2["schema_version"], "freerunescape.twin.v1")
            self.assertEqual(verdict2["domain"], "replay-policy")
            self.assertEqual(verdict2["target"], "osrs-twin-v04")
            self.assertTrue(verdict2["mock_mode"])
            self.assertTrue(verdict2["pass"])
            self.assertTrue(verdict2["checks"]["has_canvas"])
            self.assertTrue(verdict2["checks"]["has_policy_telemetry"])
            self.assertTrue(verdict2["checks"]["zero_external_urls"])
            self.assertEqual(verdict2["metrics"]["ticks"], 40)
            self.assertTrue(replay2_path.is_file())

            html2 = replay2_path.read_text(encoding="utf-8")
            self.assertIn("<canvas", html2)
            self.assertIn('id="policy-telemetry-card"', html2)
            self.assertIn('id="policy-reward-sparkline"', html2)
            self.assertEqual(_EXTERNAL_URL_RE.findall(html2), [])

            # Extract embedded JSON payload and verify per-tick policy telemetry
            m_payload = re.search(
                r'<script id="frs-viewer-data" type="application/json">(.*?)</script>',
                html2,
                re.DOTALL,
            )
            self.assertIsNotNone(m_payload, "embedded JSON payload missing")
            payload = json.loads(m_payload.group(1).replace("<\\/", "</"))
            self.assertIn("policy_meta", payload)
            self.assertEqual(len(payload["frames"]), 40)
            first_policy = payload["frames"][0]["policy"]
            self.assertIn("action_name", first_policy)
            self.assertEqual(len(first_policy["probs"]), 10)
            self.assertEqual(len(first_policy["mask"]), 10)
            self.assertAlmostEqual(sum(first_policy["probs"]), 1.0, places=2)

            # 3. replay-policy on synthetic 64x64 Lumbridge region (--region 50_50)
            proc3 = _run_twin(
                "replay-policy",
                "--policy",
                str(policy_path),
                "--region",
                "50_50",
                "--ticks",
                "30",
                "--out",
                str(replay_region_path),
                "--seed",
                "42",
                "--json",
            )
            self.assertEqual(proc3.returncode, 0, f"replay-policy region failed:\n{proc3.stdout}\n{proc3.stderr}")
            verdict3 = json.loads(proc3.stdout)
            self.assertTrue(verdict3["pass"])
            self.assertEqual(verdict3["metrics"]["region_key"], "50_50")
            self.assertTrue(replay_region_path.is_file())

    def test_train_rl_stdlib_grpo(self) -> None:
        proc = _run_twin(
            "train-rl",
            "--algo",
            "grpo",
            "--backend",
            "stdlib",
            "--envs",
            "32",
            "--updates",
            "15",
            "--horizon",
            "24",
            "--seed",
            "42",
            "--json",
        )
        self.assertEqual(proc.returncode, 0, f"train-rl grpo failed:\n{proc.stdout}\n{proc.stderr}")
        val = _validate_verdict_cli(proc.stdout)
        self.assertTrue(val["valid"], f"train-rl grpo verdict invalid: {val}")
        verdict = json.loads(proc.stdout)
        self.assertTrue(verdict["pass"])
        self.assertEqual(verdict["domain"], "train-rl")
        self.assertEqual(verdict["target"], "osrs-twin-v04")
        self.assertEqual(verdict["metrics"]["algo"], "grpo")
        self.assertGreater(verdict["metrics"]["final_eval_reward"], verdict["metrics"]["initial_eval_reward"])

    def test_sweep_vec_envs_and_colab_v04_notebook(self) -> None:
        with tempfile.TemporaryDirectory(prefix="frs_test_v04_sweep_") as tmpdir:
            nb_path = Path(tmpdir) / "colab_v04.ipynb"
            proc = _run_twin(
                "sweep",
                "--vec-envs",
                "64",
                "--scenarios",
                "6",
                "--workers",
                "1",
                "--emit-notebook",
                str(nb_path),
                "--seed",
                "42",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, f"sweep --vec-envs failed:\n{proc.stdout}\n{proc.stderr}")
            val = _validate_verdict_cli(proc.stdout)
            self.assertTrue(val["valid"], f"sweep --vec-envs verdict invalid: {val}")

            verdict = json.loads(proc.stdout)
            self.assertEqual(verdict["domain"], "sweep")
            self.assertEqual(verdict["target"], "osrs-twin-v04")
            self.assertTrue(verdict["pass"])
            self.assertTrue(verdict["checks"]["vec_env_burst_passed"])
            m = verdict["metrics"]
            self.assertEqual(m["vec_envs"], 64)
            self.assertGreater(m["vec_env_agent_ticks_per_sec"], 0.0)
            self.assertGreater(m["vec_env_realtime_speedup_x"], 0.0)

            self.assertTrue(nb_path.is_file())
            nb_raw = nb_path.read_text(encoding="utf-8")
            nb = json.loads(nb_raw)
            self.assertEqual(nb["nbformat"], 4)
            joined = "\n".join("".join(c.get("source", [])) for c in nb["cells"])
            self.assertIn("train-rl", joined)
            self.assertIn("/tmp/trained_replay.html", joined)
            self.assertIn("IPython.display", joined)
            self.assertIn("<iframe srcdoc=", joined)
            for marker in _forbidden_markers():
                self.assertNotIn(marker, nb_raw, f"notebook leaked forbidden marker: {marker}")


if __name__ == "__main__":
    unittest.main()
