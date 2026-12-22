"""Tests for the market-wide HK volume ranking used by push summaries."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from watcher.collectors.hk_market import (
    EASTMONEY_CLIST_HOSTS,
    MarketScanError,
    fetch_ah_top_volume,
    fetch_hk_top_volume,
)
from watcher.core.session_tagger import HKT


def _raw(
    code: str,
    name: str,
    *,
    volume: float,
    turnover: float,
    change: float = 0.0,
    ratio: float | str = 1.0,
    turnover_rate: float | str = 1.0,
    inflow: float = 0.0,
    industry: str = "测试行业",
) -> dict:
    return {
        "f2": 1.0,
        "f3": change,
        "f5": volume,
        "f6": turnover,
        "f7": 2.0,
        "f8": turnover_rate,
        "f9": 10.0,
        "f10": ratio,
        "f12": code,
        "f14": name,
        "f20": 1_000_000_000,
        "f62": inflow,
        "f100": industry,
        "f184": 0.0,
    }


def _handler(request: httpx.Request) -> httpx.Response:
    fs = request.url.params.get("fs")
    if fs == "m:116+t:3":
        rows = [
            _raw(
                "03800",
                "协鑫科技",
                volume=1_000_000,
                turnover=24_000_000,
                change=-25.25,
                ratio=10.04,
                turnover_rate=6.06,
                inflow=-49_655_895,
                industry="工业工程",
            ),
            _raw(
                "00939",
                "建设银行",
                volume=200_000,
                turnover=1_000_000,
                change=1.59,
                ratio=1.02,
                turnover_rate=0.1,
                inflow=-199_717_607,
                industry="银行",
            ),
        ]
    elif fs == "m:116+t:1":
        rows = [
            _raw(
                "07709",
                "南方东英SK海力士每日杠杆最多2x",
                volume=1_500_000,
                turnover=20_000_000,
                change=2.9,
                ratio=1.16,
                turnover_rate="-",
                inflow=42_131_970,
                industry="-",
            ),
            _raw(
                "03033",
                "南方恒生科技",
                volume=2_000_000,
                turnover=11_000_000,
                change=-1.02,
                ratio=0.92,
                turnover_rate="-",
                inflow=0.0,
                industry="-",
            ),
        ]
    else:
        return httpx.Response(400, text="unexpected fs")
    return httpx.Response(200, json={"data": {"diff": rows}})


def test_fetch_hk_top_volume_merges_stock_and_etf_lists():
    result = fetch_hk_top_volume(
        limit=3,
        universe="hk_stocks_etfs",
        sort_by="volume",
        now=datetime(2025, 1, 9, 11, 0, tzinfo=HKT),
        transport=httpx.MockTransport(_handler),
    )
    assert [row["code"] for row in result["rows"]] == [
        "03033.HK",
        "07709.HK",
        "03800.HK",
    ]
    assert [row["rank"] for row in result["rows"]] == [1, 2, 3]
    assert [row["kind"] for row in result["rows"]] == ["ETF/REIT", "ETF/REIT", "股票"]
    assert result["rows"][1]["signal"] == "量平涨·主力流入"
    assert result["rows"][2]["signal"] == "放量跌·换手6.06%·主力流出"
    assert result["partial"] is False
    assert result["errors"] == []
    summary = result["summary"]
    assert summary["count"] == 3
    assert summary["total_volume"] == pytest.approx(4_500_000)
    assert summary["advancers"] == 1
    assert summary["decliners"] == 2
    assert summary["high_volume_ratio"] == 1
    assert summary["main_inflow_positive"] == 1
    assert summary["top_turnover"]["code"] == "03800.HK"
    assert summary["top_volume_ratio"]["code"] == "03800.HK"
    assert summary["top_inflow"]["code"] == "07709.HK"
    assert summary["top_industries"] == [{"industry": "工业工程", "count": 1}]


def test_fetch_hk_top_volume_sorts_by_turnover():
    result = fetch_hk_top_volume(
        limit=2,
        universe="hk_stocks_etfs",
        sort_by="turnover",
        transport=httpx.MockTransport(_handler),
    )
    assert [row["code"] for row in result["rows"]] == ["03800.HK", "07709.HK"]
    assert result["sort_by"] == "turnover"


def test_fetch_hk_top_volume_returns_partial_list_when_one_universe_fails():
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        fs = request.url.params.get("fs")
        calls.append(fs)
        if fs == "m:116+t:3":
            return httpx.Response(500, text="temporary upstream failure")
        return _handler(request)

    result = fetch_hk_top_volume(
        limit=1,
        universe="hk_stocks_etfs",
        transport=httpx.MockTransport(handler),
    )
    assert calls.count("m:116+t:3") == len(EASTMONEY_CLIST_HOSTS)
    assert result["partial"] is True
    assert result["errors"]
    assert result["requested_limit"] == 1
    assert [row["code"] for row in result["rows"]] == ["03033.HK"]


def test_fetch_hk_top_volume_falls_back_to_alternate_host():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "push2.eastmoney.com":
            return httpx.Response(502, text="temporary gateway error")
        return _handler(request)

    result = fetch_hk_top_volume(
        limit=1,
        transport=httpx.MockTransport(handler),
    )
    assert result["partial"] is False
    assert [row["code"] for row in result["rows"]] == ["03033.HK"]


def test_total_eastmoney_failure_is_concise_and_does_not_leak_request_url():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(502, text="temporary upstream error")

    with pytest.raises(MarketScanError) as error:
        fetch_hk_top_volume(
            limit=1,
            universe="hk_stocks",
            transport=httpx.MockTransport(handler),
        )
    assert calls == len(EASTMONEY_CLIST_HOSTS)
    assert "东方财富行情服务暂不可用" in str(error.value)
    assert "节点" in str(error.value)
    assert "push2.eastmoney.com" not in str(error.value)
    assert "m:116+t:3" not in str(error.value)


def test_fetch_hk_top_volume_rejects_invalid_options():
    with pytest.raises(ValueError):
        fetch_hk_top_volume(universe="hk_all")
    with pytest.raises(ValueError):
        fetch_hk_top_volume(sort_by="price")


def test_top_volume_config_is_loaded():
    from watcher.config_loader import load_config

    _, settings = load_config("watcher/config")
    assert settings.top_volume.enabled is True
    assert settings.top_volume.top_n == 30
    assert settings.top_volume.universe == "hk_stocks_etfs"
    assert settings.top_volume.sort_by == "volume"
    assert settings.ah_volume.enabled is True
    assert settings.ah_volume.top_n == 10
    assert settings.transmission_live.enabled is True
    assert settings.transmission_live.ai_enabled is True


def _ah_raw(
    *,
    name: str,
    a_code: str,
    h_code: str,
    h_volume: float | str,
    h_price: float = 10.0,
    h_change: float = 1.0,
    a_price: float = 12.0,
    a_change: float = 0.5,
    h_turnover: float = 1_000_000,
    h_ratio: float = 1.0,
    h_rate: float | str = 0.5,
    h_inflow: float = 0.0,
) -> dict:
    return {
        "f193": name,
        "f191": a_code,
        "f12": h_code,
        "f2": h_price,
        "f3": h_change,
        "f5": h_volume,
        "f6": h_turnover,
        "f8": h_rate,
        "f10": h_ratio,
        "f62": h_inflow,
        "f184": 0.0,
        "f186": a_price,
        "f187": a_change,
    }


def _ah_handler(request: httpx.Request) -> httpx.Response:
    if request.url.params.get("fs") != "b:DLMK0101":
        return httpx.Response(400, text="unexpected fs")
    rows = [
        _ah_raw(
            name="中国银行",
            a_code="601988",
            h_code="03988",
            h_volume=2_000_000,
            h_change=1.2,
            h_ratio=1.0,
            h_inflow=500_000,
        ),
        _ah_raw(
            name="建设银行",
            a_code="601939",
            h_code="00939",
            h_volume=1_000_000,
            h_change=-0.5,
            h_ratio=0.8,
            h_inflow=-200_000,
        ),
        _ah_raw(
            name="工商银行",
            a_code="601398",
            h_code="01398",
            h_volume=1_500_000,
            h_change=0.8,
            h_ratio=1.8,
            h_inflow=100_000,
        ),
        _ah_raw(
            name="无成交量",
            a_code="600000",
            h_code="09999",
            h_volume="-",
        ),
    ]
    return httpx.Response(200, json={"data": {"diff": rows}})


def test_fetch_ah_top_volume_sorts_by_h_share_volume():
    result = fetch_ah_top_volume(
        limit=3,
        now=datetime(2025, 1, 9, 11, 0, tzinfo=HKT),
        transport=httpx.MockTransport(_ah_handler),
    )
    assert [row["name"] for row in result["rows"]] == ["中国银行", "工商银行", "建设银行"]
    assert [row["h_code"] for row in result["rows"]] == [
        "03988.HK",
        "01398.HK",
        "00939.HK",
    ]
    assert result["rows"][0]["a_code"] == "601988"
    assert result["rows"][0]["kind"] == "A+H"
    assert result["rows"][0]["h_price"] == 10.0
    assert result["rows"][0]["a_price"] == 12.0
    assert result["sort_by"] == "h_volume"
    assert result["requested_limit"] == 3
    assert result["summary"]["count"] == 3
    assert result["summary"]["total_h_volume"] == pytest.approx(4_500_000)
    assert result["summary"]["top_h_volume"]["name"] == "中国银行"
    assert result["summary"]["high_volume_ratio"] == 1
    assert result["summary"]["main_inflow_positive"] == 2


def test_fetch_ah_top_volume_uses_limit():
    result = fetch_ah_top_volume(
        limit=1,
        transport=httpx.MockTransport(_ah_handler),
    )
    assert [row["name"] for row in result["rows"]] == ["中国银行"]
    assert result["rows"][0]["rank"] == 1
