"""可用性讀取投影（#419 批 1，C-1～C-8）：假時鐘、真 RegistryService、無上游呼叫。

C-1 窗口／快照優先、C-2 冷卻推算與過期 false、C-3 有效 true 與整管冷卻、C-4 不輸出的管、
C-7 對外欄位與 CLI；C-5／C-6 見 test_availability_checker.py 與 test_availability_socket.py，
C-8 的 socket 失敗見 test_availability_socket.py。
"""
import datetime as dt
import json
from unittest.mock import Mock

import pytest

from lgwd.clock import to_rfc3339
from lgwd.policy import PolicyError, SubscriptionPolicy, _parse_subscription
from lgwd.registry import (
    STALE_FALSE_MAX_AGE,
    _FAILURE_REASONS,
    _LEGACY_SPECIAL_REASONS,
)
from tests.test_registry import RegistryCase

REQUIRED_KEYS = {"id", "available", "checked_at", "source"}


def test_subscription_policy_rejects_unknown_and_bad_enabled():
    spec = {"priority": 1, "agents": ["opencode"], "models": {"allow": ["*"]}}
    assert _parse_subscription("ollama-cloud", spec).availability_enabled is True
    assert not _parse_subscription("ollama-cloud", {**spec, "availability_enabled": False}).availability_enabled
    with pytest.raises(PolicyError):
        _parse_subscription("ollama-cloud", {**spec, "availability_enabled": 0})
    with pytest.raises(PolicyError):
        _parse_subscription("ollama-cloud", {**spec, "unexpected": 1})


class AvailabilityCase(RegistryCase):
    """讀取投影的測試底座：用出廠政策，驗證 C-1～C-3。"""

    def setUp(self):
        super().setUp()

    def rows(self):
        return {x["id"]: x for x in self.service.availability()["items"]}

    def row(self, name="ollama-cloud"):
        return self.rows()[name]

    def snapshot(self, name, offset, source="api", available=1, reason=None, cooldown=None):
        stamp = to_rfc3339(self.clock.now() + dt.timedelta(seconds=offset))
        with self.service._store.txn() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO availability_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                (name, available, stamp, source, reason, cooldown),
            )

    def raw_snapshot(self, name, checked_at, available=1, reason=None, cooldown=None,
                     source="api"):
        with self.service._store.txn() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO availability_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                (name, available, checked_at, source, reason, cooldown),
            )

    def iso(self, offset):
        return to_rfc3339(self.clock.now() + dt.timedelta(seconds=offset))

    def whole_cooldown(self, name="ollama-cloud", offset=300):
        self.service.register_cooldown(name, {"until": self.iso(offset)})

    def model_cooldown(self, name="ollama-cloud", model="beam-free", offset=300):
        self.service.register_cooldown(name, {"until": self.iso(offset), "model": model})

    def clear_cooldowns(self, name="ollama-cloud"):
        with self.service._store.txn() as cur:
            cur.execute("DELETE FROM cooldowns WHERE subscription = ?", (name,))
            cur.execute("DELETE FROM model_cooldowns WHERE subscription = ?", (name,))


class C1SnapshotPriorityTests(AvailabilityCase):
    def test_window_boundaries_and_original_fields(self):
        for offset in (-3600, -1, 0, 60):
            with self.subTest(offset=offset):
                self.snapshot("ollama-cloud", offset)
                item = self.row()
                assert item["available"] is True
                assert item["checked_at"] == self.iso(offset)
                assert item["source"] == "api"
                assert "reason" not in item
        for offset in (-3601, 61):
            with self.subTest(offset=offset):
                self.snapshot("ollama-cloud", offset)
                item = self.row()
                # 無有效快照且無冷卻 → 推算 true；但 checked_at／source 必須是推算列。
                assert item["checked_at"] is None
                assert item["source"] == "cooldown"
                assert item["available"] is True
                assert "reason" not in item

    def test_clock_rollback_past_future_window(self):
        self.raw_snapshot("ollama-cloud", self.iso(0))
        self.clock.advance(seconds=-61)  # checked_at 變成 now+61s，超出 +60s 窗口
        assert self.row()["source"] == "cooldown"

    def test_failure_reasons_and_unknown_mapping(self):
        for reason in sorted(_FAILURE_REASONS):
            with self.subTest(reason=reason):
                self.snapshot("ollama-cloud", 0, available=0, reason=reason)
                item = self.row()
                assert item["available"] is False
                assert item["reason"] == reason
                assert item["checked_at"] == self.iso(0)
                assert item["source"] == "api"
        self.snapshot("ollama-cloud", 0, available=0, reason="secret-xyz")
        assert self.row()["reason"] == "unknown"

    def test_success_omits_reason_and_manual_false_keeps_none(self):
        self.snapshot("ollama-cloud", 0, available=1, reason=None)
        assert "reason" not in self.row()
        self.snapshot("opencode-zen", 0, source="manual", available=0, reason=None)
        zen = self.row("opencode-zen")
        assert zen["available"] is False
        assert "reason" not in zen
        assert zen["checked_at"] == self.iso(0)
        assert zen["source"] == "manual"

    def test_zen_manual_never_expires(self):
        self.snapshot("opencode-zen", -100000, source="manual", available=1)
        zen = self.row("opencode-zen")
        assert zen["available"] is True
        assert zen["checked_at"] == self.iso(-100000)
        assert zen["source"] == "manual"
        assert "cooldown_until" not in zen

    def test_bad_checked_at_is_projected(self):
        self.raw_snapshot("ollama-cloud", "not-a-date", available=0, reason="auth")
        item = self.row()
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"
        assert item["available"] is True
        assert "reason" not in item


class C2CooldownProjectionTests(AvailabilityCase):
    def test_stale_false_without_until_keeps_false_within_24h(self):
        self.snapshot("ollama-cloud", -(STALE_FALSE_MAX_AGE - 100), available=0, reason="auth")
        item = self.row()
        assert item["available"] is False
        assert item["reason"] == "auth"
        assert item["checked_at"] == self.iso(-(STALE_FALSE_MAX_AGE - 100))
        assert item["source"] == "api"

    def test_stale_false_without_until_projects_after_24h(self):
        for offset in (-STALE_FALSE_MAX_AGE, -(STALE_FALSE_MAX_AGE + 1)):
            with self.subTest(offset=offset):
                self.snapshot("ollama-cloud", offset, available=0, reason="network")
                item = self.row()
                assert item["available"] is True
                assert item["checked_at"] is None
                assert item["source"] == "cooldown"
                assert "reason" not in item

    def test_stale_false_with_future_until_waits_then_projects(self):
        self.snapshot("ollama-cloud", -7200, available=0, reason="timeout",
                      cooldown=self.iso(300))
        assert self.row()["available"] is False
        self.clock.advance(seconds=301)
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"

    def test_stale_false_with_expired_until_projects_without_24h_extension(self):
        self.snapshot("ollama-cloud", -7200, available=0, reason="parse",
                      cooldown=self.iso(-10))
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"

    def test_stale_false_with_whole_cooldown_keeps_false_until_expiry(self):
        self.snapshot("ollama-cloud", -7200, available=0, reason="auth")
        self.whole_cooldown(offset=600)
        assert self.row()["available"] is False
        # 整管冷卻到期後仍受「無 until 的 24 小時上限」保護，不會立刻翻 true。
        self.clock.advance(seconds=601)
        assert self.row()["available"] is False
        # checked_at + 24h 過後才轉推算（此時無冷卻 → true）。
        self.clock.advance(seconds=STALE_FALSE_MAX_AGE - 7200 - 601 + 1)
        assert self.row()["available"] is True

    def test_stale_false_expired_until_with_whole_cooldown_keeps_false_row(self):
        # 低-1：過期 false 帶已過期 until，但整管冷卻未到期 → 仍保留原列（不是推算列）。
        self.snapshot("ollama-cloud", -7200, available=0, reason="auth", cooldown=self.iso(-10))
        self.whole_cooldown(offset=600)
        item = self.row()
        assert item["available"] is False
        assert item["reason"] == "auth"
        assert item["checked_at"] == self.iso(-7200)
        assert item["source"] == "api"
        self.clock.advance(seconds=601)
        item = self.row()
        assert item["available"] is True
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"

    def test_stale_false_without_until_boundary_is_strictly_within_24h(self):
        # 低-3：checked_at + 24 小時 > now 才保持 false；恰等於 now 即轉推算（設計「滿 24 小時」）。
        self.snapshot("ollama-cloud", -(STALE_FALSE_MAX_AGE - 1), available=0, reason="auth")
        assert self.row()["available"] is False
        self.clock.advance(seconds=1)
        item = self.row()
        assert item["available"] is True
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"

    def test_stale_false_reason_outside_whitelist_becomes_unknown(self):
        # 中-3：過期 false 分支的 reason 也必須過白名單，秘密字串不外露。
        for cooldown in (None, self.iso(300)):
            with self.subTest(cooldown=cooldown):
                self.snapshot("ollama-cloud", -7200, available=0, reason="secret-xyz",
                              cooldown=cooldown)
                item = self.row()
                assert item["available"] is False
                assert item["reason"] == "unknown"
                assert item["checked_at"] == self.iso(-7200)
                assert item["source"] == "api"
                assert "secret-xyz" not in json.dumps(item)

    def test_stale_true_with_snapshot_until(self):
        for offset, expected in ((200, False), (-10, True), (0, True)):
            with self.subTest(until_offset=offset):
                self.snapshot("ollama-cloud", -7200, available=1,
                              cooldown=self.iso(offset))
                item = self.row()
                assert item["available"] is expected
                assert item["checked_at"] is None
                assert item["source"] == "cooldown"

    def test_stale_true_with_invalid_until_is_projected(self):
        self.snapshot("ollama-cloud", -7200, available=1, cooldown="invalid")
        item = self.row()
        assert item["available"] is True
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"

    def test_legacy_special_rows_are_projected(self):
        for reason in sorted(_LEGACY_SPECIAL_REASONS):
            with self.subTest(reason=reason):
                self.snapshot("ollama-cloud", 0, available=0, reason=reason)
                item = self.row()
                assert item["available"] is True
                assert item["checked_at"] is None
                assert item["source"] == "cooldown"
                assert "reason" not in item
        self.whole_cooldown(offset=300)
        self.snapshot("ollama-cloud", 0, available=0, reason="disabled")
        item = self.row()
        assert item["available"] is False
        assert item["source"] == "cooldown"

    def test_projection_without_snapshot_and_max_cooldown(self):
        self.whole_cooldown(offset=300)
        self.model_cooldown(offset=400)
        item = self.row()
        assert item["available"] is False
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"
        assert item["cooldown_until"] == self.iso(400)

    def test_model_cooldown_alone_does_not_flip_available(self):
        self.model_cooldown(offset=400)
        item = self.row()
        assert item["available"] is True
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"
        assert item["cooldown_until"] == self.iso(400)

    def test_cooldown_until_is_max_of_snapshot_whole_and_model(self):
        self.snapshot("ollama-cloud", 0, available=1, cooldown=self.iso(200))
        self.whole_cooldown(offset=300)
        self.model_cooldown(offset=400)
        item = self.row()
        assert item["available"] is False  # C-3：整管冷卻仍會覆蓋有效 true
        assert "reason" not in item
        assert item["cooldown_until"] == self.iso(400)

    def test_snapshot_until_is_max_when_it_is_largest(self):
        # 中-2：snapshot until 當最大值時 cooldown_until 必須取它（只比 whole／model 會漏掉）。
        cases = (
            ("over_whole", 500, 300, None),
            ("over_model", 500, None, 400),
            ("over_both", 500, 300, 400),
        )
        for label, snap, whole, model in cases:
            with self.subTest(label):
                self.clear_cooldowns()
                self.snapshot("ollama-cloud", 0, available=0, reason="rate_limit",
                              cooldown=self.iso(snap))
                if whole is not None:
                    self.whole_cooldown(offset=whole)
                if model is not None:
                    self.model_cooldown(offset=model)
                item = self.row()
                assert item["available"] is False
                assert item["reason"] == "rate_limit"
                assert item["cooldown_until"] == self.iso(snap)

    def test_zen_without_manual_uses_projection(self):
        self.whole_cooldown("opencode-zen", offset=300)
        zen = self.row("opencode-zen")
        assert zen["available"] is False
        assert zen["checked_at"] is None
        assert zen["source"] == "cooldown"
        assert zen["cooldown_until"] == self.iso(300)


class C2aValidRowsIgnoreExpiredUntilTests(AvailabilityCase):
    def test_valid_true_with_expired_equal_or_bad_until_keeps_value(self):
        # 中-1（C-2a）：有效 true 的過期／等於 now／壞格式 until 不翻轉，且不輸出 cooldown_until。
        for raw in (self.iso(-10), self.iso(0), "invalid"):
            with self.subTest(until=raw):
                self.snapshot("ollama-cloud", 0, available=1, cooldown=raw)
                item = self.row()
                assert item["available"] is True
                assert item["checked_at"] == self.iso(0)
                assert item["source"] == "api"
                assert "reason" not in item
                assert "cooldown_until" not in item

    def test_valid_false_with_expired_equal_or_bad_until_keeps_value(self):
        for raw in (self.iso(-10), self.iso(0), "invalid"):
            with self.subTest(until=raw):
                self.snapshot("ollama-cloud", 0, available=0, reason="rate_limit", cooldown=raw)
                item = self.row()
                assert item["available"] is False
                assert item["reason"] == "rate_limit"
                assert item["checked_at"] == self.iso(0)
                assert item["source"] == "api"
                assert "cooldown_until" not in item


class C3ValidTrueWithNewCooldownTests(AvailabilityCase):
    def test_valid_true_with_unexpired_whole_cooldown_becomes_false(self):
        self.snapshot("ollama-cloud", 0, available=1)
        self.whole_cooldown(offset=300)
        item = self.row()
        assert item["available"] is False
        assert "reason" not in item
        assert item["checked_at"] == self.iso(0)
        assert item["source"] == "api"
        assert item["cooldown_until"] == self.iso(300)

    def test_expired_or_cleared_cooldown_keeps_true(self):
        self.snapshot("ollama-cloud", 0, available=1)
        self.whole_cooldown(offset=300)
        self.clock.advance(seconds=301)
        assert self.row()["available"] is True
        self.snapshot("ollama-cloud", 0, available=1)
        self.whole_cooldown(offset=300)
        self.clear_cooldowns()
        assert self.row()["available"] is True

    def test_model_cooldown_does_not_override_valid_true(self):
        self.snapshot("ollama-cloud", 0, available=1)
        self.model_cooldown(offset=400)
        item = self.row()
        assert item["available"] is True
        assert item["cooldown_until"] == self.iso(400)

    def test_valid_false_unchanged(self):
        self.snapshot("ollama-cloud", 0, available=0, reason="rate_limit")
        self.whole_cooldown(offset=300)
        item = self.row()
        assert item["available"] is False
        assert item["reason"] == "rate_limit"
        assert item["checked_at"] == self.iso(0)

    def test_zen_manual_not_overridden_and_no_cooldown_until(self):
        self.snapshot("opencode-zen", 0, source="manual", available=1)
        self.whole_cooldown("opencode-zen", offset=300)
        zen = self.row("opencode-zen")
        assert zen["available"] is True
        assert zen["checked_at"] == self.iso(0)
        assert "cooldown_until" not in zen


class C4HiddenSubscriptionsTests(RegistryCase):
    def test_factory_policy_has_no_removed_subscriptions(self):
        # 用出廠政策：#443 後不再有已移除的兩管，其餘訂閱都列出。
        ids = {item["id"] for item in self.service.availability()["items"]}
        assert "opencode-go" not in ids
        assert "openrouter" not in ids
        assert "opencode-zen" in ids
        assert "ollama-cloud" in ids

    def test_出廠claude_company不列入availability(self):
        # #464：claude-company 在出廠政策（availability_enabled 關）：list 看得到，availability 不列
        ids = {item["id"] for item in self.service.availability()["items"]}
        assert "claude-company" not in ids
        assert "claude-personal" in ids
        listed = {x["id"] for x in self.service.list_subscriptions()["subscriptions"]}
        assert "claude-company" in listed

    def test_db_rows_of_removed_subscriptions_are_ignored(self):
        # DB 有已移除兩管的舊快照與冷卻列時，availability 不報錯也不列出。
        snapshot = to_rfc3339(self.clock.now())
        for name in ("openrouter", "opencode-go"):
            with self.service._store.txn() as cur:
                cur.execute(
                    "INSERT OR REPLACE INTO availability_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                    (name, 1, snapshot, "api", None, None),
                )
                cur.execute(
                    "INSERT OR REPLACE INTO cooldowns VALUES (?, ?)",
                    (name, to_rfc3339(self.clock.now() + dt.timedelta(seconds=300))),
                )
        ids = {item["id"] for item in self.service.availability()["items"]}
        assert "openrouter" not in ids and "opencode-go" not in ids
        # 其他端點也不受舊列影響。
        self.assertIn("ollama-cloud", {x["id"] for x in self.service.list_subscriptions()["subscriptions"]})
        assert self.service.list_usage_summary()["schema"] == 1

    def test_custom_policy_hidden_subs_are_not_listed(self):
        self.policy.subscriptions["groq"] = SubscriptionPolicy(
            name="groq", priority=12, agents=("opencode",), models_allow=("*",),
            models_default="m", privacy="public", availability_enabled=False)
        self.policy.subscriptions["claude-company"] = SubscriptionPolicy(
            name="claude-company", priority=5, agents=("claude-code",), models_allow=("*",),
            models_default=None, privacy="real", availability_enabled=False)
        ids = {item["id"] for item in self.service.availability()["items"]}
        assert "groq" not in ids and "claude-company" not in ids

    def test_hidden_does_not_change_list_or_resolve(self):
        self.policy.subscriptions["groq"] = SubscriptionPolicy(
            name="groq", priority=12, agents=("opencode",), models_allow=("*",),
            models_default="m", privacy="public", availability_enabled=False)
        listed = {item["id"] for item in self.service.list_subscriptions()["subscriptions"]}
        assert "groq" in listed
        resolved = self.service.resolve("opencode", "groq")
        assert resolved["meta"]["subscription"] == "groq"


class C7ShapeTests(AvailabilityCase):
    def test_every_item_has_required_keys_and_no_legacy_reason(self):
        self.snapshot("ollama-cloud", 0, available=0, reason="auth")
        self.snapshot("opencode-zen", -100000, source="manual", available=1)
        self.whole_cooldown("ollama-cloud", offset=300)
        payload = self.service.availability()
        assert payload["schema"] == 1
        for item in payload["items"]:
            assert REQUIRED_KEYS <= set(item)
            assert isinstance(item["available"], bool)
            assert item["source"] in ("api", "probe", "manual", "cooldown", "usage")
            if "reason" in item:
                assert item["reason"] in _FAILURE_REASONS
                assert item["reason"] not in _LEGACY_SPECIAL_REASONS

    def test_empty_rows_are_optimistic_projection(self):
        self.service._usage = Mock()
        payload = self.service.availability()
        for item in payload["items"]:
            assert item["available"] is True
            assert item["checked_at"] is None
            assert item["source"] == "cooldown"
            assert "reason" not in item
        # #441：只讀快取（cached_usage）；不得走會觸發背景取用量的 usage_for。
        self.service._usage.cached_usage.assert_called()
        self.service._usage.usage_for.assert_not_called()
        # 除了 cached_usage，其他 usage 方法一律不准碰（保留原斷言的強度）。
        self.assertEqual(
            [c for c in self.service._usage.method_calls if c[0] != "cached_usage"], [])

    def test_cli_and_client_pass_through_projection(self):
        from lgw.client import Client, Result
        from lgwctl.usage import run_availability
        self.snapshot("ollama-cloud", -7200, available=1)
        self.whole_cooldown(offset=300)
        payload = self.service.availability()
        client = Client("http://127.0.0.1:1")
        client._send = Mock(return_value=Result(ok=True, status=200, data=payload))
        assert client.availability().ok
        client._send.assert_called_once_with("GET", "/v1/availability", None)
        output = []
        assert run_availability(Mock(), client=client, out=output.append) == 0
        assert json.loads(output[0]) == payload
        item = {x["id"]: x for x in json.loads(output[0])["items"]}["ollama-cloud"]
        assert item["available"] is False
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"
        assert "reason" not in item


def test_old_database_creates_snapshot_table(tmp_path):
    import sqlite3
    from lgwd.store import Store
    path = str(tmp_path / 'old.db')
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE cooldowns (subscription TEXT PRIMARY KEY, until TEXT NOT NULL)')
        conn.execute("INSERT INTO cooldowns VALUES ('ollama-cloud', '2030-01-01T00:00:00Z')")
    store = Store(path)
    with store.txn() as cur:
        assert cur.execute('SELECT count(*) FROM availability_snapshots').fetchone()[0] == 0
        assert store.cooldown_get(cur, 'ollama-cloud')['until'] == '2030-01-01T00:00:00Z'
    store.close()
