"""AlphaPilot remote-MCP client for optional daily research data.

AlphaPilot's Hong Kong data is daily-only and is downloaded from signed Parquet
files exposed by its remote MCP server.  Access uses the OAuth grant created by
AlphaPilot's agent setup; the grant is read from ``ALPHAPILOT_HOME`` (default
``~/.alphapilot``) and refreshed automatically.

This module is deliberately separate from the live watcher feed: it does not
provide intraday bars and the KRX benchmark is outside AlphaPilot's universe.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

MCP_URL = "https://api.alphapilot.tech/mcp"
TOKEN_URL = "https://api.alphapilot.tech/token"
MCP_PROTOCOL = "2025-11-25"
DEFAULT_USER_AGENT = "hk-watch-alphalab/0.1"
_TOKEN_REFRESH_MARGIN_SECONDS = 300


class AlphaPilotError(RuntimeError):
    """AlphaPilot MCP, OAuth, or data-file failure."""


class AlphaPilotAuthError(AlphaPilotError):
    """The local AlphaPilot OAuth grant is missing, expired, or rejected."""


def default_oauth_home() -> Path:
    configured = os.environ.get("ALPHAPILOT_HOME", "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".alphapilot"


def alpha_symbol(symbol: str) -> str:
    """Map a project symbol to AlphaPilot's listed symbol.

    AlphaPilot's HK universe uses four-digit symbols.  Project codes such as
    ``07709.HK`` therefore map to ``7709.HK``; already-padded codes such as
    ``0700.HK`` keep their four digits.
    """

    text = str(symbol).strip().upper()
    if text.endswith(".HK"):
        digits = text[:-3]
        if not digits.isdigit():
            raise ValueError(f"invalid HK symbol: {symbol!r}")
        significant = digits.lstrip("0") or "0"
        if len(significant) <= 4:
            significant = significant.zfill(4)
        return f"{significant}.HK"
    return text


def alpha_symbol_for(instrument: Any) -> str:
    """Resolve an Instrument, preferring its explicit ``alphapilot`` mapping."""

    provider = getattr(instrument, "provider_symbol", None)
    if callable(provider):
        configured = provider("alphapilot")
        if configured:
            return alpha_symbol(configured)
    return alpha_symbol(str(getattr(instrument, "code", instrument)))


def parse_mcp_body(text: str, content_type: str = "") -> dict[str, Any]:
    """Parse a JSON or Streamable-HTTP SSE response into one JSON-RPC message."""

    body = (text or "").strip()
    if not body:
        return {}
    if "text/event-stream" in (content_type or "").lower() or body.startswith("data:"):
        candidates: list[dict[str, Any]] = []
        for line in body.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                item = json.loads(payload)
            except ValueError:
                continue
            if isinstance(item, dict):
                candidates.append(item)
        for item in reversed(candidates):
            if "result" in item or "error" in item:
                return item
        if candidates:
            return candidates[-1]
        raise AlphaPilotError("AlphaPilot returned an empty SSE response")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise AlphaPilotError("AlphaPilot returned a non-JSON response") from exc
    if not isinstance(data, dict):
        raise AlphaPilotError("AlphaPilot returned an unexpected JSON-RPC response")
    return data


def tool_payload(result: dict[str, Any]) -> Any:
    """Extract the JSON payload from an MCP tools/call result."""

    structured = result.get("structuredContent")
    if structured is not None:
        return structured
    for content in result.get("content", []) or []:
        if not isinstance(content, dict) or content.get("type") != "text":
            continue
        text = str(content.get("text") or "")
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}
    return result


def _expiry_epoch(grant: dict[str, Any]) -> float:
    if grant.get("expires_at"):
        try:
            return float(grant["expires_at"])
        except (TypeError, ValueError):
            pass
    if grant.get("obtained_at"):
        try:
            from datetime import datetime

            obtained = datetime.fromisoformat(str(grant["obtained_at"]).replace("Z", "+00:00"))
            return obtained.timestamp() + float(grant.get("expires_in") or 0)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


class AlphaPilotClient:
    """Minimal Streamable-HTTP MCP client with refresh-token handling."""

    def __init__(
        self,
        home: str | Path | None = None,
        *,
        mcp_url: str = MCP_URL,
        token_url: str = TOKEN_URL,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.home = Path(home).expanduser() if home is not None else default_oauth_home()
        self.mcp_url = mcp_url
        self.token_url = token_url
        self.timeout = float(timeout)
        self.client = httpx.Client(
            timeout=self.timeout,
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": DEFAULT_USER_AGENT},
        )
        self._grant: dict[str, Any] | None = None
        self._registration: dict[str, Any] | None = None
        self._initialized = False
        self._protocol = MCP_PROTOCOL
        self._request_id = 0

    def __enter__(self) -> "AlphaPilotClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------------
    # OAuth grant handling

    @property
    def token_file(self) -> Path:
        return self.home / "token.json"

    @property
    def client_file(self) -> Path:
        return self.home / "oauth_client.json"

    def _read_json(self, path: Path, description: str) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise AlphaPilotAuthError(
                f"AlphaPilot OAuth {description} missing at {path}; "
                "connect AlphaPilot via its agent setup first"
            ) from exc
        except (OSError, ValueError) as exc:
            raise AlphaPilotAuthError(f"could not read AlphaPilot {description} at {path}") from exc
        if not isinstance(data, dict):
            raise AlphaPilotAuthError(f"AlphaPilot {description} at {path} is not a JSON object")
        return data

    def _load_grant(self) -> dict[str, Any]:
        if self._grant is None:
            self._grant = self._read_json(self.token_file, "token")
        return self._grant

    def _load_registration(self) -> dict[str, Any]:
        if self._registration is None:
            bundle = self._read_json(self.client_file, "OAuth client")
            registration = bundle.get("registration") or bundle
            if not isinstance(registration, dict) or not registration.get("client_id"):
                raise AlphaPilotAuthError(
                    f"AlphaPilot OAuth client registration at {self.client_file} has no client_id"
                )
            self._registration = registration
        return self._registration

    def _is_fresh(self, grant: dict[str, Any]) -> bool:
        return bool(grant.get("access_token")) and (
            _expiry_epoch(grant) - time.time() > _TOKEN_REFRESH_MARGIN_SECONDS
        )

    def _refresh_grant(self) -> str:
        grant = self._load_grant()
        refresh_token = str(grant.get("refresh_token") or "")
        if not refresh_token:
            raise AlphaPilotAuthError(
                "AlphaPilot access token expired and no refresh_token is stored; "
                "run AlphaPilot's agent setup again"
            )
        registration = self._load_registration()
        try:
            response = self.client.post(
                self.token_url,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": str(registration["client_id"]),
                    "client_secret": str(registration.get("client_secret") or ""),
                    "resource": self.mcp_url,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            response.raise_for_status()
            refreshed = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AlphaPilotAuthError(
                "AlphaPilot token refresh failed; re-run AlphaPilot's agent setup"
            ) from exc
        if not isinstance(refreshed, dict) or not refreshed.get("access_token"):
            raise AlphaPilotAuthError("AlphaPilot token refresh returned no access_token")
        refreshed.setdefault("refresh_token", refresh_token)
        refreshed["obtained_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        refreshed["expires_at"] = time.time() + float(refreshed.get("expires_in") or 3600)
        refreshed["resource"] = self.mcp_url
        self._grant = refreshed
        self.token_file.write_text(json.dumps(refreshed, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(refreshed["access_token"])

    def _access_token(self, *, force_refresh: bool = False) -> str:
        grant = self._load_grant()
        if force_refresh or not self._is_fresh(grant):
            return self._refresh_grant()
        return str(grant["access_token"])

    # ------------------------------------------------------------------
    # MCP calls

    def _mcp_post(
        self,
        payload: dict[str, Any],
        *,
        token: str | None = None,
    ) -> dict[str, Any]:
        try:
            response = self.client.post(
                self.mcp_url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token or self._access_token()}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
            )
        except httpx.HTTPError as exc:
            raise AlphaPilotError(f"AlphaPilot MCP network error: {exc}") from exc
        if response.status_code == 401:
            raise AlphaPilotAuthError("AlphaPilot MCP rejected the access token")
        if response.status_code >= 400:
            raise AlphaPilotError(
                f"AlphaPilot MCP HTTP {response.status_code}: {response.text[:300]}"
            )
        return parse_mcp_body(
            response.text, response.headers.get("content-type", "")
        )

    def _initialize(self) -> None:
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "hk-watch-alphalab", "version": "0.1.0"},
            },
        }
        response: dict[str, Any] = {}
        for attempt in range(2):
            try:
                response = self._mcp_post(payload)
                break
            except AlphaPilotAuthError:
                if attempt:
                    raise
                self._access_token(force_refresh=True)
        else:  # pragma: no cover - the loop either returns or raises
            raise AlphaPilotError("AlphaPilot initialize failed after token refresh")
        if "result" not in response:
            raise AlphaPilotError(f"AlphaPilot initialize failed: {str(response)[:300]}")
        result = response["result"]
        self._protocol = str(result.get("protocolVersion") or MCP_PROTOCOL)
        try:
            self._mcp_post(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                }
            )
        except AlphaPilotError:
            # The notification is best-effort; subsequent calls may still work.
            pass
        self._initialized = True

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        response: dict[str, Any] = {}
        for attempt in range(2):
            if not self._initialized:
                self._initialize()
            try:
                response = self._mcp_post(payload)
                break
            except AlphaPilotAuthError:
                if attempt:
                    raise
                self._access_token(force_refresh=True)
                self._initialized = False
        else:  # pragma: no cover - the loop either returns or raises
            raise AlphaPilotError("AlphaPilot MCP request failed after token refresh")
        if "error" in response:
            raise AlphaPilotError(
                f"AlphaPilot tool {name} error: {str(response['error'])[:500]}"
            )
        result = response.get("result")
        if not isinstance(result, dict):
            raise AlphaPilotError(f"AlphaPilot tool {name} returned no result")
        if result.get("isError"):
            messages = [
                str(item.get("text") or "")
                for item in result.get("content", [])
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            raise AlphaPilotError(
                f"AlphaPilot tool {name} failed: {' '.join(messages)[:500]}"
            )
        return result

    def resolve_instruments(self, instruments: list[str]) -> dict[str, Any]:
        payload = tool_payload(self.call_tool("resolve_instruments", {"instruments": instruments}))
        if not isinstance(payload, dict):
            raise AlphaPilotError("AlphaPilot resolve_instruments returned no JSON object")
        return payload

    def data_urls(self, keys: list[str]) -> dict[str, str]:
        payload = tool_payload(self.call_tool("data_urls", {"keys": keys}))
        if not isinstance(payload, dict):
            raise AlphaPilotError("AlphaPilot data_urls returned no JSON object")
        urls = payload.get("urls") if isinstance(payload.get("urls"), dict) else payload
        if not isinstance(urls, dict):
            raise AlphaPilotError("AlphaPilot data_urls returned no URL mapping")
        return {str(key): str(value) for key, value in urls.items() if value}

    def download_bytes(self, url: str) -> bytes:
        try:
            response = self.client.get(url)
            response.raise_for_status()
            return response.content
        except httpx.HTTPError as exc:
            raise AlphaPilotError(f"AlphaPilot download failed: {exc}") from exc
