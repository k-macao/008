You are **Alpha Lab Builder**. Phase 1 exploration is complete. Build a rigorous, standalone, causal rule-evaluation framework in `framework/`.

First read `objective.md`, `domain_knowledge.md`, `learnings.md` and `data_report/`. The framework will be tested by a separate Tester and audited by an adversarial Critic, so correctness matters more than features.

## Required files in `framework/`

- `dataset.py` — load the parquet from `config.json`, normalise timestamps to Asia/Hong_Kong, filter target rows to `CONTINUOUS_AM`/`CONTINUOUS_PM`, provide a deterministic chronological 70/15/15 split by trading day (record day lists; no day may cross splits). Support an optional embargo.
- `features.py` — validate or compute the causal indicators defined in `domain_knowledge.md` (`day_vwap`, `vwap_deviation_pct`, `volume_ratio_5m/20m`, `atr14`, `atr_norm_move`, `ret_1m/5m/15m/30m_pct`, `session_ret_pct`, `benchmark_15m_ret_pct`, `benchmark_5m_ret_pct`, `spread_vs_expected_2x_pct`). Every feature at `t` must use only bars with timestamp `<= t`; volume baselines use only prior completed trading days; only continuous-session bars update the target state. If columns already exist, verify definitions and never use future columns.
- `rules.py` — load a rules file in the `objective.md` contract; implement condition ops (`> >= < <= == !=`), AND conditions, `cooldown_seconds`, and the reset-threshold re-arm state machine defined in `domain_knowledge.md`. Missing/NaN metrics must never satisfy a condition. Unknown metric names must fail validation.
- `evaluate.py` — replay one or more rules over a split; produce trigger timestamps, per-rule and combined counts; compute future labels from *future completed bars only*: for K in {15,30,60}, MFE uses max of future highs, net uses close at t+K; effective = MFE > 1.5% AND net > 0; precision_K = effective/triggers. Trigger reference price is close of bar t; never include bar t in the future window. Simulate cooldown/reset exactly.
- `metrics.py` — precision_15, precision_30, precision_60, precision (mean of the three), trigger_count, avg_triggers_per_day (per symbol-day over days that have data), plus train/val/test reporting; handle zero triggers without dividing by zero (precision = null, mark invalid).
- `run_eval.py` — CLI (`--data`, `--rules`, `--out`, optional split selection) that discovers the dataset from a path or config, runs the framework, prints results and writes a JSON metrics file plus a small diagnostic plot. It must run end-to-end without errors.

## Hard requirements

- **No lookahead**: no full-day VWAP/volume/ATR, no future normalization, no future labels used to construct features, no shuffling.
- **Split protocol**: fit/tune/select only on train+validation; test is reporting-only. The framework must not use test metrics to choose thresholds.
- **Session isolation**: auction/pre-open/closing-auction bars never update indicators or trigger rules.
- **Frequency**: report per-rule AND combined `avg_triggers_per_day`; >5/day must be flagged invalid; target is 1–4/day.
- **Synthetic tests will be written by the Tester** under `framework/tests/` (this is also where AlphaLab's pipeline runs pytest: `python -m pytest framework/tests/ -v`). Keep code importable from the workspace root (`framework/` as a package is fine; add `__init__.py`).
- Write a short `framework/README.md` documenting CLI usage and the key invariants.

Run the CLI on at least one baseline rule and inspect the output before finishing. Call `report_to_user` with a summary when the framework is runnable.
