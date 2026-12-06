"""#417 PR 1：角色名冊快照的熱重載（C-7）、服務層的名冊與輪換表查詢（C-13、C-14、C-16）。

只用假資料與暫存目錄；不碰 /var/lib、不讀憑證。RegistryService 用真的 policy 與真的
輪換表（policy/role-rotation.default.json），名冊是測試內建的合成內容。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lgwd import main as gateway_main
from lgwd import roletable, roster
from lgwd.clock import FakeClock
from lgwd.errors import ApiError
from lgwd.keys import KeyStore
from lgwd.policy import SELECTABLE_ROLES, load_policy
from lgwd.registry import RegistryService

REPO_ROOT = Path(__file__).resolve().parent.parent
POLICY = REPO_ROOT / "policy" / "default.json"
ROTATION = REPO_ROOT / "policy" / "role-rotation.default.json"

#: 假 canary：只出現在 keys 檔，回應與 log 都不得含它（C-16）。
CANARY = "canary-417-never-real-keyvalue"
SLOT_FIELDS = ("agent", "subscription", "model", "effort", "tier", "family",
               "short_only", "unscored")


def roster_bytes(*names, harness=None):
    roles = [{"name": name, "single": name in ("PMO", "PM"),
              "default_harness": harness, "harness_required": False} for name in names]
    return json.dumps({"schema": 1, "roles": roles}).encode("utf-8")


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        keys = self.root / "keys.env"
        keys.write_text(f"OPENCODE_ZEN_API_KEY={CANARY}\n", encoding="utf-8")
        self.policy = load_policy(str(POLICY))
        self.keys = KeyStore(str(keys))
        self.table = roletable.load_valid(str(ROTATION), self.policy)
        assert self.table is not None

    def service(self, *, roster_value=None, table=None):
        svc = RegistryService(
            str(self.root / "llm.db"), self.policy, self.keys, FakeClock(),
            roles_provider=lambda: table,
            roster_provider=lambda: roster_value)
        self.addCleanup(svc.close)
        return svc


class RosterServiceTests(ServiceCase):
    """C-13 整份名冊；C-8／C-9 單筆與查無角色；C-16 白名單欄位。"""

    def setUp(self):
        super().setUp()
        self.roster = roster.parse(roster_bytes("PMO", "PM", "impl"))

    def test_list_keeps_file_order_and_four_fields(self):
        out = self.service(roster_value=self.roster).roster_list()
        self.assertEqual(out["schema"], 1)
        self.assertEqual([r["role"] for r in out["roles"]], ["PMO", "PM", "impl"])
        for item in out["roles"]:
            self.assertEqual(set(item), {"role", "single", "default_harness", "harness_required"})

    def test_list_without_snapshot_is_503(self):
        with self.assertRaises(ApiError) as cm:
            self.service(roster_value=None).roster_list()
        self.assertEqual((cm.exception.status, cm.exception.code), (503, "roles_unavailable"))

    def test_list_is_independent_of_rotation_table(self):
        out = self.service(roster_value=self.roster, table=None).roster_list()
        self.assertEqual(len(out["roles"]), 3)

    def test_item_matches_list_entry_exactly(self):
        svc = self.service(roster_value=self.roster)
        listed = {r["role"]: r for r in svc.roster_list()["roles"]}
        self.assertEqual(svc.roster_item("PM"), listed["PM"])

    def test_item_is_case_sensitive(self):
        svc = self.service(roster_value=self.roster)
        with self.assertRaises(ApiError) as cm:
            svc.roster_item("pm")
        self.assertEqual((cm.exception.status, cm.exception.code), (404, "unknown_role"))

    def test_item_without_snapshot_is_503_before_lookup(self):
        with self.assertRaises(ApiError) as cm:
            self.service(roster_value=None).roster_item("NOPE")
        self.assertEqual(cm.exception.code, "roles_unavailable")

    def test_no_canary_in_outputs(self):
        svc = self.service(roster_value=self.roster, table=self.table)
        blob = json.dumps([svc.roster_list(), svc.roster_item("PM"), svc.rotation()])
        self.assertNotIn(CANARY, blob)


class RotationServiceTests(ServiceCase):
    """C-14：整份輪換表來自 resolve 使用的同一份快照，八欄白名單，角色鍵按 SELECTABLE_ROLES。"""

    def test_rotation_has_selectable_roles_in_order_and_full_slots(self):
        out = self.service(table=self.table).rotation()
        self.assertEqual(out["schema"], 1)
        self.assertEqual(list(out["roles"]), list(SELECTABLE_ROLES))
        for role in SELECTABLE_ROLES:
            slots = out["roles"][role]
            self.assertEqual(len(slots), len(self.table.roles[role]))
            for got, want in zip(slots, self.table.roles[role]):
                self.assertEqual(set(got), set(SLOT_FIELDS))
                self.assertEqual(got["agent"], want.agent)
                self.assertEqual(got["subscription"], want.subscription)
                self.assertEqual(got["model"], want.model)
                self.assertEqual(got["short_only"], want.short_only)
                self.assertEqual(got["unscored"], want.unscored)

    def test_rotation_is_not_a_candidate_projection(self):
        # 不依呼叫者或 data 篩選：每一格都在（即使其中有 short_only 或 unscored）。
        out = self.service(table=self.table).rotation()
        total = sum(len(out["roles"][r]) for r in SELECTABLE_ROLES)
        expected = sum(len(self.table.roles[r]) for r in SELECTABLE_ROLES)
        self.assertEqual(total, expected)

    def test_rotation_without_table_is_503(self):
        with self.assertRaises(ApiError) as cm:
            self.service(table=None).rotation()
        self.assertEqual((cm.exception.status, cm.exception.code), (503, "roles_unavailable"))

    def test_rotation_works_without_roster(self):
        # 名冊缺檔不影響輪換表（沒有 tag fallback 的名冊與獨立的輪換表快照）。
        out = self.service(roster_value=None, table=self.table).rotation()
        self.assertTrue(out["roles"])


# --- C-7：Gateway 快照與熱重載 -----------------------------------------------------------

def _gw(path, roster_value=None, stamp=None):
    """只帶 reload_roster_if_changed 用到的欄位的替身（真的 Gateway 建構太重）。"""
    return SimpleNamespace(
        _roster_path=str(path), _roster=roster_value, _roster_stamp=stamp,
        _roster_lock=threading.Lock(), _roster_warned_stamp=gateway_main._UNWARNED)


class RosterReloadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "role-roster.json")

    def write(self, raw: bytes):
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, self.path)  # 原子換檔（與 role-sync 的安裝相同）

    def reload(self, gw):
        return gateway_main.Gateway.reload_roster_if_changed(gw)

    def test_initial_missing_file_gives_no_snapshot(self):
        gw = _gw(self.path)
        self.assertFalse(self.reload(gw))
        self.assertIsNone(gw._roster)

    def test_load_then_atomic_replace_is_picked_up(self):
        self.write(roster_bytes("PM"))
        gw = _gw(self.path, roster_value=roster.load_valid(self.path))
        self.write(roster_bytes("PM", "impl"))
        self.assertTrue(self.reload(gw))
        self.assertEqual([r.role for r in gw._roster.roles], ["PM", "impl"])

    def test_unchanged_stamp_does_not_reload(self):
        self.write(roster_bytes("PM"))
        gw = _gw(self.path, roster_value=roster.load_valid(self.path),
                 stamp=gateway_main._stat_stamp(self.path))
        self.assertFalse(self.reload(gw))

    def test_successful_load_records_stamp_so_next_call_does_not_reparse(self):  # M12
        # 第一次成功載入必須推進 stamp；之後同一個檔不應再被開啟、解析。改壞（成功後
        # 不記 stamp）時，第二次呼叫會再進 load_valid，這裡的計數會轉紅。
        self.write(roster_bytes("PM"))
        gw = _gw(self.path)
        self.assertTrue(self.reload(gw))
        self.assertEqual(gw._roster_stamp, gateway_main._stat_stamp(self.path))
        with mock.patch.object(gateway_main.roster, "load_valid",
                               wraps=roster.load_valid) as spy:
            self.assertFalse(self.reload(gw))
            self.assertFalse(self.reload(gw))
        spy.assert_not_called()

    def test_bad_update_keeps_last_valid_snapshot_and_warns_once(self):
        self.write(roster_bytes("PM"))
        gw = _gw(self.path, roster_value=roster.load_valid(self.path),
                 stamp=gateway_main._stat_stamp(self.path))
        before = gw._roster
        self.write(b'{"schema":1,"schema":1,"roles":[]}')  # 重複鍵，不合法
        with self.assertLogs("lgwd.main", level="WARNING") as logs:
            self.assertFalse(self.reload(gw))
            self.assertFalse(self.reload(gw))  # 同一個壞 stamp：不再警告
        self.assertIs(gw._roster, before)
        self.assertEqual(len(logs.output), 1)
        # 失敗不推進成功 stamp：之後同一個檔再換成好的就會重試並成功。
        self.assertNotEqual(gw._roster_stamp, gateway_main._stat_stamp(self.path))

    def test_delete_keeps_old_snapshot_then_repair_loads_new(self):
        self.write(roster_bytes("PM"))
        gw = _gw(self.path, roster_value=roster.load_valid(self.path),
                 stamp=gateway_main._stat_stamp(self.path))
        old = gw._roster
        os.remove(self.path)
        with self.assertLogs("lgwd.main", level="WARNING"):
            self.assertFalse(self.reload(gw))
        self.assertIs(gw._roster, old)
        self.write(roster_bytes("PMO"))
        self.assertTrue(self.reload(gw))
        self.assertEqual([r.role for r in gw._roster.roles], ["PMO"])

    def test_concurrent_reads_only_see_complete_snapshots(self):
        a, b = roster_bytes("PM"), roster_bytes("PMO", "PM")
        self.write(a)
        gw = _gw(self.path, roster_value=roster.load_valid(self.path),
                 stamp=gateway_main._stat_stamp(self.path))
        seen = set()
        stop = threading.Event()

        def reader():
            while not stop.is_set():
                self.reload(gw)
                roles = tuple(r.role for r in gw._roster.roles)
                seen.add(roles)

        thread = threading.Thread(target=reader)
        thread.start()
        try:
            for i in range(60):
                self.write(b if i % 2 else a)
        finally:
            stop.set()
            thread.join(timeout=10)
        self.assertTrue(seen <= {("PM",), ("PMO", "PM")}, seen)


class CurrentRosterDelegationTests(unittest.TestCase):
    """C-7：_Current.__getattr__ 每次查詢先呼叫 reload_roster_if_changed，再委派給 service。"""

    def test_getattr_triggers_roster_reload_before_delegating(self):
        calls = []

        class Owner:
            def reload_keys_if_changed(self):
                calls.append("keys")

            def reload_roles_if_changed(self):
                calls.append("roles")

            def reload_roster_if_changed(self):
                calls.append("roster")

        class Service:
            def roster_list(self):
                calls.append("service")
                return {"schema": 1, "roles": []}

        current = gateway_main._Current(Owner(), Service())
        self.assertEqual(current.roster_list(), {"schema": 1, "roles": []})
        self.assertEqual(calls, ["keys", "roles", "roster", "service"])


if __name__ == "__main__":
    unittest.main()
