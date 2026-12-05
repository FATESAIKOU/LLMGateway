"""First-batch HTTP availability adapters (Ollama and Go).

Standalone implementation: does not import ``lgwd`` runtime internals.
"""

from __future__ import annotations

import datetime as _dt
import http.client
import json
import math
import socket
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

OLLAMA_HOST = "ollama.com"
OLLAMA_PATH = "/api/balance"
OLLAMA_URL = f"https://{OLLAMA_HOST}{OLLAMA_PATH}"

GO_HOST = "opencode.ai"
GO_PATH = "/inference/go/v1/usage"
GO_URL = f"https://{GO_HOST}{GO_PATH}"

ALLOWED_HOSTS = frozenset({OLLAMA_HOST, GO_HOST})
ALLOWED_ENDPOINTS = frozenset({
    (OLLAMA_HOST, OLLAMA_PATH),
    (GO_HOST, GO_PATH),
})

TIMEOUT_SECONDS = 10.0
MAX_BODY = 65536
_READ_CHUNK_SIZE = 4096

_GO_METERS = ("rolling", "weekly", "monthly")
_GO_OK_STATUSES = frozenset({"ok", "available", "active", "normal"})
_GO_RATE_LIMIT_STATUSES = frozenset({"rate-limited", "rate_limited", "exhausted", "limited"})
# 403 body 的 error.type 白名單；不在內的一律記 "other"，不印原文。
_AUTH_ERROR_TYPES = frozenset({"EntitlementError", "PermissionError", "AuthenticationError"})


class DisallowedHostError(ValueError):
    """Raised when an HTTP request targets a host or path outside the whitelist."""


class _BodyTooLargeError(ValueError):
    """Raised when an upstream response body exceeds MAX_BODY."""


@dataclass(frozen=True)
class AdapterResult:
    available: bool
    reason: str | None = None
    cooldown_until: str | None = None
    # 僅供 journal 固定碼日誌使用：不參與相等比較，也不進 commit 或 probe_stats。
    http_status: int | None = field(default=None, compare=False)
    error_type: str | None = field(default=None, compare=False)


def _parse_rfc3339_utc(text: str) -> _dt.datetime:
    if not isinstance(text, str) or not text:
        raise ValueError("invalid timestamp")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    dt = _dt.datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError("missing timezone")
    return dt.astimezone(_dt.timezone.utc)


def _format_rfc3339_utc(dt: _dt.datetime) -> str:
    return dt.astimezone(_dt.timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_finite_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def validate_allowed_url(url: str) -> tuple[str, str]:
    """Validate that ``url`` is an allowed HTTPS whitelist endpoint."""
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.hostname not in ALLOWED_HOSTS
        or (parsed.hostname, parsed.path) not in ALLOWED_ENDPOINTS
    ):
        raise DisallowedHostError("disallowed_url")
    return parsed.hostname, parsed.path


def default_http_get(
    url: str,
    headers: dict[str, str],
    timeout: float,
    *,
    clock=time.monotonic,
    connection_factory=http.client.HTTPSConnection,
) -> tuple[int, dict[str, str], bytes]:
    """Standard-library HTTPS GET: whitelist-enforced, no redirects, total deadline."""
    host, path = validate_allowed_url(url)
    deadline = clock() + timeout

    def _remaining() -> float:
        rem = deadline - clock()
        if rem <= 0:
            raise TimeoutError("request_deadline_exceeded")
        return rem

    conn = connection_factory(host, timeout=_remaining())
    try:
        rem = _remaining()
        if hasattr(conn, "timeout"):
            conn.timeout = rem
        conn.request("GET", path, headers=headers)

        rem = _remaining()
        sock = getattr(conn, "sock", None)
        if sock is not None and hasattr(sock, "settimeout"):
            sock.settimeout(rem)
        elif hasattr(conn, "timeout"):
            conn.timeout = rem
        resp = conn.getresponse()

        read_fn = getattr(resp, "read1", None) or resp.read
        chunks: list[bytes] = []
        total = 0
        while True:
            rem = _remaining()
            sock = getattr(conn, "sock", None)
            if sock is not None and hasattr(sock, "settimeout"):
                sock.settimeout(rem)
            to_read = min(_READ_CHUNK_SIZE, MAX_BODY + 1 - total)
            chunk = read_fn(to_read)
            if clock() > deadline:
                raise TimeoutError("request_deadline_exceeded")
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_BODY:
                raise _BodyTooLargeError("body_too_large")
        body = b"".join(chunks)
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body
    finally:
        conn.close()


def _parse_ollama_balance(body: bytes) -> AdapterResult:
    # Adapted from lgwd/usage_ollama.py without importing lgwd internals.
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeError):
        return AdapterResult(False, "parse")
    if not isinstance(data, dict):
        return AdapterResult(False, "parse")
    included = data.get("included")
    if not isinstance(included, dict):
        return AdapterResult(False, "parse")

    # Legacy plan: included.session / included.weekly
    if "session" in included or "weekly" in included:
        has_window = False
        exhausted_resets: list[_dt.datetime] = []
        for name in ("session", "weekly"):
            if name not in included or included[name] is None:
                continue
            obj = included[name]
            if not isinstance(obj, dict):
                return AdapterResult(False, "parse")
            percent = obj.get("remaining_percent")
            resets = obj.get("resets_at")
            if not _is_finite_number(percent) or not 0 <= percent <= 100 or not isinstance(resets, str):
                return AdapterResult(False, "parse")
            try:
                reset_dt = _parse_rfc3339_utc(resets)
            except ValueError:
                return AdapterResult(False, "parse")
            has_window = True
            if percent <= 0:
                exhausted_resets.append(reset_dt)
        if not has_window:
            return AdapterResult(False, "parse")
        if exhausted_resets:
            return AdapterResult(False, "rate_limit", _format_rfc3339_utc(max(exhausted_resets)))
        return AdapterResult(True, None, None)

    # New plan: included.balance_usd / allowance_usd / period.until + purchased.balance_usd
    balance_usd = included.get("balance_usd")
    if not _is_finite_number(balance_usd) or balance_usd < 0:
        return AdapterResult(False, "parse")
    if "allowance_usd" in included and included["allowance_usd"] is not None:
        allowance = included["allowance_usd"]
        if not _is_finite_number(allowance) or allowance < 0:
            return AdapterResult(False, "parse")

    period_until: _dt.datetime | None = None
    if "period" in included and included["period"] is not None:
        period = included["period"]
        if not isinstance(period, dict):
            return AdapterResult(False, "parse")
        if "until" in period and period["until"] is not None:
            try:
                period_until = _parse_rfc3339_utc(period["until"])
            except ValueError:
                return AdapterResult(False, "parse")

    purchased_bal = 0.0
    if "purchased" in data and data["purchased"] is not None:
        purchased = data["purchased"]
        if not isinstance(purchased, dict):
            return AdapterResult(False, "parse")
        if "balance_usd" in purchased and purchased["balance_usd"] is not None:
            pb = purchased["balance_usd"]
            if not _is_finite_number(pb) or pb < 0:
                return AdapterResult(False, "parse")
            purchased_bal = float(pb)

    if balance_usd > 0 or purchased_bal > 0:
        return AdapterResult(True, None, None)
    cooldown = _format_rfc3339_utc(period_until) if period_until is not None else None
    return AdapterResult(False, "rate_limit", cooldown)


def _parse_go_usage(body: bytes) -> AdapterResult:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeError):
        return AdapterResult(False, "parse")
    if not isinstance(data, dict):
        return AdapterResult(False, "parse")
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return AdapterResult(False, "parse")

    observed = 0
    rate_limited = False
    unhealthy_status = False
    reset_dts: list[_dt.datetime] = []

    for name in _GO_METERS:
        if name not in usage or usage[name] is None:
            continue
        meter = usage[name]
        if not isinstance(meter, dict):
            return AdapterResult(False, "parse")
        percent = meter.get("percent")
        status = meter.get("status")
        if not _is_finite_number(percent) or not 0 <= percent <= 100:
            return AdapterResult(False, "parse")
        if not isinstance(status, str) or not status.strip():
            return AdapterResult(False, "parse")

        reset_dt: _dt.datetime | None = None
        if "resetsAt" in meter and meter["resetsAt"] is not None:
            try:
                reset_dt = _parse_rfc3339_utc(meter["resetsAt"])
            except ValueError:
                return AdapterResult(False, "parse")

        observed += 1
        norm_status = status.strip().lower()
        if percent >= 100 or norm_status in _GO_RATE_LIMIT_STATUSES:
            rate_limited = True
            if reset_dt is not None:
                reset_dts.append(reset_dt)
        elif norm_status not in _GO_OK_STATUSES:
            unhealthy_status = True

    if observed == 0:
        return AdapterResult(False, "parse")
    if rate_limited:
        cooldown = _format_rfc3339_utc(max(reset_dts)) if reset_dts else None
        return AdapterResult(False, "rate_limit", cooldown)
    if unhealthy_status:
        return AdapterResult(False, "upstream_error", None)
    return AdapterResult(True, None, None)


def _auth_error_type(body: bytes) -> str:
    """Classify a 403 body into a fixed token; never returns the raw body or message."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        return "none"
    err = data.get("error") if isinstance(data, dict) else None
    etype = err.get("type") if isinstance(err, dict) else None
    if isinstance(etype, str) and etype in _AUTH_ERROR_TYPES:
        return etype
    return "other"


def _fetch_and_parse(url: str, key: str | None, parser, http_get=None) -> AdapterResult:
    if not isinstance(key, str) or not key.strip():
        return AdapterResult(False, "auth")
    getter = http_get or default_http_get
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    try:
        validate_allowed_url(url)
        status, _resp_headers, body = getter(url, headers, TIMEOUT_SECONDS)
    except DisallowedHostError:
        return AdapterResult(False, "network")
    except _BodyTooLargeError:
        return AdapterResult(False, "parse")
    except (socket.timeout, TimeoutError):
        return AdapterResult(False, "timeout")
    except ValueError:
        return AdapterResult(False, "auth")
    except (OSError, http.client.HTTPException):
        return AdapterResult(False, "network")
    if status == 401:
        return AdapterResult(False, "auth", http_status=401)
    if status == 403:
        return AdapterResult(False, "auth", http_status=403, error_type=_auth_error_type(body))
    if status == 429:
        return AdapterResult(False, "rate_limit")
    if 300 <= status < 400:
        return AdapterResult(False, "upstream_error")
    if status != 200:
        return AdapterResult(False, "upstream_error")
    return parser(body)


def check_ollama(key: str | None, http_get=None) -> AdapterResult:
    """Check ``ollama-cloud`` availability via ``/api/balance``."""
    return _fetch_and_parse(OLLAMA_URL, key, _parse_ollama_balance, http_get=http_get)


def check_go(key: str | None, http_get=None) -> AdapterResult:
    """Check ``opencode-go`` availability via ``/inference/go/v1/usage``."""
    return _fetch_and_parse(GO_URL, key, _parse_go_usage, http_get=http_get)
