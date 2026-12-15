# AlphaLab 任务目标：港股纯盯盘高胜率异动规则与过滤条件挖掘

## 0. 任务背景与边界

本任务服务于 `hk-watch-alphalab` 的**纯盯盘**引擎：只做行情监控、看板展示和人工决策提醒，
**不包含任何下单、撤单、改单、资金划转或券商交易接口**。因此不需要也不允许优化执行策略、
仓位或交易收益曲线；优化目标是**告警质量**。

- 目标标的：`07709.HK`（南方两倍做多海力士，2x 每日杠杆 ETF）
- 关联基准：`KRX:000660`（SK海力士）
- 运行环境：先阅读工作区根目录的 `objective.md` 与本适配器注入的 `domain_knowledge.md`。
- 规则必须可以直接被 `watcher/core/rule_matcher.py` 解释执行，不得引入实时 LLM 推理或重型黑盒模型。

## 1. 核心目标（Objective）

为港股纯盯盘系统挖掘一组**可解释、低误报、样本外稳健**的盘中异动触发规则与特征阈值。

### 主评估指标（Primary Metric）

- `precision`（最大化）：规则触发后，未来 `K ∈ {15, 30, 60}` 分钟窗口内出现有效单边波动的
  **精确率**，对三个窗口取平均：
  - 触发时点：规则在已完结 K 线 `t` 的收盘价 `C_t` 触发（5 分钟 K 线，`t` 为 K 线开始时间，
    评估时使用该 K 线收盘后才可得的信息）。
  - 对每个 `K`：未来 `K` 分钟窗口为后续 `K / 5` 根 K 线 `t+1 … t+K/5`。
  - 有利最大偏移 `MFE_K = (max(high_{t+1..t+K/5}) - C_t) / C_t * 100%`。
  - 净收益 `net_K = (close_{t+K/5} - C_t) / C_t * 100%`（纯盯盘、无交易成本）。
  - 一次触发在窗口 `K` 上为“有效”，当且仅当 `MFE_K > 1.5%` 且 `net_K > 0`。
  - `precision_K = 有效触发数_K / 总触发数`；`precision = mean(precision_15, precision_30, precision_60)`。
  - 三个窗口的精确率必须分别写入 `metrics.json`。

### 硬性约束（Hard Constraints）

1. **刷屏约束**：单个候选规则在单个标的、单个交易日内的平均有效触发次数（验证集统计）应在
   **1 至 4 次**之间；超过 5 次/日直接判为无效。若最终合并多条规则，合并规则的
   单标的日均触发次数也必须控制在 1 至 4 次之间。训练集上频率不低于 1 次/日但需重点检查
   验证集和测试集，避免只在训练集活跃。
2. **结构化规则**：规则必须输出为结构化条件表达式与参数（指标名、比较符、阈值、冷却秒数、
   回落重置阈值、适用时段），禁止无法在流式引擎中毫秒级计算的黑盒模型。
3. **可解释性**：每条规则必须能用一句话解释经济含义，且每条条件对应 `domain_knowledge.md`
   中已定义的指标。
4. **无泄漏**：严格满足第 3 节的因果性与时段隔离要求。

### 次要评估指标（Secondary Metrics）

- `precision_15`、`precision_30`、`precision_60`
- `avg_triggers_per_day`（验证集，单标的日均触发次数）
- `trigger_count`、`coverage_days`、`recall_at_frequency`（可选）
- `train_precision`、`val_precision`、`test_precision`（分别按同样口径计算）
- 平均 `MFE` 与平均 `net`（可选）

选择阈值与规则组合时**只使用训练集与验证集**；测试集只能用于最终报告和样本外稳健性审计，
不得反复据此调参。

## 2. 数据契约（Data Contract）

- 数据文件：`../data/processed/hk_watch_dataset.parquet`（相对于 AlphaLab workspace 的上一级；
  实际路径以任务配置 `data_path` 为准）
- 时间戳：`timestamp`，Asia/Hong_Kong（HKT）时区的 K 线**开始时间**，5 分钟粒度。
- 核心字段：

| 字段 | 说明 |
|---|---|
| `timestamp` | HKT 时间戳（5 分钟 K 线开始时间） |
| `symbol` | 标的代码，如 `07709.HK` |
| `session` | 时段标签；数据集中只保留连续交易时段的行 |
| `open`, `high`, `low`, `close` | 5 分钟 OHLC |
| `volume` | 5 分钟成交量 |
| `turnover` | 5 分钟成交额（港币）；免费源可能以 `close * volume` 近似 |
| `ref_index_ret` | 关联基准在 t 时点的 15 分钟收益率（%），即 `benchmark_15m_ret_pct` 的别名 |

- 数据文件还可能包含 `vwap_deviation_pct`、`volume_ratio_20m`、`atr_norm_move`、
  `benchmark_15m_ret_pct`、`benchmark_5m_ret_pct`、`spread_vs_expected_2x_pct`、
  `ret_1m_pct`、`ret_5m_pct`、`ret_15m_pct`、`ret_30m_pct` 等**严格因果**特征列。
  规则中可以引用这些指标名，但评估框架必须保证计算口径与 watcher 一致。
- **严格时间顺序划分**：前 70% 交易日/行作为训练集，中间 15% 作为验证集，最后 15% 作为样本外测试集。
  不得随机打乱；同一天不得跨集合。若按行切分，必须保证集合间时间严格递增。
- 所有特征只能由 `≤ t` 的连续交易 K 线计算。

## 3. 防泄漏与港股特殊审计规则（Critic 必查项）

1. **严格因果性**：`t` 时刻是否触发告警，只能使用 `≤ t` 时刻已完结 K 线计算的特征；严禁使用
   当日收盘价、全天均量、未来窗口归一化或任何未来信息。特征中的历史同时段均量只能来自
   **已完结的前 N 个交易日**，不能来自当日未来。
2. **时段隔离**：仅允许在 `CONTINUOUS_AM`（09:30–12:00）与 `CONTINUOUS_PM`（13:00–16:00）
   触发业务告警；开市前竞价（`PRE_OPEN_CAS`）与收市竞价（`CLOSING_UCM`）价格不得混入
   滚动均量、VWAP、ATR 或振幅计算。数据集中若出现非连续交易时段行，必须过滤。
3. **强制冷却模拟**：回测评估规则表现时，必须模拟规则自身的 `cooldown_seconds`（例如 30 分钟）。
   同一标的、同一规则触发后，冷却窗口内即使条件再次满足也不得计入触发次数或收益统计。
   抗抖动配置有 `reset_metric` 时，冷却结束后仍需等 `reset_below` / `reset_above` 条件满足
   才允许再次触发；评估框架必须与 `rule_matcher.py` 的状态机一致。
4. **杠杆品种特性**：`07709.HK` 是 2x 每日杠杆产品，存在隔夜跳空、复利路径依赖与波动率衰减；
   关联基准 SK海力士在 KRX 的交易时段与港股不同（KRX 15:30 收市 ≈ HKT 14:30）。14:30 之后
   ETF 仍在交易，关联基准的 15 分钟收益可能不更新，规则研发必须评估这种“基准已收市”状态的
   误报/漏报，并考虑使用波动率自适应阈值与联动偏离度。不要把杠杆 ETF 的长期净值表现当作规则目标。

## 4. 可用指标（与实时引擎完全一致）

规则只能引用 `alphalab_task/domain_knowledge.md` 中列出的 watcher 指标，主要包括：

- `vwap_deviation_pct`, `day_vwap`
- `volume_ratio_5m`, `volume_ratio_20m`, `volume_5m`, `volume_20m`, `baseline_volume_5m`, `baseline_volume_20m`
- `atr14`, `atr_norm_move`
- `ret_1m_pct`, `ret_5m_pct`, `ret_15m_pct`, `ret_30m_pct`, `session_ret_pct`
- `benchmark_15m_ret_pct`, `benchmark_5m_ret_pct`, `benchmark_close`, `benchmark_stale_seconds`
- `spread_vs_expected_2x_pct`
- 原始 `open`, `high`, `low`, `close`, `volume`, `turnover`

指标异常（如不足 14 根连续 K 线、没有历史基线）时 watcher 返回空值并抑制触发，评估时同样处理。

## 5. 交付产物要求

工作区至少生成：

1. `data_report/`：探索报告（schema / statistics / findings），说明数据覆盖、缺口、交易日与分布。
2. `playbook.md`：跨实验积累的规则挖掘经验、失败教训与下一轮假设。
3. `framework/`：因果规则评估框架与自动化测试（无泄漏、冷却、时段、边界测试）；至少包含
   `dataset.py`、`features.py`、`rules.py`、`evaluate.py`、`metrics.py`、`run_eval.py`。
4. `experiments/{name}/`：每个实验包含 `rule_spec.yaml` 与 `run_experiment.py`；
   `results/metrics.json` 写入上述指标；`debrief.md` 写入分析结论。
5. **`best_rules.yaml`**（工作区根目录，标准交付物）：可直接被 `watcher` 加载的规则集，
   包含 `version`、`generated_by`、`symbols`、`rules`，结构见下方契约。可同时保留
   `experiments/*/best_rules.yaml`，但根目录文件是最终导出源。
6. `reports/` 与 `reports/overview.md`：里程碑报告和总结。

## 6. 规则文件交付契约（rules.yaml）

```yaml
version: "2026.12.15-v1"
generated_by: "alphalab-campaign-01"
symbols:
  - code: "07709.HK"
    name: "南方两倍做多海力士"
    benchmark: "KRX:000660"
    allowed_sessions: ["CONTINUOUS_AM", "CONTINUOUS_PM"]

rules:
  - id: "vol_breakout_vwap"
    name: "放量突破日内VWAP且波动率确认"
    enabled: true
    priority: "HIGH"           # LOW / MEDIUM / HIGH / CRITICAL
    conditions:
      - metric: "volume_ratio_20m"
        op: ">"                # > >= < <= == !=
        value: 2.35
      - metric: "vwap_deviation_pct"
        op: ">"
        value: 1.15
      - metric: "atr_norm_move"
        op: ">"
        value: 1.40
    anti_spam:
      cooldown_seconds: 1800
      reset_metric: "vwap_deviation_pct"
      reset_below: 0.40        # 或 reset_above
  - id: "underlying_lag_divergence"
    name: "关联正股异动但杠杆ETF响应滞后"
    enabled: true
    priority: "CRITICAL"
    conditions:
      - metric: "benchmark_15m_ret_pct"
        op: ">"
        value: 1.20
      - metric: "spread_vs_expected_2x_pct"
        op: "<"
        value: -0.65
    anti_spam:
      cooldown_seconds: 1200
      reset_metric: "spread_vs_expected_2x_pct"
      reset_above: -0.20
```

约束：

- `id` 全局唯一；`conditions` 为 AND 组合；条件指标名必须属于 watcher 支持集合。
- `cooldown_seconds` 必须为非负数；`anti_spam` 若设置 `reset_metric`，必须且只能设置
  `reset_below` 或 `reset_above` 之一。
- 不要在规则中写入 token、密钥、账户信息或下单指令。规则文件只描述只读告警逻辑。

## 7. 导出与闭环

AlphaLab 完成后，由 `alphalab_task/export_rules.py` 将最优规则导出到
`watcher/config/rules.yaml`：

```bash
python alphalab_task/export_rules.py \
  --workspace runs/campaign-01 \
  --out watcher/config/rules.yaml
```

导出时会校验指标、时段、条件比较符、冷却与重置字段。交易时段之外的结果不得作为规则触发。
周末再把本周实时告警日志（由 watcher 页面/日志归档）并入 `hk_watch_dataset.parquet`，
基于最新 `playbook.md` 做下一轮增量优化，并更新 `rules.yaml`。
