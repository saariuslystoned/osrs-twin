# Autoresearch Loop: OSRS 3-Cape (Quest + Diary + Max) Strategy & Agent-Economics Optimizer

## Objective
Minimize **`blended_3cape_cost`** (`18.0 * calendar_days + 0.25 * api_usd`, lower is better — true **wall-clock calendar days** + API spend!) across a full coupled OSRS **Quest Cape + Achievement Diary Cape + Max Cape** campaign in the locked CRN discrete-event simulator (`sim/three_cape_world.py`, updated with **post-Oct 2024 Wintertodt Warmth** where cold ignores HP and crate GP scales up to `2.4x` with high non-combat skills), while keeping organic human-likeness `>= 80.0`, chaos-stress wipe rate `<= 10.0%/100h`, and strict OSRS prerequisite / GP-cashflow / automation-budget invariants intact.

## Metrics
- **Primary**: `blended_3cape_cost` (unit: `pts`, direction: **lower** is better; every `-1h` saves `1.0` and every `-$4` API spend saves `1.0`)
- **Secondary**: `hours_to_3capes`, `calendar_days`, `quest_cape_days`, `diary_cape_days`, `api_usd`, `api_usd_per_hr`, `min_gp_m`, `cash_detour_h`, `end_gp_m`, `p99_hours`, `wipe_prob_pct`, `reflex_local_pct`, `reflex_sme2_ms`, `human_likeness_score`

## How to Run
- `./.auto/measure.sh` — runs 300 deterministic CRN trials on `dev` and prints `METRIC name=value` lines (~0.6s).
- `./.auto/checks.sh` — enforces SHA-256 lock on `sim/three_cape_world.py`, clean-room audit, unit tests, and 300-trial disjoint chaos `stress_gate` (`+25%` buyable prices, `-25%` flip yields, `+20%` stalls, `1.5x` boss wipes, `human_likeness_score >= 80`).

## Files in Scope
- **`sim/three_cape_policy.py`** — **ONLY file to edit!**

## Off Limits (STRICT)
- NEVER edit `sim/three_cape_world.py`, `tests/test_three_cape_sim.py`, `.auto/measure.sh`, `.auto/checks.sh`, or `scripts/clean-room-audit.sh`.
- NEVER embed host paths or private organization strings (clean-room audit will fail closed).

## High-Leverage Axes to Explore in `sim/three_cape_policy.py`
1. **Eliminate the Cashflow Crunch (`cash_detour_h = 130h` dev / `306h` stress!):**
   - Reorder high-profit skills (`Slayer`, `agil_sepulchre`, `rc_bloods`, `thiev_plunder`, `hunt_herbiboar`, `mine_mlm`/`mine_volcanic`, `wc_redwoods`) BEFORE expensive buyables (`Prayer`, `Herblore`, `Construction`, `Crafting`, `Smithing`, `own_poh_84`, `rigour_unlock`).
   - Test cost-optimal methods (`pray_ensouled_heads` vs `pray_gilded_altar` vs `pray_chaos_altar`, `con_mahogany_homes` vs `con_mythical_capes` vs `con_mahogany_tables`, `craft_glassmake` vs `craft_battlestaves`/`craft_dhide`, `cook_karambwans_1t` vs `cook_wines`, `rc_zmi`/`rc_lavas`/`rc_bloods`).
   - Tune `flip_reserve_m` (`12M..30M`) so liquid GE flipping capital compounds throughout the entire 3-Cape timeline without starving buyables.
2. **Reallocate the Bounded `100.0`-Point `automation_budget` Toward Action-Dense Bottlenecks:**
   - Baseline splits `12.5` evenly across all 8 tracks (`0..25` each, sum `<= 100`).
   - Inspect where total actions & API `$` concentrate (`quest_dialogue_nav`, `world_object_gathering`, `banking_presets`, `combat_slayer_guard`, `reflex_ui_promotion`, `poh_teleport_hub`, `skilling_make_x`, `ge_flip_batching`) and concentrate the 100 points on the highest marginal `$/pt` and `h/pt` tracks!
3. **Reflex Tier-0 Operating Point (`reflex_prompt_tokens`, `tau_readonly`, `tau_ui`, `tau_mutating`, `max_chain`):**
   - Test tightening `reflex_prompt_tokens` (`108 -> 64`, cutting M5 Max SME2 latency `84ms -> 25ms` + cloud token cost, while avoiding `< 60` truncation cliff).
   - Test calibrated `tau_readonly` (`0.95..0.975`), `tau_ui` (`0.965..1.00`, paired with `reflex_ui_promotion` budget!), `tau_mutating` (`0.985..1.01`), and `max_chain` (`5..6`) within `human_likeness_score >= 80`.
4. **Unlock, Quest, Diary & Combat Synergy Sequencing:**
   - Unlock `farm_quests_34`, `bone_voyage`, `fairy_rings`, `varrock_lumby_ardy_med`, `graceful_unlock`, and `Magic 55` as early as possible so passive Farming/Birdhouse/Battlestaff/travel multipliers compound from Day 1.
   - Post-2024 Wintertodt uses Warmth (ignores HP) and crate GP scales up to `2.4x` with high non-combat skills: test deferring `fm_wintertodt` (`50->99`) to mid/late game vs early Forester's Campfire `33->50`!
   - Test `ranged` chinning stop level (`85..95`, `longrange` vs `rapid`) and `Slayer` before final Melee/Magic/Ranged 99 cleanup so zero passive Slayer combat XP is wasted post-99.
   - Test `lamp_priority` (`Runecraft`, `Agility`, `Herblore`, `Prayer`, `Mining`, `Fishing`) and `own_poh_84` timing (early transit multiplier vs late GP cost).
   - Test `fish_tempoross` / `fish_barbarian` (`+free Agility & Strength XP`) / `fish_karambwans`, `mine_granite_3t` vs `mine_volcanic`, `agil_sepulchre` vs `agil_seers_kandarin`, `rc_bloods` vs `rc_zmi` vs `rc_lavas`.

## Rules of Engagement
- Call `init_experiment(name="osrs-twin-3cape", metric="blended_3cape_cost", unit="pts", direction="lower")` ONCE at the start.
- Run the untouched baseline FIRST with `run_experiment` so all subsequent gains are cleanly anchored.
- Make ONE clear, hypothesis-driven change per experiment; always inspect secondary metrics (`cash_detour_h`, `api_usd`, `hours_to_3capes`, `wipe_prob_pct`, `reflex_local_pct`, `min_gp_m`) in your reasoning so you target the true remaining bottleneck!
