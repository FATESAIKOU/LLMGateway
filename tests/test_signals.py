"""lgw/signals.py 的測試：樣本照 docs/research/quota-signals.md，正反兩面。"""

import ast
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import lgw.signals as signals_mod
from lgw.signals import (
    OPENCODE_QUOTA_REASONS,
    RULES,
    Classification,
    Signal,
    classify,
    from_claude_rate_limit_event,
    from_opencode_status,
)

UTC = timezone.utc
TZ8 = timezone(timedelta(hours=8))  # 固定時區，測「轉 UTC」與「隔天」


def at_utc(*args):
    return datetime(*args, tzinfo=UTC)


class ClaudeTest(unittest.TestCase):
    def test_session_limit(self):
        now = datetime(2026, 10, 11, 15, 0, tzinfo=TZ8)  # 週日
        res = classify("claude-code", "You've hit your session limit · resets 3:45pm",
                       now=now, tz=TZ8)
        self.assertEqual(res.kind, "exhausted")
        self.assertEqual(res.signal, "claude_limit")
        self.assertEqual(res.resets_at, at_utc(2026, 10, 11, 7, 45))

    def test_weekly_limit_next_monday(self):
        now = datetime(2026, 10, 11, 15, 0, tzinfo=TZ8)  # 週日
        res = classify("claude-code", "You've hit your weekly limit · resets Mon 12:00am",
                       now=now, tz=TZ8)
        self.assertEqual(res.signal, "claude_limit")
        self.assertEqual(res.resets_at, at_utc(2026, 10, 11, 16, 0))

    def test_opus_sonnet(self):
        now = datetime(2026, 10, 11, 10, 0, tzinfo=UTC)
        for family in ("Opus", "Sonnet"):
            with self.subTest(family=family):
                res = classify(
                    "claude-code",
                    "You've hit your {0} limit · resets 3:45pm".format(family),
                    now=now, tz=UTC)
                self.assertEqual((res.kind, res.signal), ("exhausted", "claude_limit"))
                self.assertEqual(res.resets_at, at_utc(2026, 10, 11, 15, 45))

    def test_past_today_goes_tomorrow(self):
        now = datetime(2026, 10, 11, 16, 0, tzinfo=UTC)  # 已過 3:45pm
        res = classify("claude-code", "You've hit your session limit · resets 3:45pm",
                       now=now, tz=UTC)
        self.assertEqual(res.resets_at, at_utc(2026, 10, 12, 15, 45))

    def test_same_weekday_past_goes_next_week(self):
        now = datetime(2026, 10, 12, 1, 0, tzinfo=UTC)  # 週一，已過 00:00
        res = classify("claude-code", "You've hit your weekly limit · resets Mon 12:00am",
                       now=now, tz=UTC)
        self.assertEqual(res.resets_at, at_utc(2026, 10, 19, 0, 0))

    def test_spend_limit_no_reset(self):
        now = datetime(2026, 10, 11, 10, 0, tzinfo=UTC)
        texts = [
            "You've hit your monthly spend limit · raise it at https://example.com",
            "You've hit your individual spend limit · ask your admin for a higher limit",
            "You've hit your team's shared budget · ask your admin to raise it",
            "spend limit reached (daily; resets 2026-08-09 00:00 UTC)",
            "spend limit reached",
            "You've hit your individual usage limit",
        ]
        for text in texts:
            with self.subTest(text=text[:40]):
                res = classify("claude-code", text, now=now, tz=UTC)
                self.assertEqual(res.kind, "exhausted")
                self.assertEqual(res.signal, "claude_limit")
                self.assertIsNone(res.resets_at)  # 用政策預設冷卻，不拿訊息時間

    def test_warning_is_normal(self):
        # 85% 預警不是用完，不換把
        res = classify("claude-code",
                       "You've used 85% of your session limit · resets 3:45pm")
        self.assertEqual(res.kind, "normal")
        self.assertIsNone(res.signal)


class ZenTest(unittest.TestCase):
    def test_free_type_only(self):
        res = classify("opencode", '{"type":"error","error":{"type":"FreeUsageLimitError",'
                                   '"message":"Error from provider (Console): Rate limit '
                                   'exceeded. Please try again later."}}')
        self.assertEqual((res.kind, res.signal), ("exhausted", "zen_free_limit"))
        self.assertIsNone(res.resets_at)  # 沒 footer 就拿不到時間

    def test_free_with_retrying_in(self):
        now = datetime(2026, 10, 11, 10, 0, tzinfo=UTC)
        res = classify("opencode", "Free usage exceeded, subscribe to Go "
                                   "[retrying in 15h 30m attempt #1]",
                       now=now, tz=UTC)
        self.assertEqual((res.kind, res.signal), ("exhausted", "zen_free_limit"))
        self.assertEqual(res.resets_at, at_utc(2026, 10, 12, 1, 30))

    def test_free_retrying_without_duration(self):
        res = classify("opencode", "Free usage exceeded, subscribe to Go "
                                   "[retrying attempt #2]")
        self.assertEqual((res.kind, res.signal), ("exhausted", "zen_free_limit"))
        self.assertIsNone(res.resets_at)

    def test_go_limit(self):
        now = datetime(2026, 10, 11, 10, 0, tzinfo=UTC)
        res = classify("opencode", "5 hour usage limit reached. It will reset in "
                                   "5 hours 23 minutes. To continue using this model now, "
                                   "enable usage from your available balance - https://x",
                       now=now, tz=UTC)
        self.assertEqual((res.kind, res.signal), ("exhausted", "zen_go_limit"))
        self.assertEqual(res.resets_at, at_utc(2026, 10, 11, 15, 23))

    def test_go_limit_short(self):
        now = datetime(2026, 10, 11, 10, 0, tzinfo=UTC)
        res = classify("opencode", '{"type":"error","error":{"type":"GoUsageLimitError",'
                                   '"message":"Subscription quota exceeded."}}',
                       now=now, tz=UTC)
        self.assertEqual((res.kind, res.signal), ("exhausted", "zen_go_limit"))
        self.assertIsNone(res.resets_at)

    def test_credit_limit(self):
        res = classify("opencode", '{"type":"error","error":{"type":"CreditLimitExceeded",'
                                   '"message":"Account budget exceeded."}}')
        self.assertEqual((res.kind, res.signal), ("exhausted", "credit_limit"))
        self.assertIsNone(res.resets_at)


class ProviderTest(unittest.TestCase):
    def test_openrouter_402(self):
        res = classify("opencode", '{"error":{"code":402,"message":"Insufficient credits.",'
                                   '"metadata":{"limit_source":"openrouter_credits"}}}')
        self.assertEqual((res.kind, res.signal), ("exhausted", "openrouter_limit"))

    def test_openrouter_in_flight_is_transient(self):
        res = classify("opencode", '{"error":{"code":402,"message":"in-flight",'
                                   '"metadata":{"reason":"in_flight_budget_exhausted",'
                                   '"limit_source":"openrouter_in_flight_budget"}}}')
        self.assertEqual(res.kind, "transient")
        self.assertIsNone(res.signal)

    def test_ollama_session_limit(self):
        res = classify("opencode", 'HTTP 429: {"error":"you (bob) have reached your '
                                   'session usage limit, upgrade for higher limits: '
                                   'https://ollama.com/upgrade"}')
        self.assertEqual((res.kind, res.signal), ("exhausted", "ollama_limit"))

    def test_ollama_weekly_limit(self):
        res = classify("opencode", "weekly usage limit exceeded, retry later")
        self.assertEqual((res.kind, res.signal), ("exhausted", "ollama_limit"))


class TransientTest(unittest.TestCase):
    def test_markers(self):
        texts = [
            "API Error: Request rejected (429) · this may be a temporary capacity issue.",
            '{"error":{"code":429,"message":"Rate limit exceeded"}}',
            "Rate limit exceeded, please try again later",
            "Provider is overloaded",
            "Error: 429: Too Many Requests",
        ]
        for text in texts:
            with self.subTest(text=text[:40]):
                res = classify("opencode", text)
                self.assertEqual(res.kind, "transient")
                self.assertIsNone(res.signal)
                self.assertIsNone(res.resets_at)

    def test_claude_agent_also_transient(self):
        res = classify("claude-code", "API Error: Request rejected (429)")
        self.assertEqual(res.kind, "transient")


class NormalTest(unittest.TestCase):
    def test_normal_texts(self):
        texts = [
            "Hello, world",
            "",
            "Credit balance is too low",  # API key 配錯，不是額度用完
            "API Error: Usage credits required for 1M context · run /usage-credits",
            "API Error: Server is temporarily limiting requests (not your usage limit)",
        ]
        for text in texts:
            with self.subTest(text=text[:40]):
                res = classify("opencode", text)
                self.assertEqual(res, Classification(kind="normal"))

    def test_agent_scope(self):
        # 规则只认自己 agent 的画面：拿錯 agent 就判不出（fail closed）
        res = classify("opencode", "You've hit your session limit · resets 3:45pm")
        self.assertEqual(res.kind, "normal")
        res = classify("claude-code", "Free usage exceeded, subscribe to Go")
        self.assertEqual(res.kind, "normal")
        res = classify("unknown-agent", "You've hit your session limit · resets 3:45pm")
        self.assertEqual(res.kind, "normal")

    def test_none_text(self):
        self.assertEqual(classify("opencode", None).kind, "normal")


class CodexTest(unittest.TestCase):
    NOW = datetime(2026, 2, 23, 12, 0, tzinfo=UTC)
    # 樣本逐字取自 design 引的公開錯誤文字（openai/codex#12299 與 app-server 文件）
    WITH_DATE = ("You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), "
                 "visit https://chatgpt.com/codex/settings/usage to purchase more credits "
                 "or try again at Feb 23rd, 2026 9:01 PM.")
    TIME_ONLY = ("You've hit your usage limit. Visit https://chatgpt.com/codex/settings/usage "
                 "to purchase more credits or try again at 1:36 PM.")

    def _cls(self, text, agent="codex"):
        return classify(agent, text, now=self.NOW, tz=UTC)

    def test_c13_usage_limit_exhausted(self):
        for text in (
            self.TIME_ONLY,
            "You've hit your usage limit for <limit>. Switch to another model now, or try again at ...",
            "You've hit your weekly usage limit",  # 措辭變體（design：逐限額版本未在原文確認）
            "codexErrorInfo: usageLimitExceeded",
        ):
            with self.subTest(text=text):
                res = self._cls(text)
                self.assertEqual((res.kind, res.signal), ("exhausted", "codex_limit"))

    def test_c13_順序在通用規則之前(self):
        # 額度文字若同時帶通用標記（429、rate limit），仍要判成 codex 的 exhausted
        for extra in ("429 Too Many Requests", "rate limit"):
            with self.subTest(extra=extra):
                res = self._cls("You've hit your usage limit. " + extra)
                self.assertEqual((res.kind, res.signal), ("exhausted", "codex_limit"))

    def test_c14_date_without_tz_falls_back(self):
        res = self._cls(self.WITH_DATE)
        self.assertEqual((res.kind, res.signal), ("exhausted", "codex_limit"))
        self.assertIsNone(res.resets_at)  # 不換算；呼叫方用 now＋1 小時

    def test_c15_time_only_falls_back(self):
        res = self._cls(self.TIME_ONLY)
        self.assertEqual(res.kind, "exhausted")
        self.assertIsNone(res.resets_at)

    def test_c16_capacity_not_exhausted(self):
        res = self._cls("Selected model is at capacity")
        self.assertEqual((res.kind, res.signal), ("transient", None))

    def test_c17_other_agents_unchanged(self):
        text = self.TIME_ONLY
        self.assertEqual(self._cls(text, "claude-code").kind, "normal")
        self.assertEqual(self._cls(text, "opencode").kind, "normal")
        cap = "Selected model is at capacity"
        self.assertEqual(self._cls(cap, "claude-code").kind, "normal")
        res = self._cls("You've hit your session limit · resets 3:45pm", "claude-code")
        self.assertEqual((res.kind, res.signal), ("exhausted", "claude_limit"))
        res = self._cls("FreeUsageLimitError retrying in 2h 5m", "opencode")
        self.assertEqual((res.kind, res.signal), ("exhausted", "zen_free_limit"))
        self.assertEqual(self._cls("HTTP 429 Too Many Requests", "opencode").kind,
                         "transient")
        self.assertEqual(self._cls("HTTP 429 Too Many Requests").kind, "transient")


class TableTest(unittest.TestCase):
    def test_rules_shape(self):
        kinds = {"exhausted", "transient"}
        for rule in RULES:
            with self.subTest(rule=rule.get("signal") or rule["kind"]):
                self.assertIn("agent", rule)
                self.assertIn("pattern", rule)
                self.assertIn("signal", rule)
                self.assertIn(rule["kind"], kinds)
                self.assertIn("reset", rule)
                rule["pattern"].search("")  # regex 可編譯可用
                if rule.get("reset_pattern") is not None:
                    rule["reset_pattern"].search("")

    def test_no_agent_tool_imports(self):
        """signals 不引用 subprocess、herdr、agora，不做平台判斷。」"""
        tree = ast.parse(Path(signals_mod.__file__).read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
            if isinstance(node, ast.Attribute) and node.attr == "platform":
                self.fail("sys.platform 判断不允许")
        self.assertTrue(imported.isdisjoint({"subprocess", "herdr", "agora", "sys"}),
                        imported)


class OpencodeStatusTest(unittest.TestCase):
    def test_sample_session_status(self):
        sample = {
            "type": "session.status",
            "properties": {
                "sessionID": "ses_FAKE",
                "status": {
                    "type": "retry",
                    "attempt": 1,
                    "message": "Free usage exceeded, subscribe to Go",
                    "action": {
                        "reason": "free_tier_limit",
                        "provider": "opencode",
                        "title": "Free limit reached",
                        "message": "…",
                        "label": "subscribe",
                        "link": "https://opencode.ai/go",
                    },
                    "next": 1791763200000,
                },
            },
        }
        sig = from_opencode_status(sample)
        self.assertIsNotNone(sig)
        self.assertTrue(sig.exhausted)
        self.assertEqual(sig.source, "opencode")
        self.assertEqual(sig.resets_at, at_utc(2026, 10, 12, 0, 0))

    def test_direct_status_layer(self):
        status = {
            "type": "retry",
            "attempt": 1,
            "message": "Free usage exceeded, subscribe to Go",
            "action": {
                "reason": "free_tier_limit",
                "provider": "opencode",
            },
            "next": 1791763200000,
        }
        sig = from_opencode_status(status)
        self.assertIsNotNone(sig)
        self.assertTrue(sig.exhausted)
        self.assertEqual(sig.source, "opencode")
        self.assertEqual(sig.resets_at, at_utc(2026, 10, 12, 0, 0))

    def test_non_quota_retry_reason(self):
        sample = {
            "type": "session.status",
            "properties": {
                "status": {
                    "type": "retry",
                    "action": {"reason": "rate_limit"},
                    "next": 1791763200000,
                }
            },
        }
        self.assertIsNone(from_opencode_status(sample))

    def test_busy_and_idle(self):
        for stype in ("busy", "idle"):
            with self.subTest(stype=stype):
                self.assertIsNone(from_opencode_status({"type": stype}))
                self.assertIsNone(from_opencode_status({
                    "type": "session.status",
                    "properties": {"status": {"type": stype}},
                }))


class ClaudeRateLimitEventTest(unittest.TestCase):
    def setUp(self):
        self.sample = {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "allowed",
                "resetsAt": 1791748200,
                "rateLimitType": "five_hour",
                "overageStatus": "rejected",
                "overageDisabledReason": "org_level_disabled_until",
                "isUsingOverage": False,
                "unifiedWindows": {
                    "five_hour": {"utilization": 0, "resetsAt": 1791748200},
                    "seven_day": {"utilization": 0.01, "resetsAt": 1792220400},
                },
            },
            "uuid": "FAKE",
            "session_id": "FAKE",
        }

    def test_sample_allowed_returns_none(self):
        self.assertIsNone(from_claude_rate_limit_event(self.sample))

    def test_rejected_status_five_hour(self):
        event = dict(self.sample)
        info = dict(self.sample["rate_limit_info"])
        info["status"] = "rejected"
        event["rate_limit_info"] = info
        sig = from_claude_rate_limit_event(event)
        self.assertIsNotNone(sig)
        self.assertTrue(sig.exhausted)
        self.assertEqual(sig.source, "claude-code")
        self.assertEqual(sig.resets_at, at_utc(2026, 10, 11, 19, 50))

    def test_rejected_seven_day(self):
        info = dict(self.sample["rate_limit_info"])
        info["status"] = "rejected"
        info["rateLimitType"] = "seven_day"
        info["resetsAt"] = 1792220400
        sig = from_claude_rate_limit_event(info)  # 直接傳 rate_limit_info 層
        self.assertIsNotNone(sig)
        self.assertTrue(sig.exhausted)
        self.assertEqual(sig.source, "claude-code")
        self.assertEqual(sig.resets_at, at_utc(2026, 10, 17, 7, 0))

    def test_other_rate_limit_type_still_exhausted(self):
        info = dict(self.sample["rate_limit_info"])
        info["status"] = "rejected"
        info["rateLimitType"] = "other_window"
        sig = from_claude_rate_limit_event({"type": "rate_limit_event", "rate_limit_info": info})
        self.assertIsNotNone(sig)
        self.assertTrue(sig.exhausted)
        self.assertEqual(sig.source, "claude-code")
        self.assertEqual(sig.resets_at, at_utc(2026, 10, 11, 19, 50))


class StructuralSignalEdgeCasesTest(unittest.TestCase):
    def test_epoch_units_conversion(self):
        # opencode: milliseconds
        opencode_raw = {
            "type": "retry",
            "action": {"reason": "free_tier_limit"},
            "next": 1791763200000,
        }
        sig_op = from_opencode_status(opencode_raw)
        self.assertIsNotNone(sig_op)
        self.assertEqual(sig_op.resets_at, at_utc(2026, 10, 12, 0, 0))

        # claude: seconds
        claude_raw = {
            "status": "rejected",
            "resetsAt": 1791763200,
            "rateLimitType": "five_hour",
        }
        sig_cl = from_claude_rate_limit_event(claude_raw)
        self.assertIsNotNone(sig_cl)
        self.assertEqual(sig_cl.resets_at, at_utc(2026, 10, 12, 0, 0))

    def test_missing_fields_returns_none(self):
        # opencode missing fields
        for bad in (
            {},
            {"type": "session.status"},
            {"type": "session.status", "properties": {}},
            {"type": "session.status", "properties": {"status": {}}},
            {"type": "retry"},
            {"type": "retry", "action": {}},
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(from_opencode_status(bad))

        # claude missing fields
        for bad in (
            {},
            {"type": "rate_limit_event"},
            {"type": "rate_limit_event", "rate_limit_info": {}},
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(from_claude_rate_limit_event(bad))

    def test_missing_next_or_resets_at(self):
        # opencode with no next field still returns Signal with resets_at=None
        op_no_next = {
            "type": "retry",
            "action": {"reason": "free_tier_limit"},
        }
        sig_op = from_opencode_status(op_no_next)
        self.assertIsNotNone(sig_op)
        self.assertTrue(sig_op.exhausted)
        self.assertIsNone(sig_op.resets_at)

        # claude with no resetsAt field still returns Signal with resets_at=None
        cl_no_resets = {
            "status": "rejected",
            "rateLimitType": "five_hour",
        }
        sig_cl = from_claude_rate_limit_event(cl_no_resets)
        self.assertIsNotNone(sig_cl)
        self.assertTrue(sig_cl.exhausted)
        self.assertIsNone(sig_cl.resets_at)

    def test_non_dict_inputs_returns_none(self):
        for bad in (None, "string", 12345, [1, 2, 3], True, False):
            with self.subTest(bad=bad):
                self.assertIsNone(from_opencode_status(bad))
                self.assertIsNone(from_claude_rate_limit_event(bad))

    def test_nested_non_dict_returns_none(self):
        # opencode nested non-dict
        self.assertIsNone(from_opencode_status({
            "type": "session.status",
            "properties": "not_a_dict",
        }))
        self.assertIsNone(from_opencode_status({
            "type": "session.status",
            "properties": {"status": "not_a_dict"},
        }))
        self.assertIsNone(from_opencode_status({
            "type": "retry",
            "action": "not_a_dict",
        }))

        # claude nested non-dict
        self.assertIsNone(from_claude_rate_limit_event({
            "type": "rate_limit_event",
            "rate_limit_info": "not_a_dict",
        }))

    def test_wrong_types_returns_none(self):
        # opencode next wrong type
        self.assertIsNone(from_opencode_status({
            "type": "retry",
            "action": {"reason": "free_tier_limit"},
            "next": "1791763200000",  # string instead of number
        }))
        self.assertIsNone(from_opencode_status({
            "type": "retry",
            "action": {"reason": "free_tier_limit"},
            "next": True,  # boolean
        }))

        # claude resetsAt wrong type or status wrong type
        self.assertIsNone(from_claude_rate_limit_event({
            "status": "rejected",
            "resetsAt": "1791748200",  # string instead of number
        }))
        self.assertIsNone(from_claude_rate_limit_event({
            "status": "rejected",
            "resetsAt": True,  # boolean
        }))
        self.assertIsNone(from_claude_rate_limit_event({
            "status": 12345,  # int instead of str
        }))

    def test_unknown_reason_returns_none(self):
        for reason in ("unknown_reason", "billing_issue", "auth_failed", "", 123):
            with self.subTest(reason=reason):
                self.assertIsNone(from_opencode_status({
                    "type": "retry",
                    "action": {"reason": reason},
                    "next": 1791763200000,
                }))

    def test_signal_dataclass_features(self):
        sig = Signal(
            exhausted=True,
            resets_at=at_utc(2026, 10, 11, 19, 50),
            source="claude-code",
        )
        self.assertTrue(sig.exhausted)
        self.assertEqual(sig.source, "claude-code")
        self.assertEqual(
            sig.to_cooldown_body(),
            {"until": "2026-10-11T19:50:00Z"},
        )

        # 帶時差的 resets_at 轉成 UTC 的 until
        sig_tz = Signal(
            exhausted=True,
            resets_at=datetime(2026, 10, 12, 3, 0, tzinfo=TZ8),  # +08:00
            source="opencode",
        )
        self.assertEqual(sig_tz.to_cooldown_body(), {"until": "2026-10-11T19:00:00Z"})

        # 判讀不出恢復時間：丟 ValueError，由呼叫方用「現在＋1 小時」登錄
        sig_no_reset = Signal(exhausted=True, resets_at=None, source="opencode")
        with self.assertRaises(ValueError):
            sig_no_reset.to_cooldown_body()

        # frozen check
        with self.assertRaises(Exception):
            sig.exhausted = False  # type: ignore

    def test_resets_in_compact_ignores_trailing_upgrade_and_non_compact(self):
        now = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)
        # 緊湊格式後接 "Upgrade for 2 more limits."，不該把 "2 m" 當成額外 120 秒
        out_upgrade = classify(
            "agy",
            "RESOURCE_EXHAUSTED: You have exhausted your capacity on this model. "
            "Resets in 143h57m55s. Upgrade for 2 more limits.",
            now=now,
        )
        self.assertEqual(out_upgrade.kind, "exhausted")
        self.assertEqual(
            out_upgrade.resets_at,
            now + timedelta(hours=143, minutes=57, seconds=55),
        )

        # 非緊湊格式（如 "2 days."、"1 day 3 hours."、"1h 30m."）回 None（由 cooldown 走預設 1 小時）
        for msg in (
            "RESOURCE_EXHAUSTED: You have exhausted your capacity on this model. Resets in 2 days.",
            "RESOURCE_EXHAUSTED: You have exhausted your capacity on this model. Resets in 1h 30m.",
            "RESOURCE_EXHAUSTED: You have exhausted your capacity on this model. Resets in 1 day 3 hours.",
        ):
            out_non_compact = classify("agy", msg, now=now)
            self.assertEqual(out_non_compact.kind, "exhausted")
            self.assertIsNone(out_non_compact.resets_at)

        # 緊湊格式（含句點與無句點結尾）
        out_hms_dot = classify(
            "agy",
            "RESOURCE_EXHAUSTED: Resets in 1h30m55s.",
            now=now,
        )
        self.assertEqual(out_hms_dot.kind, "exhausted")
        self.assertEqual(
            out_hms_dot.resets_at,
            now + timedelta(hours=1, minutes=30, seconds=55),
        )

        out_no_dot = classify(
            "agy",
            "RESOURCE_EXHAUSTED: Resets in 143h57m55s",
            now=now,
        )
        self.assertEqual(out_no_dot.kind, "exhausted")
        self.assertEqual(
            out_no_dot.resets_at,
            now + timedelta(hours=143, minutes=57, seconds=55),
        )


if __name__ == "__main__":
    unittest.main()
