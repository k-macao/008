"""HK Watch — deterministic read-only intraday watcher.

No broker, order, cancellation or capital APIs are implemented anywhere in
this package.  The watcher only fetches market data, evaluates pre-approved
rules and renders/pushes alerts.
"""

__version__ = "2026.12.15"
