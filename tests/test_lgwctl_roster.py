"""#417 PR 1：llmgwctl 的角色名冊檢查（C-5 的唯讀項）與升級 dry-run 的名冊驗證（tasks 2.2）。

- check：缺檔 todo、壞檔 fail（且不洩內容）、過期 todo、有效 ok、回滾到沒有解析器的版本不適用。
- upgrade dry-run：名冊存在但壞 → 不切版；缺檔不阻止升級；沒有解析器的舊 tag 不強制執行新解析器。

沙箱與假 git 見 tests/lgwctl_fakes.py；只用假資料。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from .lgwctl_fakes import (
        FAKE_KEY_VALUE,
        FAKE_TAG,
        NEW_TAG,
        REPO_ROOT,
        Sandbox,
        has_line,
    )
except ImportError:  # python3 -m unittest discover -s tests
    from lgwctl_fakes import (
        FAKE_KEY_VALUE,
        FAKE_TAG,
        NEW_TAG,
        REPO_ROOT,
        Sandbox,
        has_line,
    )

from lgwctl import check
from lgwctl.report import Report
from lgwctl.upgrade import DRY_RUN_SNIPPET

CANARY = "canary-417-roster-never-real"
#: 固定的「現在」：門檻的邊界（1800 秒）用假時鐘判，不靠真實時間差（真時鐘下 1800 會飄）。
NOW = 1_800_000_000.0
VALID = json.dumps({"schema": 1, "roles": [
    {"name": "PM", "single": True, "default_harness": None, "harness_required": False}]}).encode()


class RosterCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.release = os.path.join(self._tmp.name, "current")
        os.makedirs(os.path.join(self.release, "lgwd"))
        Path(self.release, "lgwd", "roster.py").write_text("# release with roster\n")
        self.path = os.path.join(self._tmp.name, "role-roster.json")
        self.layout = SimpleNamespace(current_link=self.release, role_roster_file=self.path)

    def run_check(self):
        lines = []
        report = Report(out=lines.append)
        check._check_roster(self.layout, report)
        return report.level_of("roster"), "\n".join(lines)

    def write(self, raw: bytes, age: float = 0):
        Path(self.path).write_bytes(raw)
        when = time.time() - age
        os.utime(self.path, (when, when))

    def test_missing_file_is_todo(self):  # C-5：缺檔 todo（新端點 503，舊端點不變）
        level, out = self.run_check()
        self.assertEqual(level, "todo", out)

    def test_valid_fresh_file_is_ok(self):  # C-5
        self.write(VALID)
        level, out = self.run_check()
        self.assertEqual(level, "ok", out)

    def run_check_at_now(self):
        with mock.patch.object(check.time, "time", return_value=NOW):
            return self.run_check()

    def write_at_now(self, raw: bytes, age: float):
        Path(self.path).write_bytes(raw)
        os.utime(self.path, (NOW - age, NOW - age))

    def test_valid_but_older_than_thirty_minutes_is_todo(self):  # C-5：超過 1800 秒未更新
        self.write_at_now(VALID, age=1801)  # 1801 秒：超過門檻，必須 todo
        level, out = self.run_check_at_now()
        self.assertEqual(level, "todo", out)

    def test_exactly_thirty_minutes_is_not_old(self):  # C-5 邊界：1800 秒本身不算舊
        self.write_at_now(VALID, age=1800)
        level, out = self.run_check_at_now()
        self.assertEqual(level, "ok", out)

    def test_unparseable_file_is_fail_without_leaking_content(self):  # C-5、C-16
        self.write(b'{"schema":1,"schema":1,"roles":[],"x":"' + CANARY.encode() + b'"}')
        level, out = self.run_check()
        self.assertEqual(level, "fail", out)
        self.assertNotIn(CANARY, out)

    def test_bom_file_is_fail(self):  # C-1 經由 check 的呈現
        self.write(b"\xef\xbb\xbf" + VALID)
        self.assertEqual(self.run_check()[0], "fail")

    def test_release_without_roster_parser_is_not_applicable(self):  # C-5：回滾到舊版
        os.remove(os.path.join(self.release, "lgwd", "roster.py"))
        self.write(b"{not json")  # 即使檔案壞掉，舊版也不判
        level, out = self.run_check()
        self.assertEqual(level, "ok", out)
        self.assertIn("不適用", out)


class RosterUpgradeTests(unittest.TestCase):
    """升級 dry-run 只在名冊存在時驗它；缺檔不阻止升級。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.box.install_state(FAKE_TAG)
        self.box.write(self.box.etc("llmgateway.env"), 'LGW_API_PORT="8480"\n')
        self.box.write(self.box.state("keys.env"),
                       f"CLAUDE_PERSONAL_OAUTH_TOKEN={FAKE_KEY_VALUE}\n", 0o600)
        self.box.write(self.box.state(".keysync.status"),
                       json.dumps({"ts": time.time(), "ok": True, "reason": "ok"}), 0o644)
        self.box.set_active("llmgateway.service")
        self.box.set_active("llmgateway-tunnel.service")
        self.box.write(self.box.unit("llmgateway.service"), f"[Unit]\n# llmgateway {FAKE_TAG}\n")
        self.box.write(self.box.unit("llmgateway-tunnel.service"),
                       f"[Unit]\n# tunnel {FAKE_TAG}\n")

    def upgrade(self, tag=NEW_TAG):
        return self.box.run_cli(["upgrade", "--tag", tag], env=dict(self.box.env))

    def current(self):
        return self.box.read(os.path.join(self.box.current_link, ".lgw-tag")).strip()

    def test_missing_installed_roster_does_not_block_upgrade(self):  # tasks 2.2：缺檔不阻止
        rc, out, err = self.upgrade()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.current(), NEW_TAG)

    def test_corrupt_installed_roster_blocks_the_switch(self):  # tasks 2.2：損壞
        self.box.write(self.box.state("role-roster.json"), '{"schema":1,"schema":1}', 0o644)
        rc, out, err = self.upgrade()
        self.assertEqual(rc, 1, out + err)
        self.assertTrue(has_line(out, "policy", "fail"), out)
        self.assertEqual(self.current(), FAKE_TAG)
        self.assertNotIn("restart llmgateway.service", self.box.actions())

    def test_valid_installed_roster_passes(self):  # tasks 2.2
        self.box.write(self.box.state("role-roster.json"), VALID.decode(), 0o644)
        rc, out, err = self.upgrade()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.current(), NEW_TAG)


class OldTagDryRunTests(unittest.TestCase):
    """回滾到沒有名冊解析器的舊 tag：dry-run 不強制執行新解析器（tasks 2.2）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        shutil.copytree(REPO_ROOT / "lgwd", root / "lgwd",
                        ignore=shutil.ignore_patterns("roster.py", "__pycache__"))
        self.tag_dir = root
        self.policy = str(REPO_ROOT / "policy" / "default.json")
        self.rotation = str(REPO_ROOT / "policy" / "role-rotation.default.json")
        self.roster = root / "installed-role-roster.json"

    def dry_run(self):
        return subprocess.run(
            [sys.executable, "-c", DRY_RUN_SNIPPET, self.policy, self.rotation,
             str(self.tag_dir / "no-such-role-rotation.json"), str(self.roster)],
            cwd=str(self.tag_dir), capture_output=True, text=True, timeout=60)

    def test_old_tag_without_parser_ignores_a_corrupt_installed_roster(self):
        self.roster.write_text("{not json", encoding="utf-8")
        proc = self.dry_run()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
