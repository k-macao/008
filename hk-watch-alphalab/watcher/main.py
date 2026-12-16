"""Deterministic market watcher. Run from this directory: python -m watcher.main --csv ..."""
from __future__ import annotations

import argparse
import logging
import time
from datetime import date
from pathlib import Path
from threading import Event, Thread

from watcher.collectors.hk_feed import CsvReplayFeed, FailoverFeed, TickFeed, append_raw_tick
from watcher.core.config import load_rules, load_yaml
from watcher.core.health_guard import HealthGuard
from watcher.core.indicator_engine import IndicatorEngine
from watcher.core.rule_matcher import RuleMatcher
from watcher.core.session_tagger import SessionTagger
from watcher.outputs.dashboard import DashboardState, create_app
from watcher.outputs.notifier import Notifier

log = logging.getLogger("hk_watcher")


def _load_tagger(config_path: Path) -> SessionTagger:
    data = load_yaml(config_path)
    holidays = {date.fromisoformat(str(day)) for day in data.get("holidays", [])}
    half_days = {date.fromisoformat(str(day)) for day in data.get("half_days", [])}
    return SessionTagger(holidays=holidays, half_days=half_days, sessions=data.get("sessions"))


def run(feed: TickFeed, watchlist_path: Path, rules_path: Path, sessions_path: Path, raw_path: Path, once: bool = False, max_ticks: int | None = None, tick_delay: float = 0.0, dashboard_state: DashboardState | None = None) -> DashboardState:
    watchlist = load_yaml(watchlist_path)
    instruments = {item["symbol"].upper(): item for item in watchlist.get("instruments", [])}
    target_symbols = set(instruments)
    linked_symbols = {
        str(link["symbol"]).upper()
        for item in instruments.values()
        for link in item.get("links", [])
        if link.get("symbol")
    }
    accepted_symbols = target_symbols | linked_symbols
    rules = load_rules(rules_path)
    tagger = _load_tagger(sessions_path)
    engine = IndicatorEngine()
    matcher = RuleMatcher(rules)
    health = HealthGuard(session_tagger=tagger)
    notifier = Notifier()
    dashboard = dashboard_state or DashboardState()
    latest_by_symbol = {}
    processed = 0
    stop_watchdog = Event()

    def watchdog_loop():
        while not stop_watchdog.wait(1.0):
            for finding in health.check_stale():
                log.warning("health %s: %s", finding.code, finding.message)
                dashboard.add_health(finding)
                notifier.notify_health(finding)

    if getattr(feed, "live", False):
        Thread(target=watchdog_loop, daemon=True, name="hk-feed-health-watchdog").start()

    for tick in feed:
        if accepted_symbols and tick.symbol not in accepted_symbols:
            continue
        if tick.price <= 0:
            log.warning("drop non-positive price source=%s symbol=%s", tick.source, tick.symbol)
            continue
        append_raw_tick(raw_path, tick)
        replay = tick.source.startswith("csv-")
        findings = health.inspect(tick, check_freshness=not replay)
        for finding in findings:
            log.warning("health %s: %s", finding.code, finding.message)
            dashboard.add_health(finding)
            notifier.notify_health(finding)
        if any(f.code in {"out_of_order", "future_timestamp"} for f in findings):
            continue
        info = tagger.classify(tick.timestamp, vcm_active=tick.vcm_active)
        # Linked-only symbols seed the as-of cache; they do not get independent
        # strategy alerts unless also listed as a top-level monitored instrument.
        instrument = instruments.get(tick.symbol)
        if instrument is None:
            latest_by_symbol[tick.symbol] = tick
            processed += 1
            if tick_delay > 0:
                time.sleep(tick_delay)
            if max_ticks is not None and processed >= max_ticks:
                break
            if once:
                break
            continue
        linked = {}
        # Resolve only previously observed linked ticks (never forward-fill from future).
        for link in instrument.get("links", []):
            prior = latest_by_symbol.get(link["symbol"].upper())
            if prior:
                linked[link["symbol"].upper()] = (prior.price, prior.timestamp, float(link.get("weight", 1.0)))
        snapshot = engine.update(tick, info.tag, linked)
        latest_by_symbol[tick.symbol] = tick
        dashboard.update_quote(snapshot)
        # VCM/closed/lunch and suspicious feed states suppress signal alerts.
        suspicious_health = {"future_timestamp", "out_of_order", "price_jump", "feed_delay", "feed_gap"}
        eligible = info.tag not in {"VCM", "CLOSED", "LUNCH"} and not any(f.code in suspicious_health for f in findings)
        for alert in matcher.match(snapshot, eligible=eligible):
            payload = alert.as_dict()
            log.info("alert %s %s %s", alert.severity, alert.symbol, alert.rule_id)
            dashboard.add_alert(payload)
            notifier.notify(payload)
        processed += 1
        if tick_delay > 0:
            time.sleep(tick_delay)
        if max_ticks is not None and processed >= max_ticks:
            break
        if once:
            break
    stop_watchdog.set()
    log.info("finished feed=%s processed_ticks=%d", getattr(feed, "name", "feed"), processed)
    return dashboard


def main() -> int:
    parser = argparse.ArgumentParser(description="HK market deterministic watcher (CSV replay unless vendor adapter is plugged in)")
    parser.add_argument("--csv", type=Path, required=True, help="CSV fields: symbol,timestamp,price,volume[,bid,ask]")
    parser.add_argument("--backup-csv", type=Path, help="Optional CSV backup feed for failover demonstration")
    parser.add_argument("--watchlist", type=Path, default=Path("watcher/config/watchlist.yaml"))
    parser.add_argument("--rules", type=Path, default=Path("watcher/config/rules.yaml"))
    parser.add_argument("--sessions", type=Path, default=Path("watcher/config/sessions.yaml"))
    parser.add_argument("--raw", type=Path, default=Path("data/raw/watcher_ticks.jsonl"))
    parser.add_argument("--max-ticks", type=int)
    parser.add_argument("--delay", type=float, default=0, help="seconds between replayed ticks")
    parser.add_argument("--dashboard", action="store_true", help="serve local FastAPI dashboard while watcher runs")
    parser.add_argument("--host", default="0.0.0.0", help="dashboard bind host")
    parser.add_argument("--port", type=int, default=8000, help="dashboard port")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    primary = CsvReplayFeed(args.csv)
    feed = FailoverFeed(primary, CsvReplayFeed(args.backup_csv, "csv-backup")) if args.backup_csv else primary
    dashboard = DashboardState()
    if args.dashboard:
        import uvicorn
        app = create_app(dashboard)
        server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning"))
        Thread(target=server.run, daemon=True, name="hk-watch-dashboard").start()
        log.info("dashboard listening on http://%s:%d", args.host, args.port)
    run(feed, args.watchlist, args.rules, args.sessions, args.raw, max_ticks=args.max_ticks, tick_delay=args.delay, dashboard_state=dashboard)
    if args.dashboard:
        # Keep the HTTP server alive after finite CSV replay so the final state
        # remains inspectable; Ctrl+C stops it. A live adapter keeps updating it.
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
