"""Best-effort cooldown calculation and process-local throttling for lgw."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from lgw.signals import Classification

UTC = timezone.utc

DEFAULT_MAX_AHEAD = timedelta(hours=24)
DEFAULT_EXHAUSTED_COOLDOWN = timedelta(hours=1)
DEFAULT_TRANSIENT_COOLDOWN = timedelta(seconds=120)
THROTTLE_WINDOW = timedelta(seconds=60)
THROTTLE_EXTEND_MARGIN = timedelta(seconds=30)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_cooldown_until(
    classification: Classification,
    *,
    now: datetime,
    max_ahead: timedelta = DEFAULT_MAX_AHEAD,
) -> datetime | None:
    """Compute the requested cooldown deadline in UTC, or None if not applicable.

    now 必須是 aware datetime；naive 時 raise ValueError。
    """
    if max_ahead <= timedelta(0):
        raise ValueError("max_ahead must be positive")
    if now.tzinfo is None:
        raise ValueError("now must be an aware datetime")
    now_utc = _ensure_utc(now)
    cap = now_utc + max_ahead

    if classification.kind == "exhausted":
        resets_at = classification.resets_at
        if isinstance(resets_at, datetime):
            candidate = _ensure_utc(resets_at)
            if candidate > now_utc:
                return min(candidate, cap)
        return min(now_utc + DEFAULT_EXHAUSTED_COOLDOWN, cap)

    if classification.kind == "transient":
        return min(now_utc + DEFAULT_TRANSIENT_COOLDOWN, cap)

    return None


@dataclass(frozen=True)
class CooldownOutcome:
    """Safe outcome of a best-effort cooldown registration attempt."""

    status: str  # registered | throttled | not_applicable | skipped_no_model | failed
    registered: bool
    until: datetime | None = None
    scope: str | None = None
    error_code: str | None = None


class CooldownThrottler:
    """Thread-safe process-local throttler for best-effort cooldown registration."""

    def __init__(self, *, _after_check_hook: Callable[[], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str, str | None], tuple[datetime, datetime]] = {}
        # 正在 cooldown HTTP 的 key（中-3：鎖內只標記，HTTP 在鎖外）
        self._in_flight: set[tuple[str, str, str | None]] = set()
        # 僅測試用：在檢查 _in_flight 與 add 之間呼叫（在鎖內）
        self._after_check_hook = _after_check_hook

    def _sweep_expired(self, now: datetime) -> None:
        """刪除 cached_at 已過 THROTTLE_WINDOW 的快取項目（寫入時呼叫）。"""
        expired = [
            k for k, (_, cached_at) in self._cache.items()
            if (now - cached_at) >= THROTTLE_WINDOW
        ]
        for k in expired:
            del self._cache[k]

    def register(
        self,
        client,
        subscription: str,
        classification: Classification,
        *,
        model: str | None = None,
        now: datetime | None = None,
        max_ahead: timedelta = DEFAULT_MAX_AHEAD,
    ) -> CooldownOutcome:
        """Attempt best-effort cooldown registration with process-local throttling.

        now 必須是 aware datetime；naive 時 raise ValueError。
        鎖內只做節流檢查與 in-flight 標記；client.cooldown 在鎖外呼叫；
        成功後在鎖內寫快取（失敗清 in-flight）。
        """
        if now is not None and now.tzinfo is None:
            raise ValueError("now must be an aware datetime")
        if now is None:
            now_utc = datetime.now(UTC)
        else:
            now_utc = _ensure_utc(now)
        until = compute_cooldown_until(classification, now=now_utc, max_ahead=max_ahead)
        if until is None:
            return CooldownOutcome(status="not_applicable", registered=False)

        scope = classification.scope
        if scope == "model" and not model:
            return CooldownOutcome(
                status="skipped_no_model",
                registered=False,
                scope=scope,
            )

        key = (subscription, scope, model if scope == "model" else None)
        until_str = until.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        claimed = False
        # try/finally 確保 BaseException（包含鎖內與 HTTP 期間）也只清自己取得的 in-flight
        try:
            with self._lock:
                cached = self._cache.get(key)
                if cached is not None:
                    last_until, cached_at = cached
                    if (now_utc - cached_at) < THROTTLE_WINDOW and until <= (
                        last_until + THROTTLE_EXTEND_MARGIN
                    ):
                        return CooldownOutcome(
                            status="throttled",
                            registered=False,
                            until=last_until,
                            scope=scope,
                        )
                if key in self._in_flight:
                    # 同 key 併發者：另一執行緒在 cooldown HTTP 中，視為 throttled
                    return CooldownOutcome(
                        status="throttled",
                        registered=False,
                        until=until,
                        scope=scope,
                    )
                if self._after_check_hook is not None:
                    self._after_check_hook()
                self._in_flight.add(key)
                claimed = True

            # HTTP 在鎖外（中-3）
            try:
                result = client.cooldown(
                    subscription,
                    until_str,
                    model=model if scope == "model" else None,
                )
            except Exception:
                return CooldownOutcome(
                    status="failed",
                    registered=False,
                    until=until,
                    scope=scope,
                    error_code="transport_error",
                )

            if not getattr(result, "ok", False):
                status_code = getattr(result, "status", None)
                error_code = f"http_{status_code}" if status_code else "request_failed"
                return CooldownOutcome(
                    status="failed",
                    registered=False,
                    until=until,
                    scope=scope,
                    error_code=error_code,
                )

            with self._lock:
                self._sweep_expired(now_utc)
                self._cache[key] = (until, now_utc)
            return CooldownOutcome(
                status="registered",
                registered=True,
                until=until,
                scope=scope,
            )
        finally:
            if claimed:
                with self._lock:
                    self._in_flight.discard(key)
