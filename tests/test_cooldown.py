"""Tests for #390 PR-1: agy classification, cooldown calculation, and throttling (A-1..A-4)."""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta, timezone

from lgw.client import Result
from lgw.cooldown import (
    DEFAULT_EXHAUSTED_COOLDOWN,
    DEFAULT_MAX_AHEAD,
    DEFAULT_TRANSIENT_COOLDOWN,
    CooldownThrottler,
    compute_cooldown_until,
)
from lgw.signals import Classification, classify

UTC = timezone.utc


class FakeClient:
    def __init__(self, responses=None, exc=None):
        self.calls: list[tuple[str, str, str | None]] = []
        self._responses = list(responses) if responses is not None else []
        self._exc = exc
        self._lock = threading.Lock()

    def cooldown(self, id: str, until: str, model: str | None = None) -> Result:
        with self._lock:
            self.calls.append((id, until, model))
            if self._exc is not None:
                raise self._exc
            if self._responses:
                return self._responses.pop(0)
            return Result(ok=True, status=204, data=None, error=None)


class TestA1Classification(unittest.TestCase):
    def test_classification_backward_compat_default_scope(self):
        c = Classification(kind="exhausted")
        self.assertEqual(c.scope, "subscription")
        self.assertIsNone(c.signal)
        self.assertIsNone(c.resets_at)

    def test_agy_model_limit_classified_as_model_scope(self):
        for text in (
            "MODEL_CAPACITY_EXHAUSTED for gemini-2.5-pro",
            "error: model_rate_limit exceeded",
            "model quota exceeded",
            "rate limit exceeded for model claude-sonnet",
        ):
            with self.subTest(text=text):
                res = classify("agy", text)
                self.assertEqual(res.kind, "exhausted")
                self.assertEqual(res.scope, "model")
                self.assertEqual(res.signal, "agy_model_limit")

    def test_agy_subscription_exhausted_including_429(self):
        for text in (
            "HTTP 429 Too Many Requests",
            "RESOURCE_EXHAUSTED: quota exceeded",
            "rate limit reached",
        ):
            with self.subTest(text=text):
                res = classify("agy", text)
                self.assertEqual(res.kind, "exhausted")
                self.assertEqual(res.scope, "subscription")
                self.assertEqual(res.signal, "agy_limit")

    def test_normal_and_unknown_not_registered(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        client = FakeClient()
        throttler = CooldownThrottler()

        for c in (classify("agy", "all good"), Classification(kind="unknown")):
            self.assertIsNone(compute_cooldown_until(c, now=now))
            out = throttler.register(client, "sub-1", c, model="m1", now=now)
            self.assertFalse(out.registered)
            self.assertEqual(out.status, "not_applicable")
        self.assertEqual(client.calls, [])


class TestA2UntilAndFailures(unittest.TestCase):
    def test_max_ahead_truncation_and_default_24h(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        far_future = now + timedelta(days=5)
        c = Classification(kind="exhausted", resets_at=far_future, scope="subscription")

        # Default 24h cap
        self.assertEqual(
            compute_cooldown_until(c, now=now),
            now + DEFAULT_MAX_AHEAD,
        )
        # Injected max_ahead
        self.assertEqual(
            compute_cooldown_until(c, now=now, max_ahead=timedelta(hours=6)),
            now + timedelta(hours=6),
        )

    def test_missing_past_and_invalid_resets_at_fallback_to_1h(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        expected = now + DEFAULT_EXHAUSTED_COOLDOWN

        for resets_at in (
            None,
            now - timedelta(minutes=5),
            "not-a-datetime",
        ):
            with self.subTest(resets_at=resets_at):
                c = Classification(kind="exhausted", resets_at=resets_at)  # type: ignore[arg-type]
                self.assertEqual(compute_cooldown_until(c, now=now), expected)

    def test_registration_failures_do_not_cache_or_leak_raw_error(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")

        for resp, exc in (
            (Result(ok=False, status=400, data=None, error="until_out_of_range secret_canary"), None),
            (Result(ok=False, status=400, data=None, error="policy_max_ahead_lt_120s"), None),
            (Result(ok=False, status=400, data=None, error="clock_skew"), None),
            (Result(ok=False, status=404, data=None, error="unsupported"), None),
            (None, RuntimeError("connection reset secret_canary")),
        ):
            client = FakeClient(responses=[resp] if resp else None, exc=exc)
            throttler = CooldownThrottler()
            out = throttler.register(client, "sub-1", c, now=now)
            self.assertFalse(out.registered)
            self.assertEqual(out.status, "failed")
            self.assertNotIn("secret_canary", repr(out))


class TestA3Transient(unittest.TestCase):
    def test_transient_requests_model_120s(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        c = classify("codex", "at capacity", now=now)
        self.assertEqual(c.kind, "transient")
        self.assertEqual(c.scope, "model")

        client = FakeClient()
        throttler = CooldownThrottler()
        out = throttler.register(client, "sub-codex", c, model="gpt-5", now=now)
        self.assertTrue(out.registered)
        self.assertEqual(out.until, now + DEFAULT_TRANSIENT_COOLDOWN)
        self.assertEqual(
            client.calls,
            [("sub-codex", "2026-12-05T10:02:00Z", "gpt-5")],
        )


class TestA4Throttling(unittest.TestCase):
    def test_throttle_window_and_ttl_expiry(self):
        t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        c = Classification(kind="transient", scope="model")
        client = FakeClient()
        throttler = CooldownThrottler()

        out1 = throttler.register(client, "sub-1", c, model="m1", now=t0)
        self.assertEqual(out1.status, "registered")

        # Within 60s and new_until <= last_until + 30s -> throttled
        out2 = throttler.register(
            client, "sub-1", c, model="m1", now=t0 + timedelta(seconds=20)
        )
        self.assertEqual(out2.status, "throttled")
        self.assertFalse(out2.registered)
        self.assertEqual(len(client.calls), 1)

        # After 60s TTL -> re-sent
        out3 = throttler.register(
            client, "sub-1", c, model="m1", now=t0 + timedelta(seconds=61)
        )
        self.assertEqual(out3.status, "registered")
        self.assertEqual(len(client.calls), 2)

    def test_interleaved_scopes_models_subscriptions_all_sent(self):
        t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        c_model = Classification(kind="exhausted", scope="model")
        c_sub = Classification(kind="exhausted", scope="subscription")
        client = FakeClient()
        throttler = CooldownThrottler()

        throttler.register(client, "sub-1", c_model, model="m1", now=t0)
        throttler.register(client, "sub-1", c_sub, model="m1", now=t0)
        throttler.register(client, "sub-1", c_model, model="m2", now=t0)
        throttler.register(client, "sub-2", c_model, model="m1", now=t0)
        self.assertEqual(len(client.calls), 4)

    def test_failure_does_not_cache(self):
        t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")
        client = FakeClient(
            responses=[
                Result(ok=False, status=503, data=None, error="unavailable"),
                Result(ok=True, status=204, data=None, error=None),
            ]
        )
        throttler = CooldownThrottler()

        out1 = throttler.register(client, "sub-1", c, now=t0)
        self.assertEqual(out1.status, "failed")
        out2 = throttler.register(client, "sub-1", c, now=t0 + timedelta(seconds=1))
        self.assertEqual(out2.status, "registered")
        self.assertEqual(len(client.calls), 2)

    def test_concurrent_same_key_sends_once(self):
        t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")
        client = FakeClient()
        throttler = CooldownThrottler()
        barrier = threading.Barrier(4)
        outcomes = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            out = throttler.register(client, "sub-1", c, now=t0)
            with lock:
                outcomes.append(out)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(client.calls), 1)
        self.assertEqual(sum(1 for o in outcomes if o.registered), 1)
        self.assertEqual(sum(1 for o in outcomes if o.status == "throttled"), 3)
