"""#417 PR 1：三條唯讀路由的 HTTP 行為（C-8、C-9、C-10、C-13、C-14、C-15）。

兩段：
- 不開認證（off）：路由、query、編碼、404／503 的 body 與 no-store 標頭；舊端點不變（C-15）。
- enforce／warn／off 的簽章與 `roles` op（C-10、C-15）：沿用 test_http_authz 的真 runtime
  與簽章工具；service 是真的 RegistryService（帶名冊與輪換表快照）。

只用假資料，不碰 /var/lib、不讀憑證。
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lgwd import roletable, roster
from lgwd.clock import FakeClock
from lgwd.http import make_api_server
from lgwd.keys import KeyStore
from lgwd.policy import load_policy
from lgwd.registry import RegistryService
from tests.auth_fakes import principal_all
from tests.test_http_authz import FORBIDDEN, UNAUTHORIZED, HttpAuthzCase, RecordingService

REPO_ROOT = Path(__file__).resolve().parent.parent
POLICY = REPO_ROOT / "policy" / "default.json"
ROTATION = REPO_ROOT / "policy" / "role-rotation.default.json"
HOST = "127.0.0.1"
NO_STORE = "no-store"
NO_CACHE = "no-cache"
PM_BODY = {"role": "PM", "single": True,
           "default_harness": "atelier:worker-team-pm@v11", "harness_required": True}
UNKNOWN = {"error": "unknown_role"}
UNAVAILABLE = {"error": "roles_unavailable"}
NOT_FOUND = {"error": "not_found"}


def roster_bytes():
    roles = [
        {"name": "PMO", "single": True, "default_harness": "atelier:worker-team-pmo@v11",
         "harness_required": True},
        dict(name="PM", single=True, default_harness="atelier:worker-team-pm@v11",
             harness_required=True),
        {"name": "impl", "single": False, "default_harness": None, "harness_required": False},
    ]
    return json.dumps({"schema": 1, "roles": roles}).encode("utf-8")


def build_service(root: Path, *, roster_value=None, table=None) -> RegistryService:
    keys = root / "keys.env"
    keys.write_text("OPENCODE_ZEN_API_KEY=fake-zen\n", encoding="utf-8")
    policy = load_policy(str(POLICY))
    return RegistryService(str(root / "llm.db"), policy, KeyStore(str(keys)), FakeClock(),
                           roles_provider=lambda: table,
                           roster_provider=lambda: roster_value)


class RosterRecordingService(RecordingService):
    """RecordingService 加上三個新方法的轉發（記下呼叫，斷言被拒者沒進業務）。"""

    def roster_list(self):
        self.calls.append(("roster_list",))
        return self.real.roster_list()

    def roster_item(self, role):
        self.calls.append(("roster_item", role))
        return self.real.roster_item(role)

    def rotation(self):
        self.calls.append(("rotation",))
        return self.real.rotation()


class OffCase(unittest.TestCase):
    """不開認證的 HTTP 測試基底。"""

    def serve(self, service):
        self._server = make_api_server(service, HOST, 0)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        host, port = self._server.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        if hasattr(self, "_server"):
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)

    def call(self, method, path):
        req = urllib.request.Request(self.base + path, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"null"), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null"), exc.headers

    def assertNoStore(self, headers):
        self.assertEqual(headers.get("Cache-Control"), NO_STORE)
        self.assertEqual(headers.get("Pragma"), NO_CACHE)


class RosterRouteTests(OffCase):
    """C-8、C-9、C-13、C-15（off）：有快照、無快照、查無角色、路徑與 query。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.table = roletable.load_valid(str(ROTATION), load_policy(str(POLICY)))
        self.roster = roster.parse(roster_bytes())

    def start(self, *, roster_value=None, table=None):
        root = Path(tempfile.mkdtemp(dir=self._tmp.name))
        self.serve(build_service(root, roster_value=roster_value, table=table))

    def test_single_role_returns_exact_body_with_no_store(self):  # C-8、C-15
        self.start(roster_value=self.roster, table=self.table)
        status, body, headers = self.call("GET", "/v1/roster/PM")
        self.assertEqual((status, body), (200, PM_BODY))
        self.assertNoStore(headers)

    def test_percent_encoding_is_decoded_once_and_matched_exactly(self):  # C-8
        self.start(roster_value=self.roster, table=self.table)
        self.assertEqual(self.call("GET", "/v1/roster/%50M")[:2], (200, PM_BODY))
        self.assertEqual(self.call("GET", "/v1/roster/pm")[:2], (404, UNKNOWN))

    def test_double_encoding_is_not_decoded_twice(self):  # C-8、M14（安全）
        # 路由先依原始 "/" 切段、再解碼一次。%2550 解一次得字面 "%50M"：是一段合法的
        # 角色字串但不是任何角色，精確比對不到，所以現況回 404 unknown_role（路徑形狀
        # 合法，不會落到 not_found）。若改成解碼兩次會得到 "PM" 而回 200，這裡會轉紅。
        self.start(roster_value=self.roster, table=self.table)
        status, body, headers = self.call("GET", "/v1/roster/%2550M")
        self.assertEqual((status, body), (404, UNKNOWN))
        self.assertNoStore(headers)
        # %2F 解碼後含斜線，仍是單段、查無此角色：同樣 404 unknown_role，不會被當成多段路徑。
        self.assertEqual(self.call("GET", "/v1/roster/PM%2FX")[:2], (404, UNKNOWN))
        self.assertEqual(self.call("GET", "/v1/roster/%252F")[:2], (404, UNKNOWN))

    def test_query_is_ignored_for_new_routes(self):  # C-8
        self.start(roster_value=self.roster, table=self.table)
        for query in ("?agent=opencode", "?agent=a&agent=b&data=real", "?x=", "?"):
            with self.subTest(query=query):
                self.assertEqual(self.call("GET", "/v1/roster/PM" + query)[:2], (200, PM_BODY))

    def test_empty_multi_and_wrong_method_paths_are_not_found(self):  # C-8
        self.start(roster_value=self.roster, table=self.table)
        for method, path in (("GET", "/v1/roster/"), ("GET", "/v1/roster/PM/x"),
                             ("POST", "/v1/roster/PM"), ("POST", "/v1/roster")):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.call(method, path)[:2], (404, NOT_FOUND))

    def test_unknown_role_is_404_unknown_role_with_no_store(self):  # C-9、C-15
        self.start(roster_value=self.roster, table=self.table)
        status, body, headers = self.call("GET", "/v1/roster/NOPE")
        self.assertEqual((status, body), (404, UNKNOWN))
        self.assertNoStore(headers)

    def test_no_snapshot_is_503_for_single_and_list_and_rotation_has_own_status(self):
        self.start(roster_value=None, table=self.table)  # C-9：無名冊＋未知角色也先回 503
        for path in ("/v1/roster/NOPE", "/v1/roster/PM", "/v1/roster"):
            with self.subTest(path=path):
                status, body, headers = self.call("GET", path)
                self.assertEqual((status, body), (503, UNAVAILABLE))
                self.assertNoStore(headers)
        self.assertEqual(self.call("GET", "/v1/rotation")[0], 200)  # 輪換表獨立可用

    def test_known_role_with_snapshot_and_unknown_role_gives_unknown_role(self):  # C-9
        self.start(roster_value=self.roster, table=None)
        self.assertEqual(self.call("GET", "/v1/roster/NOPE")[:2], (404, UNKNOWN))
        self.assertEqual(self.call("GET", "/v1/rotation")[:2], (503, UNAVAILABLE))

    def test_roster_list_returns_file_order_and_no_store(self):  # C-13、C-15
        self.start(roster_value=self.roster, table=self.table)
        status, body, headers = self.call("GET", "/v1/roster")
        self.assertEqual(status, 200)
        self.assertEqual(body["schema"], 1)
        self.assertEqual([r["role"] for r in body["roles"]], ["PMO", "PM", "impl"])
        self.assertEqual(body["roles"][1], PM_BODY)
        self.assertNoStore(headers)

    def test_roster_list_without_snapshot_is_503(self):  # C-13
        self.start(roster_value=None, table=self.table)
        self.assertEqual(self.call("GET", "/v1/roster")[:2], (503, UNAVAILABLE))

    def test_rotation_full_table_with_fixed_key_order_and_no_store(self):  # C-14、C-15
        self.start(roster_value=self.roster, table=self.table)
        status, body, headers = self.call("GET", "/v1/rotation")
        self.assertEqual(status, 200)
        self.assertEqual(body["schema"], 1)
        self.assertEqual(list(body["roles"]), ["impl", "rev", "qa", "arch"])
        first = body["roles"]["impl"][0]
        self.assertEqual(set(first), {"agent", "subscription", "model", "effort", "tier",
                                      "family", "short_only", "unscored"})
        self.assertEqual(len(body["roles"]["impl"]), len(self.table.roles["impl"]))
        self.assertNoStore(headers)

    def test_rotation_without_table_is_503(self):  # C-14
        self.start(roster_value=self.roster, table=None)
        status, body, headers = self.call("GET", "/v1/rotation")
        self.assertEqual((status, body), (503, UNAVAILABLE))
        self.assertNoStore(headers)

    def test_old_roles_endpoint_is_unchanged_and_not_no_store(self):  # C-15、舊 reader
        self.start(roster_value=self.roster, table=self.table)
        status, body, headers = self.call("GET", "/v1/roles/impl?agent=opencode")
        self.assertEqual(status, 200)
        self.assertIn("candidates", body)
        self.assertIsNone(headers.get("Cache-Control"))
        self.assertEqual(self.call("GET", "/v1/roles/NOPE?agent=opencode")[:2], (404, NOT_FOUND))
        status, body, _ = self.call("GET", "/v1/roles/impl")  # 缺 agent：仍是既有的 400
        self.assertEqual(status, 400, body)
        self.assertEqual(self.call("GET", "/v1/nope")[:2], (404, NOT_FOUND))


class RosterAuthzTests(HttpAuthzCase):
    """C-10、C-15（enforce／warn／off）：三路由沿用既有 `roles` op；無簽章、缺 op、竄改 query。"""

    def make_service(self):
        root = Path(tempfile.mkdtemp(dir=self.dir))
        table = roletable.load_valid(str(ROTATION), load_policy(str(POLICY)))
        return build_service(root, roster_value=roster.parse(roster_bytes()), table=table)

    def roster_service(self):
        service = RosterRecordingService(self.make_service())
        self.addCleanup(service.real.close)
        return service

    def routes(self):
        return (
            ("/v1/roster", "roster_list"),
            ("/v1/roster/PM", "roster_item"),
            ("/v1/rotation", "rotation"),
        )

    def test_c10_roles_op_is_enough_for_all_three_routes(self):  # C-10
        principal = principal_all(ops=["roles"], resolve_agents=[], roles={})
        service = self.roster_service()
        runtime, service, port = self.server_for(principal=principal, service=service)
        for target, _ in self.routes():
            with self.subTest(target=target):
                status, body, _ = self.call(port, "GET", target, self.sign(target=target))
                self.assertEqual(status, 200, body)

    def test_c10_roles_op_limited_to_one_role_still_reads_all_roster_routes(self):  # C-10
        principal = principal_all(ops=["roles"], resolve_agents=[],
                                  roles={"impl": ["opencode"]})
        service = self.roster_service()
        runtime, service, port = self.server_for(principal=principal, service=service)
        for target, _ in self.routes():
            with self.subTest(target=target):
                self.assertEqual(
                    self.call(port, "GET", target, self.sign(target=target))[0], 200)

    def test_c10_without_roles_op_is_403_and_never_reaches_service(self):  # C-10
        principal = principal_all(ops=["list", "usage"], resolve_agents=[], roles={})
        service = self.roster_service()
        runtime, service, port = self.server_for(principal=principal, service=service)
        for target, _ in self.routes():
            with self.subTest(target=target):
                status, body, _ = self.call(port, "GET", target, self.sign(target=target))
                self.assertEqual((status, body), (403, FORBIDDEN))
        self.assertEqual(service.calls, [])

    def test_c10_unsigned_is_401_in_enforce(self):  # C-10、C-15
        principal = principal_all(ops=["roles"], resolve_agents=[], roles={})
        service = self.roster_service()
        runtime, service, port = self.server_for(principal=principal, service=service)
        for target, _ in self.routes():
            with self.subTest(target=target):
                self.assertEqual(self.call(port, "GET", target)[:2], (401, UNAUTHORIZED))
        self.assertEqual(service.calls, [])

    def test_c10_warn_records_would_deny_and_continues(self):  # C-10、C-15
        principal = principal_all(ops=["list"], resolve_agents=[], roles={})
        service = self.roster_service()
        runtime, service, port = self.server_for(mode="warn", principal=principal,
                                                 service=service)
        status, body, _ = self.call(port, "GET", "/v1/rotation", self.sign(target="/v1/rotation"))
        self.assertEqual(status, 200)
        self.assertEqual(service.calls, [("rotation",)])

    def test_c10_off_never_verifies_and_serves(self):  # C-10、C-15
        principal = principal_all(ops=[], resolve_agents=[], roles={})
        service = self.roster_service()
        _, port = self.serve(None, service)  # off：沒有 gate，不開 runtime
        for target, _ in self.routes():
            with self.subTest(target=target):
                self.assertEqual(self.call(port, "GET", target)[0], 200)

    def test_c15_query_tampering_breaks_the_signature(self):  # C-15、C-8
        principal = principal_all(ops=["roles"], resolve_agents=[], roles={})
        service = self.roster_service()
        runtime, service, port = self.server_for(principal=principal, service=service)
        signed = self.sign(target="/v1/roster/PM")
        status, body, _ = self.call(port, "GET", "/v1/roster/PM?agent=opencode", signed)
        self.assertEqual((status, body), (401, UNAUTHORIZED))
        self.assertEqual(service.calls, [])


if __name__ == "__main__":
    unittest.main()
