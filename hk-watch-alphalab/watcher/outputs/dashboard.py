"""Optional local FastAPI dashboard for current quotes and recent alerts."""
from __future__ import annotations

from collections import deque
from dataclasses import asdict
from datetime import datetime
from threading import Lock

from fastapi import FastAPI
from fastapi.responses import HTMLResponse


class DashboardState:
    def __init__(self, max_alerts: int = 100):
        self._lock = Lock()
        self.quotes: dict[str, dict] = {}
        self.alerts: deque[dict] = deque(maxlen=max_alerts)
        self.health: list[dict] = []
        self.updated_at: str | None = None

    def update_quote(self, snapshot) -> None:
        payload = snapshot.as_dict() if hasattr(snapshot, "as_dict") else dict(snapshot)
        payload["timestamp"] = payload["timestamp"].isoformat() if isinstance(payload.get("timestamp"), datetime) else payload.get("timestamp")
        with self._lock:
            self.quotes[payload["symbol"]] = payload
            self.updated_at = datetime.now().astimezone().isoformat()

    def add_alert(self, alert: dict) -> None:
        with self._lock:
            self.alerts.appendleft(alert)

    def add_health(self, finding) -> None:
        with self._lock:
            self.health.append({"code": finding.code, "symbol": finding.symbol, "severity": finding.severity, "message": finding.message})
            self.health = self.health[-100:]

    def snapshot(self) -> dict:
        with self._lock:
            return {"quotes": list(self.quotes.values()), "alerts": list(self.alerts), "health": list(self.health), "updated_at": self.updated_at}


def create_app(state: DashboardState | None = None) -> FastAPI:
    state = state or DashboardState()
    app = FastAPI(title="HK Watch AlphaLab", version="0.1.0")
    app.state.dashboard_state = state

    @app.get("/health")
    def health():
        return {"ok": True, "updated_at": state.updated_at}

    @app.get("/snapshot")
    def snapshot():
        return state.snapshot()

    @app.get("/", response_class=HTMLResponse)
    def dashboard():
        return """<!doctype html><html lang='zh-Hant'><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>HK Watch</title>
<style>body{font:15px system-ui;background:#0b1220;color:#e5e7eb;margin:2rem}h1{color:#7dd3fc}.card{background:#172033;padding:1rem;margin:.7rem 0;border-radius:12px}small{color:#94a3b8}pre{white-space:pre-wrap}</style>
<h1>HK Watch · 實時盯盤</h1><small>確定性規則執行；告警不構成投資建議</small><div id='status' class='card'>正在連接…</div><h2>行情</h2><div id='quotes'></div><h2>告警</h2><div id='alerts'></div><script>
async function refresh(){try{let d=await(await fetch('/snapshot')).json();document.querySelector('#status').textContent='更新：'+(d.updated_at||'等待行情');document.querySelector('#quotes').innerHTML=d.quotes.map(q=>`<div class="card"><b>${q.symbol}</b>　${q.price}　<span>${q.session_tag}</span><br><small>${q.timestamp} · VWAP ${q.vwap??'—'} · 量比 ${q.volume_ratio??'—'}</small></div>`).join('')||'<div class="card">尚無行情</div>';document.querySelector('#alerts').innerHTML=d.alerts.map(a=>`<div class="card"><b>${a.severity} · ${a.symbol} · ${a.rule_id}</b><br>${a.description}<br><small>${a.timestamp}</small></div>`).join('')||'<div class="card">尚無告警</div>'}catch(e){document.querySelector('#status').textContent='連線失敗：'+e}}refresh();setInterval(refresh,2000);
</script></html>"""

    return app
