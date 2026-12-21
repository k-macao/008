# hk-watch-alphalab

**AlphaLab 离线规则发现 + 港股纯盯盘（无下单）实时引擎。**

- 只读行情、只看盘、只告警：**仓库中没有任何券商、下单、撤单、改单或资金划转接口**。
- 目标标的：`07709.HK`（南方两倍做多海力士，2x 杠杆 ETF），关联基准 `KRX:000660`。
- 离线侧：`alphalab_task/` 把规则发现任务交给 Morgan Stanley MSML 的 AlphaLab。
- 可选的日线研究补充：AlphaPilot 港股日线 + Yahoo 的 KRX 000660 日线基准，独立于 5 分钟 AlphaLab 数据集。
- 实时侧：`watcher/` 以确定性方式计算因果指标、匹配规则、执行冷却去重、做数据健康守卫，并输出 DOS 复古风静态看板。
- 自动化：GitHub Actions 盘中每 15 分钟刷新页面数据；每天 4 次（默认 10:15 / 13:15 / 14:30 / 15:45 HKT）通过 PushPlus 推送微信汇总，每次附带全市场成交量 Top30 分析 + A+H 两地上市公司 H 股成交量 Top10 + 跨市场传导 20 条框架。每次推送前先抓取最新数据并写入看板数据文件，更新落盘后才发微信。

> 本工程嵌入在 `k-macao/008` 仓库中，页面地址为
> https://k-macao.github.io/008/ 。根目录 `.github/workflows/hk-watch.yml` 负责定时刷新和 Pages 发布。

## 1. 目录

```
hk-watch-alphalab/
├── alphalab_task/              # AlphaLab 离线挖掘任务包
│   ├── objective.md            # 任务目标 / 指标 / 防泄漏契约
│   ├── domain_knowledge.md     # 港股时段、杠杆 ETF、指标精确口径
│   ├── adapter/                # 已特化的 AlphaLab domain adapter（9 个 prompt + manifest）
│   ├── config_cpu.json         # AlphaLab CPU 运行配置示例
│   ├── prepare_workspace.py    # 生成隔离 workspace + config.json
│   └── export_rules.py         # best_rules.yaml -> watcher/config/rules.yaml
├── data/
│   ├── raw/                    # 原始 5m bars / AlphaPilot 日线缓存（git 忽略，可重建）
│   │   └── alphapilot/         # AlphaPilot 年度日线 Parquet 与 index.json
│   └── processed/
│       ├── hk_watch_dataset.parquet  # AlphaLab 5m 数据集（git 忽略，可重建）
│       └── hk_daily_research.parquet # 可选日线研究数据集（git 忽略，可重建）
├── watcher/
│   ├── config/
│   │   ├── watchlist.yaml      # 标的 + benchmark + 各数据源代码映射
│   │   ├── rules.yaml          # 规则契约（AlphaLab 导出目标）
│   │   └── settings.yaml       # 数据源优先级、健康阈值、推送时段
│   ├── collectors/hk_feed.py   # 同花顺 → 新浪 → 腾讯/Yahoo 多源回退
│   ├── collectors/alphapilot.py # 可选 AlphaPilot 日线 MCP 客户端
│   ├── collectors/hk_market.py # 东方财富港股成交量排行（推送时抓取）
│   ├── core/
│   │   ├── session_tagger.py   # HKT 交易时段
│   │   ├── indicator_engine.py # 严格因果的流式指标
│   │   ├── rule_matcher.py     # 规则条件 + 冷却/回落重置状态机
│   │   └── health_guard.py     # 延迟/心跳/跳价健康检查
│   ├── outputs/
│   │   ├── notifier.py         # PushPlus / Webhook / Telegram 分级通知
│   │   ├── dashboard.py        # 静态 DOS 看板生成
│   │   └── templates/          # index.html + CSS + JS（CRT 扫描线/等宽终端风）
│   └── main.py                 # 主循环 / --once 单次周期
├── scripts/build_dataset.py    # 拉取真实 5m 行情并生成 AlphaLab parquet
├── scripts/build_alphapilot_daily.py  # AlphaPilot 日线 + Yahoo 基准日线
├── tests/                      # 无泄漏、时段、冷却、健康、数据源、主流程、导出测试
├── docs/                       # GitHub Pages 产物（index.html + transmission.html + discussion.html + data/*.json）
└── external/MSML/              # 稀疏克隆的 AlphaLab 上游（git 忽略）
```

## 2. 本地运行盯盘看板

```powershell
cd hk-watch-alphalab
python -m pip install -r requirements.txt   # Python >= 3.11
python -m watcher.main --once --no-push     # 单次刷新 docs/ 数据，不发送通知
python -m watcher.main --loop --interval 60 # 本地持续监控（默认每 60 秒）
python -m pytest -q                         # 离线测试
```

- 本地先 `Copy-Item .env.example .env` 并填入 token（`.env` 已被 git 忽略），程序通过 `python-dotenv` 读取。
- `python -m watcher.main --once` 默认在推送时段才发微信；`--force-push` 或环境变量 `WATCH_FORCE_PUSH=1` 可立即发一条汇总。
- `--no-push` 仅刷新页面数据，不调用通知通道。
- 看板是纯静态页面：直接用本地静态服务器打开 `docs/index.html`，或看 GitHub Pages。

### 数据源优先级

1. **同花顺 iFinD**：需要有效的 refresh token（工作流优先读取仓库 Secret `REFRESH_TOKEN`，兼容 `ths_token`）；配置为第一优先级，覆盖 quote / bars。
2. **新浪**：免 token 的港股实时快照；新浪公开接口没有可靠的分钟历史 K 线，因此 bars 自动落到免费源。
3. **免费源**：腾讯 qt.gtimg.cn（快照）、腾讯分时接口（当日分钟线，可聚合 5m）、Yahoo Chart（5m 历史，约 60 天；1m 约 7 天）作为备选。
4. 每次回退失败会写入看板 `fetch_errors`，但只要有可用回退，在看板上会标明实际来源（`SINA`/`TENCENT`/`YAHOO`/`THS`）。
5. `settings.yaml` 中 `provider_order_quote` / `provider_order_bars` 可调整顺序。

6. **AlphaPilot（可选离线日线）**：通过 OAuth 保护的 MCP 获取港股日线，仅用于离线研究，不进入盘中 `provider_order_*` 回退序列；KRX 000660 基准仍由 Yahoo 补齐。详见 5.5。

> 仓库工作流优先读取 `REFRESH_TOKEN` Secret，未设置时回退到旧的 `ths_token`。refresh token 过期时页面会自动回退到新浪/腾讯/Yahoo；
> 更新有效 token 后无需改代码，同花顺会自动恢复为第一优先级。

## 3. 指标、冷却与健康守卫（与 AlphaLab 契约一致）

- 交易时段：`PRE_OPEN_CAS` 09:00–09:30，`CONTINUOUS_AM` 09:30–12:00，`LUNCH_BREAK` 12:00–13:00，
  `CONTINUOUS_PM` 13:00–16:00，`CLOSING_UCM` 16:00–16:10，其余 `CLOSED`。仅连续交易时段更新指标与触发规则。
- 流式指标：`day_vwap`、`vwap_deviation_pct`、`volume_ratio_{5,20}m`、`atr14`、`atr_norm_move`、
  `ret_{1,5,15,30}m_pct`、`session_ret_pct`、`benchmark_{5,15}m_ret_pct`、`benchmark_stale_seconds`、
  `spread_vs_expected_2x_pct`。完整口径见 `alphalab_task/domain_knowledge.md`。
- 冷却去重：触发后 `armed=false`，`cooldown_seconds` 内静默；有 `reset_metric` 时必须等回落/回升阈值满足才重新武装，
  无 reset 的规则冷却结束后自动重新武装。
- 健康守卫：行情时间戳延迟 **>10 秒** 或超过心跳超时，产生 `SYSTEM_HEALTH` 告警并暂停业务规则告警，
  恢复后发出恢复事件；另检测跳价。看板用 `FEED: OK / WARN / PAUSED` 显示，业务告警在 `paused` 时不进入微信推送。

## 4. GitHub Actions 与页面发布

- 工作流：仓库根目录 `.github/workflows/hk-watch.yml`（不在项目子目录内，因为 GitHub 只识别仓库根 workflow）。
- 计划任务：`*/15 1-8 * * 1-5` UTC = 港股交易时段每 15 分钟一次（HKT 09:00–16:45）。
- 每天 4 次微信推送：`settings.yaml` 的 `push.slot_times_hkt: ["10:15", "13:15", "14:30", "15:45"]`（上午 / 午后开盘 / 午后中段 / 收盘前）；
  每次触发窗口宽 `grace_minutes: 30`，按日期记录已发时段避免重复。GitHub 调度可能延迟，宽窗口可容忍。
  推送顺序固定为「先更新数据、再推送」：同一周期内先抓取行情/指标与推送专属数据（Top30、AH Top10、跨市场传导实时数据 + AI），
  把最新数据写入 `docs/data/latest.json`、`state.json`、`transmission_live.json` 落盘，之后才调用 PushPlus 发送微信；
  发送结果与已发时段再回写状态文件，由工作流随数据一并提交保存，保证后续周期不重复推送同一时段。
  每次推送包含目标盯盘摘要 + 港股成交量 Top30 + A+H 公司 H 股成交量 Top10 + 跨市场传导实时数据与 AI 分析；分别由 `top_volume.enabled` / `ah_volume.enabled` / `transmission_live.enabled` 控制。
- 工作流动作：checkout → 安装依赖 → 跑离线测试 → `watcher.main --once` → 提交 `hk-watch-alphalab/docs`
  → 上传 Pages 产物 → `actions/deploy-pages`。
- Secrets（仓库 Settings → Secrets and variables → Actions）：
  - `pushplus_token`（必需；微信推送）
  - `REFRESH_TOKEN` 或 `ths_token`（可选；有效的 iFinD refresh_token，工作流优先使用前者，过期时自动回退）
  - `deepseek_token`（可选但推荐；用于跨市场传导的 AI 分析，工作流会映射为 `DEEPSEEK_API_KEY`；缺失时仍会推送实时数据，但 AI 部分显示未配置）
- `workflow_dispatch` 可手动触发：
  - `force_summary=true`（手动运行默认勾选）：手动运行 yml 时先刷新并落盘数据、再自动推送一次汇总（不会改变每天 4 次的时间表状态）；取消勾选则只刷新页面不推送；
  - `no_push=true`：只更新页面数据、绝不推送（与 `force_summary` 同时设置时以 `no_push` 为准）。
- 页面：https://k-macao.github.io/008/ （首次启用 Pages 后生效；数据文件在 `hk-watch-alphalab/docs/data/`）。
- 跨市场传导栏目：https://k-macao.github.io/008/transmission.html （20 个案例，VIX 与英伟达单独拆解；页面展示最近一次推送时抓取的数据）。
- 七席风格讨论：https://k-macao.github.io/008/discussion.html （七个原始风格席位基于同一份已落盘数据独立投票，并列出理由）。
  长期价值席位所需的多年财报、估值、现金流、定价权等数据当前未完整接入时，会保留弃权记录，并从英文投资者风格库按数据适配性寻找候补：Howard Marks、Ray Dalio、George Soros、Stanley Druckenmiller 等；Warren Buffett、Charlie Munger、Peter Lynch、Benjamin Graham、Cathie Wood、John Bogle 等也列在库中，若缺少其风格所需数据则不强行投票。
  至少 4 张有效票才达到讨论门槛，某一方向获有效票三分之二才显示合议方向，否则明确显示分歧或票数不足。规则模拟不代表相关人士本人观点，也不构成投资建议。
- 每次工作流提交 docs 时不会再次触发自己；初始手动提交用 `[skip ci]` 避免旧测试工作流被无关改动触发。

### 推送与页面数据

- 品牌：微信推送标题固定为**章鱼 AI**，正文带“作者：章鱼 AI”；网页看板标题、顶部品牌、`meta author` 与页脚作者署名同样为**章鱼 AI**。
- 推送时抓取东方财富港股榜单，默认样本为**港股股票 + ETF/REIT**（`universe: hk_stocks_etfs`），排除成交股数会被窝轮/牛熊证扭曲的品种。默认按成交量（股，`f5`）排序；`sort_by: turnover` 可切换为成交额。
- Top30 分析包含每只股票的成交量、成交额、量比、换手率、主力净额、价格涨跌和“放量/缩量/量平 × 涨跌/主力流入流出”标签；同时输出涨跌家数、量比≥1.5 家数、主力净流入家数、成交额/量比/主力资金领头羊及行业分布。自选目标（如 `07709.HK`）进入 Top30 时会高亮并显示排名。
- A+H 两地上市公司取同一公司的 A 股和 H 股，按 **H 股成交量（股）** 排 Top10；展示 A 股/ H 股价格与涨跌、H 股成交量、H 股成交额、H 股量比和 H 股量价/资金标签。数据源为东方财富 AH 股比价，文档标注约 15 分钟延迟。
- 跨市场传导：微信推送正文附 20 条框架（含 VIX、英伟达拆解），与网页栏目同源；完整版约 2.5 万字符，需 PushPlus 会员的 10 万字额度。非会员请将 `push.include_transmission` 设为 `false`，以免触发 2 万字上限。
- 实时匹配：每次推送时用真实源数据更新 20 条因果链——Yahoo Finance 取 VIX、NVDA、TSM、TSLA、AAPL、LVMH、HXC、美债10Y、美元/CNH、黄金、铜铝、SOX 及港股映射标的；DICJ 取澳门月度 GGR；HandyBulk 取 BDI；Sina 取碳酸锂连续；东方财富取南向资金；Trading Economics 取美国 CPI 同比。AI 使用 DeepSeek，按“验证 / 部分验证 / 未验证 / 数据不足 / 事件驱动”逐条研判。数据与 AI 紧跟在推送里的跨市场传导栏目顶部，网页栏目通过 `data/transmission_live.json` 渲染。
- 配置：
  ```yaml
  push:
    include_transmission: true   # 会员 10 万字额度；免费账号建议 false
  top_volume:
    enabled: true
    top_n: 30
    universe: "hk_stocks_etfs"   # hk_stocks / hk_etfs / hk_stocks_etfs
    sort_by: "volume"            # volume / turnover
    timeout_seconds: 15
  ah_volume:
    enabled: true
    top_n: 10
    timeout_seconds: 15
  transmission_live:
    enabled: true
    ai_enabled: true
    ai_model: "deepseek-flash"
    timeout_seconds: 25
    ai_timeout_seconds: 90
  ```
- 东方财富请求在 502/网络错误时会自动切换备用节点；任一子市场榜单仍失败时，发送可用的部分榜单并标注“部分数据源失败”；全部失败时保留原有盯盘摘要并附上失败说明，不会因为榜单故障阻断推送。`force_summary` 手动推送同样附带 Top30、AH Top10 与跨市场传导。
- 页面 JSON：`docs/data/latest.json`（当前价格、指标、健康状态、规则、今日告警、推送计划）；
  `docs/data/state.json` 是跨周期幂等状态（推送时段记录、健康守卫状态），由工作流提交以跨 runner 保持。
- 实时传导文件：`docs/data/transmission_live.json`（20 条实时的驱动/映射数据与 DeepSeek AI 研判），网页栏目顶部在每次推送后更新；页面原静态 20 条案例继续作为框架说明。
- 推送周期发生时，`latest.json` 还会附带当次的 `top_volume` 快照，便于核对推送时使用的榜单数据。
- 页面风格：DOS/CRT 复古终端；使用本地 CSS/JS，无外部 CDN；红涨绿跌（港股习惯）；扫描线、等宽字体、ASCII banner、闪烁光标。

## 5. AlphaLab 离线规则挖掘

### 5.1 数据集

```powershell
cd hk-watch-alphalab
python -m pip install -r requirements-data.txt   # 含 pandas / pyarrow
python scripts/build_dataset.py --range 60d
```

生成 `data/processed/hk_watch_dataset.parquet`（连续交易时段目标 bars，5m；字段包含 `timestamp, symbol,
session, open, high, low, close, volume, turnover, ref_index_ret` 及严格因果特征列）。原始 bars 在
`data/raw/`。`data/raw` 与 `data/processed` 已 git 忽略；任何人可重新生成。当前本地样本为约 42 个交易日、
2772 行（Yahoo 5m 免费历史窗口所限）。

### 5.2 获取 AlphaLab

```powershell
cd hk-watch-alphalab
git clone --depth 1 --filter=blob:none --no-checkout https://github.com/morganstanley/MSML.git external/MSML
git -C external/MSML sparse-checkout set projects/alpha-lab
git -C external/MSML checkout
# 然后按其 README 在 projects/alpha-lab 安装 requirements（建议独立 venv；AlphaLab 有 shell 权限，务必隔离）
```

### 5.3 准备隔离 workspace 并运行

```powershell
python alphalab_task/prepare_workspace.py --workspace runs/campaign-01 --max-experiments 15
# 按提示准备 provider API key（OPENAI_API_KEY 或 ANTHROPIC_API_KEY），然后：
cd external/MSML/projects/alpha-lab
python run.py --config "../../../../runs/campaign-01/config.json" --workspace "../../../../runs/campaign-01"
```

- 任务包已包含特化 adapter（`alphalab_task/adapter/`），workspace/adapter 存在时 AlphaLab 会直接加载，不会重新生成通用时间序列 adapter。
- 默认配置 `provider=openai, model=gpt-5.2, max_experiments=15`（先小预算验证；完整 50 轮按 AlphaLab 官方说明成本较高）。
- 运行前请设置预算/API 限额；AlphaLab 会在隔离 workspace 中执行 shell、安装包和写文件。
- 完成后导出规则：

```powershell
python alphalab_task/export_rules.py --workspace runs/campaign-01 --out watcher/config/rules.yaml
```

导出脚本会校验指标、连续时段、冷却/重置字段，并只从 `best_rules.yaml`（workspace 根目录优先）或
experiments 的候选规则中选择；选择指标时只使用验证集 precision，测试集仅用于报告。

### 5.4 本仓库当前规则

`watcher/config/rules.yaml` 当前是手动基线（`generated_by: manual-baseline`），包含：
- `vol_breakout_vwap`：放量 + VWAP 偏离 + ATR 归一化波幅；
- `underlying_lag_divergence`：基准 15 分钟上涨但 2x ETF 响应滞后。

AlphaLab 跑完并导出后，此文件可被新规则覆盖，无需改 watcher 代码。

### 5.5 AlphaPilot 日线补充数据（可选）

AlphaPilot 的港股数据是**日线**，通过 OAuth 保护的远程 MCP 提供；它不是盘中数据源，也不会改变上面的 5 分钟 AlphaLab 数据集。

先决条件：本机已完成 AlphaPilot 的 OAuth 接入（AlphaPilot agent setup 或 DSH AlphaPilot connector），授权文件位于 `~/.alphapilot`；可用环境变量 `ALPHAPILOT_HOME` 或 `settings.yaml` 的 `providers.alphapilot.oauth_home` 覆盖。安装数据依赖：`pip install -r requirements-data.txt`。

```powershell
cd hk-watch-alphalab
python scripts/build_alphapilot_daily.py
python scripts/build_alphapilot_daily.py --start 2025-11-10 --end 2026-12-15
```

输出：

- `data/processed/hk_daily_research.parquet`：目标 AlphaPilot 日线 + 基准 Yahoo 日线；
- `data/raw/alphapilot/kline_1d_hk_YYYY.parquet`、`index.json`：AlphaPilot 原始年度日线缓存；
- `data/raw/07709.HK_1d.csv`、`data/raw/KRX_000660_1d.csv`：过滤后的目标/基准日线。

字段：`timestamp, symbol, benchmark_symbol, leverage, target_currency, benchmark_currency, open, high, low, close, volume, target_return_1d_pct, benchmark_date, benchmark_close, benchmark_return_1d_pct, benchmark_gap_days, target_source, benchmark_source`。

- 目标：`07709.HK` 在 AlphaPilot 的代码是四位的 `7709.HK`；映射写在 `watchlist.yaml` 的 `provider_symbols.alphapilot`。
- 基准：AlphaPilot 不覆盖 KRX 000660，因此 `benchmark_close`/收益来自 Yahoo 日线；基准按目标交易日做因果 as-of 对齐，`benchmark_gap_days` 记录基准节假日等滞后天数。
- 刷新：每次生成本年会重新下载 AlphaPilot 当前年度文件；历史年度默认复用缓存，`--refresh` 可强制重下。
- 限制：AlphaPilot 港股只有日线、没有分钟线/实时行情，字段没有 `turnover`/`vwap`，因此不能用于 5 分钟 AlphaLab 数据集或盘中 watcher；日线基准也仅覆盖到最新可用的 Yahoo 交易日。

## 6. 测试覆盖

`python -m pytest -q`（107 项：106 passed, 1 skipped）覆盖：
- 时段边界、周末/节假日/时区转换、竞价隔离；
- 指标因果性：追加未来 bars、篡改未来价格、基准未来数据不能改变早期快照；
- 竞价 bar 不污染 VWAP/ATR/量比；
- 冷却、回落/回升重置、缺失/NaN 指标 fail-closed、暂停与竞价时段禁止触发；
- 数据源解析（新浪/腾讯/THS/Yahoo）与主备回退；
- 健康守卫延迟、心跳、跳价、恢复、状态持久化；
- 主流程写出页面 JSON/状态、规则触发、每日四次推送窗口、推送前先落盘更新数据（通知发送时 `latest.json` 已是本周期新数据）与暂停时推送内容抑制；
- 导出脚本与 AlphaLab workspace 准备；
- AlphaPilot 代码映射、MCP 响应解析、过期 refresh token 刷新、AlphaPilot/Yahoo 日线对齐与日线数据集合并；
- 港股成交量排行合并排序、部分数据源失败降级、量价/资金标签与推送消息中的 Top30 渲染。
- A+H 公司 H 股成交量排行、A/H 双市场代码映射、H 股成交量排序与推送消息中的 AH Top10 渲染。
- 跨市场传导实时快照、BDI/GGR 解析、市场简报生成与缺少密钥时的降级；七席风格讨论的独立规则投票、证据理由、弃权/法定票数/分歧处理及 Pages 渲染。

## 7. 重要限制与安全说明

- **无交易能力**：不包含也不应添加任何券商、下单、撤单、资金交易接口；仅用于盯盘提醒。
- 免费数据可能有延迟、缺口或成交量/成交额口径差异；看板 `fetch_errors` 与 `FEED` 状态会暴露回退和异常。
- 港股成交量 Top30 来自东方财富公开榜单，盘中数据可能延迟；默认包含股票与 ETF/REIT、排除窝轮/牛熊证，且是按成交股数排序。它仅用于盘面活跃度参考，不构成投资建议。
- A+H Top10 来自东方财富 AH 股比价，文档标注约 15 分钟延迟；只按 H 股成交量排序，A 股数据用于同一公司 A/H 对照。
- 跨市场传导的实时快照只在每次推送时刷新（页面保留最近一次）；AI 分析只基于所提供的数据，不构成投资建议。事件类（政策）缺少自动文本源，月度 GGR/CPI 缺少市场一致预期，相关结论会标注数据缺口；Yahoo 行情可能延迟或缺失。
- AlphaPilot 日线是独立补充：仅覆盖港股日线、没有 KRX 000660，不能替代 5 分钟实时盯盘；其基准由 Yahoo 日线补齐。
- GitHub Actions 的 cron 只能精确到约 5 分钟且可能排队延迟；盘中每 15 分钟刷新，不是交易所级 tick 实时推送。
- 交易所公众假期未内置日历；假期会出现无新 bar/行情滞后，健康守卫会标记异常而非伪造数据。
- AlphaLab 完整运行需要 LLM provider API key 和预算；本仓库已准备好任务包、adapter、导出器与数据集生成器，但未在当前环境启动付费 campaign。
- iFinD/PushPlus 等 Token 只从环境变量/Secrets 读取；AlphaPilot OAuth 授权只从本机 `~/.alphapilot`（或 `ALPHAPILOT_HOME`）读取。不要把 `.env`、token 或 `.alphapilot` 授权文件提交到仓库。
