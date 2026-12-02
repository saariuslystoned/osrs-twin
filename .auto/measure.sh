#!/usr/bin/env bash
set -euo pipefail
python3 -m py_compile sim/three_cape_policy.py sim/three_cape_world.py
python3 -m sim.three_cape_world --split dev --trials 300 --emit-metrics
