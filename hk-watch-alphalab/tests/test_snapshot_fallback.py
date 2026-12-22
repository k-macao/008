import json
from datetime import datetime, timedelta

import httpx
import pytest

from watcher.collectors.transmission_live import _request_get
from watcher.core.session_tagger import HKT
from watcher.main import (
    _load_cached_market_snapshot,
    _merge_transmission_fallback,
    _render_transmission_live,
    _stale_transmission_snapshot,
)


NOW = datetime(2026, 12, 21, 15, 0, tzinfo=HKT)


def test_market_rank_cache_is_used_only_within_max_age_and_marked_stale(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cached = {
        "as_of": "2026-12-21T14:30:00+08:00",
        "source": "eastmoney",
        "universe": "hk_stocks_etfs",
        "sort_by": "volume",
        "requested_limit": 30,
        "partial": False,
        "rows": [{"code": "00001.HK"}],
        "summary": {"count": 1},
    }
    (data_dir / "top_volume_cache.json").write_text(json.dumps(cached), encoding="utf-8")

    request = {"universe": "hk_stocks_etfs", "sort_by": "volume", "requested_limit": 30}
    result = _load_cached_market_snapshot(tmp_path, "top_volume", NOW, expected=request)
    assert result is not None
    assert result["rows"] == cached["rows"]
    assert result["source"] == "eastmoney"
    assert result["as_of"] == cached["as_of"]
    assert result["fallback_used"] is True
    assert result["fallback_age_minutes"] == 30
    assert result["partial"] is True
    assert "上次有效数据" in result["errors"][0]

    wrong_sort = {**cached, "sort_by": "turnover"}
    (data_dir / "top_volume_cache.json").write_text(json.dumps(wrong_sort), encoding="utf-8")
    assert _load_cached_market_snapshot(tmp_path, "top_volume", NOW, expected=request) is None
    wrong_limit = {**cached, "requested_limit": 10}
    (data_dir / "top_volume_cache.json").write_text(json.dumps(wrong_limit), encoding="utf-8")
    assert _load_cached_market_snapshot(tmp_path, "top_volume", NOW, expected=request) is None

    expired = {**cached, "as_of": "2026-12-15T14:30:00+08:00"}
    (data_dir / "top_volume_cache.json").write_text(json.dumps(expired), encoding="utf-8")
    assert _load_cached_market_snapshot(tmp_path, "top_volume", NOW, expected=request) is None


def test_missing_live_indicator_uses_recent_snapshot_with_age_and_label():
    current = {
        "as_of": NOW.isoformat(),
        "source_note": "公开数据源",
        "indicators": {"ggr": {"id": "ggr", "label": "澳门GGR", "missing": True, "display": "澳门GGR 数据缺失"}},
        "cases": [{"drivers": [{"id": "ggr"}], "targets": [], "data_line": "原数据"}],
        "errors": ["澳门博彩收入数据源暂不可用（HTTP 502）"],
    }
    previous = {
        "as_of": "2026-12-21T14:30:00+08:00",
        "indicators": {"ggr": {"id": "ggr", "label": "澳门GGR", "value": 18000, "period": "2026-11", "source": "DICJ", "missing": False, "display": "澳门GGR 18000 百万澳门元"}},
    }
    result = _merge_transmission_fallback(current, previous, NOW)
    indicator = result["indicators"]["ggr"]
    assert indicator["missing"] is False
    assert indicator["stale"] is True
    assert indicator["stale_age_minutes"] == 30
    assert indicator["source"] == "DICJ"
    assert indicator["stale_as_of"] == previous["as_of"]
    assert "沿用上次有效数据" in indicator["display"]
    assert "18000" in result["cases"][0]["data_line"]
    assert result["fallback_indicators"][0]["id"] == "ggr"
    assert result["errors"] == current["errors"]

    no_fallback = _merge_transmission_fallback(current, None, NOW)
    assert no_fallback["indicators"]["ggr"]["missing"] is True
    assert "fallback_indicators" not in no_fallback


def test_monthly_official_indicators_have_a_limited_longer_fallback_window():
    ten_days_ago = NOW - timedelta(days=10)
    current = {
        "as_of": NOW.isoformat(),
        "indicators": {
            "ggr": {"id": "ggr", "label": "澳门GGR", "missing": True},
            "vix": {"id": "vix", "label": "VIX", "missing": True},
        },
        "cases": [],
    }
    previous = {
        "as_of": ten_days_ago.isoformat(),
        "indicators": {
            "ggr": {"id": "ggr", "label": "澳门GGR", "value": 18000, "missing": False, "display": "澳门GGR 18000"},
            "vix": {"id": "vix", "label": "VIX", "value": 18, "missing": False, "display": "VIX 18"},
        },
    }
    result = _merge_transmission_fallback(current, previous, NOW)
    assert result["indicators"]["ggr"]["stale"] is True
    assert result["indicators"]["ggr"]["stale_age_minutes"] == 10 * 24 * 60
    assert result["indicators"]["vix"]["missing"] is True
    assert "vix" not in [item["id"] for item in result["fallback_indicators"]]


def test_whole_transmission_snapshot_fallback_keeps_old_timestamp_and_renders_it():
    previous = {
        "as_of": "2026-12-21T14:30:00+08:00",
        "source_note": "公开数据源",
        "indicators": {"vix": {"label": "VIX", "value": 18, "source": "Yahoo Finance", "missing": False, "display": "VIX 18点"}},
        "cases": [],
    }
    result = _stale_transmission_snapshot(previous, NOW)
    assert result is not None
    assert result["as_of"] == previous["as_of"]
    assert result["fallback_used"] is True
    assert result["fallback_age_minutes"] == 30
    assert result["indicators"]["vix"]["stale"] is True
    assert "本轮跨市场数据采集失败" in result["errors"][0]
    assert _stale_transmission_snapshot(None, NOW) is None
    expired = {**previous, "as_of": "2026-12-15T14:30:00+08:00"}
    assert _stale_transmission_snapshot(expired, NOW) is None
    html, text = _render_transmission_live(result)
    assert "Yahoo Finance" in " ".join(html + text)
    assert "沿用最近有效数据" in " ".join(html + text)
    assert "2026" in " ".join(html + text)


def test_transient_http_failures_are_retried_without_exposing_url(monkeypatch):
    monkeypatch.setattr("watcher.collectors.transmission_live.time.sleep", lambda _: None)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(502, text="temporary")
        return httpx.Response(200, text="ok")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        response = _request_get(client, "https://example.invalid/private/path")
    assert response.text == "ok"
    assert calls == 3


def test_retry_after_is_honored_with_a_five_second_cap(monkeypatch):
    sleeps = []
    monkeypatch.setattr("watcher.collectors.transmission_live.time.sleep", sleeps.append)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "12"})
        return httpx.Response(200, text="ok")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert _request_get(client, "https://example.invalid/data").text == "ok"
    assert calls == 2
    assert sleeps == [5.0]


def test_non_retryable_status_fails_immediately_and_transient_exhaustion_is_bounded(monkeypatch):
    monkeypatch.setattr("watcher.collectors.transmission_live.time.sleep", lambda _: None)
    permanent_calls = 0

    def permanent_handler(request: httpx.Request) -> httpx.Response:
        nonlocal permanent_calls
        permanent_calls += 1
        return httpx.Response(403, text="forbidden")

    with httpx.Client(transport=httpx.MockTransport(permanent_handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            _request_get(client, "https://example.invalid/data")
    assert permanent_calls == 1

    transient_calls = 0

    def transient_handler(request: httpx.Request) -> httpx.Response:
        nonlocal transient_calls
        transient_calls += 1
        return httpx.Response(502, text="gateway failure")

    with httpx.Client(transport=httpx.MockTransport(transient_handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            _request_get(client, "https://example.invalid/data")
    assert transient_calls == 3
