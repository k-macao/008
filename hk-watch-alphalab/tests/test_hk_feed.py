from datetime import datetime, timezone

import pytest

from watcher.collectors.hk_feed import (
    HKFeed,
    ProviderError,
    parse_sina_quote,
    parse_tencent_minute,
    parse_tencent_quote,
    parse_ths_high_frequency,
    parse_ths_quote,
    parse_yahoo_chart,
)
from watcher.config_loader import Instrument, Settings, Watchlist
from watcher.core.session_tagger import HKT
from watcher.models import Bar, Quote

TARGET = "07709.HK"


def instrument(**kwargs) -> Instrument:
    defaults = {
        "code": TARGET,
        "name": "南方两倍做多海力士",
        "currency": "HKD",
        "provider_symbols": {
            "ths": TARGET,
            "sina": "hk07709",
            "tencent": "hk07709",
            "yahoo": "7709.HK",
        },
    }
    defaults.update(kwargs)
    return Instrument(**defaults)


def test_parse_sina_quote():
    payload = (
        "XL2CSOPHYNIX,南方两倍做多海力士,12.880,14.230,13.470,12.550,13.430,"
        "-0.800,-5.622,13.420,13.430,2181858624.780,168383446,0.000,0.000,"
        "193.650,10.520,2026/12/15,16:08:55,100|0,N|Y|Y,13.410|13.000|13.500,"
        "0|||0.000|0.000|0.000, |0,Y"
    )
    quote = parse_sina_quote(payload, instrument())
    assert quote.price == pytest.approx(13.43)
    assert quote.prev_close == pytest.approx(14.23)
    assert quote.open == pytest.approx(12.88)
    assert quote.high == pytest.approx(13.47)
    assert quote.low == pytest.approx(12.55)
    assert quote.change == pytest.approx(-0.80)
    assert quote.change_pct == pytest.approx(-5.622)
    assert quote.volume == pytest.approx(168_383_446)
    assert quote.turnover == pytest.approx(2_181_858_624.78)
    assert quote.timestamp == datetime(2026, 12, 15, 16, 8, 55, tzinfo=HKT)


def test_parse_tencent_quote():
    fields = [
        "100",
        "Test",
        "07709",
        "13.430",
        "14.230",
        "12.880",
        "168383446.0",
    ] + ["0"] * 23 + [
        "2026/12/15 16:08:55",
        "-0.800",
        "-5.62",
        "13.470",
        "12.550",
        "13.430",
        "168383446.0",
        "2181858624.780",
    ]
    quote = parse_tencent_quote("~".join(fields), instrument())
    assert quote.price == pytest.approx(13.43)
    assert quote.prev_close == pytest.approx(14.23)
    assert quote.open == pytest.approx(12.88)
    assert quote.high == pytest.approx(13.47)
    assert quote.low == pytest.approx(12.55)
    assert quote.change_pct == pytest.approx(-5.62)
    assert quote.volume == pytest.approx(168_383_446)
    assert quote.timestamp == datetime(2026, 12, 15, 16, 8, 55, tzinfo=HKT)


def test_parse_tencent_minute_and_resample_to_five_minutes():
    data = {
        "data": {
            "hk07709": {
                "data": {
                    "date": "20240102",
                    "data": [
                        "0930 10 100 1000",
                        "0931 11 150 1600",
                        "0932 12 200 2200",
                        "0935 13 260 2800",
                    ],
                }
            }
        }
    }
    bars = parse_tencent_minute(
        data, "hk07709", instrument(), interval="5m", now=datetime(2024, 1, 2, 10, 0, tzinfo=HKT)
    )
    assert len(bars) == 2
    first, second = bars
    assert first.timestamp == datetime(2024, 1, 2, 9, 30, tzinfo=HKT)
    assert first.open == pytest.approx(10)
    assert first.high == pytest.approx(12)
    assert first.low == pytest.approx(10)
    assert first.close == pytest.approx(12)
    assert first.volume == pytest.approx(200)
    assert first.turnover == pytest.approx(2200)
    assert second.timestamp == datetime(2024, 1, 2, 9, 35, tzinfo=HKT)
    assert second.open == pytest.approx(12)
    assert second.close == pytest.approx(13)
    assert second.volume == pytest.approx(60)
    assert second.turnover == pytest.approx(600)


def test_parse_yahoo_chart_converts_epoch_to_hkt():
    epoch = int(datetime(2024, 1, 2, 1, 30, tzinfo=timezone.utc).timestamp())
    data = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "currency": "HKD",
                        "regularMarketPrice": 10.5,
                        "regularMarketTime": epoch,
                        "longName": "Test ETF",
                    },
                    "timestamp": [epoch],
                    "indicators": {
                        "quote": [
                            {
                                "open": [10.0],
                                "high": [11.0],
                                "low": [9.5],
                                "close": [10.5],
                                "volume": [1000],
                            }
                        ]
                    },
                }
            ],
            "error": None,
        }
    }
    meta, bars = parse_yahoo_chart(data, instrument())
    assert meta["currency"] == "HKD"
    assert len(bars) == 1
    bar = bars[0]
    assert bar.timestamp == datetime(2024, 1, 2, 9, 30, tzinfo=HKT)
    assert bar.open == pytest.approx(10.0)
    assert bar.high == pytest.approx(11.0)
    assert bar.low == pytest.approx(9.5)
    assert bar.close == pytest.approx(10.5)
    assert bar.volume == pytest.approx(1000)
    assert bar.turnover == pytest.approx(10_500)


def test_parse_ths_quote_payload():
    indicators = [
        "tradeDate",
        "tradeTime",
        "preClose",
        "open",
        "high",
        "low",
        "latest",
        "avgPrice",
        "changeRatio",
    ]
    row = ["2024/01/02", "09:35:00", "100", "101", "102", "99", "101.5", "101", "1.5"]
    data = {"errorcode": 0, "tables": [{"thscode": TARGET, "table": [row]}]}
    quote = parse_ths_quote(data, instrument(), indicators)
    assert quote.price == pytest.approx(101.5)
    assert quote.prev_close == pytest.approx(100.0)
    assert quote.open == pytest.approx(101.0)
    assert quote.high == pytest.approx(102.0)
    assert quote.low == pytest.approx(99.0)
    assert quote.change == pytest.approx(1.5)
    assert quote.change_pct == pytest.approx(1.5)
    assert quote.timestamp == datetime(2024, 1, 2, 9, 35, tzinfo=HKT)


def test_parse_ths_high_frequency_payload():
    indicators = ["open", "high", "low", "close", "volume", "amount"]
    row = ["2024-01-02 09:30:00", "100", "101", "99", "100", "100", "10000"]
    data = {"errorcode": 0, "tables": [{"thscode": TARGET, "table": [row]}]}
    bars = parse_ths_high_frequency(
        data, instrument(), indicators, interval="1m"
    )
    assert len(bars) == 1
    assert bars[0].timestamp == datetime(2024, 1, 2, 9, 30, tzinfo=HKT)
    assert bars[0].close == pytest.approx(100)
    assert bars[0].volume == pytest.approx(100)
    assert bars[0].turnover == pytest.approx(10000)


class _FailingProvider:
    name = "a"

    def get_quote(self, inst):
        raise ProviderError("primary down")

    def get_bars(self, inst, interval, start=None, end=None, range_hint=None):
        raise ProviderError("primary down")


class _GoodProvider:
    name = "b"

    def __init__(self, quote: Quote):
        self.quote = quote

    def get_quote(self, inst):
        return self.quote

    def get_bars(self, inst, interval, start=None, end=None, range_hint=None):
        return [Bar(inst.code, self.quote.timestamp, 1, 1, 1, 1)]


def test_feed_falls_back_in_order_and_records_attempt_error():
    now = datetime(2024, 1, 2, 9, 35, tzinfo=HKT)
    quote = Quote(symbol=TARGET, price=101.0, timestamp=now, source="b")
    watchlist = Watchlist(
        version="t",
        symbols={
            TARGET: Instrument(
                code=TARGET,
                name="t",
                provider_symbols={"a": "x", "b": "y"},
            )
        },
        benchmarks={},
    )
    settings = Settings(
        provider_order_quote=["a", "b"],
        provider_order_bars=["a", "b"],
    )
    feed = HKFeed(
        watchlist,
        settings,
        providers={"a": _FailingProvider(), "b": _GoodProvider(quote)},
    )
    got = feed.get_quote(watchlist.symbols[TARGET])
    assert got.source == "b"
    errors = feed.last_errors["quote:07709.HK"]
    assert errors and errors[0]["provider"] == "a"
    assert "primary down" in errors[0]["error"]
