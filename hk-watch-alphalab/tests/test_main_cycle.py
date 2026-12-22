import copy
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from watcher.collectors.hk_feed import ProviderError
from watcher.config_loader import DEFAULT_PUSH_SLOTS_HKT, PushConfig, load_config
from watcher.core.session_tagger import HKT
from watcher.main import (
    DEFAULT_SLOTS,
    _build_summary_message,
    _due_slot,
    _next_slot,
    run_cycle,
)
from watcher.models import Bar, Quote
from watcher.outputs.notifier import NotificationBatch, NotificationResult

ROOT = Path(__file__).resolve().parents[1]
TARGET = "07709.HK"
BENCH = "KRX:000660"
NOW = datetime(2025, 1, 9, 11, 0, tzinfo=HKT)


class FakeFeed:
    def __init__(self, quotes, bars):
        self.quotes = quotes
        self.bars = bars
        self.last_errors = {}

    def get_quote(self, instrument):
        quote = self.quotes.get(instrument.code)
        if quote is None:
            raise ProviderError(f"no fake quote for {instrument.code}")
        return quote

    def get_bars(self, instrument, interval=None, start=None, end=None, range_hint=None):
        return self.bars.get(instrument.code, [])

    def close(self):
        pass


def _bar(symbol: str, timestamp: datetime, close: float, *, open_: float, high: float, low: float, volume: float) -> Bar:
    return Bar(
        symbol=symbol,
        timestamp=timestamp,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        turnover=close * volume,
        source="fake",
    )


def build_synthetic_bars():
    bars = {TARGET: [], BENCH: []}
    days = [6, 7, 8, 9]
    for day in days:
        current_day = day == 9
        for i in range(19):
            timestamp = datetime(2025, 1, day, 9, 30, tzinfo=HKT) + timedelta(minutes=5 * i)
            if not current_day:
                bars[TARGET].append(_bar(TARGET, timestamp, 100.0, open_=100.0, high=100.2, low=99.8, volume=100.0))
            elif i < 14:
                bars[TARGET].append(_bar(TARGET, timestamp, 100.0, open_=100.0, high=100.2, low=99.8, volume=100.0))
            elif i == 14:
                bars[TARGET].append(_bar(TARGET, timestamp, 106.0, open_=100.0, high=107.0, low=100.0, volume=1000.0))
            else:
                bars[TARGET].append(_bar(TARGET, timestamp, 106.0, open_=106.0, high=107.0, low=105.0, volume=1000.0))
            bars[BENCH].append(_bar(BENCH, timestamp, 1000.0, open_=1000.0, high=1001.0, low=999.0, volume=500.0))
    return bars


def build_fake_feed():
    bars = build_synthetic_bars()
    quotes = {
        TARGET: Quote(
            symbol=TARGET,
            price=106.0,
            timestamp=NOW,
            source="fake",
            open=100.0,
            high=107.0,
            low=99.8,
            prev_close=100.0,
            volume=7600.0,
            turnover=660000.0,
            change=6.0,
            change_pct=6.0,
            currency="HKD",
        ),
        BENCH: Quote(
            symbol=BENCH,
            price=1000.0,
            timestamp=NOW,
            source="fake",
            open=1000.0,
            high=1001.0,
            low=999.0,
            prev_close=1000.0,
            volume=100000.0,
            turnover=100000000.0,
            change=0.0,
            change_pct=0.0,
            currency="KRW",
        ),
    }
    return FakeFeed(quotes, bars)


def test_due_slot_windows_and_dedup():
    assert _due_slot(datetime(2025, 1, 9, 10, 20, tzinfo=HKT), DEFAULT_SLOTS, 30, []) == "10:15"
    assert _due_slot(datetime(2025, 1, 9, 10, 20, tzinfo=HKT), DEFAULT_SLOTS, 30, ["10:15"]) is None
    assert _due_slot(datetime(2025, 1, 9, 10, 45, tzinfo=HKT), DEFAULT_SLOTS, 30, []) is None
    assert _due_slot(datetime(2025, 1, 9, 13, 30, tzinfo=HKT), DEFAULT_SLOTS, 30, []) == "13:15"
    assert _due_slot(datetime(2025, 1, 9, 14, 35, tzinfo=HKT), DEFAULT_SLOTS, 30, []) == "14:30"
    assert _due_slot(datetime(2025, 1, 9, 14, 35, tzinfo=HKT), DEFAULT_SLOTS, 30, ["14:30"]) is None
    assert _due_slot(datetime(2025, 1, 9, 9, 0, tzinfo=HKT), DEFAULT_SLOTS, 30, []) is None


def test_next_slot_respects_weekends():
    assert _next_slot(datetime(2025, 1, 9, 10, 0, tzinfo=HKT), DEFAULT_SLOTS) == "10:15"
    assert _next_slot(datetime(2025, 1, 9, 10, 20, tzinfo=HKT), DEFAULT_SLOTS) == "13:15"
    assert _next_slot(datetime(2025, 1, 9, 13, 20, tzinfo=HKT), DEFAULT_SLOTS) == "14:30"
    assert _next_slot(datetime(2025, 1, 10, 16, 0, tzinfo=HKT), DEFAULT_SLOTS) == "01-13 10:15"


def test_default_push_schedule_is_four_times_daily():
    expected = ["10:15", "13:15", "14:30", "15:45"]
    assert DEFAULT_PUSH_SLOTS_HKT == expected
    assert DEFAULT_SLOTS == expected
    assert PushConfig().slot_times_hkt == expected
    settings = load_config(ROOT / "watcher" / "config")[1]
    assert settings.push.slot_times_hkt == expected
    assert len(settings.push.slot_times_hkt) == 4


def test_run_cycle_writes_dashboard_and_state(tmp_path):
    feed = build_fake_feed()
    docs = tmp_path / "docs"
    state_file = tmp_path / "state.json"
    payload = run_cycle(
        ROOT / "watcher" / "config",
        docs_dir=docs,
        state_file=state_file,
        now=NOW,
        feed=feed,
        no_push=True,
    )
    assert payload["session"] == "CONTINUOUS_AM"
    assert payload["health"]["healthy"] is True
    assert payload["health"]["paused"] is False
    assert payload["health"]["source"] == "fake"
    assert len(payload["symbols"]) == 1
    symbol = payload["symbols"][0]
    assert symbol["code"] == TARGET
    assert symbol["quote"]["source"] == "fake"
    assert symbol["metrics"]["close"] == pytest.approx(106.0)
    assert symbol["metrics"]["atr14"] is not None
    assert symbol["sparkline"]
    assert payload["rules"]
    assert any(alert["rule_id"] == "vol_breakout_vwap" for alert in payload["alerts"])
    assert all(alert["kind"] in {"RULE", "SYSTEM_HEALTH"} for alert in payload["alerts"])

    assert (docs / "index.html").is_file()
    assert (docs / "assets" / "style.css").is_file()
    assert (docs / "assets" / "app.js").is_file()
    latest = json.loads((docs / "data" / "latest.json").read_text(encoding="utf-8"))
    assert latest["symbols"][0]["code"] == TARGET
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["last_cycle_at"] == NOW.isoformat()
    assert state["health"]["paused_by_symbol"][TARGET] is False
    assert state["health_guards"][TARGET]["last_price"] == pytest.approx(106.0)


def test_summary_message_and_paused_suppression(tmp_path):
    payload = run_cycle(
        ROOT / "watcher" / "config",
        docs_dir=tmp_path / "docs",
        state_file=tmp_path / "state.json",
        now=NOW,
        feed=build_fake_feed(),
        no_push=True,
    )
    settings = load_config(ROOT / "watcher" / "config")[1]
    message = _build_summary_message(payload, settings)
    assert message.title == "章鱼 AI"
    assert "作者：章鱼 AI" in message.text
    assert "跨市场传导 · 20 条框架" in message.html
    assert "20 个传导案例" in message.html
    assert "VIX 飙升：全球风险偏好的“总开关”" in message.text
    assert TARGET in message.html
    assert "TODAY ALERTS" in message.text
    assert "打开 DOS 看板" in message.html

    settings_without_transmission = copy.deepcopy(settings)
    settings_without_transmission.push.include_transmission = False
    without_transmission = _build_summary_message(payload, settings_without_transmission)
    assert "跨市场传导" not in without_transmission.text

    paused = copy.deepcopy(payload)
    paused["health"]["paused"] = True
    paused["health"]["healthy"] = False
    paused["alerts"].insert(
        0,
        {
            "kind": "RULE",
            "rule_id": "should_not_appear",
            "rule_name": "hidden",
            "symbol": TARGET,
            "priority": "HIGH",
            "timestamp": NOW.isoformat(),
            "message": "SHOULD_NOT_APPEAR",
        },
    )
    paused_message = _build_summary_message(paused, settings)
    assert paused_message.title == "章鱼 AI"
    assert "FEED PAUSED" in paused_message.text
    assert "业务规则告警暂停推送" in paused_message.text
    assert "SHOULD_NOT_APPEAR" not in paused_message.text


def _top_volume_fixture():
    return {
        "as_of": NOW.isoformat(),
        "source": "eastmoney",
        "universe": "hk_stocks_etfs",
        "universe_label": "港股股票+ETF/REIT",
        "sort_by": "volume",
        "sort_label": "成交量",
        "count": 1,
        "partial": False,
        "errors": [],
        "rows": [
            {
                "rank": 1,
                "code": TARGET,
                "name": "南方两倍做多海力士",
                "kind": "ETF/REIT",
                "industry": None,
                "price": 106.0,
                "change_pct": 6.0,
                "volume": 100.0,
                "turnover": 10000.0,
                "amplitude_pct": 2.0,
                "turnover_rate": None,
                "pe": None,
                "volume_ratio": 1.8,
                "market_cap": None,
                "main_inflow": 1234.0,
                "main_inflow_pct": 1.0,
                "signal": "放量涨·主力流入",
            }
        ],
        "summary": {
            "count": 1,
            "total_volume": 100.0,
            "total_turnover": 10000.0,
            "advancers": 1,
            "decliners": 0,
            "unchanged": 0,
            "high_volume_ratio": 1,
            "main_inflow_positive": 1,
            "top_turnover": None,
            "top_volume_ratio": None,
            "top_inflow": None,
            "top_industries": [],
        },
    }


def _ah_top_volume_fixture():
    return {
        "as_of": NOW.isoformat(),
        "source": "eastmoney_ah",
        "universe": "ah",
        "universe_label": "A+H 两地上市",
        "sort_by": "h_volume",
        "sort_label": "H股成交量",
        "count": 1,
        "partial": False,
        "errors": [],
        "rows": [
            {
                "rank": 1,
                "name": "建设银行",
                "kind": "A+H",
                "a_code": "601939",
                "h_code": "00939.HK",
                "a_price": 11.51,
                "a_change_pct": 0.09,
                "h_price": 9.88,
                "h_change_pct": 1.59,
                "h_volume": 239084278,
                "h_turnover": 2353250752,
                "h_turnover_rate": 0.1,
                "h_volume_ratio": 1.02,
                "h_main_inflow": -199717607,
                "h_main_inflow_pct": -8.49,
                "signal": "量平涨·换手0.10%·主力流出",
            }
        ],
        "summary": {
            "count": 1,
            "total_h_volume": 239084278,
            "total_h_turnover": 2353250752,
            "advancers": 1,
            "decliners": 0,
            "high_volume_ratio": 0,
            "main_inflow_positive": 0,
            "top_h_volume": {
                "name": "建设银行",
                "a_code": "601939",
                "h_code": "00939.HK",
                "value": 239084278,
            },
            "top_h_turnover": None,
            "top_h_volume_ratio": None,
        },
    }


def _transmission_live_fixture():
    return {
        "as_of": NOW.isoformat(),
        "source_note": "数据来源：Yahoo Finance、澳门博彩监察局",
        "indicators": {},
        "cases": [
            {
                "no": "01",
                "section": "一、情绪与 AI 龙头映射",
                "title": "VIX（恐慌指数）飙升 → 港股高 Beta 科技/小盘股承压",
                "drivers": [{"id": "vix", "expected": "up"}],
                "targets": [{"id": "hstech", "expected": "down"}],
                "data_line": "外部/宏观指标：VIX 25.00点 日变 +10.00%；相关港股：恒生科技ETF 3.400港元 日变 -1.20%",
            }
        ],
        "errors": [],
        "ai": {
            "model": "deepseek-flash",
            "text": "【先看结论】VIX 明显上升，恒生科技同步回落，短线情绪偏弱。\n01｜部分吻合：VIX 上升，恒生科技下跌 1.2%。",
            "error": "",
        },
    }


def test_force_push_includes_market_top_volume(monkeypatch, tmp_path):
    import watcher.main as main_module

    captured: dict = {}
    captured_ah: dict = {}
    captured_live: dict = {}

    def fake_fetch(**kwargs):
        captured.update(kwargs)
        return _top_volume_fixture()

    def fake_fetch_ah(**kwargs):
        captured_ah.update(kwargs)
        return _ah_top_volume_fixture()

    def fake_fetch_live(**kwargs):
        captured_live.update(kwargs)
        return _transmission_live_fixture()

    sent = []

    class FakeNotifier:
        def __init__(self, settings):
            self.settings = settings

        def notify(self, message):
            sent.append(message)
            return NotificationBatch([NotificationResult("pushplus", True, "ok")])

        def close(self):
            pass

    monkeypatch.setattr(main_module, "fetch_hk_top_volume", fake_fetch)
    monkeypatch.setattr(main_module, "fetch_ah_top_volume", fake_fetch_ah)
    monkeypatch.setattr(main_module, "fetch_transmission_live", fake_fetch_live)
    monkeypatch.setattr(
        main_module,
        "generate_ai_analysis",
        lambda live, **kwargs: _transmission_live_fixture()["ai"],
    )
    monkeypatch.setattr(main_module, "Notifier", FakeNotifier)
    payload = run_cycle(
        ROOT / "watcher" / "config",
        docs_dir=tmp_path / "docs",
        state_file=tmp_path / "state.json",
        now=NOW,
        feed=build_fake_feed(),
        force_push=True,
    )
    assert captured["limit"] == 30
    assert captured["universe"] == "hk_stocks_etfs"
    assert captured["sort_by"] == "volume"
    assert captured["now"] == NOW
    assert captured_ah["limit"] == 10
    assert captured_ah["now"] == NOW
    assert captured_live["now"] == NOW
    assert payload["top_volume"]["rows"][0]["code"] == TARGET
    assert payload["ah_top_volume"]["rows"][0]["h_code"] == "00939.HK"
    assert payload["transmission_live"]["cases"][0]["no"] == "01"
    assert (tmp_path / "docs" / "data" / "transmission_live.json").exists()
    assert len(sent) == 1
    assert "成交量 TOP30" in sent[0].text
    assert "自选股" in sent[0].text
    assert "A+H 两地上市 · H股成交量 TOP10" in sent[0].text
    assert "跨市场传导 · 盘面研判" in sent[0].text
    assert "【盘面研判】" in sent[0].text
    assert "VIX 明显上升，恒生科技同步回落" in sent[0].text
    assert "驱动：" not in sent[0].text
    assert "AI 分析" not in sent[0].text
    assert "deepseek-flash" not in sent[0].text
    assert sent[0].title == "章鱼 AI"


def test_push_sends_only_after_dashboard_data_is_refreshed(monkeypatch, tmp_path):
    """推送前先更新数据：notify 被调用时，看板数据文件必须已是本周期新数据。"""
    import watcher.main as main_module

    events: list[str] = []
    at_notify: dict = {}

    def fake_fetch(**kwargs):
        events.append("fetch_top_volume")
        return _top_volume_fixture()

    def fake_fetch_ah(**kwargs):
        events.append("fetch_ah_top_volume")
        return _ah_top_volume_fixture()

    def fake_fetch_live(**kwargs):
        events.append("fetch_transmission_live")
        return _transmission_live_fixture()

    class FakeNotifier:
        def __init__(self, settings):
            self.settings = settings

        def notify(self, message):
            events.append("notify")
            docs = tmp_path / "docs"
            at_notify["latest"] = json.loads(
                (docs / "data" / "latest.json").read_text(encoding="utf-8")
            )
            at_notify["live_exists"] = (
                docs / "data" / "transmission_live.json"
            ).exists()
            at_notify["council"] = json.loads(
                (docs / "data" / "investment_council.json").read_text(encoding="utf-8")
            )
            at_notify["message_text"] = message.text
            return NotificationBatch([NotificationResult("pushplus", True, "ok")])

        def close(self):
            pass

    monkeypatch.setattr(main_module, "fetch_hk_top_volume", fake_fetch)
    monkeypatch.setattr(main_module, "fetch_ah_top_volume", fake_fetch_ah)
    monkeypatch.setattr(main_module, "fetch_transmission_live", fake_fetch_live)
    monkeypatch.setattr(
        main_module,
        "generate_ai_analysis",
        lambda live, **kwargs: _transmission_live_fixture()["ai"],
    )
    monkeypatch.setattr(main_module, "Notifier", FakeNotifier)
    payload = run_cycle(
        ROOT / "watcher" / "config",
        docs_dir=tmp_path / "docs",
        state_file=tmp_path / "state.json",
        now=NOW,
        feed=build_fake_feed(),
        force_push=True,
    )

    # 所有数据抓取都必须发生在发送推送之前。
    assert events.index("fetch_top_volume") < events.index("notify")
    assert events.index("fetch_ah_top_volume") < events.index("notify")
    assert events.index("fetch_transmission_live") < events.index("notify")
    # 推送瞬间落盘的 latest.json 已包含本周期行情与三类推送数据（即数据已先更新）。
    latest = at_notify["latest"]
    assert latest["generated_at"] == NOW.isoformat()
    assert latest["symbols"][0]["quote"]["price"] == pytest.approx(106.0)
    assert latest["top_volume"]["rows"][0]["code"] == TARGET
    assert latest["ah_top_volume"]["rows"][0]["h_code"] == "00939.HK"
    assert latest["transmission_live"]["cases"][0]["no"] == "01"
    assert at_notify["live_exists"] is True
    assert at_notify["council"]["as_of"] == NOW.isoformat()
    assert len(at_notify["council"]["votes"]) == 7
    assert "七席风格讨论与投票理由" in at_notify["message_text"]
    assert payload["investment_council"]["decision"] == at_notify["council"]["decision"]
    assert "106.000" in at_notify["message_text"]
    # 每日 4 次推送：页面数据里的推送计划应为 4 个时段。
    assert payload["push"]["slots"] == ["10:15", "13:15", "14:30", "15:45"]
    assert payload["push"]["last_result"] == "pushplus:OK(ok)"


def test_due_slot_push_marks_sent_and_dedups(monkeypatch, tmp_path):
    """到点自动推送（无需 force）：14:30 时段触发一次，再次周期不重发。"""
    import dataclasses

    import watcher.main as main_module

    due_now = datetime(2025, 1, 9, 14, 35, tzinfo=HKT)
    feed = build_fake_feed()
    for code, quote in list(feed.quotes.items()):
        feed.quotes[code] = dataclasses.replace(quote, timestamp=due_now)

    sent = []

    class FakeNotifier:
        def __init__(self, settings):
            self.settings = settings

        def notify(self, message):
            sent.append(message)
            return NotificationBatch([NotificationResult("pushplus", True, "ok")])

        def close(self):
            pass

    monkeypatch.setattr(
        main_module, "fetch_hk_top_volume", lambda **kwargs: _top_volume_fixture()
    )
    monkeypatch.setattr(
        main_module, "fetch_ah_top_volume", lambda **kwargs: _ah_top_volume_fixture()
    )
    monkeypatch.setattr(
        main_module,
        "fetch_transmission_live",
        lambda **kwargs: _transmission_live_fixture(),
    )
    monkeypatch.setattr(
        main_module,
        "generate_ai_analysis",
        lambda live, **kwargs: _transmission_live_fixture()["ai"],
    )
    monkeypatch.setattr(main_module, "Notifier", FakeNotifier)

    docs = tmp_path / "docs"
    state_file = tmp_path / "state.json"
    payload = run_cycle(
        ROOT / "watcher" / "config",
        docs_dir=docs,
        state_file=state_file,
        now=due_now,
        feed=feed,
    )
    assert len(sent) == 1
    assert payload["push"]["sent_today"] == ["14:30"]
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["push"]["sent"]["2025-01-09"] == ["14:30"]

    # 同一时段窗口内的下一次周期不应重复推送。
    run_cycle(
        ROOT / "watcher" / "config",
        docs_dir=docs,
        state_file=state_file,
        now=due_now + timedelta(minutes=5),
        feed=feed,
    )
    assert len(sent) == 1


@pytest.mark.parametrize("cache_available", [True, False])
def test_run_cycle_handles_total_ranking_failure_concisely(monkeypatch, tmp_path, cache_available):
    import watcher.main as main_module

    docs = tmp_path / "docs"
    data_dir = docs / "data"
    data_dir.mkdir(parents=True)
    cached_at = NOW - timedelta(minutes=5)
    if cache_available:
        top_cache = _top_volume_fixture()
        top_cache["as_of"] = cached_at.isoformat()
        top_cache["requested_limit"] = 30
        ah_cache = _ah_top_volume_fixture()
        ah_cache["as_of"] = cached_at.isoformat()
        ah_cache["requested_limit"] = 10
        (data_dir / "top_volume_cache.json").write_text(json.dumps(top_cache), encoding="utf-8")
        (data_dir / "ah_top_volume_cache.json").write_text(json.dumps(ah_cache), encoding="utf-8")
    sent = []

    def unavailable(**kwargs):
        raise RuntimeError("https://private.example.invalid/api?token=hidden disconnected")

    class FakeNotifier:
        def __init__(self, settings):
            self.settings = settings

        def notify(self, message):
            sent.append(message)
            return NotificationBatch([NotificationResult("pushplus", True, "ok")])

        def close(self):
            pass

    monkeypatch.setattr(main_module, "fetch_hk_top_volume", unavailable)
    monkeypatch.setattr(main_module, "fetch_ah_top_volume", unavailable)
    monkeypatch.setattr(main_module, "fetch_transmission_live", lambda **kwargs: _transmission_live_fixture())
    monkeypatch.setattr(main_module, "generate_ai_analysis", lambda live, **kwargs: _transmission_live_fixture()["ai"])
    monkeypatch.setattr(main_module, "Notifier", FakeNotifier)

    payload = run_cycle(
        ROOT / "watcher" / "config",
        docs_dir=docs,
        state_file=tmp_path / "state.json",
        now=NOW,
        feed=build_fake_feed(),
        force_push=True,
    )

    assert len(sent) == 1
    if cache_available:
        assert payload["top_volume"]["fallback_used"] is True
        assert payload["ah_top_volume"]["fallback_used"] is True
        assert payload["top_volume"]["as_of"] == cached_at.isoformat()
        assert payload["ah_top_volume"]["rows"]
        assert "暂用上次成功排行" in sent[0].text
        persisted = json.loads((data_dir / "top_volume_cache.json").read_text(encoding="utf-8"))
        assert persisted["as_of"] == cached_at.isoformat()
    else:
        assert payload["top_volume"]["rows"] == []
        assert payload["ah_top_volume"]["rows"] == []
        assert "没有可用的历史数据" in sent[0].text
        assert "private.example.invalid" not in sent[0].text
        assert "token=hidden" not in sent[0].text
