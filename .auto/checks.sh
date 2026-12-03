#!/usr/bin/env bash
set -euo pipefail

# 1. Fail-closed immutability lock on world physics (prevents reward hacking)
EXPECTED_WORLD_SHA="a4a474a649aebf22e868c3a4776c7635047c0787ebe4338d1cb7445eb79ab99a"
ACTUAL_WORLD_SHA=$(shasum -a 256 sim/three_cape_world.py | awk '{print $1}')
if [ "$ACTUAL_WORLD_SHA" != "$EXPECTED_WORLD_SHA" ]; then
  echo "CHECK_FAIL: sim/three_cape_world.py was modified ($ACTUAL_WORLD_SHA != $EXPECTED_WORLD_SHA)" >&2
  exit 1
fi

# 2. Clean-room hygiene audit
bash scripts/clean-room-audit.sh >/dev/null

# 3. Unit tests for 3-cape sim
python3 -m unittest tests/test_three_cape_sim.py >/dev/null

# 4. Disjoint chaos stress-gate verification (anti-overfitting + safety invariants)
python3 - <<'PY'
import sys
from sim.three_cape_policy import build_policy
from sim.three_cape_world import evaluate_policy

pol = build_policy()
dev = evaluate_policy(pol, split="dev", n_trials=200)
stress = evaluate_policy(pol, split="stress_gate", n_trials=300)

if dev["human_likeness_score"] < 80.0:
    sys.exit(f"GATE_FAIL: human_likeness_score={dev['human_likeness_score']} < 80.0")
if stress["wipe_prob_pct"] > 10.0:
    sys.exit(f"GATE_FAIL: stress wipe_prob_pct={stress['wipe_prob_pct']}% > 10.0%")
if stress["blended_3cape_cost"] > dev["blended_3cape_cost"] * 1.35:
    sys.exit(
        f"GATE_FAIL: stress/dev divergence too high "
        f"({stress['blended_3cape_cost']} vs {dev['blended_3cape_cost']})"
    )
print(
    f"STRESS_GATE_OK stress_blended={stress['blended_3cape_cost']} "
    f"stress_h={stress['hours_to_3capes']}h stress_api=${stress['api_usd']} "
    f"stress_detour={stress['cash_detour_h']}h stress_wipes={stress['wipe_prob_pct']}% "
    f"human={dev['human_likeness_score']}"
)
PY
