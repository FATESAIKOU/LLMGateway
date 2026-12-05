"""#390 PR-2：`lgw.fallback.open_with_fallback`（tasks 2.1～2.8；契約 A-5～A-11）。

- A-5～A-10 用假 client（回 `lgw.client.Result`）與假時鐘，不 sleep、不連真機。
- A-11 用 in-process lgwd（真的 RegistryService＋ThreadingHTTPServer，loopback），
  假政策與 codex-subscription C-11a／b 同一套（出廠 policy/default.json）。
"""

from __future__ import annotations

import copy
import dataclasses
import json
import logging
import pickle
import tempfile
import threading
import traceback
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lgw.client import Client, Result  # noqa: E402
from lgw.cooldown import CooldownThrottler  # noqa: E402
from lgw.fallback import (  # noqa: E402
    FallbackResult,
    Handle,
    OpenFailed,
    OpenResult,
    open_with_fallback,
)
from lgwd import auth  # noqa: E402
from lgwd.auth_registry import PrincipalEntry  # noqa: E402
from lgwd.clock import FakeClock  # noqa: E402
from lgwd.http import make_api_server  # noqa: E402
from lgwd.keys import KeyStore  # noqa: E402
from lgwd.policy import load_policy  # noqa: E402
from lgwd.registry import RegistryService  # noqa: E402
from lgwd.roletable import load_valid  # noqa: E402
from tests.test_registry import CANARY as KEY_CANARY, key_text  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
CANARY = "canary-fallback-7f3a-SECRET"
ROOT = Path(__file__).resolve().parent.parent
POLICY = ROOT / "policy" / "default.json"
ROTATION = ROOT / "policy" / "role-rotation.default.json"


# --- 假 client 與 opener ---


class FakeClient:
    """依序回傳 resolve 結果；resolve 用完會 IndexError（測試會紅，不會無限迴圈）。"""

    def __init__(self, resolves, cooldowns=()):
        self._resolves = list(resolves)
        self._cooldowns = list(cooldowns)
        self.resolve_calls: list[dict] = []
        self.cooldown_calls: list[dict] = []

    def resolve_role(self, role, task_length, **kwargs):
        self.resolve_calls.append(dict(role=role, task_length=task_length, **kwargs))
        return self._resolves.pop(0)

    def cooldown(self, id, until, model=None):
        self.cooldown_calls.append({"id": id, "until": until, "model": model})
        if self._cooldowns:
            item = self._cooldowns.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return Result(ok=True, status=204)


class Opener:
    """依序執行行為：OpenFailed／其他例外會被拋出，OpenResult 會被回傳。"""

    def __init__(self, *behaviours):
        self._behaviours = list(behaviours)
        self.calls: list[Handle] = []

    def __call__(self, handle):
        self.calls.append(handle)
        item = self._behaviours.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def resolved(sub, agent="opencode", model="m-1", slot=1, env=None, skipped=None):
    meta = {"subscription": sub, "agent": agent, "model": model, "slot": slot,
            "skipped": skipped if skipped is not None else []}
    return Result(ok=True, status=200, data={
        "schema": 1, "env_schema": 1, "meta": meta,
        "env": env if env is not None else {"API_KEY": "fake-value"}})


def conflict(error, until=None, skipped=None):
    return Result(ok=False, status=409, error=error,
                  data={"until": until, "skipped": skipped or []})


def refused(status, error="refused"):
    return Result(ok=False, status=status, error=error, data={})


UNREACHABLE = Result(ok=False, unreachable=True, error="unreachable")


def run(client, opener, **kwargs):
    kwargs.setdefault("now_fn", lambda: NOW)
    kwargs.setdefault("throttler", CooldownThrottler())
    return open_with_fallback(client, "impl", "short", opener, **kwargs)


EXHAUSTED_TEXT = "Free usage exceeded"  # opencode → exhausted（無重置時刻 → now＋1 小時）
TRANSIENT_TEXT = "429 Too Many Requests"  # 通用 → transient（model scope，now＋120 秒）
NORMAL_TEXT = "bad request"  # 不命中任何規則 → normal


class ValidationTests(unittest.TestCase):
    def test_invalid_max_attempts_rejected_before_any_network_call(self):
        for bad in (0, -1, True, 1.5, None, "3"):
            with self.subTest(max_attempts=bad):
                client = FakeClient([])
                with self.assertRaises(ValueError):
                    run(client, Opener(), max_attempts=bad)
                self.assertEqual(client.resolve_calls, [])

    def test_invalid_max_ahead_rejected_before_any_network_call(self):
        for bad in (timedelta(0), timedelta(seconds=-1), 60, None):
            with self.subTest(max_ahead=bad):
                client = FakeClient([])
                with self.assertRaises(ValueError):
                    run(client, Opener(), max_ahead=bad)
                self.assertEqual(client.resolve_calls, [])

    def test_missing_task_length_rejected_before_any_network_call(self):
        client = FakeClient([])
        with self.assertRaises(TypeError):
            open_with_fallback(client, "impl", None, Opener(), now_fn=lambda: NOW)
        self.assertEqual(client.resolve_calls, [])


class HappyPathTests(unittest.TestCase):
    def test_first_attempt_success_returns_safe_selected_and_info(self):
        client = FakeClient([resolved("opencode-zen", model="big-pickle", slot=3)])
        opener = Opener(OpenResult({"pid": 7}))
        result = run(client, opener)
        self.assertTrue(result.ok)
        self.assertIsNone(result.error)
        self.assertEqual(result.selected, {"slot": 3, "subscription": "opencode-zen",
                                           "model": "big-pickle", "agent": "opencode"})
        self.assertEqual(result.info, {"pid": 7})
        self.assertEqual(result.attempts, 1)
        self.assertEqual(client.cooldown_calls, [])
        self.assertEqual([h.subscription for h in opener.calls], ["opencode-zen"])
        # 結果不含 handle（也就不含 env）
        for field in dataclasses.fields(FallbackResult):
            self.assertNotIsInstance(getattr(result, field.name), Handle)

    def test_a5_failure_registers_cooling_and_excludes_whole_subscription(self):
        client = FakeClient([resolved("A", model="ma"), resolved("B", model="mb")])
        opener = Opener(OpenFailed("opencode", EXHAUSTED_TEXT), OpenResult({}))
        caller_exclude = ["X"]
        result = run(client, opener, exclude=caller_exclude, exclude_family=["fam"])
        self.assertTrue(result.ok)
        self.assertEqual(result.selected["subscription"], "B")
        self.assertEqual(result.attempts, 2)
        # 原始 exclude 保留，失敗的 A 加入；明確傳入的 exclude_family 原樣轉送
        self.assertEqual(client.resolve_calls[0]["exclude"], ["X"])
        self.assertEqual(client.resolve_calls[1]["exclude"], ["X", "A"])
        self.assertEqual(client.resolve_calls[0]["exclude_family"], ["fam"])
        self.assertEqual(client.resolve_calls[1]["exclude_family"], ["fam"])
        self.assertEqual(caller_exclude, ["X"])  # 呼叫端的 list 不被改動
        self.assertEqual(client.cooldown_calls, [
            {"id": "A", "until": "2026-12-05T13:00:00Z", "model": None}])

    def test_default_exclude_family_is_forwarded_as_none(self):
        client = FakeClient([resolved("A")])
        run(client, Opener(OpenResult({})))
        self.assertIsNone(client.resolve_calls[0]["exclude_family"])
        self.assertEqual(client.resolve_calls[0]["exclude"], [])


class StopRuleTests(unittest.TestCase):
    def test_a6_409_passes_until_and_skipped_and_keeps_gateway_code(self):
        skipped = [{"slot": 1, "subscription": "A", "model": "ma",
                    "reason": "subscription_cooling", "until": "2026-12-05T12:30:00Z"}]
        for code in ("cooling", "no_candidate", "not_deployed"):
            with self.subTest(gateway_error=code):
                until = "2026-12-05T12:30:00Z" if code == "cooling" else None
                client = FakeClient([conflict(code, until=until, skipped=skipped)])
                opener = Opener()
                result = run(client, opener)
                self.assertFalse(result.ok)
                self.assertEqual(result.error, "exhausted_chain")
                self.assertEqual(result.gateway_error, code)
                self.assertEqual(result.until, until)
                self.assertEqual(result.skipped, skipped)
                self.assertEqual(opener.calls, [])
                self.assertEqual(client.cooldown_calls, [])

    def test_a6_policy_statuses_stop_without_retry_or_registration(self):
        for status in (400, 401, 403, 404):
            with self.subTest(status=status):
                client = FakeClient([refused(status, "bad_request")])
                opener = Opener()
                result = run(client, opener)
                self.assertEqual(result.error, "policy_rejected")
                self.assertIsNone(result.gateway_error)
                self.assertEqual(len(client.resolve_calls), 1)
                self.assertEqual(client.cooldown_calls, [])
                self.assertEqual(opener.calls, [])

    def test_a6_service_failures_are_unreachable_and_stop(self):
        for item in (refused(503, "auth_unavailable"), refused(500, "x"),
                     refused(429, "rate_limited"), UNREACHABLE):
            with self.subTest(status=item.status):
                client = FakeClient([item])
                result = run(client, Opener())
                self.assertEqual(result.error, "unreachable")
                self.assertIsNone(result.gateway_error)
                self.assertEqual(len(client.resolve_calls), 1)

    def test_a7_max_attempts_stops_without_extra_resolve(self):
        client = FakeClient([resolved("A"), resolved("B"), resolved("C")])
        opener = Opener(OpenFailed("opencode", EXHAUSTED_TEXT),
                        OpenFailed("opencode", EXHAUSTED_TEXT))
        result = run(client, opener, max_attempts=2)
        self.assertEqual(result.error, "max_attempts")
        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(client.resolve_calls), 2)  # 第三次 resolve 不發出
        self.assertEqual(len(opener.calls), 2)

    def test_a7_reselecting_tried_subscription_stops_as_exhausted_chain(self):
        client = FakeClient([resolved("A", model="ma"), resolved("A", model="ma")])
        opener = Opener(OpenFailed("opencode", TRANSIENT_TEXT))
        result = run(client, opener)
        self.assertEqual(result.error, "exhausted_chain")
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(opener.calls), 1)  # 不重複開員

    def test_a7_unknown_exception_excludes_whole_subscription_and_continues(self):
        client = FakeClient([resolved("A"), resolved("B")])
        opener = Opener(RuntimeError("boom"), OpenResult({}))
        result = run(client, opener)
        self.assertTrue(result.ok)
        self.assertEqual(client.resolve_calls[1]["exclude"], ["A"])
        self.assertEqual(client.cooldown_calls, [])
        self.assertEqual(result.trail[0]["kind"], "unknown")
        self.assertEqual(result.trail[0]["exception"], "RuntimeError")
        self.assertFalse(result.trail[0]["registered"])

    def test_normal_openfailed_is_not_registered_but_excludes_subscription(self):
        client = FakeClient([resolved("A"), resolved("B")])
        opener = Opener(OpenFailed("opencode", NORMAL_TEXT), OpenResult({}))
        result = run(client, opener)
        self.assertTrue(result.ok)
        self.assertEqual(client.cooldown_calls, [])
        self.assertEqual(client.resolve_calls[1]["exclude"], ["A"])
        self.assertEqual(result.trail[0]["kind"], "normal")

    def test_opener_returning_wrong_type_stops_without_retry(self):
        client = FakeClient([resolved("A")])
        result = run(client, Opener("oops"))
        self.assertEqual(result.error, "opener_invalid")
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(client.resolve_calls), 1)

    def test_opener_info_must_be_json_values(self):
        client = FakeClient([resolved("A")])
        result = run(client, Opener(OpenResult({"x": object()})))
        self.assertEqual(result.error, "opener_invalid")

    def test_base_exceptions_propagate_out(self):
        for exc in (KeyboardInterrupt(), SystemExit(1)):
            with self.subTest(exc=type(exc).__name__):
                client = FakeClient([resolved("A")])
                with self.assertRaises(type(exc)):
                    run(client, Opener(exc))

    def test_type_error_from_opener_is_unknown_with_class_name_only(self):
        client = FakeClient([resolved("A"), resolved("B")])
        result = run(client, Opener(TypeError("bad arg"), OpenResult({})))
        self.assertTrue(result.ok)
        self.assertEqual(result.trail[0]["exception"], "TypeError")
        self.assertEqual(client.cooldown_calls, [])


class ModelScopeTests(unittest.TestCase):
    def test_a8_model_scope_uses_resolved_model_not_caller_or_opener_value(self):
        # 選中格是 gemini-4-neon-low；呼叫端傳的 model 與它不同，登記仍要用選中格
        client = FakeClient([resolved("antigravity-gemini", agent="agy",
                                      model="gemini-4-neon-low"),
                             resolved("antigravity-claude-oss", agent="agy",
                                      model="claude-sonnet-5-5-medium")])
        opener = Opener(OpenFailed("agy", TRANSIENT_TEXT), OpenResult({}))
        result = run(client, opener, model="gemini-4-neon-low-high")
        self.assertTrue(result.ok)
        self.assertEqual(client.cooldown_calls, [{
            "id": "antigravity-gemini", "until": "2026-12-05T12:02:00Z",
            "model": "gemini-4-neon-low"}])
        self.assertEqual(client.resolve_calls[1]["exclude"], ["antigravity-gemini"])
        self.assertEqual(client.resolve_calls[1]["model"], "gemini-4-neon-low-high")

    def test_a8_model_scope_without_selected_model_is_not_registered_but_excludes(self):
        client = FakeClient([resolved("A", model=None), resolved("B")])
        opener = Opener(OpenFailed("opencode", TRANSIENT_TEXT), OpenResult({}))
        result = run(client, opener)
        self.assertTrue(result.ok)
        self.assertEqual(client.cooldown_calls, [])
        self.assertEqual(result.trail[0]["cooldown"], "skipped_no_model")
        self.assertEqual(client.resolve_calls[1]["exclude"], ["A"])

    def test_a8_same_model_key_inside_window_is_throttled_across_calls(self):
        throttler = CooldownThrottler()
        client = FakeClient([resolved("A", model="ma"), resolved("B"),
                             resolved("A", model="ma"), resolved("B")])
        opener = Opener(OpenFailed("opencode", TRANSIENT_TEXT), OpenResult({}),
                        OpenFailed("opencode", TRANSIENT_TEXT), OpenResult({}))
        run(client, Opener(OpenFailed("opencode", TRANSIENT_TEXT), OpenResult({})),
            throttler=throttler)
        result = run(client, opener, throttler=throttler)
        self.assertTrue(result.ok)
        self.assertEqual(len(client.cooldown_calls), 1)  # 第二次在 60 秒內被節流


class CooldownFailureTests(unittest.TestCase):
    def test_a9_rejected_model_cooldown_is_not_downgraded_to_subscription(self):
        client = FakeClient([resolved("A", model="ma"), resolved("B")],
                            cooldowns=[refused(400, "until_out_of_range")])
        opener = Opener(OpenFailed("opencode", TRANSIENT_TEXT), OpenResult({}))
        result = run(client, opener)
        self.assertTrue(result.ok)
        self.assertEqual(len(client.cooldown_calls), 1)  # 只試了 model 登記
        self.assertIsNotNone(client.cooldown_calls[0]["model"])
        self.assertFalse(result.trail[0]["registered"])
        self.assertEqual(result.trail[0]["cooldown_error"], "http_400")
        self.assertEqual(client.resolve_calls[1]["exclude"], ["A"])

    def test_a9_rejected_subscription_cooldown_still_excludes_and_continues(self):
        client = FakeClient([resolved("A"), resolved("B")],
                            cooldowns=[refused(400, "until_out_of_range")])
        opener = Opener(OpenFailed("opencode", EXHAUSTED_TEXT), OpenResult({}))
        result = run(client, opener)
        self.assertTrue(result.ok)
        self.assertEqual(result.trail[0]["cooldown"], "failed")
        self.assertEqual(client.resolve_calls[1]["exclude"], ["A"])

    def test_a9_transport_error_during_cooldown_does_not_register_or_stop(self):
        client = FakeClient([resolved("A", model="ma"), resolved("B")],
                            cooldowns=[RuntimeError("socket gone")])
        result = run(client, Opener(OpenFailed("opencode", TRANSIENT_TEXT), OpenResult({})))
        self.assertTrue(result.ok)
        self.assertEqual(result.trail[0]["cooldown_error"], "transport_error")

    def test_a9_unreachable_cooldown_reply_is_not_registered(self):
        client = FakeClient([resolved("A"), resolved("B")], cooldowns=[UNREACHABLE])
        result = run(client, Opener(OpenFailed("opencode", EXHAUSTED_TEXT), OpenResult({})))
        self.assertTrue(result.ok)
        self.assertEqual(result.trail[0]["cooldown_error"], "request_failed")


class CanaryTests(unittest.TestCase):
    def test_openfailed_text_never_appears_in_str_repr_args_or_traceback(self):
        err = OpenFailed("opencode", CANARY)
        self.assertNotIn(CANARY, str(err))
        self.assertNotIn(CANARY, repr(err))
        self.assertNotIn(CANARY, repr(err.args))
        try:
            raise err
        except OpenFailed:
            formatted = traceback.format_exc()
        self.assertNotIn(CANARY, formatted)

    def test_result_handle_and_logs_never_contain_canary(self):
        records: list[str] = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        handler = Capture(level=logging.DEBUG)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            client = FakeClient([resolved("A", model="ma", env={"OPENCODE_API_KEY": CANARY}),
                                 resolved("B", env={"OPENCODE_API_KEY": CANARY})])
            opener = Opener(OpenFailed("opencode", "Free usage exceeded " + CANARY),
                            OpenResult({"pid": 1}))
            result = run(client, opener)
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        self.assertTrue(result.ok)
        self.assertNotIn(CANARY, repr(result))
        self.assertNotIn(CANARY, str(result))
        self.assertNotIn(CANARY, repr(result.trail))
        self.assertNotIn(CANARY, repr(result.selected))
        self.assertTrue(all(CANARY not in line for line in records))
        handle = opener.calls[0]
        self.assertNotIn(CANARY, repr(handle))
        self.assertNotIn(CANARY, str(handle))
        for action in (lambda: json.dumps(handle), lambda: pickle.dumps(handle),
                       lambda: copy.copy(handle), lambda: copy.deepcopy(handle)):
            with self.assertRaises(TypeError) as ctx:
                action()
            self.assertNotIn(CANARY, str(ctx.exception))

    def test_unknown_exception_text_is_not_kept(self):
        for exc in (RuntimeError(CANARY), TypeError(CANARY)):
            with self.subTest(exc=type(exc).__name__):
                client = FakeClient([resolved("A"), resolved("B")])
                result = run(client, Opener(exc, OpenResult({})))
                self.assertTrue(result.ok)
                self.assertNotIn(CANARY, repr(result))
                self.assertEqual(result.trail[0]["exception"], type(exc).__name__)

    def test_stop_result_after_unknown_does_not_carry_exception_text(self):
        client = FakeClient([resolved("A"), conflict("no_candidate")])
        result = run(client, Opener(RuntimeError(CANARY)))
        self.assertEqual(result.error, "exhausted_chain")
        self.assertEqual(result.gateway_error, "no_candidate")
        self.assertNotIn(CANARY, repr(result))


# --- A-11：in-process lgwd＋假政策（與 codex-subscription C-11a／b 同一套出廠政策） ---

IMPL_CODEX_THEN_OLLAMA = [
    {"agent": "codex", "subscription": "chatgpt-personal", "model": "gpt-6.1-terra",
     "effort": "medium", "tier": "low", "family": "openai"},
    {"agent": "opencode", "subscription": "ollama-cloud", "model": "deepseek-v4.1-flash",
     "effort": "max", "tier": "low", "family": "deepseek"},
]


class _Gate:
    def __init__(self, mode, entry):
        self.mode = mode
        self._entry = entry

    def authenticate(self, **kwargs):
        return auth.passed("test", self._entry)


class _AuthLog:
    def record(self, **kwargs):
        pass


class ChainIntegrationTests(unittest.TestCase):
    """A-11：codex（chatgpt-personal）整把冷卻後，同角色下一管接手。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        keys = self.root / "keys.env"
        keys.write_text(key_text(KEY_CANARY), encoding="utf-8")
        self.keys_path = keys
        self._servers = []

    def _service(self, impl_slots):
        obj = json.loads(ROTATION.read_text(encoding="utf-8"))
        obj["roles"]["impl"] = impl_slots
        rotation = self.root / "role-rotation.json"
        rotation.write_text(json.dumps(obj), encoding="utf-8")
        policy = load_policy(str(POLICY))
        table = load_valid(rotation, policy)
        assert table is not None
        service = RegistryService(str(self.root / "db"), policy, KeyStore(str(self.keys_path)),
                                  FakeClock(NOW), roles_provider=lambda: table)
        self.addCleanup(service.close)
        return service

    def _client(self, service, gate=None):
        server = make_api_server(service, "127.0.0.1", 0, gate=gate, auth_log=_AuthLog())
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join()

        self.addCleanup(stop)
        return Client("http://127.0.0.1:{0}".format(server.server_address[1]), timeout=5)

    def _cool_codex(self, service):
        service.register_cooldown("chatgpt-personal", {"until": "2026-12-05T12:30:00Z"})

    def test_a11_cooled_codex_next_slot_opened_exactly_once(self):
        service = self._service(IMPL_CODEX_THEN_OLLAMA)
        self._cool_codex(service)
        client = self._client(service)
        opener = Opener(OpenResult({"started": True}))
        result = run(client, opener, data="public")
        self.assertTrue(result.ok, result)
        self.assertEqual(result.selected["subscription"], "ollama-cloud")
        self.assertEqual(result.attempts, 1)
        self.assertEqual([h.subscription for h in opener.calls], ["ollama-cloud"])
        self.assertTrue(any(s["reason"] == "subscription_cooling"
                            and s["subscription"] == "chatgpt-personal"
                            for s in result.skipped), result.skipped)

    def test_a11_no_next_slot_is_409_and_opener_not_called(self):
        service = self._service(IMPL_CODEX_THEN_OLLAMA[:1])
        self._cool_codex(service)
        client = self._client(service)
        opener = Opener()
        result = run(client, opener, data="public")
        self.assertEqual(result.error, "exhausted_chain")
        self.assertEqual(result.gateway_error, "cooling")
        self.assertEqual(result.until, "2026-12-05T12:30:00Z")
        self.assertEqual(opener.calls, [])

    def test_a11_next_slot_forbidden_by_authz_is_policy_rejected_without_open(self):
        service = self._service(IMPL_CODEX_THEN_OLLAMA)
        self._cool_codex(service)
        # 下一管是 opencode；主體只授權 codex → 403
        entry = PrincipalEntry(frozenset({"resolve"}), ("codex",), {"impl": ("codex",)})
        client = self._client(service, gate=_Gate("enforce", entry))
        opener = Opener()
        result = run(client, opener, data="public")
        self.assertEqual(result.error, "policy_rejected")
        self.assertEqual(opener.calls, [])

    def test_a11_next_slot_authorized_under_enforce_opens_next(self):
        service = self._service(IMPL_CODEX_THEN_OLLAMA)
        self._cool_codex(service)
        entry = PrincipalEntry(frozenset({"resolve"}), ("opencode",), {"impl": ("opencode",)})
        client = self._client(service, gate=_Gate("enforce", entry))
        opener = Opener(OpenResult({}))
        result = run(client, opener, data="public")
        self.assertTrue(result.ok, result)
        self.assertEqual([h.subscription for h in opener.calls], ["ollama-cloud"])


class ClockAndArgumentHardeningTests(unittest.TestCase):
    def test_naive_now_fn_rejected_before_any_network_call(self):
        client = FakeClient([])
        opener = Opener()
        with self.assertRaises(TypeError):
            run(client, opener, now_fn=lambda: datetime(2026, 12, 5, 12, 0, 0))
        self.assertEqual(client.resolve_calls, [])
        self.assertEqual(opener.calls, [])

    def test_now_fn_raising_or_non_datetime_rejected_before_any_network_call(self):
        def boom():
            raise RuntimeError(CANARY)

        for bad in (boom, lambda: "2026-12-05", lambda: None):
            with self.subTest(now_fn=bad):
                client = FakeClient([])
                opener = Opener()
                with self.assertRaises(TypeError) as ctx:
                    run(client, opener, now_fn=bad)
                self.assertNotIn(CANARY, repr(ctx.exception))
                self.assertEqual(client.resolve_calls, [])
                self.assertEqual(opener.calls, [])

    def test_exclude_as_str_or_bytes_rejected_before_any_network_call(self):
        for bad in ("A", b"A"):
            with self.subTest(exclude=bad):
                client = FakeClient([])
                with self.assertRaises(TypeError):
                    run(client, Opener(), exclude=bad)
                self.assertEqual(client.resolve_calls, [])

    def test_trail_at_is_request_time_in_utc_from_injected_clock(self):
        local = timezone(timedelta(hours=8))
        moment = datetime(2026, 12, 5, 17, 30, 0, tzinfo=local)  # 即 UTC 09:30
        client = FakeClient([resolved("A"), resolved("B")])
        result = run(client, Opener(OpenFailed("opencode", NORMAL_TEXT), OpenResult({})),
                     now_fn=lambda: moment)
        self.assertTrue(result.ok)
        self.assertEqual(result.trail[0]["at"], "2026-12-05T09:30:00Z")

    def test_malformed_gateway_error_is_dropped(self):
        for bad in ("Cooling", "x" * 41, "cooling\n", "no-candidate", "", None):
            with self.subTest(gateway_error=bad):
                client = FakeClient([conflict(bad)])
                opener = Opener()
                result = run(client, opener)
                self.assertEqual(result.error, "exhausted_chain")
                self.assertIsNone(result.gateway_error)
                self.assertEqual(opener.calls, [])

    def test_max_attempts_one_with_successful_open_is_not_reported_as_max_attempts(self):
        client = FakeClient([resolved("A")])
        result = run(client, Opener(OpenResult({"pid": 1})), max_attempts=1)
        self.assertTrue(result.ok)
        self.assertIsNone(result.error)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(client.resolve_calls), 1)


class ClassifyAndRegisterFailureTests(unittest.TestCase):
    def test_classify_raising_with_canary_is_unknown_and_keeps_trying(self):
        client = FakeClient([resolved("A", model="ma"), resolved("B")])
        opener = Opener(OpenFailed("opencode", EXHAUSTED_TEXT), OpenResult({}))
        with mock.patch("lgw.fallback.classify", side_effect=RuntimeError(CANARY)):
            result = run(client, opener)
        self.assertTrue(result.ok)
        self.assertEqual(result.selected["subscription"], "B")
        self.assertEqual(client.resolve_calls[1]["exclude"], ["A"])
        self.assertEqual(result.trail[0]["kind"], "unknown")
        self.assertEqual(result.trail[0]["exception"], "RuntimeError")
        self.assertFalse(result.trail[0]["registered"])
        self.assertEqual(client.cooldown_calls, [])
        self.assertNotIn(CANARY, repr(result))
        self.assertNotIn(CANARY, repr(result.trail))

    def test_register_raising_with_canary_is_unknown_not_registered_and_keeps_trying(self):
        client = FakeClient([resolved("A", model="ma"), resolved("B")])
        opener = Opener(OpenFailed("opencode", EXHAUSTED_TEXT), OpenResult({}))
        throttler = mock.Mock()
        throttler.register.side_effect = RuntimeError(CANARY)
        result = run(client, opener, throttler=throttler)
        self.assertTrue(result.ok)
        self.assertEqual(throttler.register.call_count, 1)
        self.assertEqual(result.trail[0]["kind"], "unknown")
        self.assertEqual(result.trail[0]["exception"], "RuntimeError")
        self.assertFalse(result.trail[0]["registered"])
        self.assertEqual(client.resolve_calls[1]["exclude"], ["A"])
        self.assertNotIn(CANARY, repr(result))


if __name__ == "__main__":
    unittest.main()
