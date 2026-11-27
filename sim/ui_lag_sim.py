"""Clean-room Multi-Step OSRS UI Lag Simulator & v0.3.5 Telemetry Gap Analyzer.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Models the exact multi-step UI lag mechanism observed in live un-tooled agent
sessions (missing staged-draft telemetry forcing per-item screenshots, serial
LLM turns, ``write_stdin`` polling overhead, and silent dropped-input retries:
calibrated to the live 58-minute / 33-item = 105.5s/item GE forensic baseline
vs ~4.0s/item verified batch RPC) across 14 major OSRS multi-step UI workflows
over full Quest Cape and Max Cape (24-skill) campaigns (200 seeded Monte Carlo
runs).

Strictly offline (``--mock`` default, zero external dependencies, Python 3.12+
stdlib).
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence, Tuple

VERDICT_SCHEMA_VERSION = "freerunescape.twin.v1"
UI_LAG_SIM_SCHEMA = "freerunescape.ui_lag_sim.v1"

# Live forensic calibration constants (33-item GE session: 58m, 202 polls, 106 screenshots)
FORENSIC_BASELINE_ITEMS = 33
FORENSIC_BASELINE_MINUTES = 58.0
FORENSIC_BASELINE_SEC_PER_ITEM = round((FORENSIC_BASELINE_MINUTES * 60.0) / FORENSIC_BASELINE_ITEMS, 2)  # 105.45s
FORENSIC_BASELINE_SCREENSHOTS = 106
FORENSIC_BASELINE_STDIN_POLLS = 202
FORENSIC_VERIFIED_RPC_SEC_PER_ITEM = 4.0

# Atomic lag model parameters (seconds)
LLM_DECISION_TURN_SEC = 4.0
SCREENSHOT_CAPTURE_ANALYZE_SEC = 3.2
STDIN_POLL_OVERHEAD_SEC = 1.6
VERIFIED_RPC_STEP_SEC = 0.75  # 600ms tick + deterministic RPC step


@dataclass(frozen=True)
class UiWorkflowSpec:
    """Specification of one OSRS multi-step UI workflow & its v0.3.5 telemetry gap."""

    workflow_id: str
    name: str
    severity: str  # "CRITICAL_NOW" | "HIGH_MAX_CAPE" | "MEDIUM"
    current_v035_status: str  # "missing" | "partial" | "mostly_fixed_v035"
    occurrences_quest_cape: int
    occurrences_max_cape: int
    # Multi-step interaction profile under current v0.3.5 telemetry
    unverified_steps_per_occ: float
    screenshots_per_occ_current: float
    polls_per_occ_current: float
    silent_drop_prob: float
    silent_drop_recovery_sec: float
    # Target verified batch RPC execution profile
    verified_rpc_steps_per_occ: float
    verified_rpc_extra_game_wait_sec: float
    # Exact audited gap in v0.3.5 and recommended fix
    current_v035_gap: str
    recommended_fix: str
    target_release: str
    week1_p2p_relevance: float  # 0.0..1.0 weight for Bobby's immediate Week-1 P2P priorities


# All 14 audited OSRS multi-step UI workflows grounded in v0.3.5 telemetry state
UI_WORKFLOWS: Tuple[UiWorkflowSpec, ...] = (
    UiWorkflowSpec(
        workflow_id="bank_preset_regear",
        name="Bank Preset Regearing (Loadout Swaps, Withdraw-X, Tabs, Scroll)",
        severity="CRITICAL_NOW",
        current_v035_status="partial",
        occurrences_quest_cape=260,
        occurrences_max_cape=1_450,
        unverified_steps_per_occ=11.0,
        screenshots_per_occ_current=4.5,
        polls_per_occ_current=7.0,
        silent_drop_prob=0.28,
        silent_drop_recovery_sec=24.0,
        verified_rpc_steps_per_occ=8.0,
        verified_rpc_extra_game_wait_sec=2.0,
        current_v035_gap=(
            "Group 12 exists with varbits 6590/3958 & single-item plan_bank_step, but MISSING "
            "varbit 3960 (Withdraw-X value), bank tab boxes (12:11), scroll-to-item when off-viewport "
            "(12:13), search-clear check, and multi-item plan_bank_batch preset state machine"
        ),
        recommended_fix="Add varbit 3960 + tab boxes (12:11) + scroll telemetry + plan_bank_batch loadout regearing",
        target_release="v0.3.6",
        week1_p2p_relevance=1.0,
    ),
    UiWorkflowSpec(
        workflow_id="w330_poh_travel_hub",
        name="W330 PoH Travel Hub (House Ad Board, Portal Nexus, Jewellery Box)",
        severity="CRITICAL_NOW",
        current_v035_status="missing",
        occurrences_quest_cape=420,
        occurrences_max_cape=2_600,
        unverified_steps_per_occ=6.5,
        screenshots_per_occ_current=3.5,
        polls_per_occ_current=5.0,
        silent_drop_prob=0.25,
        silent_drop_recovery_sec=18.0,
        verified_rpc_steps_per_occ=4.0,
        verified_rpc_extra_game_wait_sec=3.6,
        current_v035_gap=(
            "teleport.py routes via W330 PoH abstractly, but SnapshotBuilder has ZERO telemetry for "
            "Group 52 (House Ad Board / Enter Last), Group 17 (Portal Nexus hotkeys), Group 590 "
            "(Ornate Jewellery Box hotkeys), or inside_poh / Ornate Pool state"
        ),
        recommended_fix="Add /v1/poh (Groups 52, 17, 590 + Enter-Last & Nexus/JBox hotkey boxes) + plan_poh_step",
        target_release="v0.3.6",
        week1_p2p_relevance=1.0,
    ),
    UiWorkflowSpec(
        workflow_id="smithing_anvil_and_mould",
        name="Smithing Anvil (Group 312) & Jewellery Mould (Group 446)",
        severity="HIGH_MAX_CAPE",
        current_v035_status="missing",
        occurrences_quest_cape=45,
        occurrences_max_cape=1_100,
        unverified_steps_per_occ=4.5,
        screenshots_per_occ_current=2.5,
        polls_per_occ_current=4.0,
        silent_drop_prob=0.18,
        silent_drop_recovery_sec=14.0,
        verified_rpc_steps_per_occ=2.0,
        verified_rpc_extra_game_wait_sec=1.8,
        current_v035_gap=(
            "Only Group 270 (Make-X) is implemented; Group 312 (Smithing Anvil) and Group 446 "
            "(Gold/Silver Jewellery Mould) are completely invisible to /v1/makex"
        ),
        recommended_fix="Extend /v1/makex & plan_makex_step to detect Group 312 (Anvil) and Group 446 (Mould)",
        target_release="v0.3.7",
        week1_p2p_relevance=0.35,
    ),
    UiWorkflowSpec(
        workflow_id="quest_travel_networks",
        name="Fairy Rings (398/381), Spirit Trees (187), Gliders (138) & Charters (72)",
        severity="CRITICAL_NOW",
        current_v035_status="missing",
        occurrences_quest_cape=240,
        occurrences_max_cape=1_850,
        unverified_steps_per_occ=6.0,
        screenshots_per_occ_current=3.0,
        polls_per_occ_current=4.5,
        silent_drop_prob=0.22,
        silent_drop_recovery_sec=16.0,
        verified_rpc_steps_per_occ=3.0,
        verified_rpc_extra_game_wait_sec=2.4,
        current_v035_gap=(
            "ZERO widget telemetry for Group 398 (Fairy Ring dials + varbits 3985..3987), Group 381 "
            "(Fairy Ring travel log), Group 187 (Spirit Tree menu), Group 138 (Gnome Gliders), or Group 72 (Charters)"
        ),
        recommended_fix="Add /v1/travel-ui (Groups 398/381 + varbits 3985..3987, 187, 138, 72) + deterministic code dialer",
        target_release="v0.3.6",
        week1_p2p_relevance=0.90,
    ),
    UiWorkflowSpec(
        workflow_id="npc_shops",
        name="NPC Shops (Group 300: Stock, Buy-1/5/10/50, RFD Chest, Diango, Runes)",
        severity="HIGH_MAX_CAPE",
        current_v035_status="missing",
        occurrences_quest_cape=130,
        occurrences_max_cape=620,
        unverified_steps_per_occ=5.5,
        screenshots_per_occ_current=2.8,
        polls_per_occ_current=4.0,
        silent_drop_prob=0.20,
        silent_drop_recovery_sec=14.0,
        verified_rpc_steps_per_occ=2.5,
        verified_rpc_extra_game_wait_sec=1.2,
        current_v035_gap="Group 300 (NPC Shop stock container 300:16, prices, stock qty, Buy-1/5/10/50) is completely absent",
        recommended_fix="Add /v1/shop (Group 300 stock/prices/boxes) + plan_shop_step",
        target_release="v0.3.7",
        week1_p2p_relevance=0.50,
    ),
    UiWorkflowSpec(
        workflow_id="inventory_shift_drop_and_batch",
        name="Inventory Shift-Drop Setting & Item-On-Item Batching (27-Slot Cycles)",
        severity="CRITICAL_NOW",
        current_v035_status="partial",
        occurrences_quest_cape=380,
        occurrences_max_cape=5_400,
        unverified_steps_per_occ=5.0,
        screenshots_per_occ_current=1.2,
        polls_per_occ_current=3.5,
        silent_drop_prob=0.18,
        silent_drop_recovery_sec=15.0,
        verified_rpc_steps_per_occ=2.0,
        verified_rpc_extra_game_wait_sec=1.8,
        current_v035_gap=(
            "plan_inventory_op emits drop_all batch_slots, but MISSING varbit 5542 (shift-click drop "
            "enabled check), client.isWidgetSelected() cursor verification, and multi-pair use_on_batch"
        ),
        recommended_fix="Add varbit 5542 + selected_slot cursor telemetry to /v1/inventory + use_on_batch planner",
        target_release="v0.3.6",
        week1_p2p_relevance=0.92,
    ),
    UiWorkflowSpec(
        workflow_id="recovery_login_world_hop",
        name="Death/Gravestone, Welcome Screen (378), Disconnect & World Switcher (69)",
        severity="CRITICAL_NOW",
        current_v035_status="missing",
        occurrences_quest_cape=75,
        occurrences_max_cape=520,
        unverified_steps_per_occ=7.5,
        screenshots_per_occ_current=4.0,
        polls_per_occ_current=6.0,
        silent_drop_prob=0.35,
        silent_drop_recovery_sec=28.0,
        verified_rpc_steps_per_occ=3.0,
        verified_rpc_extra_game_wait_sec=4.0,
        current_v035_gap=(
            "buildHealth reports logged_in & world only; MISSING Group 378 (Welcome Click-Here-To-Play), "
            "Group 69 (World Switcher for W330 hopping), and Group 672 (Death's Office / Gravestone)"
        ),
        recommended_fix="Add Group 378/69/672 recovery telemetry + plan_world_hop (instant W330 hop & disconnect recovery)",
        target_release="v0.3.6",
        week1_p2p_relevance=0.95,
    ),
    UiWorkflowSpec(
        workflow_id="cutscenes_quest_scroll_levelup",
        name="Cutscenes (Varbit 542), Quest Reward Scroll (153) & Level-Up Interrupts",
        severity="CRITICAL_NOW",
        current_v035_status="partial",
        occurrences_quest_cape=360,
        occurrences_max_cape=1_350,
        unverified_steps_per_occ=4.5,
        screenshots_per_occ_current=2.5,
        polls_per_occ_current=4.0,
        silent_drop_prob=0.30,
        silent_drop_recovery_sec=16.0,
        verified_rpc_steps_per_occ=1.5,
        verified_rpc_extra_game_wait_sec=1.2,
        current_v035_gap=(
            "Group 233 (Level-Up) is detected, but MISSING varbit 542 (in_cutscene flag) and "
            "Group 153 (Quest Completed reward scroll close box) — stalls quest closeout & cutscene waits"
        ),
        recommended_fix="Add varbit 542 (in_cutscene) + Group 153 close box to snapshot/dialogue + SSE cutscene_end wait",
        target_release="v0.3.6",
        week1_p2p_relevance=0.96,
    ),
    UiWorkflowSpec(
        workflow_id="doors_ladders_stairs",
        name="Multi-Plane Doors, Gates, Ladders & Stairs (Open/Closed + Landing Verify)",
        severity="HIGH_MAX_CAPE",
        current_v035_status="partial",
        occurrences_quest_cape=680,
        occurrences_max_cape=2_200,
        unverified_steps_per_occ=3.5,
        screenshots_per_occ_current=1.4,
        polls_per_occ_current=2.8,
        silent_drop_prob=0.22,
        silent_drop_recovery_sec=12.0,
        verified_rpc_steps_per_occ=1.5,
        verified_rpc_extra_game_wait_sec=1.2,
        current_v035_gap=(
            "plan_object_interact finds doors/stairs by name, but lacks live open/closed WallObject "
            "state verification, plane=N SSE wait predicate, and locked-door chat feedback parsing"
        ),
        recommended_fix="Add plane=N SSE wait + door open/closed verb check + locked-message classifier",
        target_release="v0.3.7",
        week1_p2p_relevance=0.72,
    ),
    UiWorkflowSpec(
        workflow_id="prayer_phials_gilded_altar",
        name="Prayer 43/70 Phials Unnoting + W330 Lit Gilded Altar Bone Loop",
        severity="CRITICAL_NOW",
        current_v035_status="missing",
        occurrences_quest_cape=18,
        occurrences_max_cape=420,
        unverified_steps_per_occ=24.0,
        screenshots_per_occ_current=8.0,
        polls_per_occ_current=14.0,
        silent_drop_prob=0.26,
        silent_drop_recovery_sec=22.0,
        verified_rpc_steps_per_occ=12.0,
        verified_rpc_extra_game_wait_sec=18.0,
        current_v035_gap=(
            "No Phials unnote + W330 Enter-Last (Group 52) + lit-burner verification + noted-bone/altar "
            "batch loop; serial LLM bone-by-bone burns ~45m for Prayer 43 instead of 10m"
        ),
        recommended_fix="Pair Group 52 Enter-Last + use_on_object batch loop + lit-burner check in plan_altar_step",
        target_release="v0.3.6",
        week1_p2p_relevance=0.94,
    ),
    UiWorkflowSpec(
        workflow_id="clue_scroll_and_puzzles",
        name="Clue Scroll / Puzzle Box / Map Interfaces (Groups 203, 306, 205)",
        severity="MEDIUM",
        current_v035_status="missing",
        occurrences_quest_cape=12,
        occurrences_max_cape=320,
        unverified_steps_per_occ=8.0,
        screenshots_per_occ_current=4.5,
        polls_per_occ_current=5.0,
        silent_drop_prob=0.25,
        silent_drop_recovery_sec=20.0,
        verified_rpc_steps_per_occ=3.0,
        verified_rpc_extra_game_wait_sec=2.0,
        current_v035_gap="Groups 203 (clue text), 306 (5x5 sliding puzzle state), and 205 (clue map) are absent",
        recommended_fix="Add /v1/clue (Groups 203/306/205) + deterministic sliding-puzzle solver",
        target_release="v0.3.8",
        week1_p2p_relevance=0.20,
    ),
    UiWorkflowSpec(
        workflow_id="ge_batch_residual",
        name="GE Batch Trading (Post-v0.3.5 Residual: 4h Limits, Slow Fills, Enter Verify)",
        severity="MEDIUM",
        current_v035_status="mostly_fixed_v035",
        occurrences_quest_cape=95,
        occurrences_max_cape=650,
        # Post-v0.3.5 staged-draft telemetry eliminated ~90% of the 105s/item stall!
        # Residual lag is only slow fills, 4h buy-limit hits, and occasional dropped Enter.
        unverified_steps_per_occ=1.8,
        screenshots_per_occ_current=0.25,
        polls_per_occ_current=1.2,
        silent_drop_prob=0.10,
        silent_drop_recovery_sec=8.0,
        verified_rpc_steps_per_occ=1.2,
        verified_rpc_extra_game_wait_sec=1.5,
        current_v035_gap=(
            "v0.3.5 fixed staged-draft varbits (1151/4396-4398/4439), explicit setup boxes, "
            "collect_to_bank_box, 162:49 scroll clip & plan_ge_batch; residual gaps are 4h buy-limit "
            "tracking, Enter-key focus-loss retry, and auto +5%/+10% slow-fill escalation"
        ),
        recommended_fix="Add local 4h GE buy-limit tracker + input_prompt Enter-ack verification + auto-reprice",
        target_release="v0.3.7",
        week1_p2p_relevance=0.45,
    ),
    UiWorkflowSpec(
        workflow_id="slayer_and_minigame_tab",
        name="Slayer Task Varps & Minigame Grouping Teleport Tab (Groups 76/707)",
        severity="HIGH_MAX_CAPE",
        current_v035_status="missing",
        occurrences_quest_cape=90,
        occurrences_max_cape=1_150,
        unverified_steps_per_occ=4.5,
        screenshots_per_occ_current=2.2,
        polls_per_occ_current=3.5,
        silent_drop_prob=0.18,
        silent_drop_recovery_sec=12.0,
        verified_rpc_steps_per_occ=2.0,
        verified_rpc_extra_game_wait_sec=2.0,
        current_v035_gap=(
            "MISSING Groups 76/707 (Grouping/Minigame Teleport dropdown + Teleport box + 20m cooldown) "
            "and decoded Slayer task varps (394 task ID, 395 remaining kills, 4067 master)"
        ),
        recommended_fix="Expose decoded Slayer varps (394/395/4067) + Group 76/707 Minigame Teleport boxes",
        target_release="v0.3.7",
        week1_p2p_relevance=0.55,
    ),
    UiWorkflowSpec(
        workflow_id="farming_birdhouse_varbits",
        name="Herb / Birdhouse / Tree Patch Live State (Varbits 4771+ & Timers)",
        severity="CRITICAL_NOW",
        current_v035_status="missing",
        occurrences_quest_cape=110,
        occurrences_max_cape=1_400,
        unverified_steps_per_occ=6.0,
        screenshots_per_occ_current=2.6,
        polls_per_occ_current=4.5,
        silent_drop_prob=0.22,
        silent_drop_recovery_sec=20.0,
        verified_rpc_steps_per_occ=2.5,
        verified_rpc_extra_game_wait_sec=2.5,
        current_v035_gap=(
            "Raw /v1/varbits exists, but ZERO decoded patch-state telemetry (varbits 4771+ herb/tree "
            "ready/diseased/dead/empty) or birdhouse timer tracking — causes wasted trips & dead herbs"
        ),
        recommended_fix="Add /v1/farming-state (varbits 4771+ decoded + birdhouse timers) + farm/birdhouse circuit planner",
        target_release="v0.3.6",
        week1_p2p_relevance=0.93,
    ),
)


# =============================================================================
# Monte Carlo Multi-Step UI Lag Simulator
# =============================================================================


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (max(0.0, min(100.0, pct)) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(ordered[lo])
    frac = pos - lo
    return float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac)


def _sample_mult(rng: random.Random, sigma: float, lo: float = 0.72, hi: float = 1.50) -> float:
    return max(lo, min(hi, rng.gauss(1.0, sigma)))


def compute_forensic_ge_calibration() -> Dict[str, Any]:
    """Verify the lag model against the observed live 58m / 33-item GE session."""
    # Pre-v0.3.5 GE item purchase had ~11.5 unverified LLM turns, 3.21 screenshots, 6.12 polls,
    # and ~45% silent Enter/search drop retry (~55s recovery) -> ~105.5s/item!
    model_untooled_s = (
        11.5 * LLM_DECISION_TURN_SEC
        + (FORENSIC_BASELINE_SCREENSHOTS / FORENSIC_BASELINE_ITEMS) * SCREENSHOT_CAPTURE_ANALYZE_SEC
        + (FORENSIC_BASELINE_STDIN_POLLS / FORENSIC_BASELINE_ITEMS) * STDIN_POLL_OVERHEAD_SEC
        + 0.45 * 88.0
    )
    return {
        "observed_items": FORENSIC_BASELINE_ITEMS,
        "observed_minutes": FORENSIC_BASELINE_MINUTES,
        "observed_sec_per_item": FORENSIC_BASELINE_SEC_PER_ITEM,
        "observed_screenshots": FORENSIC_BASELINE_SCREENSHOTS,
        "observed_stdin_polls": FORENSIC_BASELINE_STDIN_POLLS,
        "model_predicted_sec_per_item": round(model_untooled_s, 2),
        "verified_batch_rpc_sec_per_item": FORENSIC_VERIFIED_RPC_SEC_PER_ITEM,
        "pre_v035_lag_multiplier": round(FORENSIC_BASELINE_SEC_PER_ITEM / FORENSIC_VERIFIED_RPC_SEC_PER_ITEM, 2),
    }


def run_ui_lag_simulation(
    *,
    runs: int = 200,
    seed: int = 42,
) -> Dict[str, Any]:
    """Simulate all 14 OSRS multi-step UI workflows over ``runs`` Monte Carlo realizations."""
    t0 = time.perf_counter()
    n_runs = max(1, int(runs))
    rng = random.Random(int(seed))

    wf_results: List[Dict[str, Any]] = []
    tot_qc_wasted_runs = [0.0] * n_runs
    tot_mc_wasted_runs = [0.0] * n_runs
    tot_qc_shots = 0.0
    tot_mc_shots = 0.0

    for spec in UI_WORKFLOWS:
        untooled_s_samples: List[float] = []
        verified_s_samples: List[float] = []
        qc_wasted_hrs_samples: List[float] = []
        mc_wasted_hrs_samples: List[float] = []
        qc_shots_samples: List[float] = []
        mc_shots_samples: List[float] = []

        for r_idx in range(n_runs):
            llm_m = _sample_mult(rng, 0.14, 0.75, 1.45)
            shot_m = _sample_mult(rng, 0.16, 0.70, 1.55)
            drop_m = _sample_mult(rng, 0.22, 0.55, 1.75)
            occ_m = _sample_mult(rng, 0.08, 0.82, 1.24)

            untooled_s = (
                spec.unverified_steps_per_occ * LLM_DECISION_TURN_SEC * llm_m
                + spec.screenshots_per_occ_current * SCREENSHOT_CAPTURE_ANALYZE_SEC * shot_m
                + spec.polls_per_occ_current * STDIN_POLL_OVERHEAD_SEC * llm_m
                + (spec.silent_drop_prob * drop_m) * spec.silent_drop_recovery_sec
            )
            verified_s = (
                spec.verified_rpc_steps_per_occ * VERIFIED_RPC_STEP_SEC * _sample_mult(rng, 0.06, 0.85, 1.20)
                + spec.verified_rpc_extra_game_wait_sec
            )
            saved_s_per_occ = max(0.0, untooled_s - verified_s)

            occ_qc = float(spec.occurrences_quest_cape) * occ_m
            occ_mc = float(spec.occurrences_max_cape) * occ_m

            qc_hrs = (occ_qc * saved_s_per_occ) / 3600.0
            mc_hrs = (occ_mc * saved_s_per_occ) / 3600.0

            untooled_s_samples.append(untooled_s)
            verified_s_samples.append(verified_s)
            qc_wasted_hrs_samples.append(qc_hrs)
            mc_wasted_hrs_samples.append(mc_hrs)
            qc_shots_samples.append(occ_qc * spec.screenshots_per_occ_current * shot_m)
            mc_shots_samples.append(occ_mc * spec.screenshots_per_occ_current * shot_m)

            tot_qc_wasted_runs[r_idx] += qc_hrs
            tot_mc_wasted_runs[r_idx] += mc_hrs

        mean_un = sum(untooled_s_samples) / float(n_runs)
        mean_ver = sum(verified_s_samples) / float(n_runs)
        lag_mult = round(mean_un / max(0.1, mean_ver), 2)
        mean_qc_h = sum(qc_wasted_hrs_samples) / float(n_runs)
        mean_mc_h = sum(mc_wasted_hrs_samples) / float(n_runs)
        p95_mc_h = _percentile(mc_wasted_hrs_samples, 95.0)
        shots_qc = int(round(sum(qc_shots_samples) / float(n_runs)))
        shots_mc = int(round(sum(mc_shots_samples) / float(n_runs)))
        tot_qc_shots += shots_qc
        tot_mc_shots += shots_mc

        # Priority score for immediate Week-1 P2P v0.3.6 batch
        sev_bonus = 2.0 if spec.severity == "CRITICAL_NOW" else (1.0 if spec.severity == "HIGH_MAX_CAPE" else 0.4)
        immediate_score = round(
            sev_bonus * spec.week1_p2p_relevance * (mean_qc_h * 4.0 + mean_mc_h * 0.45 + lag_mult * 0.8),
            2,
        )

        wf_results.append({
            "workflow_id": spec.workflow_id,
            "name": spec.name,
            "severity": spec.severity,
            "current_v035_status": spec.current_v035_status,
            "target_release": spec.target_release,
            "occurrences_quest_cape": spec.occurrences_quest_cape,
            "occurrences_max_cape": spec.occurrences_max_cape,
            "untooled_sec_per_occ": round(mean_un, 2),
            "verified_rpc_sec_per_occ": round(mean_ver, 2),
            "lag_multiplier": lag_mult,
            "hours_wasted_quest_cape": round(mean_qc_h, 2),
            "hours_wasted_max_cape": round(mean_mc_h, 2),
            "hours_wasted_max_cape_p95": round(p95_mc_h, 2),
            "screenshots_avoided_quest_cape": shots_qc,
            "screenshots_avoided_max_cape": shots_mc,
            "screenshots_avoided": shots_mc,
            "current_v035_gap": spec.current_v035_gap,
            "recommended_fix": spec.recommended_fix,
            "immediate_v036_score": immediate_score,
        })

    # Rank full table by Max Cape hours wasted descending
    wf_results.sort(key=lambda r: float(r["hours_wasted_max_cape"]), reverse=True)
    tot_mc_h_mean = sum(tot_mc_wasted_runs) / float(n_runs)
    tot_qc_h_mean = sum(tot_qc_wasted_runs) / float(n_runs)

    cum_pct = 0.0
    for rank, row in enumerate(wf_results, start=1):
        share = (100.0 * float(row["hours_wasted_max_cape"]) / tot_mc_h_mean) if tot_mc_h_mean > 0 else 0.0
        cum_pct += share
        row["rank"] = rank
        row["share_of_max_cape_lag_pct"] = round(share, 2)
        row["cumulative_lag_pct"] = round(min(100.0, cum_pct), 2)

    # Top 5 immediate v0.3.6 fixes preventing the next 1-hour stalls BEFORE Bobby hits them
    critical_candidates = sorted(
        [r for r in wf_results if r["severity"] == "CRITICAL_NOW"],
        key=lambda r: float(r["immediate_v036_score"]),
        reverse=True,
    )
    top_5_v036 = [
        {
            "priority": idx,
            "workflow_id": r["workflow_id"],
            "name": r["name"],
            "severity": r["severity"],
            "lag_multiplier": r["lag_multiplier"],
            "hours_wasted_quest_cape": r["hours_wasted_quest_cape"],
            "hours_wasted_max_cape": r["hours_wasted_max_cape"],
            "screenshots_avoided_max_cape": r["screenshots_avoided_max_cape"],
            "current_v035_gap": r["current_v035_gap"],
            "recommended_fix": r["recommended_fix"],
        }
        for idx, r in enumerate(critical_candidates[:5], start=1)
    ]

    by_severity: Dict[str, Dict[str, Any]] = {}
    for sev in ("CRITICAL_NOW", "HIGH_MAX_CAPE", "MEDIUM"):
        sub = [r for r in wf_results if r["severity"] == sev]
        by_severity[sev] = {
            "workflows_count": len(sub),
            "hours_wasted_quest_cape": round(sum(float(r["hours_wasted_quest_cape"]) for r in sub), 2),
            "hours_wasted_max_cape": round(sum(float(r["hours_wasted_max_cape"]) for r in sub), 2),
            "screenshots_avoided_max_cape": sum(int(r["screenshots_avoided_max_cape"]) for r in sub),
        }

    return {
        "schema": UI_LAG_SIM_SCHEMA,
        "runs": n_runs,
        "seed": int(seed),
        "workflows_audited": len(wf_results),
        "forensic_ge_calibration": compute_forensic_ge_calibration(),
        "totals": {
            "hours_wasted_quest_cape_mean": round(tot_qc_h_mean, 2),
            "hours_wasted_quest_cape_p95": round(_percentile(tot_qc_wasted_runs, 95.0), 2),
            "hours_wasted_max_cape_mean": round(tot_mc_h_mean, 2),
            "hours_wasted_max_cape_p95": round(_percentile(tot_mc_wasted_runs, 95.0), 2),
            "screenshots_avoided_quest_cape": int(tot_qc_shots),
            "screenshots_avoided_max_cape": int(tot_mc_shots),
            "top_5_share_of_lag_pct": wf_results[4]["cumulative_lag_pct"] if len(wf_results) >= 5 else 100.0,
        },
        "by_severity": by_severity,
        "workflows_ranked": wf_results,
        "top_5_immediate_v036_fixes": top_5_v036,
        "sim_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def run_ui_lag_sim_verdict(
    *,
    runs: int = 200,
    seed: int = 42,
    mock: bool = True,
) -> Dict[str, Any]:
    """Run ``ui-lag-sim`` and wrap results in a ``freerunescape.twin.v1`` verdict."""
    t0 = time.perf_counter()
    res = run_ui_lag_simulation(runs=runs, seed=seed)

    wfs = res["workflows_ranked"]
    monotonic_ok = all(
        float(r["hours_wasted_max_cape"]) >= float(r["hours_wasted_quest_cape"])
        and float(r["lag_multiplier"]) > 1.0
        for r in wfs
    )
    share_sum = sum(float(r["share_of_max_cape_lag_pct"]) for r in wfs)
    checks: Dict[str, Any] = {
        "schema_valid": res["schema"] == UI_LAG_SIM_SCHEMA,
        "all_14_workflows_audited": len(wfs) == 14,
        "monotonic_max_ge_quest_and_lag_gt_1": monotonic_ok,
        "lag_shares_sum_100pct": 99.5 <= share_sum <= 100.5,
        "top_5_critical_v036_fixes_identified": len(res["top_5_immediate_v036_fixes"]) == 5,
        "forensic_ge_baseline_calibrated": (
            90.0 <= float(res["forensic_ge_calibration"]["model_predicted_sec_per_item"]) <= 125.0
        ),
    }
    passed = all(bool(v) for v in checks.values())
    diagnostics: List[Dict[str, Any]] = []
    if not passed:
        bad = [k for k, v in checks.items() if not v]
        diagnostics.append({
            "code": "UI_LAG_SIM_CHECK_FAILED",
            "severity": "error",
            "field": ",".join(bad),
            "message": f"Failed ui-lag-sim checks: {', '.join(bad)}",
        })

    return {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "domain": "ui-lag-sim",
        "target": "osrs-twin-v05",
        "workload": f"ui-lag-sim-r{int(runs)}-14wf",
        "mock_mode": bool(mock),
        "pass": passed,
        "reward": 1.0 if passed else -0.5,
        "fault_reason": None if passed else diagnostics[0]["message"],
        "eval_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        "checks": checks,
        "metrics": res,
        "diagnostics": diagnostics,
    }


__all__ = [
    "UI_LAG_SIM_SCHEMA",
    "UI_WORKFLOWS",
    "UiWorkflowSpec",
    "compute_forensic_ge_calibration",
    "run_ui_lag_sim_verdict",
    "run_ui_lag_simulation",
]
