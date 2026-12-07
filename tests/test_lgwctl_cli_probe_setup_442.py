"""#442：upgrade 自動設定 CLI 探測（lgwctl/cli_probe_setup.py）的測試。

只用沙箱與假 deps：不讀登入檔內容、不呼叫真的 docker／systemctl／systemd-analyze。
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from .lgwctl_fakes import FAKE_TAG, NEW_TAG, Sandbox
except ImportError:  # python3 -m unittest discover -s tests
    from lgwctl_fakes import FAKE_TAG, NEW_TAG, Sandbox

from lgwctl import cli_probe_setup as cps
from lgwctl import layout as layoutmod
from lgwctl.layout import Layout
from lgwctl.report import Report
from lgwctl import run as runmod

REPO_ROOT = Path(__file__).resolve().parents[1]
CANARY = "CANARY_TOKEN_VALUE_442"
PROBE_SERVICE = cps.SERVICE_NAME
PROBE_TIMER = cps.TIMER_NAME
AVAILABILITY_SERVICE = "llmgateway-availability.service"


def completed(argv, returncode=0):
    return subprocess.CompletedProcess(argv, returncode, "", "")


class FakeClock:
    """注入的假時鐘：``sleep`` 只推進時間，測試不靠牆鐘（低-3）。

    R2-3：加上限，等待迴圈若沒走注入的時鐘（例如被改回真的 ``time.sleep``）
    會轉紅而不是永遠卡住。``monotonic`` 的呼叫次數上限特別重要：真的
    ``time.sleep`` 只會讓牆鐘前進，假時鐘不前進，迴圈就會一直問時間。
    """

    MAX_MONOTONIC_CALLS = 20
    MAX_SLEEP_SECONDS = 600.0

    def __init__(self):
        self.now = 0.0
        self.monotonic_calls = 0
        self.slept = 0.0

    def monotonic(self) -> float:
        self.monotonic_calls += 1
        if self.monotonic_calls > self.MAX_MONOTONIC_CALLS:
            raise AssertionError(
                "時鐘沒有前進：等待迴圈疑似沒走注入的 sleep／monotonic")
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept += max(float(seconds), 0.0)
        if self.slept > self.MAX_SLEEP_SECONDS:
            raise AssertionError("假時鐘推進超過測試上限：等待迴圈失控")
        self.now += max(float(seconds), 0.0)


class DepsFactory:
    """假的 home 樹與假外部指令；檔案只 stat／listdir，不讀內容。"""

    def __init__(self, tmp_path, *, image_ok=True, docker_present=True,
                 user_dir="prov"):
        self.root = Path(tmp_path)
        self.home_root = self.root / "homes"
        self.user_dir = user_dir
        self.home = self.home_root / user_dir
        self.codex = self.home / ".local/state/mlp/codex"
        self.token = self.home / ".local/state/mlp/agy/antigravity-oauth-token"
        self.onboard = self.home / ".local/state/mlp/agy-onboard"
        self.codex.mkdir(parents=True)
        (self.home / ".local/state/mlp/agy").mkdir(parents=True)
        self.token.write_text(CANARY, encoding="utf-8")
        self.onboard.mkdir(parents=True)
        self.docker = self.root / "docker"
        self.docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.docker.chmod(0o755)
        self.calls = []
        self.image_ok = image_ok
        self.docker_present = docker_present
        self.stat_override = None
        self.clock = FakeClock()

    def fake_run(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if argv[0] == str(self.docker) and argv[1:3] == ["image", "inspect"]:
            return completed(argv, 0 if self.image_ok else 1)
        return completed(argv, 0)

    def stat(self, path):
        if self.stat_override is not None:
            return self.stat_override(path)
        # R2-6／R3-3：正式路徑要求 docker 的 realpath 是 root 擁有且非 group／other
        # 可寫，父目錄也要 root 擁有；沙箱裡的假 docker 在暫存目錄（擁有者是跑測試的
        # 使用者），這裡只換掉它與父目錄的 stat 結果。
        docker_real = os.path.realpath(str(self.docker))
        if str(path) == docker_real:
            info = os.stat(path)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_gid=0)
        if str(path) == os.path.dirname(docker_real):
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_gid=0)
        return os.stat(path)

    def deps(self, **extra):
        values = dict(
            home_root=str(self.home_root),
            which=(lambda name: str(self.docker) if self.docker_present else None),
            stat=self.stat,
            lstat=os.lstat,
            realpath=os.path.realpath,
            listdir=os.listdir,
            getpwuid=__import__("pwd").getpwuid,
            getgrgid=__import__("grp").getgrgid,
            run=self.fake_run,
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            analyze="fake-systemd-analyze",
            probe_wait=5.0,
            availability_wait=5.0,
            availability=lambda: {"items": []},
            probe_keys=lambda layout, group: True,
        )
        values.update(extra)
        return cps.Deps(**values)


def install_probe_units(box):
    for name in (PROBE_SERVICE, PROBE_TIMER, AVAILABILITY_SERVICE):
        box.write(box.unit(name), f"[Unit]\n# {name}\n")
        box.write(os.path.join(box.opt(FAKE_TAG), "deploy", "units", name),
                  f"[Unit]\n# {name}\n")


class DetectTests(unittest.TestCase):
    def test_unique_provider_is_detected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            # 低-2：改用 realpath 的 tmp 基底，測試不因 TMPDIR 是 symlink 而紅。
            factory = DepsFactory(os.path.realpath(tmp))
            det = cps.detect_provider(factory.deps())
        self.assertEqual(det.user, __import__("pwd").getpwuid(os.getuid()).pw_name)
        self.assertEqual(det.group, __import__("grp").getgrgid(os.getgid()).gr_name)
        self.assertEqual(det.codex_dir, str(factory.codex))
        self.assertEqual(det.agy_token_file, str(factory.token))
        self.assertEqual(det.agy_onboard_dir, str(factory.onboard))
        self.assertEqual(det.docker, str(factory.docker))
        # 只查映像，不讀 token
        self.assertIn([str(factory.docker), "image", "inspect", cps.IMAGE_NAME],
                      [call[0] for call in factory.calls])

    def test_does_not_read_login_files(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            with mock.patch("builtins.open", side_effect=AssertionError("opened a file")):
                det = cps.detect_provider(factory.deps())
        self.assertEqual(det.uid, os.getuid())

    def test_two_owners_is_not_unique(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            second = factory.home_root / "other"
            (second / ".local/state/mlp/codex").mkdir(parents=True)
            (second / ".local/state/mlp/agy").mkdir(parents=True)
            (second / ".local/state/mlp/agy/antigravity-oauth-token").write_text("x")
            real_stat = os.stat
            real_getpwuid = __import__("pwd").getpwuid

            def fake_stat(path):
                info = real_stat(path)
                if str(path).startswith(str(second)):
                    return SimpleNamespace(st_mode=info.st_mode, st_uid=4242,
                                           st_gid=info.st_gid)
                return info

            def fake_getpwuid(uid):
                if uid == 4242:
                    return SimpleNamespace(pw_name="other", pw_uid=4242, pw_gid=4242)
                return real_getpwuid(uid)

            def fake_getgrgid(gid):
                if gid == 4242:
                    return SimpleNamespace(gr_name="othergrp", gr_gid=4242)
                return __import__("grp").getgrgid(gid)

            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps(lstat=fake_stat,
                                                 getpwuid=fake_getpwuid,
                                                 getgrgid=fake_getgrgid))
        self.assertEqual(str(caught.exception), "候選使用者不唯一")

    def test_same_uid_two_homes_is_not_unique(self):
        """R2-5：同一 uid 的多個候選 home（例如兩筆目錄）也要跳過。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            second = factory.home_root / "alias"
            (second / ".local/state/mlp/codex").mkdir(parents=True)
            (second / ".local/state/mlp/agy").mkdir(parents=True)
            (second / ".local/state/mlp/agy/antigravity-oauth-token").write_text("x")
            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps())
        self.assertEqual(str(caught.exception), "候選使用者不唯一")

    def test_symlinked_home_is_ignored(self):
        """R2-6：home 是 symlink 時視為不存在，不跟隨。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            link = factory.home_root / "alias"
            link.symlink_to(factory.home)
            det = cps.detect_provider(factory.deps())
        self.assertEqual(det.codex_dir, str(factory.codex))

    def test_symlinked_codex_dir_is_skipped(self):
        """R2-6：codex 目錄是 symlink 時視為不存在。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            target = factory.home / "real-codex"
            target.mkdir()
            factory.codex.rmdir()
            factory.codex.symlink_to(target, target_is_directory=True)
            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps())
        self.assertEqual(str(caught.exception),
                         "找不到同時擁有 codex 與 agy token 的使用者")

    def test_symlinked_token_file_is_skipped(self):
        """R2-6：token 檔是 symlink 時視為不存在。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            real = factory.home / "real-token"
            real.write_text(CANARY, encoding="utf-8")
            factory.token.unlink()
            factory.token.symlink_to(real)
            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps())
        self.assertEqual(str(caught.exception),
                         "找不到同時擁有 codex 與 agy token 的使用者")

    def test_intermediate_symlink_is_ignored(self):
        """R3-2：home 下的中間目錄（.local／state／mlp）是 symlink 也算不存在。"""
        import tempfile
        for rel in (".local", ".local/state", ".local/state/mlp"):
            with self.subTest(segment=rel):
                with tempfile.TemporaryDirectory() as tmp:
                    factory = DepsFactory(tmp)
                    moved = factory.root / "moved"
                    shutil.move(str(factory.home / rel), str(moved))
                    (factory.home / rel).symlink_to(moved, target_is_directory=True)
                    with self.assertRaises(cps.Skip) as caught:
                        cps.detect_provider(factory.deps())
                self.assertEqual(str(caught.exception),
                                 "找不到同時擁有 codex 與 agy token 的使用者")

    def test_docker_not_owned_by_root_is_skipped(self):
        """R2-6：docker realpath 不是 root 擁有就跳過（固定原因，不含路徑）。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            docker_real = os.path.realpath(str(factory.docker))

            def fake_stat(path):
                if str(path) == docker_real:
                    return SimpleNamespace(st_mode=0o100755, st_uid=1234, st_gid=1234)
                return os.stat(path)

            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps(stat=fake_stat))
        self.assertEqual(str(caught.exception),
                         "docker 路徑不是 root 擁有或可被改寫")
        self.assertNotIn(str(factory.docker), str(caught.exception))

    def test_writable_docker_is_skipped(self):
        """R2-6：docker realpath 可被 group／other 改寫就跳過。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            docker_real = os.path.realpath(str(factory.docker))

            def fake_stat(path):
                if str(path) == docker_real:
                    return SimpleNamespace(st_mode=0o100777, st_uid=0, st_gid=0)
                return os.stat(path)

            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps(stat=fake_stat))
        self.assertEqual(str(caught.exception),
                         "docker 路徑不是 root 擁有或可被改寫")

    def test_docker_symlink_is_executed_and_written_as_realpath(self):
        """R3-3：假 which 回 symlink 時，執行與寫入 drop-in 的都是 realpath。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            link = factory.root / "docker-link"
            link.symlink_to(factory.docker)
            det = cps.detect_provider(factory.deps(which=lambda name: str(link)))
        docker_real = os.path.realpath(str(factory.docker))
        self.assertEqual(det.docker, docker_real)
        self.assertEqual([call[0] for call in factory.calls],
                         [[docker_real, "image", "inspect", cps.IMAGE_NAME]])
        self.assertIn(f"Environment=LGW_PROBE_DOCKER={docker_real}\n",
                      cps.dropin_text(det))
        self.assertNotIn(str(link), cps.dropin_text(det))

    def test_writable_docker_parent_dir_is_skipped(self):
        """R3-3：docker realpath 的父目錄可被 group／other 寫入就跳過。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            parent = os.path.dirname(os.path.realpath(str(factory.docker)))

            def fake_stat(path):
                if str(path) == parent:
                    return SimpleNamespace(st_mode=0o040777, st_uid=0, st_gid=0)
                return factory.stat(path)

            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps(stat=fake_stat))
        self.assertEqual(str(caught.exception),
                         "docker 所在目錄可被 group／other 改寫")
        self.assertNotIn(parent, str(caught.exception))

    def test_docker_parent_dir_not_owned_by_root_is_skipped(self):
        """R3-3：docker realpath 的父目錄不是 root 擁有就跳過（固定原因，不含路徑）。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            parent = os.path.dirname(os.path.realpath(str(factory.docker)))

            def fake_stat(path):
                if str(path) == parent:
                    return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755,
                                           st_uid=1000, st_gid=1000)
                return factory.stat(path)

            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps(stat=fake_stat))
        self.assertEqual(str(caught.exception), "docker 所在目錄不是 root 擁有")
        self.assertNotIn(parent, str(caught.exception))

    def test_root_owned_docker_parent_dir_is_accepted(self):
        """R3-3：docker realpath 的父目錄 root 擁有且 0755 時照常通過。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp)
            parent = os.path.dirname(os.path.realpath(str(factory.docker)))

            def fake_stat(path):
                if str(path) == parent:
                    return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755,
                                           st_uid=0, st_gid=0)
                return factory.stat(path)

            det = cps.detect_provider(factory.deps(stat=fake_stat))
        self.assertEqual(det.docker, os.path.realpath(str(factory.docker)))

    def test_missing_docker_is_skipped(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp, docker_present=False)

            def fake_stat(path):
                if path == "/usr/bin/docker":
                    raise FileNotFoundError(path)
                return os.stat(path)

            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps(stat=fake_stat))
        self.assertEqual(str(caught.exception), "找不到 docker")

    def test_missing_image_is_skipped(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            factory = DepsFactory(tmp, image_ok=False)
            with self.assertRaises(cps.Skip) as caught:
                cps.detect_provider(factory.deps())
        self.assertEqual(str(caught.exception), f"找不到映像 {cps.IMAGE_NAME}")


class DropinTests(unittest.TestCase):
    def test_dropin_content_matches_docs_example(self):
        det = cps.Detection(
            user="prov", uid=1001, gid=1001, group="prov",
            codex_dir="/home/prov/.local/state/mlp/codex",
            agy_token_file="/home/prov/.local/state/mlp/agy/antigravity-oauth-token",
            agy_onboard_dir="/home/prov/.local/state/mlp/agy-onboard",
            docker="/usr/bin/docker")
        generated = cps.dropin_text(det).splitlines()
        docs = (REPO_ROOT / "docs" / "deploy.md").read_text(encoding="utf-8")
        start = docs.index("provider 端需要的 drop-in")
        block = docs[start:].split("```ini", 1)[1].split("```", 1)[0]
        documented = [line.strip() for line in block.splitlines()
                      if line.strip() and not line.strip().startswith("#")]
        self.assertEqual([line.split("=", 1)[0] for line in documented],
                         [line.split("=", 1)[0] for line in generated])
        self.assertEqual(generated[0], "[Service]")
        self.assertIn("Group=llmgw-checker", generated)
        self.assertIn("SupplementaryGroups=docker prov", generated)

    def test_existing_dropin_is_not_rewritten(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_finish(PROBE_SERVICE)
            box.set_finish(AVAILABILITY_SERVICE)
            path = cps.dropin_path(layout)
            box.write(path, "custom\n")
            report = Report()
            with tempfile_deps() as deps:
                outcome = cps.run(layout, layout.tag_dir(FAKE_TAG), report, deps=deps)
            self.assertFalse(outcome.hard_failure)
            self.assertEqual(box.read(path), "custom\n")

    def test_idempotent_when_dropin_and_timer_exist(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.write(cps.dropin_path(layout), "[Service]\n")
            box.set_unit_enabled(PROBE_TIMER)
            box.set_active(PROBE_TIMER)
            report = Report()
            with tempfile_deps() as deps:
                outcome = cps.run(layout, layout.tag_dir(FAKE_TAG), report, deps=deps)
            self.assertFalse(outcome.hard_failure)
            self.assertTrue(report.has_todo is False)
            self.assertIn("已設定（不重複觸發）", "\n".join(report.lines))
            self.assertEqual(box.actions(), [])


class StageTests(unittest.TestCase):
    def run_stage(self, box, deps, *, report=None):
        layout = Layout.from_env(box.env)
        return cps.run(layout, layout.tag_dir(FAKE_TAG), report or Report(), deps=deps)

    def test_summary_line_is_fixed_and_has_no_values(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_finish(PROBE_SERVICE)
            box.set_finish(AVAILABILITY_SERVICE)
            report = Report()
            items = [
                {"id": "chatgpt-personal", "source": "probe", "available": True},
                {"id": "antigravity-gemini", "source": "cooldown", "available": False},
                {"id": "antigravity-claude-oss", "source": "manual", "available": True},
            ]
            with tempfile_deps(availability=lambda: {"items": items}) as deps:
                outcome = self.run_stage(box, deps, report=report)
            self.assertFalse(outcome.hard_failure)
            line = "\n".join(report.lines)
            self.assertIn(
                "CLI 探測：codex=probe/true agy-gemini=cooldown/false "
                "agy-claude-oss=manual/true claude=-", line)
            self.assertNotIn(CANARY, line)
            self.assertNotIn(str(box.root), line)

    def test_timeout_is_not_a_hard_failure_and_is_marked(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            report = Report()
            # 假時鐘：start 回 0 但 unit 一直是 active，時鐘推進到上限即逾時。
            with tempfile_deps() as deps:
                deps.run = lambda argv, **kwargs: (
                    runmod.run(argv, **kwargs) if argv[0] == layout.systemctl
                    else completed(argv, 0))
                outcome = self.run_stage(box, deps, report=report)
            self.assertFalse(outcome.hard_failure)
            self.assertIn(" timeout", report.lines[-1])
            self.assertNotIn(" failed", report.lines[-1])
            self.assertNotIn(f"disable --now {PROBE_TIMER}", box.actions())

    def test_start_and_wait_uses_injected_clock(self):
        """低-3：等待與計時都走注入的 deps（不靠牆鐘）。"""
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            with tempfile_deps() as deps:
                calls = []
                advance = deps.sleep

                def sleep(seconds):
                    calls.append(seconds)
                    advance(seconds)

                deps.sleep = sleep
                deps.run = lambda argv, **kwargs: (
                    runmod.run(argv, **kwargs) if argv[0] == layout.systemctl
                    else completed(argv, 0))
                # R2-3：FakeClock 的 monotonic 上限會讓誤用真 sleep 的實作轉紅而不是卡住；
                # 不 patch 全域 time.sleep（subprocess 等待自己會用，R3-1）。
                state = cps._start_and_wait(layout, PROBE_SERVICE, 2.0, deps)
            self.assertEqual(state, cps.START_TIMEOUT)
            self.assertTrue(calls)

    def test_start_run_timeout_is_marked_timeout(self):
        """R2-2：deps.run 逾時（RunError('timeout')）是 timeout，不是 failed。"""
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)

            def timeout_run(argv, **kwargs):
                raise runmod.RunError("timeout", argv)

            with tempfile_deps(run=timeout_run) as deps:
                state = cps._start_and_wait(layout, PROBE_SERVICE, 2.0, deps)
        self.assertEqual(state, cps.START_TIMEOUT)

    def test_start_run_other_error_is_marked_failed(self):
        """R2-2：run 的其他 RunError（非逾時）仍是 failed。"""
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)

            def oserror_run(argv, **kwargs):
                raise runmod.RunError("oserror", argv)

            with tempfile_deps(run=oserror_run) as deps:
                state = cps._start_and_wait(layout, PROBE_SERVICE, 2.0, deps)
        self.assertEqual(state, cps.START_FAILED)

    def test_start_failure_is_marked_failed_not_timeout(self):
        """低-1：`systemctl start` 非零是 failed，不是 timeout，也不回滾。"""
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_start_fail(PROBE_SERVICE)
            box.set_finish(AVAILABILITY_SERVICE)
            report = Report()
            with tempfile_deps() as deps:
                deps.run = lambda argv, **kwargs: (
                    runmod.run(argv, **kwargs) if argv[0] == layout.systemctl
                    else completed(argv, 0))
                outcome = self.run_stage(box, deps, report=report)
            self.assertFalse(outcome.hard_failure)
            self.assertIn(" failed", report.lines[-1])
            self.assertNotIn(" timeout", report.lines[-1])
            self.assertNotIn(f"disable --now {PROBE_TIMER}", box.actions())

    def test_probe_keys_failure_is_marked_and_does_not_rollback(self):
        """低-2：probe-keys sync 失敗只在摘要留固定標示，不算硬失敗。"""
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_finish(PROBE_SERVICE)
            box.set_finish(AVAILABILITY_SERVICE)
            report = Report()
            with tempfile_deps(probe_keys=lambda layout, group: False) as deps:
                outcome = self.run_stage(box, deps, report=report)
            self.assertFalse(outcome.hard_failure)
            self.assertTrue(report.lines[-1].startswith("ok cli-probe"))
            self.assertIn(" probe-keys-failed", report.lines[-1])
            self.assertNotIn(f"disable --now {PROBE_TIMER}", box.actions())
            self.assertNotIn(str(box.root), report.lines[-1])

    def test_verify_failure_restores_dropin_and_reports_fail(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)

            def analyze_fail(argv, **kwargs):
                if argv[0] == "fake-systemd-analyze":
                    return completed(argv, 1)
                return completed(argv, 0)

            report = Report()
            with tempfile_deps(run=analyze_fail) as deps:
                outcome = self.run_stage(box, deps, report=report)
            self.assertTrue(outcome.hard_failure)
            self.assertFalse(os.path.lexists(cps.dropin_path(layout)))
            self.assertIn("系統單位驗證失敗", "\n".join(report.lines))
            self.assertIn(f"disable --now {PROBE_TIMER}", box.actions())

    def test_verify_timeout_is_hard_failure_and_rolls_back(self):
        """R2-4（PM 裁定）：verify 逾時無法保證 drop-in 有效，維持硬失敗並回滾。"""
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)

            def analyze_timeout(argv, **kwargs):
                if argv[0] == "fake-systemd-analyze":
                    raise runmod.RunError("timeout", argv)
                return completed(argv, 0)

            report = Report()
            with tempfile_deps(run=analyze_timeout) as deps:
                outcome = self.run_stage(box, deps, report=report)
            self.assertTrue(outcome.hard_failure)
            self.assertFalse(os.path.lexists(cps.dropin_path(layout)))
            self.assertIn(f"disable --now {PROBE_TIMER}", box.actions())

    def test_enable_failure_restores_dropin_and_reports_fail(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_enable_fail(PROBE_TIMER)
            report = Report()
            with tempfile_deps() as deps:
                outcome = self.run_stage(box, deps, report=report)
            self.assertTrue(outcome.hard_failure)
            self.assertFalse(os.path.lexists(cps.dropin_path(layout)))
            self.assertIn("啟用 timer 失敗", "\n".join(report.lines))

    def test_dropin_is_written_atomically_with_mode_0644(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_finish(PROBE_SERVICE)
            box.set_finish(AVAILABILITY_SERVICE)
            with tempfile_deps() as deps:
                cps.run(layout, layout.tag_dir(FAKE_TAG), Report(), deps=deps)
            path = cps.dropin_path(layout)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            self.assertTrue(box.read(path).startswith("[Service]\nUser="))

    def test_pre_existing_dropin_dir_mode_is_not_changed(self):
        """R2-7：只 chmod 本次新建的 .d；先前就存在的目錄權限不動。"""
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_finish(PROBE_SERVICE)
            box.set_finish(AVAILABILITY_SERVICE)
            directory = os.path.dirname(cps.dropin_path(layout))
            os.makedirs(directory, exist_ok=True)
            os.chmod(directory, 0o700)
            with tempfile_deps() as deps:
                cps.run(layout, layout.tag_dir(FAKE_TAG), Report(), deps=deps)
            self.assertEqual(stat.S_IMODE(os.stat(directory).st_mode), 0o700)

    def test_probe_keys_runs_with_provider_group(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_finish(PROBE_SERVICE)
            box.set_finish(AVAILABILITY_SERVICE)
            seen = []
            with tempfile_deps(
                    probe_keys=lambda layout, group: seen.append(group) or True) as deps:
                cps.run(layout, layout.tag_dir(FAKE_TAG), Report(), deps=deps)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0], __import__("grp").getgrgid(os.getgid()).gr_name)

    def test_no_probe_units_means_no_output(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            report = Report()
            with tempfile_deps() as deps:
                outcome = cps.run(layout, layout.tag_dir(FAKE_TAG), report, deps=deps)
            self.assertFalse(outcome.applicable)
            self.assertEqual(report.lines, [])

    def test_detection_skip_is_one_line_and_not_hard(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            report = Report()
            with tempfile_deps(home_root="/nonexistent-home-root") as deps:
                outcome = cps.run(layout, layout.tag_dir(FAKE_TAG), report, deps=deps)
            self.assertTrue(outcome.applicable)
            self.assertFalse(outcome.hard_failure)
            self.assertEqual(len(report.lines), 1)
            self.assertIn("未自動設定", report.lines[0])


class DefaultDepsTests(unittest.TestCase):
    """中-1：正式路徑的 deps 是固定值，不讀測試用環境變數。"""

    def test_default_deps_ignore_environment(self):
        # R2-1：不只要擋 layout.env，也要擋直接讀 os.environ 的回歸。
        values = {
            "LLMGW_PROBE_HOME_ROOT": "/tmp/not-home",
            "LLMGW_SYSTEMD_ANALYZE": "/tmp/not-analyze",
            "LLMGW_PROBE_CLI_WAIT": "1",
            "LLMGW_PROBE_AVAILABILITY_WAIT": "1",
        }
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            with mock.patch.dict(os.environ, values):
                layout.env.update(values)
                deps = cps.default_deps(layout)
        self.assertEqual(deps.home_root, "/home")
        self.assertEqual(deps.analyze, "systemd-analyze")
        self.assertEqual(deps.probe_wait, cps.PROBE_WAIT_SECONDS)
        self.assertEqual(deps.availability_wait, cps.AVAILABILITY_WAIT_SECONDS)
        self.assertTrue(callable(deps.availability))

    def test_no_test_seam_constants_in_module(self):
        for name in ("ENV_HOME_ROOT", "ENV_ANALYZE", "ENV_PROBE_WAIT",
                     "ENV_AVAILABILITY_WAIT"):
            self.assertFalse(hasattr(cps, name), name)


class ValueValidationTests(unittest.TestCase):
    """中-2：要寫進 drop-in 的值含不安全字元就跳過（每種字元一例）。"""

    BAD_CHARS = (" ", "%", '"', "\\", "\n", "\x01")

    def test_path_with_unsafe_char_is_skipped_without_write_or_rollback(self):
        for char in self.BAD_CHARS:
            user_dir = "prov" + char
            with self.subTest(char=repr(char)):
                with Sandbox() as box:
                    layout = Layout.from_env(box.env)
                    install_probe_units(box)
                    report = Report()
                    with tempfile_deps(user_dir=user_dir) as deps:
                        outcome = cps.run(layout, layout.tag_dir(FAKE_TAG),
                                          report, deps=deps)
                    self.assertTrue(outcome.applicable)
                    self.assertFalse(outcome.hard_failure)
                    self.assertEqual(len(report.lines), 1)
                    self.assertTrue(report.lines[0].startswith("todo cli-probe"))
                    self.assertIn("不允許的字元", report.lines[0])
                    self.assertNotIn("prov", report.lines[0])
                    self.assertFalse(os.path.lexists(cps.dropin_path(layout)))
                    self.assertFalse(os.path.isdir(
                        os.path.dirname(cps.dropin_path(layout))))
                    self.assertEqual(box.actions(), [])

    def test_unsafe_user_group_or_image_is_rejected(self):
        base = dict(user="prov", uid=1001, gid=1001, group="prov",
                    codex_dir="/home/prov/.local/state/mlp/codex",
                    agy_token_file="/home/prov/.local/state/mlp/agy/token",
                    agy_onboard_dir="/home/prov/.local/state/mlp/agy-onboard",
                    docker="/usr/bin/docker", image=cps.IMAGE_NAME)
        for field, char in (("user", " "), ("group", "%"), ("image", '"')):
            with self.subTest(field=field, char=repr(char)):
                values = dict(base)
                values[field] = values[field] + char
                with self.assertRaises(cps.Skip) as caught:
                    cps.check_detection(cps.Detection(**values))
                self.assertIn("不允許的字元", str(caught.exception))
                self.assertNotIn(char, str(caught.exception))


class WriteFailureTests(unittest.TestCase):
    """中-3／中-4：寫 drop-in 失敗也要清掉本次新建的目錄、停 timer、硬失敗。"""

    def _run(self, box, *, pre_existing_dir=False):
        layout = Layout.from_env(box.env)
        install_probe_units(box)
        path = cps.dropin_path(layout)
        directory = os.path.dirname(path)
        if pre_existing_dir:
            os.makedirs(directory, exist_ok=True)
        report = Report()
        fake_atomic = SimpleNamespace(
            write_text=mock.Mock(side_effect=OSError("disk full")))
        with tempfile_deps() as deps:
            with mock.patch.object(cps, "atomic", fake_atomic):
                outcome = cps.run(layout, layout.tag_dir(FAKE_TAG), report, deps=deps)
        return layout, path, directory, report, outcome

    def test_write_failure_removes_new_dir_and_reports_hard_failure(self):
        with Sandbox() as box:
            layout, path, directory, report, outcome = self._run(box)
            self.assertTrue(outcome.hard_failure)
            self.assertTrue(outcome.applicable)
            self.assertIn("寫 drop-in 失敗", report.lines[-1])
            self.assertFalse(os.path.lexists(path))
            self.assertFalse(os.path.isdir(directory))
            self.assertIn(f"disable --now {PROBE_TIMER}", box.actions())
            self.assertIn("daemon-reload daemon-reload", box.actions())

    def test_write_failure_keeps_pre_existing_dir(self):
        with Sandbox() as box:
            layout, path, directory, report, outcome = self._run(
                box, pre_existing_dir=True)
            self.assertTrue(outcome.hard_failure)
            self.assertTrue(os.path.isdir(directory))
            self.assertFalse(os.path.lexists(path))

    def test_write_failure_with_timer_already_enabled_still_disables_it(self):
        with Sandbox() as box:
            layout = Layout.from_env(box.env)
            install_probe_units(box)
            box.set_unit_enabled(PROBE_TIMER)   # 先前已 enabled（drop-in 被刪掉的情形）
            report = Report()
            fake_atomic = SimpleNamespace(
                write_text=mock.Mock(side_effect=OSError("disk full")))
            with tempfile_deps() as deps:
                with mock.patch.object(cps, "atomic", fake_atomic):
                    outcome = cps.run(layout, layout.tag_dir(FAKE_TAG), report, deps=deps)
            self.assertTrue(outcome.hard_failure)
            self.assertIn(f"disable --now {PROBE_TIMER}", box.actions())


class tempfile_deps:
    """暫存 home 樹＋Deps；`with` 用完清掉。"""

    def __init__(self, **extra):
        self.extra = extra
        self._tmp = None

    def __enter__(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        extra = dict(self.extra)
        user_dir = extra.pop("user_dir", "prov")
        self.factory = DepsFactory(self._tmp.name, user_dir=user_dir)
        return self.factory.deps(**extra)

    def __exit__(self, *exc):
        self._tmp.cleanup()


class UpgradeIntegrationTests(unittest.TestCase):
    """走 upgrade 的完整路徑；deps 換成假的，系統指令仍是沙箱的假 systemctl。"""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.box.install_state(FAKE_TAG)
        self.box.write(self.box.etc("llmgateway.env"), 'LGW_API_PORT="8480"\n')
        self.box.write(self.box.unit("llmgateway.service"),
                       f"[Unit]\n# llmgateway {FAKE_TAG}\n")
        self.box.write(self.box.unit("llmgateway-tunnel.service"),
                       f"[Unit]\n# tunnel {FAKE_TAG}\n")
        self.box.set_active("llmgateway.service")
        self.box.set_active("llmgateway-tunnel.service")
        # 新版才有 probe-cli unit（假的 git 從 template 複製）。
        for name in (PROBE_SERVICE, PROBE_TIMER, AVAILABILITY_SERVICE):
            self.box.write(os.path.join(self.box.template, "deploy", "units", name),
                           f"[Unit]\n# {name}\n")
        self.box.set_finish(PROBE_SERVICE)
        self.box.set_finish(AVAILABILITY_SERVICE)
        self.tmp = __import__("tempfile").TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.factory = DepsFactory(self.tmp.name)
        self.layout = Layout.from_env(self.box.env)

    def deps(self, *, analyze_rc=0, availability=None):
        layout = self.layout

        def runner(argv, **kwargs):
            if argv[0] == str(self.factory.docker):
                return completed(argv, 0)
            if argv[0] == "fake-systemd-analyze":
                return completed(argv, analyze_rc)
            if argv[0] == layout.systemctl:
                return runmod.run(argv, **kwargs)
            return completed(argv, 0)

        return self.factory.deps(
            run=runner, analyze="fake-systemd-analyze",
            probe_wait=1.0, availability_wait=1.0,
            availability=availability or (lambda: {"items": [
                {"id": "chatgpt-personal", "source": "probe", "available": True},
            ]}),
            probe_keys=lambda layout, group: True)

    def upgrade(self):
        rc, out, err = self.box.run_cli(["upgrade", "--tag", NEW_TAG],
                                        env=dict(self.box.env))
        return rc, out, err

    def test_upgrade_sets_up_probe_and_prints_one_summary_line(self):
        with mock.patch.object(cps, "default_deps", return_value=self.deps()):
            rc, out, err = self.upgrade()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("CLI 探測：", out)
        summary = [line for line in out.splitlines() if "CLI 探測：" in line]
        self.assertEqual(len(summary), 1, out)
        self.assertIn(f"enable --now {PROBE_TIMER}", self.box.actions())
        self.assertIn(f"start {PROBE_SERVICE}", self.box.actions())
        self.assertTrue(os.path.isfile(cps.dropin_path(self.layout)))

    def test_verify_failure_rolls_back_whole_upgrade(self):
        with mock.patch.object(cps, "default_deps",
                               return_value=self.deps(analyze_rc=1)):
            rc, out, err = self.upgrade()
        self.assertEqual(rc, 1, out + err)
        self.assertEqual(self.box.read(os.path.join(self.box.current_link, ".lgw-tag")).strip(),
                         FAKE_TAG)
        self.assertFalse(os.path.lexists(cps.dropin_path(self.layout)))
        self.assertFalse(os.path.lexists(self.box.unit(PROBE_TIMER)))
        self.assertIn(f"disable --now {PROBE_TIMER}", self.box.actions())
        self.assertIn("fail cli-probe", out)

    def test_enable_failure_rolls_back_whole_upgrade(self):
        self.box.set_enable_fail(PROBE_TIMER)
        with mock.patch.object(cps, "default_deps", return_value=self.deps()):
            rc, out, err = self.upgrade()
        self.assertEqual(rc, 1, out + err)
        self.assertEqual(self.box.read(os.path.join(self.box.current_link, ".lgw-tag")).strip(),
                         FAKE_TAG)
        self.assertFalse(os.path.lexists(cps.dropin_path(self.layout)))

    def test_write_failure_rolls_back_whole_upgrade(self):
        """中-3／中-4：寫 drop-in 失敗也走既有整段回滾。"""
        fake_atomic = SimpleNamespace(
            write_text=mock.Mock(side_effect=OSError("disk full")))
        with mock.patch.object(cps, "default_deps", return_value=self.deps()):
            with mock.patch.object(cps, "atomic", fake_atomic):
                rc, out, err = self.upgrade()
        self.assertEqual(rc, 1, out + err)
        self.assertEqual(self.box.read(os.path.join(self.box.current_link, ".lgw-tag")).strip(),
                         FAKE_TAG)
        self.assertFalse(os.path.lexists(cps.dropin_path(self.layout)))
        self.assertIn("fail cli-probe", out)
        self.assertIn(f"disable --now {PROBE_TIMER}", self.box.actions())


if __name__ == "__main__":
    unittest.main()
