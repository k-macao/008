# 008 — 测试环境连通性测试

## HK Watch AlphaLab
港股离线研究与确定性盯盘子项目已放在 [`hk-watch-alphalab/`](hk-watch-alphalab/README.md)，包含时段标注、因果特征、防泄漏测试、规则引擎与可插拔行情 Feed。

测试环境项目：统一验证 5 个已在 GitHub Secrets 中配置的 Token 的连通性。

| # | 服务 | GitHub Secret（环境变量名） | 接入方式 |
|---|------|------------------------------|----------|
| 1 | 新浪财经 MCP | `sina_token` | Streamable HTTP `https://mcp.finance.sina.com.cn/mcp-http`，Header `X-Auth-Token` |
| 2 | 微信 PushPlus | `pushplus_token` | `POST https://www.pushplus.plus/send`，JSON body |
| 3 | 金十数据 MCP | `j10_token` | Streamable HTTP `https://mcp.jin10.com/mcp`，Header `Authorization: Bearer` |
| 4 | DeepSeek API | `deepseek_token` | `POST https://api.deepseek.com/chat/completions`，OpenAI 兼容 |
| 5 | 同花顺 iFinD | `ths_token`（即 `refresh_token`） | `POST https://quantapi.51ifind.com/api/v1/get_access_token` 换取 `access_token` |

> **安全约定**：代码中不硬编码任何 Token，只从环境变量读取（兼容大小写两种写法，见 `app/config.py`）。
> 本地用 `.env`（已在 `.gitignore` 中），CI 用 GitHub Secrets 注入。日志中 Token 只显示掩码。

## 快速开始（本地）

```bash
pip install -r requirements.txt
cp .env.example .env   # 填入 5 个 token（本地测试用）
python -m app.run_tests --check-only   # 只检查环境变量是否齐全，不联网
python -m app.run_tests                # 实际联网测试 5 个服务
```

常用参数：

```bash
python -m app.run_tests --only sina,jin10        # 只测指定服务
python -m app.run_tests --send-pushplus          # 实际给微信发一条 PushPlus 测试消息（默认 dry-run 不发送）
python -m app.run_tests --json                   # 输出 JSON（便于 CI 解析）
```

## GitHub Actions（测试环境）

已提供 `.github/workflows/test-env.yml`，在 push 或手动触发时运行。
需要在仓库 **Settings → Secrets and variables → Actions** 中创建以下 Secrets（名称与下表完全一致）：

- `sina_token`
- `pushplus_token`
- `j10_token`
- `deepseek_token`
- `ths_token` 或 `REFRESH_TOKEN`（同花顺 refresh_token 二选一；工作流优先读取 `REFRESH_TOKEN`）

> GitHub Secret 名称大小写不敏感；工作流已按你给出的变量名引用。

工作流会先跑 `--check-only` 预检，再跑实际连通性测试。PushPlus 默认 dry-run；
在 Actions 页面手动触发时可勾选 `send_pushplus` 实际发送一条测试消息。

## MCP 客户端配置示例

见 `mcp.json.example`（Cursor / CherryStudio / Dify 等，把 `${sina_token}`、`${j10_token}` 换成你的 Token）。

## 目录结构

```
app/
  config.py        # 环境变量读取 + Token 掩码
  mcp_client.py    # 通用 MCP Streamable HTTP 客户端（JSON-RPC）
  results.py       # 检查结果数据结构
  run_tests.py     # CLI 入口
  clients/
    sina.py        # 新浪 MCP
    jin10.py       # 金十 MCP
    pushplus.py    # PushPlus 微信推送
    deepseek.py    # DeepSeek API
    ths.py         # 同花顺 iFinD
tests/             # 离线单元测试（mock 网络）
.github/workflows/test-env.yml
```

## 注意事项

- **PushPlus**：接口为异步返回，`code=200` 只代表受理。默认 dry-run，避免误发/骚扰；`903`=token 无效，`905`=未实名，`888`=积分不足，`900`=账号受限。
- **同花顺**：`ths_token` 填的是 `refresh_token`（在 iFinD 超级命令 → 工具 → refresh_token 查询，或 quantapi.51ifind.com 账号信息中查看）。程序会先换取 `access_token` 再测连通，不消耗行情数据额度。
- **DeepSeek**：使用 `deepseek_token`，同时兼容 `DEEPSEEK_API_KEY`；为兼容先前拼写，也接受 `deepserk_token`。默认模型 `deepseek-flash`，可用 `DEEPSEEK_MODEL` 覆盖。
- **新浪 / 金十**：均为 MCP 协议，测试流程为 `initialize → notifications/initialized → tools/list`，金十还会额外尝试 `get_quote(XAUUSD)`。
