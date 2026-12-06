"""Tests for llmgateway-availability.{service,timer} and layout/units integration."""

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
from lgwctl.layout import (
    AVAILABILITY_SERVICE_NAME,
    AVAILABILITY_TIMER_NAME,
    AVAILABILITY_UNIT_NAMES,
    OPTIONAL_UNIT_NAMES,
    UNIT_NAMES,
)
from lgwctl.report import Report

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIT_DIR = os.path.join(REPO_ROOT, "deploy", "units")


def _read_unit(name: str) -> str:
    with open(os.path.join(UNIT_DIR, name), encoding="utf-8") as fh:
        return fh.read()


class AvailabilityLayoutTests(unittest.TestCase):
    def test_layout_constants_include_availability_units(self):
        self.assertEqual(AVAILABILITY_SERVICE_NAME, "llmgateway-availability.service")
        self.assertEqual(AVAILABILITY_TIMER_NAME, "llmgateway-availability.timer")
        self.assertEqual(
            AVAILABILITY_UNIT_NAMES,
            (AVAILABILITY_TIMER_NAME, AVAILABILITY_SERVICE_NAME),
        )
        self.assertIn(AVAILABILITY_SERVICE_NAME, OPTIONAL_UNIT_NAMES)
        self.assertIn(AVAILABILITY_TIMER_NAME, OPTIONAL_UNIT_NAMES)
        self.assertEqual(UNIT_NAMES, layoutmod.CORE_UNIT_NAMES + OPTIONAL_UNIT_NAMES)


class AvailabilityServiceUnitTests(unittest.TestCase):
    def setUp(self):
        self.unit = _UnitFields(_read_unit(AVAILABILITY_SERVICE_NAME))

    def test_service_keys(self):
        expected = {
            "Type": "oneshot",
            "User": "llmgw-checker",
            "Group": "llmgw-checker",
            "SupplementaryGroups": "llmgw-avail",
            "RuntimeDirectory": "llmgateway-checker",
            "RuntimeDirectoryMode": "0700",
            "WorkingDirectory": "/opt/llmgateway/current",
            "ExecStartPre": "-+/usr/local/bin/llmgwctl probe-keys sync",
            "ExecStart": "/usr/bin/python3 -m lgwd.checker",
            "EnvironmentFile": "-/etc/llmgateway/checker-keys.env",
            "SyslogIdentifier": "llmgateway-availability",
            "TimeoutStartSec": "2min",
            "NoNewPrivileges": "true",
            "ProtectSystem": "strict",
            "PrivateTmp": "true",
            "ProtectHome": "read-only",
        }
        for key, value in expected.items():
            self.assertEqual(self.unit.values("Service", key), [value], key)

    def test_no_install_section(self):
        sections = {section for (section, _key, _value, _line) in self.unit.entries}
        self.assertNotIn("Install", sections)


class AvailabilityTimerUnitTests(unittest.TestCase):
    def setUp(self):
        self.unit = _UnitFields(_read_unit(AVAILABILITY_TIMER_NAME))

    def test_timer_keys(self):
        self.assertEqual(self.unit.values("Timer", "Unit"), [AVAILABILITY_SERVICE_NAME])
        self.assertEqual(self.unit.values("Timer", "OnBootSec"), ["2min"])
        self.assertEqual(self.unit.values("Timer", "OnUnitActiveSec"), ["30min"])
        self.assertEqual(self.unit.values("Install", "WantedBy"), ["timers.target"])

    def test_no_persistent_or_oncalendar(self):
        self.assertEqual(self.unit.every("Persistent"), [])
        self.assertEqual(self.unit.every("OnCalendar"), [])


class AvailabilityRollbackUnitsTests(unittest.TestCase):
    def test_remove_missing_optional_units_disables_timer_before_service(self):
        with Sandbox() as box:
            layout = layoutmod.Layout.from_env(box.env)
            os.makedirs(layout.unit_dir, exist_ok=True)
            for name in AVAILABILITY_UNIT_NAMES:
                with open(layout.unit_file(name), "w", encoding="utf-8") as fh:
                    fh.write("[Unit]\n")
            old_tag_dir = layout.tag_dir("lgw-v0.1.0")
            os.makedirs(old_tag_dir, exist_ok=True)
            report = Report()
            ok = unitsmod.remove_missing_optional_units(layout, old_tag_dir, report)
            self.assertTrue(ok)
            for name in AVAILABILITY_UNIT_NAMES:
                self.assertFalse(os.path.lexists(layout.unit_file(name)))
            actions = box.actions()
            timer_disable = f"disable --now {AVAILABILITY_TIMER_NAME}"
            service_disable = f"disable --now {AVAILABILITY_SERVICE_NAME}"
            self.assertIn(timer_disable, actions)
            self.assertIn(service_disable, actions)
            self.assertLess(actions.index(timer_disable), actions.index(service_disable))
