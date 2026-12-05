"""#404：版本目錄 ``deploy/units/`` 的 unit 探索（安裝／備份／回滾）與 check 的 unit-files 項目。

重點是「舊名單＋新版目錄」的情境：``UNIT_NAMES`` 不含新 unit，新 unit 仍要被裝、被備份，
回滾時要移除原本沒有的新 unit（timer 先停），而且名稱只接受嚴格的 llmgateway unit 名。

全在沙箱裡跑（假 systemctl 把動作記進 actions.log），不 sleep、不靠牆鐘。
"""

from __future__ import annotations

import os
import shutil
import stat
import unittest
from unittest import mock

from lgwctl import check, units
from lgwctl.layout import (CHECK_NOTIFY_NAME, CHECK_SERVICE_NAME, CHECK_TIMER_NAME, Layout,
                           SERVICE_NAME, TUNNEL_SERVICE_NAME)
from lgwctl.report import Report

try:
    from .lgwctl_fakes import FAKE_KEY_VALUE, FAKE_TAG, NEW_TAG, Sandbox, has_line
except ImportError:  # python3 -m unittest discover -s tests
    from lgwctl_fakes import FAKE_KEY_VALUE, FAKE_TAG, NEW_TAG, Sandbox, has_line

AVAIL_TIMER = "llmgateway-availability.timer"
AVAIL_SERVICE = "llmgateway-availability.service"
EXTRA_TIMER = "llmgateway-extra.timer"
EXTRA_SERVICE = "llmgateway-extra.service"
#: 舊版 lgwctl 認得的名單（沒有 availability、沒有 extra）。
OLD_UNIT_NAMES = (SERVICE_NAME, TUNNEL_SERVICE_NAME, CHECK_TIMER_NAME, CHECK_SERVICE_NAME,
                  CHECK_NOTIFY_NAME)


def _unit_text(name: str, tag: str) -> str:
    return f"[Unit]\n# {name} {tag}\n"


class UnitNameRuleTests(unittest.TestCase):
    def test_accepts_llmgateway_service_and_timer_names(self):
        for name in (SERVICE_NAME, TUNNEL_SERVICE_NAME, CHECK_TIMER_NAME, CHECK_NOTIFY_NAME,
                     AVAIL_TIMER, AVAIL_SERVICE, "llmgateway-x9-y.service"):
            self.assertTrue(units.is_unit_name(name), name)

    def test_rejects_paths_spaces_other_suffixes_and_odd_characters(self):
        for name in ("../x.service", "llmgateway/x.service", "llmgateway x.service",
                     "llmgateway-x.txt", "llmgateway-x.socket", "x.service",
                     "llmgateway-X.service", "llmgateway..service", "llmgateway.service\n",
                     "llmgateway-x.service;rm", "", None):
            self.assertFalse(units.is_unit_name(name), repr(name))


class VersionDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.tag_dir = os.path.join(self.box.root, "discover")
        self.unit_dir = os.path.join(self.tag_dir, "deploy", "units")
        os.makedirs(self.unit_dir)

    def put(self, name: str) -> None:
        with open(os.path.join(self.unit_dir, name), "w", encoding="utf-8") as fh:
            fh.write(_unit_text(name, NEW_TAG))

    def test_only_strict_llmgateway_names_are_discovered(self):
        for name in (SERVICE_NAME, AVAIL_TIMER, AVAIL_SERVICE, "llmgateway x.service",
                     "other.service", "llmgateway-a.txt"):
            self.put(name)
        os.symlink(os.path.join(self.unit_dir, SERVICE_NAME),
                   os.path.join(self.unit_dir, "llmgateway-link.service"))
        self.assertEqual(units.version_unit_names(self.tag_dir),
                         sorted([SERVICE_NAME, AVAIL_TIMER, AVAIL_SERVICE]))

    def test_missing_version_or_directory_discovers_nothing(self):
        self.assertEqual(units.version_unit_names(None), [])
        self.assertEqual(units.version_unit_names(os.path.join(self.box.root, "nope")), [])


class StaleListInstallTests(unittest.TestCase):
    """舊名單（UNIT_NAMES 不含新 unit）＋版本目錄有新 unit → 仍被安裝。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.layout = Layout.from_env(self.box.env)
        os.makedirs(self.layout.unit_dir, exist_ok=True)
        self.version = self.box.make_release(NEW_TAG)
        for name in (AVAIL_TIMER, AVAIL_SERVICE):
            self.box.write(os.path.join(self.version, "deploy", "units", name),
                           _unit_text(name, NEW_TAG))
        patcher = mock.patch.object(units, "UNIT_NAMES", OLD_UNIT_NAMES)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_new_units_are_installed_even_when_the_fixed_list_is_old(self):
        report = Report(out=lambda _line: None)
        self.assertTrue(units.install_unit_files(self.layout, self.version, report))
        for name in (AVAIL_TIMER, AVAIL_SERVICE):
            path = self.layout.unit_file(name)
            self.assertIn(NEW_TAG, self.box.read(path))
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        self.assertIn(AVAIL_TIMER, " ".join(report.lines))

    def test_unit_with_a_bad_name_in_the_version_is_not_installed(self):
        self.box.write(os.path.join(self.version, "deploy", "units", "llmgateway x.service"),
                       "[Unit]\n")
        report = Report(out=lambda _line: None)
        self.assertTrue(units.install_unit_files(self.layout, self.version, report))
        self.assertFalse(os.path.exists(self.layout.unit_file("llmgateway x.service")))


class SnapshotRestoreTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.layout = Layout.from_env(self.box.env)
        self.old = self.box.make_release(FAKE_TAG)
        self.new = self.box.make_release(NEW_TAG)
        for name in (AVAIL_TIMER, AVAIL_SERVICE):
            self.box.write(os.path.join(self.new, "deploy", "units", name),
                           _unit_text(name, NEW_TAG))
        self.box.write(self.layout.unit_file(SERVICE_NAME), _unit_text(SERVICE_NAME, FAKE_TAG))

    def test_snapshot_covers_discovered_names_and_restore_removes_the_new_ones(self):
        saved = units.snapshot_units(self.layout, self.new)
        self.assertIsNone(saved[AVAIL_TIMER])
        self.assertIsNone(saved[AVAIL_SERVICE])
        self.assertIn(FAKE_TAG, saved[SERVICE_NAME].decode())

        report = Report(out=lambda _line: None)
        self.assertTrue(units.install_unit_files(self.layout, self.new, report))
        self.assertTrue(os.path.exists(self.layout.unit_file(AVAIL_TIMER)))
        self.assertIn(NEW_TAG, self.box.read(self.layout.unit_file(SERVICE_NAME)))

        self.assertTrue(units.restore_units(self.layout, saved))
        self.assertFalse(os.path.lexists(self.layout.unit_file(AVAIL_TIMER)))
        self.assertFalse(os.path.lexists(self.layout.unit_file(AVAIL_SERVICE)))
        self.assertIn(FAKE_TAG, self.box.read(self.layout.unit_file(SERVICE_NAME)))
        # 要刪的 timer 先 disable --now 再刪檔（#289 C-984）
        self.assertIn("disable --now " + AVAIL_TIMER, self.box.actions())

    def test_remove_missing_optional_units_stops_timer_first_and_spares_core_units(self):
        for name in (AVAIL_TIMER, AVAIL_SERVICE):
            self.box.write(self.layout.unit_file(name), _unit_text(name, NEW_TAG))
        self.box.write(self.layout.unit_file(TUNNEL_SERVICE_NAME), "[Unit]\n# tunnel\n")
        report = Report(out=lambda _line: None)
        # 回滾到 old（沒有 availability）；換掉的 new 版探索到的名字要一起處理。
        ok = units.remove_missing_optional_units(self.layout, self.old, report,
                                                 from_dirs=(self.new,))
        self.assertTrue(ok, report.lines)
        self.assertFalse(os.path.lexists(self.layout.unit_file(AVAIL_TIMER)))
        self.assertFalse(os.path.lexists(self.layout.unit_file(AVAIL_SERVICE)))
        actions = self.box.actions()
        self.assertLess(actions.index("disable --now " + AVAIL_TIMER),
                        actions.index("disable --now " + AVAIL_SERVICE))
        # 核心 service 與隧道不在移除範圍（誤刪會斷線）
        self.assertTrue(os.path.exists(self.layout.unit_file(SERVICE_NAME)))
        self.assertTrue(os.path.exists(self.layout.unit_file(TUNNEL_SERVICE_NAME)))
        self.assertFalse(any(line.endswith(SERVICE_NAME) or line.endswith(TUNNEL_SERVICE_NAME)
                             for line in actions if line.startswith("disable")))


class UpgradeRollbackFlowTests(unittest.TestCase):
    """升級與回滾的整條流程（沙箱）：新版目錄多一個 unit。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.box.install_state(FAKE_TAG)
        self.box.install_version_units()
        self.box.write(self.box.etc("llmgateway.env"), 'LGW_API_PORT="8480"\n')
        self.box.write(self.box.state("keys.env"),
                       f"CLAUDE_PERSONAL_OAUTH_TOKEN={FAKE_KEY_VALUE}\n", 0o600)
        self.box.write(self.box.state(".keysync.status"),
                       '{"ts": 0, "ok": true, "reason": "ok"}', 0o644)
        self.box.set_active("llmgateway.service")
        self.box.set_active("llmgateway-tunnel.service")
        # 只有「新版」有 extra unit：先加進範本，之後才 clone 出 NEW_TAG。
        self.box.write(os.path.join(self.box.template, "deploy", "units", EXTRA_TIMER),
                       _unit_text(EXTRA_TIMER, NEW_TAG))
        self.box.write(os.path.join(self.box.template, "deploy", "units", EXTRA_SERVICE),
                       _unit_text(EXTRA_SERVICE, NEW_TAG))

    def env(self):
        return dict(self.box.env)

    def test_upgrade_installs_a_unit_the_running_fixed_list_does_not_know(self):
        rc, out, err = self.box.run_cli(["upgrade", "--tag", NEW_TAG], env=self.env())
        self.assertEqual(rc, 0, out + err)
        self.assertIn(NEW_TAG, self.box.read(self.box.unit(EXTRA_TIMER)))
        self.assertIn(NEW_TAG, self.box.read(self.box.unit(EXTRA_SERVICE)))

    def test_failed_upgrade_removes_the_unit_it_newly_added(self):
        self.box.set_daemon_reload_fail()
        rc, out, err = self.box.run_cli(["upgrade", "--tag", NEW_TAG], env=self.env())
        self.assertEqual(rc, 1, out + err)
        self.assertFalse(os.path.lexists(self.box.unit(EXTRA_TIMER)))
        self.assertFalse(os.path.lexists(self.box.unit(EXTRA_SERVICE)))
        self.assertIn(FAKE_TAG, self.box.read(self.box.unit(SERVICE_NAME)))
        self.assertIn("disable --now " + EXTRA_TIMER, self.box.actions())

    def test_rollback_removes_a_unit_the_outgoing_version_added(self):
        new_dir = self.box.make_release(NEW_TAG)
        self.box.symlink(new_dir, self.box.current_link)
        self.box.symlink(self.box.opt(FAKE_TAG), self.box.previous_link)
        self.box.install_version_units()
        self.assertTrue(os.path.exists(self.box.unit(EXTRA_TIMER)))

        rc, out, err = self.box.run_cli(["rollback"], env=self.env())
        self.assertFalse(os.path.lexists(self.box.unit(EXTRA_TIMER)), out + err)
        self.assertFalse(os.path.lexists(self.box.unit(EXTRA_SERVICE)), out + err)
        self.assertIn("disable --now " + EXTRA_TIMER, self.box.actions())
        self.assertIn(FAKE_TAG, self.box.read(self.box.unit(SERVICE_NAME)))
        self.assertFalse(has_line(out, "unit-files", "fail"), out)


class UnitFilesCheckTests(unittest.TestCase):
    """check 的 unit-files 項目（直接呼叫項目函式，不經整套 check）。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.box.install_state(FAKE_TAG)
        self.box.write(os.path.join(self.box.current_link, "deploy", "units", EXTRA_TIMER),
                       _unit_text(EXTRA_TIMER, FAKE_TAG))
        self.box.install_version_units()
        self.layout = Layout.from_env(self.box.env)

    def run_item(self) -> Report:
        report = Report(out=lambda _line: None)
        check._check_version_units(self.layout, report)
        return report

    def test_all_installed_and_identical_is_ok(self):
        report = self.run_item()
        self.assertEqual(report.level_of("unit-files"), "ok", report.lines)

    def test_missing_unit_is_fail_with_the_install_hint(self):
        os.unlink(self.box.unit(EXTRA_TIMER))
        report = self.run_item()
        self.assertEqual(report.level_of("unit-files"), "fail", report.lines)
        line = " ".join(report.lines)
        self.assertIn("缺 " + EXTRA_TIMER, line)
        self.assertIn("sudo install -m 0644 /opt/llmgateway/current/deploy/units/"
                      + EXTRA_TIMER + " /etc/systemd/system/ && sudo systemctl daemon-reload",
                      line)

    def test_content_mismatch_is_fail(self):
        self.box.write(self.box.unit(EXTRA_TIMER), "[Unit]\n# stale\n")
        report = self.run_item()
        self.assertEqual(report.level_of("unit-files"), "fail", report.lines)
        self.assertIn("內容與版本不一致 " + EXTRA_TIMER, " ".join(report.lines))

    def test_no_current_is_skipped(self):
        os.unlink(self.box.current_link)
        self.assertEqual(self.run_item().lines, [])

    def test_no_deploy_units_is_skipped(self):
        shutil.rmtree(os.path.join(self.box.opt(FAKE_TAG), "deploy"))
        self.assertEqual(self.run_item().lines, [])


if __name__ == "__main__":
    unittest.main()
