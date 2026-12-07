"""可用性投影納入 usage 耗盡（#441；C-9）：假時鐘、真 RegistryService、假 fetcher、無上游呼叫。

`/v1/availability` 只讀 usage 快取（`UsageService.cached_usage`），不觸發取用量；
規則沿用 `exhausted_until`／`available_again_at`：`remaining_percent ≤ 0` 且
`resets_at > now` 的窗口才算耗盡，`cooldown_until` 取整管／snapshot／耗盡的最晚者。
對外欄位不增不改（id／available／checked_at／source／reason／cooldown_until）。

依本人 12-07 裁定（#441 範圍修訂），openrouter／opencode-go 仍不進 availability；
這裡用有取用量實作、且會列出的 ollama-cloud 驗證投影。
"""
import datetime as dt

from lgwd.clock import to_rfc3339
from lgwd.registry import STALE_FALSE_MAX_AGE
from lgwd.usage import FetchResult, UsageService, failure
from tests.test_registry import RegistryCase
from tests.usage_fakes import FakeFetcher

SUB = "ollama-cloud"


class UsageAvailabilityCase(RegistryCase):
    """出廠政策＋可注入 usage 快取的底座（ollama-cloud 是列出的取用量管）。"""

    def rows(self):
        return {x["id"]: x for x in self.service.availability()["items"]}

    def row(self, name=SUB):
        return self.rows()[name]

    def snapshot(self, name, offset, source="api", available=1, reason=None, cooldown=None):
        stamp = to_rfc3339(self.clock.now() + dt.timedelta(seconds=offset))
        with self.service._store.txn() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO availability_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                (name, available, stamp, source, reason, cooldown),
            )

    def iso(self, offset):
        return to_rfc3339(self.clock.now() + dt.timedelta(seconds=offset))

    def whole_cooldown(self, name=SUB, offset=300):
        self.service.register_cooldown(name, {"until": self.iso(offset)})

    def windows(self, session=(0.0, 3600), weekly=(50.0, 86400)):
        """組窗口：`session`／`weekly` 是 `(remaining_percent, resets_at 相對秒數)` 或 None。"""
        now = self.clock.now()

        def build(spec):
            if spec is None:
                return None
            pct, offset = spec
            return (pct, now + dt.timedelta(seconds=offset))

        return {"session": build(session), "weekly": build(weekly)}

    def install_usage(self, windows, *, outcome=None, fetcher=None):
        """換一個假 fetcher 並跑一次取用量把快取填好（這是 list／resolve 的路徑）。"""
        self.fetcher = fetcher or FakeFetcher(base=self.clock.now())
        self.fetcher.outcome = outcome if outcome is not None else FetchResult(windows=windows)
        self.usage = UsageService(
            self.clock, fetchers={SUB: self.fetcher},
            key_of=lambda name: "fake-key", deployed=lambda name: True)
        self.service._usage = self.usage
        self.usage.usage_for(SUB, self.clock.now())
        assert self.usage.wait_idle()
        return self.fetcher

    # --- C-9 檢查 ---
    def test_exhausted_session_makes_usage_projection_false(self):
        fetcher = self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["checked_at"] is None
        assert item["source"] == "usage"
        assert item["cooldown_until"] == self.iso(3600)
        # 讀取投影不再觸發第二次取用量（availability 不碰上游）。
        assert fetcher.calls == 1

    def test_exhausted_weekly_window_is_also_detected(self):
        self.install_usage(self.windows(session=(60.0, 1800), weekly=(0.2, 86400)))
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"
        assert "cooldown_until" not in item

        self.install_usage(self.windows(session=(60.0, 1800), weekly=(0.0, 86400)))
        item = self.row()
        assert item["available"] is False
        assert item["source"] == "usage"
        assert item["cooldown_until"] == self.iso(86400)

    def test_exhausted_uses_latest_resets_of_all_exhausted_windows(self):
        self.install_usage(self.windows(session=(0.0, 600), weekly=(0.0, 7200)))
        assert self.row()["cooldown_until"] == self.iso(7200)

    def test_exhaustion_expired_returns_to_projection(self):
        self.install_usage(self.windows(session=(0.0, 600)))
        assert self.row()["available"] is False
        self.clock.advance(seconds=601)
        item = self.row()
        assert item["available"] is True
        assert item["checked_at"] is None
        assert item["source"] == "cooldown"
        assert "cooldown_until" not in item

    def test_resets_at_equal_now_is_not_exhaustion(self):
        self.install_usage(self.windows(session=(0.0, 0)))
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"

    def test_unknown_usage_does_not_downgrade(self):
        # fetch 失敗：status=unknown，快取沒有窗口 → fail-open，不降級。
        self.install_usage(None, outcome=failure("upstream_error"))
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"

    def test_never_fetched_usage_does_not_downgrade(self):
        fetcher = FakeFetcher(base=self.clock.now())
        self.usage = UsageService(
            self.clock, fetchers={SUB: fetcher},
            key_of=lambda name: "fake-key", deployed=lambda name: True)
        self.service._usage = self.usage
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"
        # 沒查過用量就沒有快取；availability 不得為了補資料去觸發。
        assert fetcher.calls == 0
        # 沒有取用量實作（not_applicable）的列出管也不降級。
        assert self.row("opencode-zen")["available"] is True

    def test_cooldown_until_is_max_of_whole_cooldown_and_exhaustion(self):
        self.install_usage(self.windows(session=(0.0, 600)))
        self.whole_cooldown(offset=300)
        item = self.row()
        assert item["available"] is False
        assert item["source"] == "usage"
        assert item["cooldown_until"] == self.iso(600)

        self.whole_cooldown(offset=900)
        item = self.row()
        assert item["cooldown_until"] == self.iso(900)

    def test_valid_probe_snapshot_still_wins_source_but_exhaustion_makes_false(self):
        self.snapshot(SUB, 0, source="probe", available=1)
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert "reason" not in item
        assert item["checked_at"] == self.iso(0)
        assert item["source"] == "probe"
        assert item["cooldown_until"] == self.iso(3600)

    def test_valid_false_snapshot_keeps_reason_with_exhaustion(self):
        self.snapshot(SUB, 0, source="api", available=0, reason="auth")
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["reason"] == "auth"
        assert item["source"] == "api"
        assert item["cooldown_until"] == self.iso(3600)

    def test_stale_true_row_projects_usage(self):
        self.snapshot(SUB, -7200, source="api", available=1)
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["source"] == "usage"
        assert item["checked_at"] is None
        assert item["cooldown_until"] == self.iso(3600)

    def test_usage_source_only_when_no_valid_snapshot(self):
        # 有效 true 快照：source 取快照；快照過期：source 改成 usage。
        self.snapshot(SUB, 0, source="api", available=1)
        self.install_usage(self.windows(session=(0.0, 3600)))
        assert self.row()["source"] == "api"
        self.snapshot(SUB, -3700, source="api", available=1)
        assert self.row()["source"] == "usage"

    def test_hidden_subscriptions_are_not_affected_by_usage(self):
        # #443：已移除的兩管不在政策，即使有同 id 的用量資料也不會出現在 availability。
        fetcher = FakeFetcher(base=self.clock.now())
        self.fetcher = fetcher
        self.install_usage(self.windows(session=(0.0, 3600)), fetcher=fetcher)
        self.usage._fetchers["openrouter"] = fetcher
        ids = {item["id"] for item in self.service.availability()["items"]}
        assert "openrouter" not in ids
        assert "opencode-go" not in ids
        assert SUB in ids

    def test_subscriptions_available_stays_coarse_hint(self):
        # `/v1/subscriptions` 不改（粗提示），權威可用性看 `/v1/availability`。
        self.install_usage(self.windows(session=(0.0, 3600)))
        listed = {x["id"]: x for x in self.service.list_subscriptions()["subscriptions"]}
        assert listed[SUB]["available"] is True
        assert listed[SUB]["available_again_at"] == self.iso(3600)
        assert self.row()["available"] is False

    def test_disabled_usage_fetch_does_not_downgrade(self):
        fetcher = FakeFetcher(base=self.clock.now(), enabled=False)
        self.install_usage(self.windows(session=(0.0, 3600)), fetcher=fetcher)
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"
        # 停用時沒有快取（取用量沒跑）。
        assert fetcher.calls == 0

    def test_usage_failure_in_cached_read_is_fail_open(self):
        self.install_usage(self.windows(session=(0.0, 3600)))
        assert self.row()["available"] is False

        def boom(subscription, now=None):
            raise RuntimeError("boom")

        self.service._usage.cached_usage = boom
        item = self.row()
        assert item["available"] is True
        assert item["source"] == "cooldown"

    def test_valid_zen_manual_is_not_downgraded_by_exhaustion(self):
        # L-1（#445）：C-3 的 manual 例外同樣套用到 C-9；耗盡不降級、不加 cooldown_until。
        self.snapshot("opencode-zen", 0, source="manual", available=1)
        fetcher = FakeFetcher(base=self.clock.now())
        self.usage = UsageService(
            self.clock, fetchers={"opencode-zen": fetcher},
            key_of=lambda name: "fake-key", deployed=lambda name: True)
        self.service._usage = self.usage
        fetcher.outcome = FetchResult(windows=self.windows(session=(0.0, 3600)))
        self.usage.usage_for("opencode-zen", self.clock.now())
        assert self.usage.wait_idle()
        item = self.row("opencode-zen")
        assert item["available"] is True
        assert item["source"] == "manual"
        assert item["checked_at"] == self.iso(0)
        assert "cooldown_until" not in item

    def test_stale_real_failure_keep_branch_with_exhaustion(self):
        # L-2（#445）組合 1：C-2b keep（24 小時內）保持 false 與原 reason，
        # cooldown_until 取耗盡時刻。
        self.snapshot(SUB, -(STALE_FALSE_MAX_AGE - 100), source="api",
                      available=0, reason="auth")
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["reason"] == "auth"
        assert item["source"] == "api"
        assert item["checked_at"] == self.iso(-(STALE_FALSE_MAX_AGE - 100))
        assert item["cooldown_until"] == self.iso(3600)

    def test_stale_real_failure_projection_branch_with_exhaustion(self):
        # L-2（#445）組合 2：C-2b else（超過 24 小時）轉推算；耗盡使它 false、source=usage。
        self.snapshot(SUB, -(STALE_FALSE_MAX_AGE + 1), source="api",
                      available=0, reason="network")
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["source"] == "usage"
        assert item["checked_at"] is None
        assert "reason" not in item
        assert item["cooldown_until"] == self.iso(3600)

    def test_stale_real_failure_keep_with_snapshot_cooldown_and_exhaustion(self):
        # 中-2（#445）：C-2b keep 的 cooldown 子分支——列上有未到期的 snapshot
        # cooldown（registry.py:267 前半）時仍 keep，不轉推算；cooldown_until 取
        # snapshot 與耗盡的最大值。
        self.snapshot(SUB, -(STALE_FALSE_MAX_AGE - 100), source="api",
                      available=0, reason="network", cooldown=self.iso(7200))
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["reason"] == "network"
        assert item["source"] == "api"
        assert item["checked_at"] == self.iso(-(STALE_FALSE_MAX_AGE - 100))
        assert item["cooldown_until"] == self.iso(7200)

    def test_stale_real_failure_keep_with_whole_cooldown_and_exhaustion(self):
        # 中-2（#445）：列上的 snapshot cooldown 已過期、但整管冷卻未到期（registry.py:267
        # 後半）→ 仍 keep；cooldown_until 取整管冷卻與耗盡的最大值。
        self.snapshot(SUB, -(STALE_FALSE_MAX_AGE - 100), source="api",
                      available=0, reason="timeout", cooldown=self.iso(-50))
        self.whole_cooldown(offset=7200)
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["reason"] == "timeout"
        assert item["source"] == "api"
        assert item["checked_at"] == self.iso(-(STALE_FALSE_MAX_AGE - 100))
        assert item["cooldown_until"] == self.iso(7200)

    def test_stale_real_failure_keep_requires_unexpired_cooldown(self):
        # 中-2（#445）：snapshot cooldown 已過期、也沒有整管冷卻時兩者皆無 → 不 keep，
        # 轉 C-2c 推算（耗盡使它 false、source=usage）。
        self.snapshot(SUB, -(STALE_FALSE_MAX_AGE - 100), source="api",
                      available=0, reason="auth", cooldown=self.iso(-50))
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert item["available"] is False
        assert item["source"] == "usage"
        assert item["checked_at"] is None
        assert "reason" not in item
        assert item["cooldown_until"] == self.iso(3600)

    def test_item_shape_is_unchanged_by_usage_projection(self):
        self.install_usage(self.windows(session=(0.0, 3600)))
        item = self.row()
        assert set(item) == {"id", "available", "checked_at", "source", "cooldown_until"}
        assert isinstance(item["available"], bool)


def test_cached_usage_does_not_trigger():
    """UsageService.cached_usage 是唯讀投影，不建背景執行緒、不打 fetcher。"""
    from lgwd.clock import FakeClock

    clock = FakeClock()
    fetcher = FakeFetcher(base=clock.now())
    service = UsageService(clock, fetchers={SUB: fetcher},
                           key_of=lambda name: "fake-key", deployed=lambda name: True)
    usage = service.cached_usage(SUB, clock.now())
    assert usage["status"] == "unknown"
    assert usage["reason"] == "not_fetched_yet"
    assert fetcher.calls == 0
    assert not service._threads
