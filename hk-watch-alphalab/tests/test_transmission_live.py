from datetime import datetime

from watcher.collectors.transmission_live import (
    _parse_bdi,
    _parse_ggr,
    _parse_yahoo_chart,
    build_ai_prompt,
    build_transmission_snapshot,
    generate_ai_analysis,
)
from watcher.core.session_tagger import HKT
import httpx
import pytest

NOW = datetime(2026, 12, 17, 13, 0, tzinfo=HKT)


def test_build_snapshot_matches_cases_to_real_data():
    snapshot = build_transmission_snapshot(
        NOW,
        yahoo={
            "vix": {
                "value": 25.0,
                "change_1d_pct": 10.0,
                "change_5d_pct": 20.0,
                "as_of": NOW.isoformat(),
            },
            "hstech": {
                "value": 3.4,
                "change_1d_pct": -1.2,
                "change_5d_pct": -2.0,
                "as_of": NOW.isoformat(),
            },
            "hsi": {
                "value": 21900.0,
                "change_1d_pct": -0.5,
                "change_5d_pct": -1.0,
                "as_of": NOW.isoformat(),
            },
        },
        specials={},
    )
    assert len(snapshot["cases"]) == 20
    first = snapshot["cases"][0]
    assert first["no"] == "01"
    assert "VIX" in first["data_line"]
    assert "恒生科技ETF" in first["data_line"]
    assert first["drivers"][0]["expected"] == "up"
    assert snapshot["indicators"]["vix"]["missing"] is False
    assert snapshot["indicators"]["nvda"]["missing"] is True
    assert "政策事件" in snapshot["cases"][11]["data_line"]


def test_ai_prompt_contains_all_cases_and_strict_format():
    snapshot = build_transmission_snapshot(NOW, yahoo={}, specials={})
    prompt = build_ai_prompt(snapshot, NOW)
    assert "01" in prompt and "20" in prompt
    assert "逐项观察" in prompt
    assert "数据不足" in prompt
    assert "不要 Markdown 表格" in prompt
    assert "不要提及 AI、模型或生成过程" in prompt
    assert "避免‘综合来看’‘值得注意的是’等套话" in prompt
    assert "吻合、部分吻合、暂不吻合" in prompt


def test_special_source_parsers():
    bdi = _parse_bdi(
        "16-December-2026 The Baltic Dry Index (BDI) decreased by 30 points to reach 3,193 points. "
        "15-December-2026 The Baltic Dry Index (BDI) decreased by 16 points to reach 3,223 points."
    )
    assert bdi["value"] == 3193
    assert bdi["change_1d_pct"] < 0

    ggr = _parse_ggr(
        "2026年及2025年每月幸運博彩毛收入 月份毛收入 累計毛收入 2026年 2025年 變動率 "
        "十月份 21,680 24,086 -10.0% 十一月份 18,774 21,088 -11.0% 十二月份 - - - "
        "2025年及2024年每月幸運博彩毛收入 十二月份 99,999 88,888 +12.3%",
        NOW,
    )
    assert ggr["value"] == 18774
    assert ggr["change_yoy_pct"] == -11.0
    assert ggr["change_mom_pct"] < -13.0
    assert ggr["period"] == "2026-11"


def test_ai_without_key_is_reported(monkeypatch):
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_TOKEN", "deepseek_token"):
        monkeypatch.delenv(name, raising=False)
    result = generate_ai_analysis({}, now=NOW)
    assert result["text"] == ""
    assert "未配置" in result["error"]


def test_ai_request_uses_deepseek_api(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization")
        seen["body"] = request.read().decode("utf-8")
        return httpx.Response(
            200,
            json={
                "model": "deepseek-flash",
                "choices": [{"message": {"content": "【总览】测试\n01|验证|理由"}}],
            },
        )

    result = generate_ai_analysis(
        {"indicators": {}, "cases": [], "errors": []},
        transport=httpx.MockTransport(handler),
        now=NOW,
    )
    assert result["text"].startswith("【总览】")
    assert seen["authorization"] == "Bearer test-key"
    assert "deepseek-flash" in seen["body"]


def test_ai_insufficient_balance_error_is_clean_and_actionable(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            402,
            json={
                "error": {
                    "message": "Insufficient Balance (request_id: secret-request-id)",
                    "type": "insufficient_balance_error",
                    "code": "insufficient_balance_error",
                }
            },
        )

    result = generate_ai_analysis(
        {"indicators": {}, "cases": [], "errors": []},
        transport=httpx.MockTransport(handler),
        now=NOW,
    )
    assert result["text"] == ""
    assert result["error"] == "账户余额不足，暂缺本轮市场研判；充值或更换有额度的 API Key 后可恢复。"
    assert "request_id" not in result["error"]
    assert "{" not in result["error"]


def test_yahoo_1d_change_uses_daily_closes_not_bad_meta():
    parsed = _parse_yahoo_chart(
        {
            "chart": {
                "result": [
                    {
                        "meta": {
                            "regularMarketPrice": 23.77,
                            "regularMarketChangePercent": -51.658,
                            "chartPreviousClose": 22.91,
                        },
                        "timestamp": [1, 2, 3, 4],
                        "indicators": {
                            "quote": [
                                {"close": [23.25, 24.61, 25.40, 23.77]}
                            ]
                        },
                    }
                ]
            }
        }
    )
    assert parsed["change_1d_pct"] == pytest.approx(-6.42, abs=0.02)
