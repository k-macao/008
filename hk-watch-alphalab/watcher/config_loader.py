"""Load watchlist / settings YAML files into typed objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_SESSIONS = ("CONTINUOUS_AM", "CONTINUOUS_PM")

# 每天 4 次微信推送（香港时间）：上午 10:15、午后开盘 13:15、午后中段 14:30、收盘前 15:45。
DEFAULT_PUSH_SLOTS_HKT = ["10:15", "13:15", "14:30", "15:45"]


@dataclass
class Instrument:
    code: str
    name: str
    benchmark: str | None = None
    leverage: float = 1.0
    role: str = "target"
    allowed_sessions: tuple[str, ...] = DEFAULT_SESSIONS
    provider_symbols: dict[str, str] = field(default_factory=dict)
    currency: str = ""

    def provider_symbol(self, provider: str) -> str | None:
        value = self.provider_symbols.get(provider)
        if not value:
            return None
        return str(value)


@dataclass
class Watchlist:
    version: str
    symbols: dict[str, Instrument]
    benchmarks: dict[str, Instrument]
    page_url: str = ""

    def targets(self) -> list[Instrument]:
        return list(self.symbols.values())

    def all_instruments(self) -> list[Instrument]:
        result: list[Instrument] = []
        seen: set[str] = set()
        for inst in [*self.symbols.values(), *self.benchmarks.values()]:
            if inst.code not in seen:
                seen.add(inst.code)
                result.append(inst)
        return result

    def benchmark_for(self, code: str) -> Instrument | None:
        inst = self.symbols.get(code)
        if not inst or not inst.benchmark:
            return None
        return self.benchmarks.get(inst.benchmark)


@dataclass
class BarsConfig:
    interval: str = "5m"
    lookback_days: int = 10
    range_hint: str = "1mo"
    dataset_range_hint: str = "60d"


@dataclass
class IndicatorConfig:
    atr_period: int = 14
    baseline_days: int = 5


@dataclass
class HealthConfig:
    max_delay_seconds: float = 10.0
    heartbeat_timeout_seconds: float = 45.0
    max_jump_pct: float | None = 12.0
    jump_window_seconds: float = 120.0


@dataclass
class PushConfig:
    enabled: bool = True
    slot_times_hkt: list[str] = field(
        default_factory=lambda: list(DEFAULT_PUSH_SLOTS_HKT)
    )
    grace_minutes: int = 30
    force_env: str = "WATCH_FORCE_PUSH"
    include_transmission: bool = False


@dataclass
class TopVolumeConfig:
    enabled: bool = False
    top_n: int = 30
    universe: str = "hk_stocks_etfs"
    sort_by: str = "volume"
    timeout_seconds: float = 15.0


@dataclass
class AHVolumeConfig:
    enabled: bool = False
    top_n: int = 10
    timeout_seconds: float = 15.0


@dataclass
class TransmissionLiveConfig:
    enabled: bool = False
    ai_enabled: bool = True
    ai_model: str = "deepseek-flash"
    timeout_seconds: float = 25.0
    ai_timeout_seconds: float = 90.0


@dataclass
class Settings:
    timezone: str = "Asia/Hong_Kong"
    provider_order_quote: list[str] = field(
        default_factory=lambda: ["ths", "sina", "tencent", "yahoo"]
    )
    provider_order_bars: list[str] = field(
        default_factory=lambda: ["ths", "yahoo", "tencent", "sina"]
    )
    providers: dict[str, dict[str, Any]] = field(default_factory=dict)
    bars: BarsConfig = field(default_factory=BarsConfig)
    indicators: IndicatorConfig = field(default_factory=IndicatorConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    push: PushConfig = field(default_factory=PushConfig)
    top_volume: TopVolumeConfig = field(default_factory=TopVolumeConfig)
    ah_volume: AHVolumeConfig = field(default_factory=AHVolumeConfig)
    transmission_live: TransmissionLiveConfig = field(
        default_factory=TransmissionLiveConfig
    )
    notifications: dict[str, dict[str, Any]] = field(default_factory=dict)
    docs_dir: str = "docs"
    state_file: str = "docs/data/state.json"
    page_title: str = "章鱼 AI"
    page_url: str = ""


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"config file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a mapping")
    return raw


def load_watchlist(path: str | Path) -> Watchlist:
    raw = _load_yaml(Path(path))
    benchmarks: dict[str, Instrument] = {}
    for item in raw.get("benchmarks") or []:
        if not isinstance(item, dict) or not item.get("code"):
            raise ValueError("each benchmark needs a code")
        code = str(item["code"]).strip()
        benchmarks[code] = Instrument(
            code=code,
            name=str(item.get("name") or code),
            benchmark=None,
            leverage=float(item.get("leverage", 1.0) or 1.0),
            role="benchmark",
            allowed_sessions=tuple(item.get("allowed_sessions") or ()),
            provider_symbols={
                str(k): str(v) for k, v in (item.get("provider_symbols") or {}).items()
            },
            currency=str(item.get("currency") or ""),
        )

    symbols: dict[str, Instrument] = {}
    for item in raw.get("symbols") or []:
        if not isinstance(item, dict) or not item.get("code"):
            raise ValueError("each symbol needs a code")
        code = str(item["code"]).strip()
        allowed = tuple(
            str(s) for s in (item.get("allowed_sessions") or DEFAULT_SESSIONS)
        )
        inst = Instrument(
            code=code,
            name=str(item.get("name") or code),
            benchmark=str(item["benchmark"]) if item.get("benchmark") else None,
            leverage=float(item.get("leverage", 1.0) or 1.0),
            role="target",
            allowed_sessions=allowed,
            provider_symbols={
                str(k): str(v) for k, v in (item.get("provider_symbols") or {}).items()
            },
            currency=str(item.get("currency") or ""),
        )
        if inst.benchmark and inst.benchmark not in benchmarks:
            raise ValueError(
                f"symbol {code} references unknown benchmark {inst.benchmark!r}"
            )
        symbols[code] = inst
    if not symbols:
        raise ValueError("watchlist has no target symbols")
    return Watchlist(
        version=str(raw.get("version", "")),
        symbols=symbols,
        benchmarks=benchmarks,
        page_url=str(raw.get("page_url", "")),
    )


def load_settings(path: str | Path) -> Settings:
    raw = _load_yaml(Path(path))
    bars_raw = raw.get("bars") or {}
    ind_raw = raw.get("indicators") or {}
    health_raw = raw.get("health") or {}
    push_raw = raw.get("push") or {}
    top_volume_raw = raw.get("top_volume") or {}
    ah_volume_raw = raw.get("ah_volume") or {}
    transmission_live_raw = raw.get("transmission_live") or {}
    bars = BarsConfig(
        interval=str(bars_raw.get("interval", "5m")),
        lookback_days=int(bars_raw.get("lookback_days", 10)),
        range_hint=str(bars_raw.get("range_hint", "1mo")),
        dataset_range_hint=str(bars_raw.get("dataset_range_hint", "60d")),
    )
    indicators = IndicatorConfig(
        atr_period=int(ind_raw.get("atr_period", 14)),
        baseline_days=int(ind_raw.get("baseline_days", 5)),
    )
    health = HealthConfig(
        max_delay_seconds=float(health_raw.get("max_delay_seconds", 10.0)),
        heartbeat_timeout_seconds=float(
            health_raw.get("heartbeat_timeout_seconds", 45.0)
        ),
        max_jump_pct=(
            float(health_raw["max_jump_pct"])
            if health_raw.get("max_jump_pct") is not None
            else None
        ),
        jump_window_seconds=float(health_raw.get("jump_window_seconds", 120.0)),
    )
    push = PushConfig(
        enabled=bool(push_raw.get("enabled", True)),
        slot_times_hkt=[str(t) for t in (push_raw.get("slot_times_hkt") or list(DEFAULT_PUSH_SLOTS_HKT))],
        grace_minutes=int(push_raw.get("grace_minutes", 30)),
        force_env=str(push_raw.get("force_env", "WATCH_FORCE_PUSH")),
        include_transmission=bool(push_raw.get("include_transmission", False)),
    )
    top_volume = TopVolumeConfig(
        enabled=bool(top_volume_raw.get("enabled", False)),
        top_n=int(top_volume_raw.get("top_n", 30)),
        universe=str(top_volume_raw.get("universe", "hk_stocks_etfs")),
        sort_by=str(top_volume_raw.get("sort_by", "volume")),
        timeout_seconds=float(top_volume_raw.get("timeout_seconds", 15.0)),
    )
    ah_volume = AHVolumeConfig(
        enabled=bool(ah_volume_raw.get("enabled", False)),
        top_n=int(ah_volume_raw.get("top_n", 10)),
        timeout_seconds=float(ah_volume_raw.get("timeout_seconds", 15.0)),
    )
    transmission_live = TransmissionLiveConfig(
        enabled=bool(transmission_live_raw.get("enabled", False)),
        ai_enabled=bool(transmission_live_raw.get("ai_enabled", True)),
        ai_model=str(transmission_live_raw.get("ai_model", "deepseek-flash")),
        timeout_seconds=float(transmission_live_raw.get("timeout_seconds", 25.0)),
        ai_timeout_seconds=float(
            transmission_live_raw.get("ai_timeout_seconds", 90.0)
        ),
    )
    return Settings(
        timezone=str(raw.get("timezone", "Asia/Hong_Kong")),
        provider_order_quote=[str(p) for p in (raw.get("provider_order_quote") or ["ths", "sina", "tencent", "yahoo"])],
        provider_order_bars=[str(p) for p in (raw.get("provider_order_bars") or ["ths", "yahoo", "tencent", "sina"])],
        providers={str(k): dict(v or {}) for k, v in (raw.get("providers") or {}).items()},
        bars=bars,
        indicators=indicators,
        health=health,
        push=push,
        top_volume=top_volume,
        ah_volume=ah_volume,
        transmission_live=transmission_live,
        notifications={
            str(k): dict(v or {}) for k, v in (raw.get("notifications") or {}).items()
        },
        docs_dir=str(raw.get("docs_dir", "docs")),
        state_file=str(raw.get("state_file", "docs/data/state.json")),
        page_title=str(raw.get("page_title", "章鱼 AI")),
        page_url=str(raw.get("page_url") or ""),
    )


def load_config(config_dir: str | Path) -> tuple[Watchlist, Settings]:
    directory = Path(config_dir)
    watchlist = load_watchlist(directory / "watchlist.yaml")
    settings = load_settings(directory / "settings.yaml")
    return watchlist, settings
