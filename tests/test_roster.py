"""角色名冊解析器（lgwd.roster）的測試：default_harness 文法（C-2，@version 選用）。只用假資料。"""

import json
import unittest
from pathlib import Path

from lgwd.policy import ROLES, SELECTABLE_ROLES
from lgwd.roster import MAX_BYTES, RosterError, parse

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "role-roster.json"


def _raw(default_harness):
    return json.dumps({
        "schema": 1,
        "roles": [{
            "name": "PM",
            "single": True,
            "default_harness": default_harness,
            "harness_required": True,
        }],
    }).encode("utf-8")


def _harness_of(default_harness):
    return parse(_raw(default_harness)).roles[0].default_harness


class DefaultHarnessAcceptTests(unittest.TestCase):
    def test_null_is_accepted(self):
        self.assertIsNone(_harness_of(None))

    def test_namespace_name_without_version_is_accepted(self):
        # 缺 @version 合法：解析為最新版，與 MAS 現行 harness 同效。
        self.assertEqual(_harness_of("atelier:worker-team-arch"), "atelier:worker-team-arch")

    def test_namespace_name_with_version_is_accepted(self):
        self.assertEqual(_harness_of("atelier:worker-team-pm@v11"), "atelier:worker-team-pm@v11")

    def test_segments_may_contain_dot_underscore_dash_after_first_char(self):
        for value in ("a:b", "a1:b.c_d-e", "A0:B9", "x:y@1.2_3-4", "x:y@v1.0"):
            with self.subTest(value=value):
                self.assertEqual(_harness_of(value), value)

    def test_length_boundaries(self):
        # 256 ASCII 字元合法（"a:" + 254 字元名稱）。
        at_limit = "a:" + "b" * 254
        self.assertEqual(len(at_limit), 256)
        self.assertEqual(_harness_of(at_limit), at_limit)


class DefaultHarnessRejectTests(unittest.TestCase):
    def assertRejected(self, value):
        with self.subTest(value=value):
            with self.assertRaises(RosterError):
                parse(_raw(value))

    def test_missing_namespace_or_name_is_rejected(self):
        for value in ("a", "a:", ":b", ":", "@v1", "a@v1", "a:@v1", ":b@v1"):
            self.assertRejected(value)

    def test_empty_version_after_at_is_rejected(self):
        self.assertRejected("a:b@")

    def test_multiple_at_signs_are_rejected(self):
        self.assertRejected("a:b@c@d")

    def test_whitespace_is_rejected(self):
        for value in ("a :b", "a: b", "a:b @c", "a:b@c ", " a:b", "a:b\n", "a:b@c\n"):
            self.assertRejected(value)

    def test_segment_must_start_with_alnum(self):
        for value in ("-a:b", "a:.b", "a:b@-c", "a:b@_c", "a:b@.c", "_a:b"):
            self.assertRejected(value)

    def test_non_ascii_is_rejected(self):
        for value in ("é:b", "a:β", "a:b@ｖ1"):
            self.assertRejected(value)

    def test_over_256_characters_is_rejected(self):
        self.assertRejected("a:" + "b" * 255)

    def test_empty_string_is_rejected(self):
        self.assertRejected("")

    def test_non_string_is_rejected(self):
        for value in (1, ["a:b"], {"a": "b"}, True):
            with self.subTest(value=value):
                with self.assertRaises(RosterError):
                    parse(_raw(value))


def _doc(roles=None, **top):
    if roles is None:
        roles = [{"name": "PM", "single": True,
                  "default_harness": None, "harness_required": False}]
    obj = {"schema": 1, "roles": roles}
    obj.update(top)
    return json.dumps(obj).encode("utf-8")


def _role(name="PM", **over):
    entry = {"name": name, "single": True,
             "default_harness": None, "harness_required": False}
    entry.update(over)
    return entry


class RosterDocumentTests(unittest.TestCase):
    """C-1：嚴格 UTF-8 JSON、頂層與每筆的鍵、型別、大小與重複鍵。"""

    def assertRejected(self, raw, label=""):
        with self.subTest(label):
            with self.assertRaises(RosterError):
                parse(raw)

    def test_minimal_valid_document_is_accepted(self):
        self.assertEqual(parse(_doc()).roles[0].role, "PM")

    def test_utf8_bom_is_rejected(self):
        self.assertRejected(b"\xef\xbb\xbf" + _doc(), "utf-8 bom")

    def test_utf16_and_utf32_boms_are_rejected(self):
        body = _doc()
        self.assertRejected(b"\xff\xfe" + body.decode().encode("utf-16-le"), "utf-16 le bom")
        self.assertRejected(b"\xfe\xff" + body.decode().encode("utf-16-be"), "utf-16 be bom")
        self.assertRejected(b"\xff\xfe\x00\x00" + body.decode().encode("utf-32-le"), "utf-32 le bom")
        self.assertRejected(b"\x00\x00\xfe\xff" + body.decode().encode("utf-32-be"), "utf-32 be bom")

    def test_invalid_utf8_is_rejected(self):
        self.assertRejected(_doc().replace(b"PM", b"P\xffM"), "invalid utf-8")

    def test_size_limit_is_one_mib_exactly(self):
        base = _doc()
        padded = base + b" " * (MAX_BYTES - len(base))
        self.assertEqual(len(padded), MAX_BYTES)
        self.assertEqual(parse(padded).roles[0].role, "PM")
        self.assertRejected(padded + b" ", "one byte over the limit")

    def test_duplicate_object_keys_are_rejected(self):
        raw = b'{"schema":1,"schema":1,"roles":[{"name":"PM","single":true,' \
              b'"default_harness":null,"harness_required":false}]}'
        self.assertRejected(raw, "duplicate top-level key")
        raw = b'{"schema":1,"roles":[{"name":"PM","name":"PM","single":true,' \
              b'"default_harness":null,"harness_required":false}]}'
        self.assertRejected(raw, "duplicate role key")

    def test_duplicate_role_names_are_rejected(self):
        self.assertRejected(_doc([_role("PM"), _role("PM")]), "duplicate role")

    def test_nonfinite_numbers_are_rejected(self):
        for token in (b"NaN", b"Infinity", b"-Infinity"):
            raw = b'{"schema":1,"roles":[{"name":"PM","single":true,' \
                  b'"default_harness":null,"harness_required":false,"x":' + token + b'}]}'
            self.assertRejected(raw, token)

    def test_schema_must_be_integer_one(self):
        for value in (2, 0, 1.0, True, "1", None):
            self.assertRejected(json.dumps({"schema": value, "roles": [_role()]}).encode(),
                                repr(value))

    def test_roles_must_be_nonempty_array(self):
        self.assertRejected(_doc([]), "empty roles")
        self.assertRejected(json.dumps({"schema": 1, "roles": {"PM": _role()}}).encode(), "object")

    def test_missing_or_unknown_keys_are_rejected(self):
        for missing in ("name", "single", "default_harness", "harness_required"):
            entry = _role()
            del entry[missing]
            self.assertRejected(_doc([entry]), "missing " + missing)
        self.assertRejected(_doc([_role(extra=1)]), "unknown role key")
        self.assertRejected(_doc(extra=1), "unknown top-level key")
        self.assertRejected(json.dumps({"roles": [_role()]}).encode(), "missing schema")

    def test_flags_must_be_booleans(self):
        for value in ("true", 1, 0, None):
            self.assertRejected(_doc([_role(single=value)]), "single=" + repr(value))
            self.assertRejected(_doc([_role(harness_required=value)]),
                                "harness_required=" + repr(value))

    def test_not_json_is_rejected(self):
        self.assertRejected(b"{not json", "syntax")
        self.assertRejected(b"", "empty")


class RoleNameTests(unittest.TestCase):
    """C-2：角色名 1–64 ASCII、``[A-Za-z][A-Za-z0-9_-]*``、精確且區分大小寫。"""

    def name_ok(self, name):
        return parse(_doc([_role(name)])).roles[0].role

    def assertNameRejected(self, name):
        with self.subTest(name=name):
            with self.assertRaises(RosterError):
                parse(_doc([_role(name)]))

    def test_case_is_preserved_and_significant(self):
        self.assertEqual(self.name_ok("PM"), "PM")
        self.assertEqual(self.name_ok("pm"), "pm")  # 解析器接受；查詢端精確比對

    def test_valid_shapes_are_accepted(self):
        for name in ("a", "PMO", "worker_1", "w-2", "A" * 64):
            self.assertEqual(self.name_ok(name), name)

    def test_trailing_newline_is_rejected(self):
        self.assertNameRejected("PM\n")

    def test_invalid_names_are_rejected(self):
        for name in ("", "1PM", "-pm", "_pm", "P M", " PM", "PM ", "P.M", "PM/x",
                     "é", "A" * 65):
            self.assertNameRejected(name)


class FixtureDriftTests(unittest.TestCase):
    """C-3（過渡 CI 閘門）：公開 fixture 的角色集合恰等於 ROLES；SELECTABLE_ROLES 是其子集。

    執行期解析不做這個檢查；這裡只是讓 fixture 與政策漂移時 CI 會紅。
    """

    def test_fixture_parses(self):
        roster = parse(FIXTURE.read_bytes())
        self.assertTrue(roster.roles)

    def test_fixture_role_set_equals_policy_roles(self):
        names = [item.role for item in parse(FIXTURE.read_bytes()).roles]
        self.assertEqual(set(names), set(ROLES))
        self.assertEqual(len(names), len(set(names)))

    def test_selectable_roles_are_a_subset_of_fixture(self):
        names = {item.role for item in parse(FIXTURE.read_bytes()).roles}
        self.assertTrue(set(SELECTABLE_ROLES) <= names)


if __name__ == "__main__":
    unittest.main()
