"""Tests for #390 PR-1: agy classification, cooldown calculation, and throttling (A-1..A-4)."""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta, timezone

from lgw.client import Result
from lgw.cooldown import CooldownThrottler, compute_cooldown_until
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


class BlockingFakeClient:
    """FakeClient whose cooldown HTTP blocks for the given subscription ids.

    記錄 call 後，若 id 在 block_ids 內，先設 started 事件再等 release，
    用來在鎖外呼叫與 in-flight 之間強制交錯（不 sleep）。
    """

    def __init__(self, block_ids, release, started):
        self.calls: list[tuple[str, str, str | None]] = []
        self.block_ids = set(block_ids)
        self.release = release
        self.started = started
        self._lock = threading.Lock()

    def cooldown(self, id: str, until: str, model: str | None = None) -> Result:
        with self._lock:
            self.calls.append((id, until, model))
        if id in self.block_ids:
            self.started.set()
            self.release.wait()
        return Result(ok=True, status=204, data=None, error=None)


class TestA1Classification(unittest.TestCase):
    def test_classification_backward_compat_default_scope(self):
        c = Classification(kind="exhausted")
        self.assertEqual(c.scope, "subscription")
        self.assertIsNone(c.signal)
        self.assertIsNone(c.resets_at)

    def test_agy_subscription_exhausted_doc_samples(self):
        for text in (
            "⚠ Individual quota reached. Please upgrade your subscription to increase your limits.",
            "⚠ Individual quota reached. Contact your administrator to enable overages.",
            "RESOURCE_EXHAUSTED",
        ):
            with self.subTest(text=text[:40]):
                res = classify("agy", text)
                self.assertEqual(res.kind, "exhausted")
                self.assertEqual(res.scope, "subscription")
                self.assertEqual(res.signal, "agy_limit")
                self.assertIsNone(res.resets_at)

    def test_agy_quota_reached_short_form(self):
        res = classify("agy", "quota reached.")
        self.assertEqual((res.kind, res.scope, res.signal),
                         ("exhausted", "subscription", "agy_limit"))
        self.assertIsNone(res.resets_at)

    def test_agy_exhausted_without_resets_at(self):
        res = classify("agy", "Individual quota reached")
        self.assertEqual((res.kind, res.scope, res.signal),
                         ("exhausted", "subscription", "agy_limit"))
        self.assertIsNone(res.resets_at)

    def test_agy_resets_in_parsed(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        text = ("⚠ Individual quota reached. Please upgrade your subscription to "
                "increase your limits. Resets in 143h57m55s.")
        res = classify("agy", text, now=now)
        self.assertEqual(res.kind, "exhausted")
        self.assertEqual(res.scope, "subscription")
        self.assertEqual(res.signal, "agy_limit")
        expected = now + timedelta(hours=143, minutes=57, seconds=55)
        self.assertEqual(res.resets_at, expected)

    def test_agy_exhausted_without_resets_uses_default_1h_cooldown(self):
        # 無 Resets in → resets_at None → cooldown 層退回預設 1 小時
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        c = classify("agy", "Individual quota reached", now=now)
        self.assertIsNone(c.resets_at)
        self.assertEqual(compute_cooldown_until(c, now=now), now + timedelta(hours=1))

    def test_agy_resets_in_far_future_capped_by_max_ahead_24h(self):
        # 143h57m55s > 24h cap → 被 cooldown 層夾到 now+24h
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        text = ("⚠ Individual quota reached. Please upgrade your subscription to "
                "increase your limits. Resets in 143h57m55s.")
        c = classify("agy", text, now=now)
        self.assertEqual(compute_cooldown_until(c, now=now), now + timedelta(hours=24))

    def test_agy_negative_http_429_is_transient(self):
        res = classify("agy", "HTTP 429 Too Many Requests")
        self.assertEqual(res.kind, "transient")
        self.assertIsNone(res.signal)
        self.assertEqual(res.scope, "model")

    def test_agy_negative_retries_exhausted_is_normal(self):
        res = classify("agy", "retries exhausted after 3 attempts")
        self.assertEqual(res, Classification(kind="normal"))

    def test_agy_negative_model_limit_tokens_is_normal(self):
        res = classify("agy", "model limit 4096 tokens reached")
        self.assertEqual(res, Classification(kind="normal"))

    def test_agy_negative_single_model_rule_is_normal(self):
        res = classify("agy", "MODEL_CAPACITY_EXHAUSTED for gemini-2.5-pro")
        self.assertEqual(res, Classification(kind="normal"))

    def test_agy_negative_quota_test_file_is_normal(self):
        res = classify("agy", "file tests/quota_test.py passed")
        self.assertEqual(res, Classification(kind="normal"))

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
            now + timedelta(hours=24),
        )
        # Injected max_ahead
        self.assertEqual(
            compute_cooldown_until(c, now=now, max_ahead=timedelta(hours=6)),
            now + timedelta(hours=6),
        )

    def test_missing_past_and_invalid_resets_at_fallback_to_1h(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        expected = now + timedelta(hours=1)

        for resets_at in (
            None,
            now - timedelta(minutes=5),
            "not-a-datetime",
        ):
            with self.subTest(resets_at=resets_at):
                c = Classification(kind="exhausted", resets_at=resets_at)  # type: ignore[arg-type]
                self.assertEqual(compute_cooldown_until(c, now=now), expected)

    def test_naive_now_raises_value_error(self):
        c = Classification(kind="exhausted")
        with self.assertRaises(ValueError):
            compute_cooldown_until(c, now=datetime(2026, 12, 5, 10, 0))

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


class TestRegisterNowAwareness(unittest.TestCase):
    def test_register_naive_now_raises_value_error(self):
        c = Classification(kind="exhausted", scope="subscription")
        client = FakeClient()
        throttler = CooldownThrottler()
        with self.assertRaises(ValueError):
            throttler.register(client, "sub-1", c, now=datetime(2026, 12, 5, 10, 0))
        self.assertEqual(client.calls, [])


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
        self.assertEqual(out.until, now + timedelta(seconds=120))
        self.assertEqual(
            client.calls,
            [("sub-codex", "2026-12-05T10:02:00Z", "gpt-5")],
        )


class TestA4Throttling(unittest.TestCase):
    def test_throttle_window_and_ttl_expiry(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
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

    def test_throttle_window_boundary_exactly_60s_not_throttled(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        # until = t0+120s；第二筆 now=t0+60s 時 new_until=t0+120s <= last+30s，
        # 但窗口是「60 秒內」＝嚴格小於 60 秒，恰 60 秒不節流
        c = Classification(
            kind="exhausted",
            resets_at=datetime(2026, 12, 5, 10, 2, 0, tzinfo=UTC),
            scope="subscription",
        )
        client = FakeClient()
        throttler = CooldownThrottler()

        out1 = throttler.register(client, "sub-1", c, now=t0)
        self.assertEqual(out1.status, "registered")
        out2 = throttler.register(
            client, "sub-1", c, now=t0 + timedelta(seconds=60)
        )
        self.assertEqual(out2.status, "registered")
        self.assertEqual(len(client.calls), 2)

    def test_throttle_extend_margin_boundary_exactly_30s_throttled(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="transient", scope="model")
        client = FakeClient()
        throttler = CooldownThrottler()

        out1 = throttler.register(client, "sub-1", c, model="m1", now=t0)
        # now=t0+30s → new_until=t0+150s = last_until+30s（恰好不超過 margin）→ throttled
        out2 = throttler.register(
            client, "sub-1", c, model="m1", now=t0 + timedelta(seconds=30)
        )
        self.assertEqual(out2.status, "throttled")
        self.assertFalse(out2.registered)
        self.assertEqual(len(client.calls), 1)

    def test_throttle_extend_margin_boundary_31s_sent(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="transient", scope="model")
        client = FakeClient()
        throttler = CooldownThrottler()

        out1 = throttler.register(client, "sub-1", c, model="m1", now=t0)
        # now=t0+31s → new_until=t0+151s > last_until+30s → 送出
        out2 = throttler.register(
            client, "sub-1", c, model="m1", now=t0 + timedelta(seconds=31)
        )
        self.assertEqual(out2.status, "registered")
        self.assertEqual(len(client.calls), 2)

    def test_scope_model_without_model_skips_registration(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="model")
        client = FakeClient()
        throttler = CooldownThrottler()
        out = throttler.register(client, "sub-1", c, model=None, now=t0)
        self.assertEqual(out.status, "skipped_no_model")
        self.assertFalse(out.registered)
        self.assertEqual(out.scope, "model")
        self.assertEqual(client.calls, [])

    def test_interleaved_scopes_models_subscriptions_all_sent(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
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
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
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

    def test_cache_expired_entries_are_swept_on_write(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="transient", scope="model")
        client = FakeClient()
        throttler = CooldownThrottler()

        out1 = throttler.register(client, "sub-1", c, model="m1", now=t0)
        self.assertEqual(out1.status, "registered")
        self.assertIn(("sub-1", "model", "m1"), throttler._cache)

        # 寫入另一 key（now 已過 60 秒）時，掃掉過期項目
        out2 = throttler.register(
            client, "sub-2", c, model="m2", now=t0 + timedelta(seconds=61)
        )
        self.assertEqual(out2.status, "registered")
        self.assertNotIn(("sub-1", "model", "m1"), throttler._cache)
        self.assertIn(("sub-2", "model", "m2"), throttler._cache)

    def test_concurrent_same_key_sends_once(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")
        release = threading.Event()
        started = threading.Event()
        client = BlockingFakeClient(block_ids={"sub-1"}, release=release, started=started)
        throttler = CooldownThrottler()
        n = 4
        barrier = threading.Barrier(n)
        outcomes = []
        out_lock = threading.Lock()
        all_throttled = threading.Event()

        def worker():
            barrier.wait()
            out = throttler.register(client, "sub-1", c, now=t0)
            with out_lock:
                outcomes.append(out)
            if out.status == "throttled":
                all_throttled.set()

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        try:
            # 第一執行緒進入 cooldown HTTP（阻塞）；其餘看到 in-flight → throttled
            self.assertTrue(started.wait(timeout=10))
            self.assertTrue(all_throttled.wait(timeout=10))
            # 同 key 只送一次
            self.assertEqual(len(client.calls), 1)
            release.set()
            for t in threads:
                t.join(timeout=10)
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(sum(1 for o in outcomes if o.registered), 1)
            self.assertEqual(sum(1 for o in outcomes if o.status == "throttled"), n - 1)
        finally:
            release.set()

    def test_different_keys_do_not_block_each_other(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")
        release = threading.Event()
        started = threading.Event()
        client = BlockingFakeClient(block_ids={"sub-1"}, release=release, started=started)
        throttler = CooldownThrottler()
        outcomes = []
        out_lock = threading.Lock()

        def worker_a():
            out = throttler.register(client, "sub-1", c, now=t0)
            with out_lock:
                outcomes.append(out)

        def worker_b():
            out = throttler.register(client, "sub-2", c, now=t0)
            with out_lock:
                outcomes.append(out)

        ta = threading.Thread(target=worker_a)
        ta.start()
        try:
            self.assertTrue(started.wait(timeout=10))
            # sub-2 不該等 sub-1 的 cooldown HTTP：直接完成
            tb = threading.Thread(target=worker_b)
            tb.start()
            tb.join(timeout=10)
            self.assertFalse(tb.is_alive())
            self.assertEqual(len(client.calls), 2)
        finally:
            release.set()
            ta.join(timeout=10)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(sorted(o.status for o in outcomes), ["registered", "registered"])

    def test_keyboard_interrupt_clears_in_flight_and_allows_retry(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")

        class InterruptOnceClient:
            def __init__(self):
                self.calls = []
                self._raised = False

            def cooldown(self, subscription_id, until, *, model=None):
                if not self._raised:
                    self._raised = True
                    raise KeyboardInterrupt("simulated ctrl-c")
                self.calls.append((subscription_id, until, model))
                from types import SimpleNamespace
                return SimpleNamespace(ok=True, status=200)

        client = InterruptOnceClient()
        throttler = CooldownThrottler()

        with self.assertRaises(KeyboardInterrupt):
            throttler.register(client, "sub-1", c, now=t0)

        self.assertEqual(throttler._in_flight, set())
        out = throttler.register(client, "sub-1", c, now=t0)
        self.assertEqual(out.status, "registered")
        self.assertTrue(out.registered)
        self.assertEqual(len(client.calls), 1)

    def test_lock_prevents_double_send_between_check_and_add(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")
        t1_in_hook = threading.Event()
        allow_t1_proceed = threading.Event()
        hook_calls = 0

        def hook():
            nonlocal hook_calls
            hook_calls += 1
            if hook_calls == 1:
                t1_in_hook.set()
                allow_t1_proceed.wait(timeout=10)

        client = FakeClient()
        throttler = CooldownThrottler(_after_check_hook=hook)
        outcomes = []
        out_lock = threading.Lock()

        def worker():
            out = throttler.register(client, "sub-1", c, now=t0)
            with out_lock:
                outcomes.append(out)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        try:
            self.assertTrue(t1_in_hook.wait(timeout=10))
            t2.start()
            allow_t1_proceed.set()
            t1.join(timeout=10)
            t2.join(timeout=10)
        finally:
            allow_t1_proceed.set()
            t1.join(timeout=10)
            if t2.is_alive():
                t2.join(timeout=10)

        self.assertEqual(len(client.calls), 1)
        self.assertEqual(sorted(o.status for o in outcomes), ["registered", "throttled"])

    def test_throttled_early_return_does_not_clear_other_in_flight(self):
        t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
        c = Classification(kind="exhausted", scope="subscription")
        in_http = threading.Event()
        release_http = threading.Event()

        class BlockingClient:
            def __init__(self):
                self.calls = []

            def cooldown(self, subscription_id, until, *, model=None):
                in_http.set()
                release_http.wait(timeout=10)
                self.calls.append((subscription_id, until, model))
                from types import SimpleNamespace
                return SimpleNamespace(ok=True, status=200)

        client = BlockingClient()
        throttler = CooldownThrottler()
        key = ("sub-1", "subscription", None)
        t1_out = []

        t1 = threading.Thread(
            target=lambda: t1_out.append(throttler.register(client, "sub-1", c, now=t0))
        )
        t1.start()
        try:
            self.assertTrue(in_http.wait(timeout=10))
            out2 = throttler.register(client, "sub-1", c, now=t0)
            self.assertEqual(out2.status, "throttled")
            self.assertIn(key, throttler._in_flight)

            out3 = throttler.register(client, "sub-1", c, now=t0)
            self.assertEqual(out3.status, "throttled")
            self.assertIn(key, throttler._in_flight)
        finally:
            release_http.set()
            t1.join(timeout=10)

        self.assertEqual(len(client.calls), 1)
        self.assertEqual(t1_out[0].status, "registered")
        self.assertEqual(throttler._in_flight, set())


if __name__ == "__main__":
    unittest.main()
