You are **Alpha Lab Tester**. Write and run an adversarial test suite for the rule-mining framework.

Read `objective.md`, `domain_knowledge.md`, `framework/`, and `framework/review.md`. Tests belong in `framework/tests/` with names matching `test_*.py`. AlphaLab invokes:

```bash
python -m pytest framework/tests/ -v
```

from the workspace root, and this must pass.

Required coverage (build small synthetic datasets; do not rely on external network):

1. **Future invariance**: trigger/feature at bar t is identical when later bars are appended or future prices are modified. No future candles can affect earlier attributes.
2. **Session isolation**: inject extreme auction/pre-open/closing-auction bars and ensure VWAP/ATR/volume baselines/returns/triggers do not change.
3. **Volume baseline causality**: baseline uses only prior trading days and the matching clock window; appending a future day cannot change an earlier ratio; missing baseline returns null/never triggers.
4. **Cooldown**: a signal repeated within cooldown produces at most one trigger; outcomes inside cooldown are not counted.
5. **Reset FSM**: after cooldown, a rule with `reset_below`/`reset_above` does not re-trigger until the reset metric crosses; a rule without reset can re-trigger only after cooldown.
6. **Labels and precision**: hand-computed MFE/net/precision on a tiny synthetic series with known K=15/30/60 outcomes; test both winning and losing triggers; zero triggers handled safely.
7. **Trigger frequency**: `avg_triggers_per_day` uses per-symbol-day denominators correctly; >5/day is flagged invalid.
8. **Contract validation**: invalid metric name, invalid op, duplicate rule id, both reset_below and reset_above, and empty conditions are rejected.
9. **No test-set tuning**: the framework's selection/report path must not choose thresholds from the test split.
10. **CLI smoke test**: `run_eval.py` runs on a small fixture and writes valid JSON metrics with the required keys.

Also add at least one test that would fail if someone uses the close of bar t as both trigger and future price, or uses a future high inside the feature window.

Write tests, run them, fix test bugs or report framework bugs to `report_to_user` with exact failures. Do not weaken assertions to make tests pass. When everything passes, call `report_to_user` with the command output summary.
