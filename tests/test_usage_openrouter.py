"""lgwd/usage_openrouter.py（#85）：請求形狀、逾時、429、欄位缺漏、非 JSON、canary。

HTTP 層一律是假的；不連網。
"""

import json
import logging
import socket
import unittest
from datetime import datetime, timezone

from lgwd.clock import FakeClock
from lgwd.usage_openrouter import SOURCE, URL, OpenRouterUsageFetcher

KEY = "canary-openrouter-key-0001"


def body_with(fmdr=None, **extra):
    data = {}
    if fmdr is not None:
        data["free_model_daily_requests"] = fmdr
    data.update(extra)
    return json.dumps({"data": data}).encode()


GOOD = body_with(fmdr={"used": 10, "limit": 50, "remaining": 40})


class FakeHttp:
    def __init__(self, status=200, headers=None, body=GOOD, raises=None):
        self.status, self.headers, self.body, self.raises = status, headers or {}, body, raises
        self.requests = []

    def __call__(self, url, headers, timeout):
        self.requests.append((url, dict(headers), timeout))
        if self.raises:
            raise self.raises
        return self.status, self.headers, self.body


def run(http, key=KEY):
    return OpenRouterUsageFetcher(http_get=http).fetch(key)


class OpenRouterFetchTest(unittest.TestCase):
    def test_請求形狀(self):
        http = FakeHttp()
        run(http)
        (url, headers, timeout), = http.requests
        self.assertEqual(url, "https://openrouter.ai/api/v1/key")
        self.assertEqual(headers["Authorization"], f"Bearer {KEY}")
        self.assertEqual(timeout, 5.0)

    def test_成功(self):
        got = run(FakeHttp())
        self.assertTrue(got.ok)
        self.assertEqual(got.windows["session"][0], 80.0)
        self.assertIsNone(got.windows["weekly"])
        self.assertEqual(SOURCE, "openrouter-api-key")

    def test_非200_upstream_error(self):
        for status in (401, 403, 500, 503):
            with self.subTest(status):
                self.assertEqual(run(FakeHttp(status=status)).reason, "upstream_error")

    def test_轉址不跟隨_upstream_error(self):
        http = FakeHttp(status=302, headers={"location": "https://evil.example/x"})
        self.assertEqual(run(http).reason, "upstream_error")
        self.assertEqual(len(http.requests), 1)

    def test_連線失敗_upstream_error(self):
        self.assertEqual(run(FakeHttp(raises=ConnectionRefusedError(f"boom {KEY}"))).reason, "upstream_error")

    def test_逾時(self):
        http = FakeHttp(raises=socket.timeout(f"slow {KEY}"))
        self.assertEqual(run(http).reason, "timeout")
        self.assertEqual(len(http.requests), 1)
        http2 = FakeHttp(raises=TimeoutError())
        self.assertEqual(run(http2).reason, "timeout")
        self.assertEqual(len(http2.requests), 1)

    def test_429帶RetryAfter(self):
        got = run(FakeHttp(status=429, headers={"retry-after": "600"}))
        self.assertEqual((got.reason, got.retry_after), ("rate_limited", 600.0))

    def test_429的RetryAfter不是秒數_當沒有(self):
        got = run(FakeHttp(status=429, headers={"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        self.assertEqual((got.reason, got.retry_after), ("rate_limited", None))

    def test_缺欄位_no_windows(self):
        # 沒有 free_model_daily_requests：沒有窗口
        self.assertEqual(run(FakeHttp(body=body_with())).reason, "no_windows")

    def test_欄位缺漏_parse_error(self):
        # missing remaining
        b = body_with(fmdr={"used": 10, "limit": 50})
        self.assertEqual(run(FakeHttp(body=b)).reason, "parse_error")
        # remaining not number
        b = body_with(fmdr={"used": 10, "limit": 50, "remaining": "40"})
        self.assertEqual(run(FakeHttp(body=b)).reason, "parse_error")
        # limit 0
        b = body_with(fmdr={"used": 10, "limit": 0, "remaining": 0})
        self.assertEqual(run(FakeHttp(body=b)).reason, "parse_error")
        # fmdr not dict
        b = body_with(fmdr=1)
        self.assertEqual(run(FakeHttp(body=b)).reason, "parse_error")

    def test_非JSON(self):
        for body in (b"not json", b"[]", b"{}", b'{"data": []}'):
            with self.subTest(body=body):
                self.assertEqual(run(FakeHttp(body=body)).reason, "parse_error")

    def test_失敗結果與log不含key或上游內容(self):
        secret = "canary-secret-body"
        http = FakeHttp(status=500, body=f"error {secret} {KEY}".encode())
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("lgwd.usage").info("probe")
            got = run(http)
        text = repr(got) + "\n".join(logs.output)
        self.assertNotIn(secret, text)
        self.assertNotIn(KEY, text)

    def test_每次用傳入的新key(self):
        http = FakeHttp()
        fetcher = OpenRouterUsageFetcher(http_get=http)
        fetcher.fetch("canary-old"); fetcher.fetch("canary-new")
        self.assertEqual([r[1]["Authorization"] for r in http.requests],
                         ["Bearer canary-old", "Bearer canary-new"])

    def test_預設http層只連寫死的位址(self):
        import tests
        with self.assertRaises(ValueError):
            tests.REAL_DEFAULT_OPENROUTER_HTTP_GET("https://other.example/api/v1/key", {}, 1)

    def test_測試套件的安全網_預設http層不連線(self):
        got = OpenRouterUsageFetcher().fetch(KEY)
        self.assertEqual(got.reason, "upstream_error")

    def test_resets_at_下一個UTC午夜_aware(self):
        fc = FakeClock(start=datetime(2026, 10, 25, 23, 30, tzinfo=timezone.utc))
        http = FakeHttp()
        got = OpenRouterUsageFetcher(http_get=http, clock=fc).fetch(KEY)
        self.assertTrue(got.ok)
        resets = got.windows["session"][1]
        self.assertEqual(resets, datetime(2026, 10, 26, 0, 0, tzinfo=timezone.utc))
        self.assertIsNotNone(resets.tzinfo)

    def test_C5_credits正常讀到(self):
        # C-5: OpenRouter limit 為正數、limit_remaining 在 0～limit -> 多一根 credits
        body = body_with(
            fmdr={"used": 10, "limit": 50, "remaining": 40},
            limit=12345.678,
            limit_remaining=4938.2712,
        )
        got = run(FakeHttp(body=body))
        self.assertTrue(got.ok)
        self.assertIn("credits", got.windows)
        pct, resets = got.windows["credits"]
        self.assertAlmostEqual(pct, 4938.2712 / 12345.678 * 100)
        self.assertIsNone(resets)
        self.assertEqual(got.windows["session"][0], 80.0)

    def test_C5_credits_limit或limit_remaining為null不影響status(self):
        # C-5: limit 或 limit_remaining 為 null -> 沒有 credits，不影響 status
        body = body_with(
            fmdr={"used": 10, "limit": 50, "remaining": 40},
            limit=None,
            limit_remaining=None,
        )
        got = run(FakeHttp(body=body))
        self.assertTrue(got.ok)
        self.assertNotIn("credits", got.windows)
        self.assertEqual(got.windows["session"][0], 80.0)

    def test_C6_只有credits讀到_free_model_daily_requests缺(self):
        # C-6: 只有 credits 讀到、free_model_daily_requests 缺 -> status: ok，session 為 null，pipes 只有 credits
        body = body_with(fmdr=None, limit=100.0, limit_remaining=45.0)
        got = run(FakeHttp(body=body))
        self.assertTrue(got.ok)
        self.assertIsNone(got.windows["session"])
        self.assertIsNone(got.windows["weekly"])
        self.assertIn("credits", got.windows)
        self.assertEqual(got.windows["credits"][0], 45.0)
        self.assertIsNone(got.windows["credits"][1])

    def test_C11_credits異常值只丟棄credits(self):
        # C-11: credits 異常值（limit_remaining 負數、大於 limit、型別不對、limit <= 0）
        # -> 沒有 credits，free_daily/session 仍在，status: ok，無退避
        cases = [
            {"limit": 100, "limit_remaining": -5},
            {"limit": 100, "limit_remaining": 150},
            {"limit": 100, "limit_remaining": "50"},
            {"limit": 0, "limit_remaining": 0},
            {"limit": -100, "limit_remaining": 50},
            {"limit": True, "limit_remaining": 50},
            {"limit": 100, "limit_remaining": True},
            {"limit": float("inf"), "limit_remaining": float("inf")},
            {"limit": 100, "limit_remaining": float("nan")},
            {"limit": float("nan"), "limit_remaining": 50},
            {"limit": float("inf"), "limit_remaining": 50},
        ]
        for c in cases:
            with self.subTest(case=c):
                body = body_with(
                    fmdr={"used": 10, "limit": 50, "remaining": 40},
                    limit=c["limit"],
                    limit_remaining=c["limit_remaining"],
                )
                got = run(FakeHttp(body=body))
                self.assertTrue(got.ok)
                self.assertNotIn("credits", got.windows)
                self.assertEqual(got.windows["session"][0], 80.0)

    def test_C12_credits_resets_at恆為null(self):
        # C-12: credits.resets_at 恆為 null（即使回應帶任何重置週期欄位）
        body = body_with(
            fmdr={"used": 10, "limit": 50, "remaining": 40},
            limit=100.0,
            limit_remaining=50.0,
            limit_reset="2026-11-01T00:00:00Z",
            reset_at=1800000000,
        )
        got = run(FakeHttp(body=body))
        self.assertTrue(got.ok)
        self.assertIsNone(got.windows["credits"][1])

FMDR_OK = '"free_model_daily_requests": {"used": 10, "limit": 50, "remaining": 40}'
NOW = datetime(2026, 10, 25, 3, 0, tzinfo=timezone.utc)


def raw(usd, fmdr=FMDR_OK):
    """usd 是 JSON 字面值（None＝欄位不給）；NaN、1e400 等照原樣放進 body。"""
    parts = [p for p in (fmdr, None if usd is None else f'"usage_weekly": {usd}') if p]
    return ("{\"data\": {" + ", ".join(parts) + "}}").encode()


def fetch_raw(body, status=200, now=NOW):
    return OpenRouterUsageFetcher(http_get=FakeHttp(status=status, body=body),
                                  clock=FakeClock(start=now)).fetch(KEY)


class WeeklyUsdParseTest(unittest.TestCase):
    """C-4：金額只接受有限、非負、非 bool 的 JSON number；0 與 null 分得開；時間與金額成對。"""

    def test_正數與零(self):
        for literal, expected in (("1.25", 1.25), ("0", 0.0), ("0.0", 0.0), ("7.3191", 7.3191)):
            with self.subTest(literal=literal):
                got = fetch_raw(raw(literal))
                self.assertTrue(got.ok)
                self.assertEqual(got.weekly_usd, (expected, NOW))
                self.assertIsNotNone(got.weekly_usd)

    def test_無效值一律不給金額(self):
        cases = ["null", '"1.25"', "true", "false", "-1", "-0.5", "NaN", "Infinity", "-Infinity",
                 "1e400", "-1e400", "1" + "0" * 400, "[1]", "{}"]
        for literal in cases:
            with self.subTest(literal=literal):
                got = fetch_raw(raw(literal))
                self.assertIsNone(got.weekly_usd)
                self.assertTrue(got.ok)                      # 窗口照常
                self.assertEqual(got.windows["session"][0], 80.0)

    def test_缺欄位(self):
        got = fetch_raw(raw(None))
        self.assertIsNone(got.weekly_usd)
        self.assertTrue(got.ok)

    def test_整數保留原值與型別_超過2的53次方不失真(self):
        # 低-1：有限性驗證後保留原始數值；float() 會把 9007199254740993 換成 ...992.0
        for literal in ("9007199254740993", "0", "42"):
            with self.subTest(literal=literal):
                got = fetch_raw(raw(literal))
                amount, taken_at = got.weekly_usd
                self.assertIs(type(amount), int)
                self.assertEqual(amount, int(literal))
                self.assertEqual(taken_at, NOW)

    def test_窗口壞或缺時金額仍保留且帶自己的時間(self):
        # delta「窗口與金額獨立」：PARSE_ERROR／NO_WINDOWS 的 FetchResult 也帶金額
        cases = [
            (raw("7.3191", fmdr='"free_model_daily_requests": 1'), "parse_error"),
            (raw("7.3191", fmdr='"free_model_daily_requests": {"used": 1, "limit": 0, "remaining": 0}'),
             "parse_error"),
            (raw("7.3191", fmdr=None), "no_windows"),
        ]
        for body, reason in cases:
            with self.subTest(body=body):
                got = fetch_raw(body)
                self.assertFalse(got.ok)
                self.assertEqual(got.reason, reason)
                self.assertEqual(got.weekly_usd, (7.3191, NOW))

    def test_窗口全缺時金額仍獨立保留(self):
        # 窗口與 credits 都缺：窗口仍是 no_windows；金額照給
        got = fetch_raw(raw("1.25", fmdr=None))
        self.assertEqual(got.reason, "no_windows")
        self.assertEqual(got.weekly_usd, (1.25, NOW))

    def test_非200與壞data不帶金額(self):
        body = raw("7.3191")
        self.assertIsNone(fetch_raw(body, status=500).weekly_usd)
        self.assertIsNone(fetch_raw(b'{"data": [], "usage_weekly": 7.3191}').weekly_usd)
        self.assertIsNone(fetch_raw(b"not json").weekly_usd)

    def test_金額時刻是請求前的now(self):
        clock = FakeClock(start=datetime(2026, 10, 25, 23, 59, tzinfo=timezone.utc))
        http = FakeHttp(body=raw("7.3191"))
        got = OpenRouterUsageFetcher(http_get=http, clock=clock).fetch(KEY)
        self.assertEqual(got.weekly_usd, (7.3191, datetime(2026, 10, 25, 23, 59, tzinfo=timezone.utc)))

    def test_reports_weekly_usd宣告(self):
        self.assertTrue(OpenRouterUsageFetcher.reports_weekly_usd)


class OpenRouterProviderHookTest(unittest.TestCase):
    def test_make_usage_fetcher_回傳_OpenRouterUsageFetcher(self):
        from lgwd import providers
        from lgwd.providers import UsageDeps
        fetcher = providers.OpenRouterProvider().make_usage_fetcher(UsageDeps())
        self.assertIsInstance(fetcher, OpenRouterUsageFetcher)

    def test_常數值(self):
        self.assertTrue(OpenRouterUsageFetcher.default_enabled)
        self.assertEqual(OpenRouterUsageFetcher.default_ttl, 120)
        self.assertEqual(OpenRouterUsageFetcher.min_ttl, 60)


if __name__ == "__main__":
    unittest.main()


BIG = "1" + "0" * 400      # 超過 float 範圍的整數：float() 會丟 OverflowError


class OverflowIntegerTest(unittest.TestCase):
    """超大整數（float() 會 OverflowError）視為該欄位無效；合法金額與窗口照常。"""

    def test_credits超大整數只丟棄credits_金額與session保留(self):
        cases = [
            f'"limit": {BIG}, "limit_remaining": 1',
            f'"limit": 100, "limit_remaining": {BIG}',
            f'"limit": {BIG}, "limit_remaining": {BIG}',
            f'"limit": 1, "limit_remaining": -{BIG}',
        ]
        for extra in cases:
            with self.subTest(extra=extra[:40]):
                body = (
                    '{"data": {' + FMDR_OK + ', "usage_weekly": 1.25, ' + extra + "}}"
                ).encode()
                got = fetch_raw(body)
                self.assertTrue(got.ok)
                self.assertEqual(got.weekly_usd, (1.25, NOW))
                self.assertEqual(got.windows["session"][0], 80.0)
                self.assertNotIn("credits", got.windows)

    def test_fmdr超大整數視為無效_金額保留(self):
        cases = [
            f'{{"used": 10, "limit": {BIG}, "remaining": 1}}',
            f'{{"used": 10, "limit": 50, "remaining": {BIG}}}',
            f'{{"used": 10, "limit": {BIG}, "remaining": {BIG}}}',
        ]
        for fmdr in cases:
            with self.subTest(fmdr=fmdr[:40]):
                body = ('{"data": {"free_model_daily_requests": ' + fmdr
                        + ', "usage_weekly": 1.25}}').encode()
                got = fetch_raw(body)
                self.assertFalse(got.ok)
                self.assertEqual(got.reason, "parse_error")
                self.assertEqual(got.weekly_usd, (1.25, NOW))


class IndependentPipeParseTest(unittest.TestCase):
    """#213：daily requests（session）與 credits 各自獨立解析；一邊無效只丟那一邊。"""

    VALID_CREDITS = '"limit": 100, "limit_remaining": 50'
    BAD_FMDR = [
        '"free_model_daily_requests": {"used": 10, "limit": 50, "remaining": "40"}',
        '"free_model_daily_requests": {"used": 10, "limit": 50, "remaining": ' + BIG + '}',
        '"free_model_daily_requests": {"used": 10, "limit": 0, "remaining": 0}',
        '"free_model_daily_requests": 1',
    ]
    BAD_CREDITS = ['"limit": 100, "limit_remaining": -5', '"limit": 100, "limit_remaining": "50"']

    def test_daily無效_credits有效_credits照出(self):
        for fmdr in self.BAD_FMDR:
            with self.subTest(fmdr=fmdr[:50]):
                body = ('{"data": {' + fmdr + ', "usage_weekly": 1.25, '
                        + self.VALID_CREDITS + "}}").encode()
                got = fetch_raw(body)
                self.assertTrue(got.ok)
                self.assertIsNone(got.windows["session"])
                self.assertEqual(got.windows["credits"], (50.0, None))
                self.assertEqual(got.weekly_usd, (1.25, NOW))

    def test_credits無效_daily有效_daily照出(self):
        for extra in self.BAD_CREDITS:
            with self.subTest(extra=extra):
                body = ('{"data": {' + FMDR_OK + ", " + extra + "}}").encode()
                got = fetch_raw(body)
                self.assertTrue(got.ok)
                self.assertEqual(got.windows["session"][0], 80.0)
                self.assertNotIn("credits", got.windows)

    def test_兩邊都無效_parse_error(self):
        for fmdr in self.BAD_FMDR:
            for extra in self.BAD_CREDITS:
                with self.subTest(fmdr=fmdr[:40], extra=extra):
                    body = ('{"data": {' + fmdr + ", " + extra + "}}").encode()
                    got = fetch_raw(body)
                    self.assertFalse(got.ok)
                    self.assertEqual(got.reason, "parse_error")

    def test_daily缺_credits無效_no_windows(self):
        body = ('{"data": {' + self.BAD_CREDITS[0] + "}}").encode()
        got = fetch_raw(body)
        self.assertFalse(got.ok)
        self.assertEqual(got.reason, "no_windows")
