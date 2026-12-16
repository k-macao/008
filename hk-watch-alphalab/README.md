# HK Watch AlphaLab

港股行情离线研究与确定性盘中盯盘骨架。实时信号执行不调用 LLM；AlphaLab 只用于离线提出候选阈值，候选须经独立时段验证后才导入 YAML。告警仅供信息提示，不构成投资建议或自动交易指令。

## 快速开始

```bash
cd hk-watch-alphalab
python -m venv .venv
. .venv/bin/activate                 # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
pytest -q

# 演示 CSV 回放（只监控 watchlist 中的标的）
python -m watcher.main --csv sample_ticks.csv --max-ticks 4 --verbose

# 带本地看板运行（行情 feed 持续时看板持续可用）
python -m watcher.main --csv sample_ticks.csv --delay 1 --dashboard --port 8000

# 把采集的 JSONL 原始数据加时段标签、因果特征并写成 Parquet
python -m watcher.collectors.hk_feed data/raw/watcher_ticks.jsonl data/processed/ticks.parquet

# 导出 AlphaLab 规则候选（需 JSON 输入，先审阅/样本外验证）
python alphalab_task/export_rules.py candidate_rules.json watcher/config/rules.yaml
```

`sample_ticks.csv` 是演示数据，不是实时行情。若未提供供应商实现，程序不会访问或假装连接任何行情 API。生产接入请实现 `watcher.collectors.hk_feed.TickFeed`，将供应商事件规范成 `symbol,timestamp,price,volume,bid,ask`，并确认 `volume` 为单笔/增量量；source timestamp 必须携带正确时区。只有可信市场状态源明确报告 VCM 时，才设置可选字段 `vcm_active=true`。`FailoverFeed` 可将适配器主源和备用源串联，接入方还应处理供应商累计量重置和来源切换审计。

## 行情/规则运行

- **主循环**：`watcher/main.py` — `python -m watcher.main --help`
- **时段**：`watcher/core/session_tagger.py` — 香港时区，标记开市前、早市、午休、午市、收市竞价（CAS）、VCM、休市；VCM 必须由可信状态事件显式给出。
- **指标**：`watcher/core/indicator_engine.py` — 实时 VWAP、只用此前 tick 的量比、会话内涨跌、关联偏离和价差。
- **规则**：`watcher/core/rule_matcher.py` — YAML 条件确定性匹配，按 symbol/rule 冷却去重；午休、休市、VCM 默认禁止信号规则。
- **健康**：`watcher/core/health_guard.py` — 延迟、断流间隔、乱序和大幅跳价提示；异常行情不产生正常规则告警。
- **接入**：`watcher/collectors/hk_feed.py` — CSV 回放、可插拔 Feed 接口、Failover 与原始 JSONL/Parquet。
- **输出**：`watcher/outputs/notifier.py` — 本地告警审计；可选 Webhook / PushPlus / Telegram。复制 `.env.example` 为 `.env` 后设置通知密钥才会发外部消息。PushPlus 会发送实际通知，切勿在无人值守环境无意开启。
- **看板**：`watcher/outputs/dashboard.py` — FastAPI 内存态 JSON/HTML dashboard（在应用中 `uvicorn.run(create_app(state), host="0.0.0.0", port=8000)` 即可启动）。

监控标的和正股/指数/汇率映射在 `watcher/config/watchlist.yaml`；默认映射是示意，部署前应审查和替换。规则位于 `watcher/config/rules.yaml`。交易日历请在 `sessions.yaml` 填入 HKEX 官方假期及特殊交易日；空日历仅按周末做基础判断，不能用于正式实盘。

## 离线研究与防泄漏

`data/raw/` 保留原始记录，`data/processed/` 产物包含 `session_tag` 和因果特征。量比基线使用 `shift(1)`，按 symbol、日期和 session 分组，VWAP/涨跌只由当前及此前的观测计算。关联行情只接受时间不晚于主标的且在配置时差内的观测。

`alphalab_task/objective.md` 定义优化目标、时间切分与防未来函数契约；`domain_knowledge.md` 记录交易时段、VCM、结构性产品风险先验。自动检查在 `tests/test_no_leakage.py`，涵盖时段边界、午休/跨会话重置、量比的历史窗口和未来关联行情拒绝。

日历和具体产品交易规则可能变化。请以 HKEX 当前公告、交易日历和授权行情源为准，并先在纸上/回放环境评估延迟、缺失、价差、除权及公司行动处理，再启用通知。

离线回归与 CSV 回放 smoke test 由仓库根目录 `.github/workflows/hk-watch.yml` 执行。
