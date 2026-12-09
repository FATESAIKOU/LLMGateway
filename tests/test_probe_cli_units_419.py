"""#419 PR-B：llmgateway-probe-cli.{service,timer} 的 unit 內容、探索與回滾（不啟用）。"""

from __future__ import annotations

import os
import unittest

try:
    from .lgwctl_fakes import Sandbox
    from .test_lgwctl_install import _UnitFields
except ImportError:  # python3 -m unittest discover -s tests
    from lgwctl_fakes import Sandbox
    from test_lgwctl_install import _UnitFields

from lgwctl import layout as layoutmod
from lgwctl import units as unitsmod
from lgwctl.report import Report

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIT_DIR = os.path.join(REPO_ROOT, "deploy", "units")
SERVICE = "llmgateway-probe-cli.service"
TIMER = "llmgateway-probe-cli.timer"
PROBE_UNITS = (SERVICE, TIMER)


def _read_unit(name: str) -> str:
    with open(os.path.join(UNIT_DIR, name), encoding="utf-8") as fh:
        return fh.read()


class ProbeCliServiceUnitTests(unittest.TestCase):
    def setUp(self):
        self.unit = _UnitFields(_read_unit(SERVICE))

    def test_service_keys(self):
        expected = {
            "Type": "oneshot",
            "RuntimeDirectory": "llmgateway-probe",
            "RuntimeDirectoryMode": "0750",
            "RuntimeDirectoryPreserve": "yes",
            "WorkingDirectory": "/opt/llmgateway/current",
            "ExecStartPre": "-+/usr/local/bin/llmgwctl probe-keys sync",
            "ExecStart": "/usr/bin/python3 ops-scripts/lgw-probe-cli",
            "ExecStartPost": "-+/usr/bin/systemctl start --no-block llmgateway-availability.service",
            "NoNewPrivileges": "true",
        }
        for key, value in expected.items():
            self.assertEqual(self.unit.values("Service", key), [value], key)

    def test_exec_start_post_follows_exec_start_and_triggers_availability(self):
        # #454：oneshot 探測成功後以 root 非阻塞觸發 checker 提交，避免等下一輪 30 分鐘
        self.assertEqual(self.unit.values("Service", "Type"), ["oneshot"])
        service_keys = [
            (key, value, line)
            for (section, key, value, line) in self.unit.entries
            if section == "Service"
        ]
        exec_start_lines = [line for (key, _v, line) in service_keys if key == "ExecStart"]
        exec_post = [(v, line) for (key, v, line) in service_keys if key == "ExecStartPost"]
        self.assertEqual(len(exec_start_lines), 1)
        self.assertEqual(len(exec_post), 1)
        post_val, post_line = exec_post[0]
        self.assertGreater(post_line, exec_start_lines[0])
        self.assertTrue(post_val.startswith("-+"), post_val)
        self.assertIn("--no-block", post_val)
        self.assertIn("llmgateway-availability.service", post_val)

    def test_user_group_are_not_hardcoded(self):
        # host-specific：User／Group 只由 drop-in 提供（C-9）
        self.assertEqual(self.unit.values("Service", "User"), [])
        self.assertEqual(self.unit.values("Service", "Group"), [])
        self.assertEqual(self.unit.values("Service", "SupplementaryGroups"), [])

    def test_no_install_section(self):
        sections = {section for (section, _key, _value, _line) in self.unit.entries}
        self.assertNotIn("Install", sections)


class ProbeCliTimerUnitTests(unittest.TestCase):
    def setUp(self):
        self.unit = _UnitFields(_read_unit(TIMER))

    def test_timer_keys(self):
        self.assertEqual(self.unit.values("Timer", "Unit"), [SERVICE])
        self.assertEqual(self.unit.values("Timer", "OnUnitActiveSec"), ["30min"])
        self.assertEqual(self.unit.values("Timer", "Persistent"), ["false"])
        self.assertEqual(self.unit.values("Install", "WantedBy"), ["timers.target"])

    def test_no_oncalendar(self):
        self.assertEqual(self.unit.every("OnCalendar"), [])


class ProbeCliDiscoveryTests(unittest.TestCase):
    def test_names_match_discovery_pattern(self):
        for name in PROBE_UNITS:
            self.assertTrue(unitsmod.is_unit_name(name), name)

    def test_version_units_include_probe_units(self):
        names = unitsmod.version_unit_names(REPO_ROOT)
        for name in PROBE_UNITS:
            self.assertIn(name, names)


class ProbeCliRollbackTests(unittest.TestCase):
    def test_rollback_disables_timer_before_service_and_removes_files(self):
        with Sandbox() as box:
            layout = layoutmod.Layout.from_env(box.env)
            os.makedirs(layout.unit_dir, exist_ok=True)
            for name in PROBE_UNITS:
                with open(layout.unit_file(name), "w", encoding="utf-8") as fh:
                    fh.write("[Unit]\n")
            new_tag_dir = layout.tag_dir("lgw-v0.2.0")
            os.makedirs(os.path.join(new_tag_dir, "deploy", "units"), exist_ok=True)
            for name in PROBE_UNITS:
                with open(os.path.join(new_tag_dir, "deploy", "units", name), "w", encoding="utf-8") as fh:
                    fh.write(_read_unit(name))
            old_tag_dir = layout.tag_dir("lgw-v0.1.0")
            os.makedirs(old_tag_dir, exist_ok=True)
            report = Report()
            ok = unitsmod.remove_missing_optional_units(layout, old_tag_dir, report,
                                                        from_dirs=(new_tag_dir,))
            self.assertTrue(ok)
            for name in PROBE_UNITS:
                self.assertFalse(os.path.lexists(layout.unit_file(name)))
            actions = box.actions()
            timer_disable = f"disable --now {TIMER}"
            service_disable = f"disable --now {SERVICE}"
            self.assertIn(timer_disable, actions)
            self.assertIn(service_disable, actions)
            self.assertLess(actions.index(timer_disable), actions.index(service_disable))


if __name__ == "__main__":
    unittest.main()
