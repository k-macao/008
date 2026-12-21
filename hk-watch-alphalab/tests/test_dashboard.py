import json
from datetime import datetime

from watcher.core.session_tagger import HKT
from watcher.outputs.dashboard import DashboardBuilder


def test_dashboard_writes_dos_assets_and_sanitizes_nan(tmp_path):
    payload = {
        "generated_at": datetime(2025, 1, 9, 11, 0, tzinfo=HKT),
        "symbols": [{"code": "07709.HK", "quote": None, "metrics": {"bad": float("nan")}}],
        "alerts": [],
        "health": {"healthy": True},
    }
    builder = DashboardBuilder(tmp_path / "docs")
    latest = builder.write(payload)
    data = json.loads(latest.read_text(encoding="utf-8"))
    assert data["symbols"][0]["metrics"]["bad"] is None
    index = (tmp_path / "docs" / "index.html").read_text(encoding="utf-8")
    style = (tmp_path / "docs" / "assets" / "style.css").read_text(encoding="utf-8")
    app = (tmp_path / "docs" / "assets" / "app.js").read_text(encoding="utf-8")
    transmission = (tmp_path / "docs" / "transmission.html").read_text(encoding="utf-8")
    discussion = (tmp_path / "docs" / "discussion.html").read_text(encoding="utf-8")
    discussion_js = (tmp_path / "docs" / "assets" / "discussion.js").read_text(encoding="utf-8")
    assert "章鱼 AI" in index and "scanlines" in index
    assert "transmission.html" in index
    assert "discussion.html" in index
    assert "七席风格讨论" in discussion
    assert "investment_council.json" in discussion_js
    assert 'name="author" content="章鱼 AI"' in index
    assert "作者：章鱼 AI" in index
    assert "跨市场传导" in transmission
    assert "VIX" in transmission and "英伟达" in transmission
    assert transmission.count('class="case"') == 20
    assert "transmission.js" in transmission
    live_js = (tmp_path / "docs" / "assets" / "transmission.js").read_text(encoding="utf-8")
    assert "transmission_live.json" in live_js
    assert "scanlines" in style and "blink" in style
    assert "data/latest.json" in app and "DO S" not in app
    state_path = builder.write_state({"push": {"sent": {}}, "last_cycle_at": payload["generated_at"]})
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["push"]["sent"] == {}
