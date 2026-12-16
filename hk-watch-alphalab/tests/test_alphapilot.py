"""Tests for the optional AlphaPilot daily-research integration."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from watcher.collectors.alphapilot import (
    AlphaPilotAuthError,
    AlphaPilotClient,
    AlphaPilotError,
    alpha_symbol,
    parse_mcp_body,
    tool_payload,
)
from watcher.config_loader import Instrument, load_config


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("07709.HK", "7709.HK"),
        ("7709.HK", "7709.HK"),
        ("0700.HK", "0700.HK"),
        ("00700.HK", "0700.HK"),
        ("0001.HK", "0001.HK"),
        ("12345.HK", "12345.HK"),
        ("600519.SS", "600519.SS"),
    ],
)
def test_alpha_symbol_normalizes_hk_codes(source, expected):
    assert alpha_symbol(source) == expected


def test_alpha_symbol_rejects_malformed_hk_codes():
    with pytest.raises(ValueError):
        alpha_symbol("ABCD.HK")


def test_alpha_symbol_for_prefers_explicit_provider_mapping():
    instrument = Instrument(
        code="07709.HK",
        name="test",
        provider_symbols={"alphapilot": "7709.HK"},
    )
    from watcher.collectors.alphapilot import alpha_symbol_for

    assert alpha_symbol_for(instrument) == "7709.HK"


def test_watchlist_has_alphapilot_mapping():
    watchlist, settings = load_config("watcher/config")
    assert watchlist.symbols["07709.HK"].provider_symbol("alphapilot") == "7709.HK"
    assert settings.providers["alphapilot"]["mcp_url"] == "https://api.alphapilot.tech/mcp"


def test_parse_mcp_body_accepts_json_and_sse():
    json_body = '{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'
    assert parse_mcp_body(json_body, "application/json")["result"] == {"ok": True}

    sse_body = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":2,"result":{"ok":true}}\n\n'
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
    )
    assert parse_mcp_body(sse_body, "text/event-stream")["result"] == {"ok": True}


def test_parse_mcp_body_rejects_non_json():
    with pytest.raises(AlphaPilotError):
        parse_mcp_body("not json", "text/plain")


def test_tool_payload_handles_structured_and_text_content():
    assert tool_payload({"structuredContent": {"a": 1}}) == {"a": 1}
    result = {"content": [{"type": "text", "text": '{"b": 2}'}]}
    assert tool_payload(result) == {"b": 2}
    plain = {"content": [{"type": "text", "text": "hello"}]}
    assert tool_payload(plain) == {"text": "hello"}


def test_missing_oauth_grant_fails_without_network(tmp_path):
    client = AlphaPilotClient(home=tmp_path / "missing-home")
    try:
        with pytest.raises(AlphaPilotAuthError):
            client.resolve_instruments(["7709.HK"])
    finally:
        client.close()


def test_client_refreshes_expired_token_and_calls_mcp(tmp_path):
    home = tmp_path / "alphapilot"
    home.mkdir()
    (home / "oauth_client.json").write_text(
        json.dumps(
            {
                "registration": {
                    "client_id": "client-id",
                    "client_secret": "client-secret",
                }
            }
        ),
        encoding="utf-8",
    )
    (home / "token.json").write_text(
        json.dumps(
            {
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "expires_at": 0,
                "expires_in": 0,
            }
        ),
        encoding="utf-8",
    )
    seen: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://api.alphapilot.tech/token":
            body = request.content.decode("utf-8")
            assert "grant_type=refresh_token" in body
            assert "refresh_token=old-refresh" in body
            return httpx.Response(
                200,
                json={
                    "access_token": "new-access",
                    "refresh_token": "new-refresh",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                },
            )
        if str(request.url) == "https://api.alphapilot.tech/mcp":
            payload = json.loads(request.content)
            seen.append((request.headers.get("authorization", ""), payload.get("method", "")))
            method = payload.get("method")
            if method == "initialize":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "alphapilot"},
                        },
                    },
                )
            if method == "notifications/initialized":
                return httpx.Response(202, text="")
            if method == "tools/call":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {
                            "content": [
                                {"type": "text", "text": '{"instruments": []}'}
                            ]
                        },
                    },
                )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with AlphaPilotClient(
        home=home, transport=httpx.MockTransport(handle)
    ) as client:
        assert client.resolve_instruments(["7709.HK"]) == {"instruments": []}

    assert seen
    assert all(auth == "Bearer new-access" for auth, _ in seen)
    stored = json.loads((home / "token.json").read_text(encoding="utf-8"))
    assert stored["access_token"] == "new-access"
    assert stored["refresh_token"] == "new-refresh"


def test_year_period_selection():
    from scripts.build_alphapilot_daily import _year_periods

    assert _year_periods(["2024", "2025", "2026"], date(2025, 11, 10), date(2026, 12, 15)) == [
        2025,
        2026,
    ]


def test_merge_daily_research_aligns_benchmark_asof():
    pd = pytest.importorskip("pandas")
    from scripts.build_alphapilot_daily import merge_daily_research

    target = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                ["2025-11-10", "2025-11-11", "2025-11-12"], utc=True
            ).tz_convert("Asia/Hong_Kong"),
            "open": [10.0, 11.0, 12.0],
            "high": [10.0, 11.0, 12.0],
            "low": [10.0, 11.0, 12.0],
            "close": [10.0, 11.0, 12.0],
            "volume": [100.0, 100.0, 100.0],
        }
    )
    benchmark = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                ["2025-11-10", "2025-11-12"], utc=True
            ).tz_convert("Asia/Hong_Kong"),
            "open": [100.0, 120.0],
            "high": [100.0, 120.0],
            "low": [100.0, 120.0],
            "close": [100.0, 120.0],
            "volume": [1.0, 1.0],
        }
    )
    merged = merge_daily_research(
        target,
        benchmark,
        symbol="07709.HK",
        benchmark_symbol="KRX:000660",
        leverage=2.0,
    )
    assert merged["benchmark_date"].tolist() == [
        date(2025, 11, 10),
        date(2025, 11, 10),
        date(2025, 11, 12),
    ]
    assert merged["benchmark_close"].tolist() == [100.0, 100.0, 120.0]
    assert merged["benchmark_gap_days"].tolist() == [0, 1, 0]
    assert merged["benchmark_return_1d_pct"].iloc[2] == pytest.approx(20.0)
    assert merged["target_return_1d_pct"].iloc[2] == pytest.approx(
        (12.0 / 11.0 - 1.0) * 100.0
    )
