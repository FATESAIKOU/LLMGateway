"""Tests for lgwd.checker: adapters, security boundaries, lock, isolation, and socket integration."""

from __future__ import annotations

import datetime as dt
import errno
import fcntl
import grp
import http.client
import http.server
import json
import logging
import os
import socket
import tempfile
import threading
import unittest
from dataclasses import replace

import pytest

from lgwd.availability_socket import start
from lgwd.checker import __main__ as checker_main
from lgwd.checker import adapters
from lgwd.checker.client import SocketClient
from lgwd.checker.runner import run_once
from lgwd.clock import to_rfc3339
from tests.test_registry import RegistryCase


def _enable(case, *names):
    """出廠政策隱藏 opencode-go（C-4）；驗證讀取語意時先打開。"""
    for name in names:
        case.policy.subscriptions[name] = replace(
            case.policy.subscriptions[name], availability_enabled=True)


def _fake_http(responses: dict[str, object]):
    calls: list[tuple[str, dict[str, str], float]] = []

    def http_get(url: str, headers: dict[str, str], timeout: float):
        calls.append((url, dict(headers), timeout))
        action = responses[url]
        if isinstance(action, Exception):
            raise action
        if callable(action):
            return action(url, headers, timeout)
        return action

    return http_get, calls


class AdapterUnitTests(unittest.TestCase):
    def test_ollama_legacy_normal_and_exhausted(self):
        ok_body = json.dumps({
            "included": {
                "session": {"remaining_percent": 40, "resets_at": "2026-12-05T12:00:00Z"},
                "weekly": {"remaining_percent": 80, "resets_at": "2026-12-10T00:00:00Z"},
            }
        }).encode()
        http_get, _ = _fake_http({adapters.OLLAMA_URL: (200, {}, ok_body)})
        res = adapters.check_ollama("k-ollama", http_get=http_get)
        self.assertEqual(res, adapters.AdapterResult(True, None, None))

        exhausted_body = json.dumps({
            "included": {
                "session": {"remaining_percent": 0, "resets_at": "2026-12-05T12:00:00Z"},
                "weekly": {"remaining_percent": 50, "resets_at": "2026-12-10T00:00:00Z"},
            }
        }).encode()
        http_get, _ = _fake_http({adapters.OLLAMA_URL: (200, {}, exhausted_body)})
        res = adapters.check_ollama("k-ollama", http_get=http_get)
        self.assertEqual(res, adapters.AdapterResult(False, "rate_limit", "2026-12-05T12:00:00Z"))

    def test_ollama_new_plan_normal_exhausted_and_insufficient(self):
        ok_body = json.dumps({
            "included": {"balance_usd": 5.0, "allowance_usd": 20.0, "period": {"until": "2026-12-31T00:00:00Z"}},
            "purchased": {"balance_usd": 0.0},
        }).encode()
        http_get, _ = _fake_http({adapters.OLLAMA_URL: (200, {}, ok_body)})
        self.assertEqual(adapters.check_ollama("k", http_get=http_get), adapters.AdapterResult(True, None, None))

        purchased_only = json.dumps({
            "included": {"balance_usd": 0, "allowance_usd": 20, "period": {"until": "2026-12-31T00:00:00Z"}},
            "purchased": {"balance_usd": 2.5},
        }).encode()
        http_get, _ = _fake_http({adapters.OLLAMA_URL: (200, {}, purchased_only)})
        self.assertEqual(adapters.check_ollama("k", http_get=http_get), adapters.AdapterResult(True, None, None))

        exhausted = json.dumps({
            "included": {"balance_usd": 0, "allowance_usd": 20, "period": {"until": "2026-12-31T00:00:00Z"}},
            "purchased": {"balance_usd": 0},
        }).encode()
        http_get, _ = _fake_http({adapters.OLLAMA_URL: (200, {}, exhausted)})
        self.assertEqual(
            adapters.check_ollama("k", http_get=http_get),
            adapters.AdapterResult(False, "rate_limit", "2026-12-31T00:00:00Z"),
        )

        insufficient = json.dumps({"included": {}}).encode()
        http_get, _ = _fake_http({adapters.OLLAMA_URL: (200, {}, insufficient)})
        self.assertEqual(adapters.check_ollama("k", http_get=http_get), adapters.AdapterResult(False, "parse", None))

    def test_go_normal_missing_window_and_exhausted(self):
        ok_body = json.dumps({
            "usage": {
                "rolling": {"status": "ok", "percent": 12, "resetsAt": "2026-12-05T13:00:00Z"},
                "weekly": {"status": "ok", "percent": 30, "resetsAt": "2026-12-10T00:00:00Z"},
                "monthly": {"status": "ok", "percent": 40, "resetsAt": "2027-01-01T00:00:00Z"},
            }
        }).encode()
        http_get, _ = _fake_http({adapters.GO_URL: (200, {}, ok_body)})
        self.assertEqual(adapters.check_go("k-go", http_get=http_get), adapters.AdapterResult(True, None, None))

        partial_body = json.dumps({
            "usage": {
                "rolling": {"status": "ok", "percent": 12, "resetsAt": "2026-12-05T13:00:00Z"},
            }
        }).encode()
        http_get, _ = _fake_http({adapters.GO_URL: (200, {}, partial_body)})
        self.assertEqual(adapters.check_go("k-go", http_get=http_get), adapters.AdapterResult(True, None, None))

        no_meters = json.dumps({"usage": {}}).encode()
        http_get, _ = _fake_http({adapters.GO_URL: (200, {}, no_meters)})
        self.assertEqual(adapters.check_go("k-go", http_get=http_get), adapters.AdapterResult(False, "parse", None))

        exhausted = json.dumps({
            "usage": {
                "rolling": {"status": "rate-limited", "percent": 100, "resetsAt": "2026-12-05T13:00:00Z"},
                "weekly": {"status": "ok", "percent": 10, "resetsAt": "2026-12-10T00:00:00Z"},
            }
        }).encode()
        http_get, _ = _fake_http({adapters.GO_URL: (200, {}, exhausted)})
        self.assertEqual(
            adapters.check_go("k-go", http_get=http_get),
            adapters.AdapterResult(False, "rate_limit", "2026-12-05T13:00:00Z"),
        )

    def test_http_errors_redirect_timeout_auth_and_whitelist(self):
        for status, expected in ((401, "auth"), (403, "auth"), (429, "rate_limit"), (302, "upstream_error"), (502, "upstream_error")):
            http_get, _ = _fake_http({adapters.GO_URL: (status, {"location": "https://evil.example/"}, b"")})
            self.assertEqual(adapters.check_go("k", http_get=http_get), adapters.AdapterResult(False, expected, None))

        http_get, _ = _fake_http({adapters.GO_URL: TimeoutError("timed out")})
        self.assertEqual(adapters.check_go("k", http_get=http_get), adapters.AdapterResult(False, "timeout", None))

        http_get, _ = _fake_http({adapters.GO_URL: OSError("network down")})
        self.assertEqual(adapters.check_go("k", http_get=http_get), adapters.AdapterResult(False, "network", None))

        self.assertEqual(adapters.check_go(None), adapters.AdapterResult(False, "auth", None))

        for bad_url in (
            "https://evil.example/api/balance",
            "http://ollama.com/api/balance",
            "https://ollama.com/other",
            "https://opencode.ai/inference/go/v1/usage?x=1",
        ):
            with self.assertRaises(adapters.DisallowedHostError):
                adapters.default_http_get(bad_url, {}, 1.0)

    def test_go_percent_is_used_and_nan_inf_rejected(self):
        # percent=100 with status="ok" must still be rate_limit (percent means used, not remaining)
        used_100 = json.dumps({
            "usage": {
                "rolling": {"status": "ok", "percent": 100, "resetsAt": "2026-12-05T13:00:00Z"},
            }
        }).encode()
        http_get, _ = _fake_http({adapters.GO_URL: (200, {}, used_100)})
        self.assertEqual(
            adapters.check_go("k-go", http_get=http_get),
            adapters.AdapterResult(False, "rate_limit", "2026-12-05T13:00:00Z"),
        )

        # percent=0 and percent=99 with status="ok" must be available
        for pct in (0, 99):
            body = json.dumps({
                "usage": {
                    "rolling": {"status": "ok", "percent": pct, "resetsAt": "2026-12-05T13:00:00Z"},
                }
            }).encode()
            http_get, _ = _fake_http({adapters.GO_URL: (200, {}, body)})
            self.assertEqual(adapters.check_go("k-go", http_get=http_get), adapters.AdapterResult(True, None, None))

        # Single meter at 100 while others are ok -> rate_limit
        one_full = json.dumps({
            "usage": {
                "rolling": {"status": "ok", "percent": 10, "resetsAt": "2026-12-05T13:00:00Z"},
                "weekly": {"status": "ok", "percent": 100, "resetsAt": "2026-12-10T00:00:00Z"},
                "monthly": {"status": "ok", "percent": 20, "resetsAt": "2027-01-01T00:00:00Z"},
            }
        }).encode()
        http_get, _ = _fake_http({adapters.GO_URL: (200, {}, one_full)})
        self.assertEqual(
            adapters.check_go("k-go", http_get=http_get),
            adapters.AdapterResult(False, "rate_limit", "2026-12-10T00:00:00Z"),
        )

        # NaN / Infinity must be rejected as parse, never treated as available or rate_limit
        for bad_num in ("NaN", "Infinity", "-Infinity"):
            ollama_bad = f'{{"included":{{"balance_usd":{bad_num}}}}}'.encode()
            http_get, _ = _fake_http({adapters.OLLAMA_URL: (200, {}, ollama_bad)})
            self.assertEqual(adapters.check_ollama("k", http_get=http_get), adapters.AdapterResult(False, "parse", None))

            go_bad = f'{{"usage":{{"rolling":{{"status":"ok","percent":{bad_num}}}}}}}'.encode()
            http_get, _ = _fake_http({adapters.GO_URL: (200, {}, go_bad)})
            self.assertEqual(adapters.check_go("k", http_get=http_get), adapters.AdapterResult(False, "parse", None))

    def test_default_http_get_no_redirect_max_body_and_newline_key(self):
        seen_paths: list[str] = []
        mode = {"kind": "redirect"}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen_paths.append(self.path)
                if mode["kind"] == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "https://evil.example/steal")
                    self.end_headers()
                elif mode["kind"] == "oversize":
                    payload = b"x" * (adapters.MAX_BODY + 100)
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif mode["kind"] == "exact_max":
                    raw = b'{"included":{"balance_usd":5.0}}'
                    payload = raw + b" " * (adapters.MAX_BODY - len(raw))
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

            def log_message(self, format, *args):
                return

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def local_conn_factory(_host: str, timeout: float = 10.0):
                return http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=timeout)

            def local_http_get(url: str, headers: dict[str, str], timeout: float):
                return adapters.default_http_get(url, headers, timeout, connection_factory=local_conn_factory)

            # 3xx is not followed
            res_302 = adapters.check_ollama("k-ok", http_get=local_http_get)
            self.assertEqual(res_302, adapters.AdapterResult(False, "upstream_error", None))
            self.assertEqual(len(seen_paths), 1)

            # Body > MAX_BODY is aborted with _BodyTooLargeError -> parse
            mode["kind"] = "oversize"
            with self.assertRaises(adapters._BodyTooLargeError):
                local_http_get(adapters.OLLAMA_URL, {}, 5.0)
            self.assertEqual(adapters.check_ollama("k-ok", http_get=local_http_get), adapters.AdapterResult(False, "parse", None))

            # Body == MAX_BODY succeeds
            mode["kind"] = "exact_max"
            self.assertEqual(adapters.check_ollama("k-ok", http_get=local_http_get), adapters.AdapterResult(True, None, None))

            # Key with newline triggers http.client header ValueError -> auth, no leak
            self.assertEqual(
                adapters.check_ollama("secret-canary\nX-Injected: 1", http_get=local_http_get),
                adapters.AdapterResult(False, "auth", None),
            )
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(2)

    def test_default_http_get_total_deadline_aborts_trickle_stream(self):
        now = [0.0]

        def fake_clock() -> float:
            return now[0]

        class FakeResp:
            status = 200

            def __init__(self):
                self.reads = 0

            def getheaders(self):
                return []

            def read1(self, _n: int) -> bytes:
                self.reads += 1
                now[0] += 2.0  # each 1-byte trickle takes 2s (< 5s per-op timeout, but exceeds 5s total)
                return b"{"

        class FakeConn:
            def __init__(self, _host: str, timeout: float = 10.0):
                self.timeout = timeout
                self.closed = False
                self.resp = FakeResp()

            def request(self, _method: str, _path: str, headers=None):
                return None

            def getresponse(self):
                return self.resp

            def close(self):
                self.closed = True

        conns: list[FakeConn] = []

        def factory(host: str, timeout: float = 10.0):
            c = FakeConn(host, timeout=timeout)
            conns.append(c)
            return c

        with self.assertRaises(TimeoutError):
            adapters.default_http_get(
                adapters.OLLAMA_URL,
                {},
                5.0,
                clock=fake_clock,
                connection_factory=factory,
            )
        self.assertEqual(len(conns), 1)
        self.assertEqual(conns[0].resp.reads, 3)  # 2s, 4s, 6s > 5.0s -> stopped immediately
        self.assertTrue(conns[0].closed)


class CheckerIntegrationTests(RegistryCase):
    def setUp(self):
        super().setUp()
        _enable(self, "opencode-go")
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.sock_path = os.path.join(self.tmpdir.name, "avail.sock")
        self.cfg_path = os.path.join(self.tmpdir.name, "checker.json")
        self.lock_path = os.path.join(self.tmpdir.name, "checker.lock")
        self.server, self.thread = start(
            self.service,
            self.sock_path,
            os.geteuid(),
            grp.getgrgid(os.getgid()).gr_name,
        )
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def _write_cfg(self, data: object):
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            if isinstance(data, str):
                fh.write(data)
            else:
                json.dump(data, fh)

    def _items(self) -> dict[str, dict]:
        return {item["id"]: item for item in self.service.availability()["items"]}

    def test_normal_round_then_probe_disabled_preserves_cooldown(self):
        self._write_cfg({
            "subscriptions": {
                "ollama-cloud": {"probe_enabled": True},
                "opencode-go": {"probe_enabled": True},
                "claude-company": {"probe_enabled": False},  # unknown_subscription -> skipped
            }
        })
        http_get, calls = _fake_http({
            adapters.OLLAMA_URL: (200, {}, json.dumps({"included": {"balance_usd": 10}}).encode()),
            adapters.GO_URL: (200, {}, json.dumps({"usage": {"rolling": {"status": "ok", "percent": 5}}}).encode()),
        })
        env = {"OLLAMA_API_KEY": "ol-secret", "OPENCODE_ZEN_API_KEY": "go-secret"}
        rc = run_once(
            config_path=self.cfg_path,
            socket_path=self.sock_path,
            lock_path=self.lock_path,
            env=env,
            http_get=http_get,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 2)
        items = self._items()
        self.assertTrue(items["ollama-cloud"]["available"])
        self.assertEqual(items["ollama-cloud"]["checked_at"], to_rfc3339(self.clock.now()))
        self.assertTrue(items["opencode-go"]["available"])

        # Register cooldown on opencode-go, then disable probe_enabled. C-5：停用不提交、
        # 不呼叫 socket、不清冷卻；既有快照保留，讀取端依 C-3／C-2 投影。
        first_checked_at = items["opencode-go"]["checked_at"]
        self.service.register_cooldown("opencode-go", {"until": to_rfc3339(self.clock.now() + dt.timedelta(seconds=300))})
        with self.service._store.txn() as cur:
            audit_before = cur.execute("SELECT COUNT(*) FROM audit").fetchone()[0]

        self._write_cfg({
            "subscriptions": {
                "ollama-cloud": {"probe_enabled": True},
                "opencode-go": {"probe_enabled": False},
            }
        })
        self.clock.advance(minutes=1)
        http_get2, calls2 = _fake_http({
            adapters.OLLAMA_URL: (200, {}, json.dumps({"included": {"balance_usd": 10}}).encode()),
        })
        change_calls = []

        class RecordingClient:
            def __init__(self, inner):
                self.inner = inner

            def start(self, sub):
                change_calls.append(("start", sub))
                return self.inner.start(sub)

            def commit_result(self, sub, *args, **kwargs):
                change_calls.append(("commit", sub))
                return self.inner.commit_result(sub, *args, **kwargs)

        run_once(
            config_path=self.cfg_path,
            socket_path=self.sock_path,
            lock_path=self.lock_path,
            env=env,
            http_get=http_get2,
            client=RecordingClient(SocketClient(self.sock_path)),
        )
        self.assertEqual(len(calls2), 1)
        self.assertEqual([call for call in change_calls if call[1] == "opencode-go"], [])
        items2 = self._items()
        # 快照仍有效（C-1）；整管冷卻未到期 → C-3 投影 false、無 reason。
        self.assertFalse(items2["opencode-go"]["available"])
        self.assertNotIn("reason", items2["opencode-go"])
        self.assertEqual(items2["opencode-go"]["checked_at"], first_checked_at)
        self.assertEqual(items2["opencode-go"]["source"], "api")
        self.assertIsNotNone(items2["opencode-go"]["cooldown_until"])
        with self.service._store.txn() as cur:
            audit_after = cur.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        self.assertEqual(audit_after, audit_before)

        # 快照過期、整管冷卻也到期 → 投影（無冷卻為 true；checked_at=null、source=cooldown）。
        self.clock.advance(seconds=4000)
        stale = self._items()["opencode-go"]
        self.assertTrue(stale["available"])
        self.assertIsNone(stale["checked_at"])
        self.assertEqual(stale["source"], "cooldown")
        self.assertNotIn("reason", stale)

    def test_illegal_entries_skip_socket_and_http(self):
        # 低-2（C-5）：非 dict、probe_enabled 非 bool 的 entry 不呼叫 socket、不呼叫上游。
        variants = (
            {"ollama-cloud": "yes"},
            {"ollama-cloud": ["probe_enabled"]},
            {"ollama-cloud": {}},
            {"ollama-cloud": {"probe_enabled": 0}},
            {"opencode-go": {"probe_enabled": "true"}},
        )
        for subs in variants:
            with self.subTest(entry=subs):
                self._write_cfg({"subscriptions": subs})
                http_get, calls = _fake_http({})
                sock_calls = []

                class RecordingClient:
                    def start(self, sub):
                        sock_calls.append(("start", sub))
                        return {"ok": True, "start_seq": 0}

                    def commit_result(self, sub, *args, **kwargs):
                        sock_calls.append(("commit", sub))
                        return {"ok": True}

                rc = run_once(
                    config_path=self.cfg_path,
                    socket_path=self.sock_path,
                    lock_path=self.lock_path,
                    env={"OLLAMA_API_KEY": "ol-secret", "OPENCODE_ZEN_API_KEY": "go-secret"},
                    http_get=http_get,
                    client=RecordingClient(),
                )
                self.assertEqual(rc, 0)
                self.assertEqual(sock_calls, [])
                self.assertEqual(calls, [])

    def test_missing_or_corrupt_config_writes_nothing(self):
        # 先留下一筆有效快照與基準稽核。
        with self.service._store.txn() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO availability_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                ("ollama-cloud", 1, to_rfc3339(self.clock.now()), "api", None, None),
            )
            audit_before = cur.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
            snapshots_before = cur.execute(
                "SELECT subscription, available, checked_at, source, reason, cooldown_until "
                "FROM availability_snapshots ORDER BY subscription").fetchall()
        self._write_cfg("{corrupt-json")
        http_get, calls = _fake_http({})
        sock_calls = []

        class RecordingClient:
            def start(self, sub):
                sock_calls.append(("start", sub))
                return {"ok": True, "start_seq": 0}

            def commit_result(self, sub, *args, **kwargs):
                sock_calls.append(("commit", sub))
                return {"ok": True}

        rc = run_once(
            config_path=self.cfg_path,
            socket_path=self.sock_path,
            lock_path=self.lock_path,
            env={},
            http_get=http_get,
            client=RecordingClient(),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertEqual(sock_calls, [])
        # 整輪無寫入：快照原樣、沒有 not_checked／disabled 新列、稽核不變。
        with self.service._store.txn() as cur:
            audit_after = cur.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
            snapshots_after = cur.execute(
                "SELECT subscription, available, checked_at, source, reason, cooldown_until "
                "FROM availability_snapshots ORDER BY subscription").fetchall()
        self.assertEqual(audit_after, audit_before)
        self.assertEqual([tuple(r) for r in snapshots_after], [tuple(r) for r in snapshots_before])
        items = self._items()
        self.assertEqual(items["ollama-cloud"]["checked_at"],
                         to_rfc3339(self.clock.now()))
        self.assertTrue(items["ollama-cloud"]["available"])
        # opencode-go 無快照 → 樂觀投影，不是 not_checked。
        self.assertTrue(items["opencode-go"]["available"])
        self.assertIsNone(items["opencode-go"]["checked_at"])
        self.assertEqual(items["opencode-go"]["source"], "cooldown")
        self.assertNotIn("reason", items["opencode-go"])
        self.assertIsNone(items["opencode-zen"]["checked_at"])

    def test_trickle_timeout_does_not_starve_other_subscriptions(self):
        self._write_cfg({
            "subscriptions": {
                "ollama-cloud": {"probe_enabled": True},
                "opencode-go": {"probe_enabled": True},
            }
        })
        now = [0.0]

        class TrickleResp:
            status = 200

            def __init__(self):
                self.reads = 0

            def getheaders(self):
                return []

            def read1(self, _n: int) -> bytes:
                self.reads += 1
                now[0] += 4.0  # 4s per 1-byte read -> exceeds TIMEOUT_SECONDS (10s) on 3rd read
                return b"{"

        class TrickleConn:
            def __init__(self, _host: str, timeout: float = 10.0):
                self.timeout = timeout
                self.resp = TrickleResp()

            def request(self, _method: str, _path: str, headers=None):
                return None

            def getresponse(self):
                return self.resp

            def close(self):
                return None

        def mixed_http_get(url: str, headers: dict[str, str], timeout: float):
            if url == adapters.OLLAMA_URL:
                return adapters.default_http_get(
                    url,
                    headers,
                    timeout,
                    clock=lambda: now[0],
                    connection_factory=TrickleConn,
                )
            return (200, {}, json.dumps({"usage": {"rolling": {"status": "ok", "percent": 5}}}).encode())

        rc = run_once(
            config_path=self.cfg_path,
            socket_path=self.sock_path,
            lock_path=self.lock_path,
            env={"OLLAMA_API_KEY": "k1", "OPENCODE_ZEN_API_KEY": "k2"},
            http_get=mixed_http_get,
        )
        self.assertEqual(rc, 0)
        items = self._items()
        self.assertFalse(items["ollama-cloud"]["available"])
        self.assertEqual(items["ollama-cloud"]["reason"], "timeout")
        self.assertTrue(items["opencode-go"]["available"])

    def test_lock_file_rejects_symlink(self):
        if not hasattr(os, "O_NOFOLLOW"):
            self.skipTest("O_NOFOLLOW not supported")
        target = os.path.join(self.tmpdir.name, "real.lock")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("")
        symlink_lock = os.path.join(self.tmpdir.name, "symlink.lock")
        os.symlink(target, symlink_lock)
        self._write_cfg({"subscriptions": {"ollama-cloud": {"probe_enabled": True}}})
        with self.assertRaises(OSError) as ctx:
            run_once(
                config_path=self.cfg_path,
                socket_path=self.sock_path,
                lock_path=symlink_lock,
                env={},
                http_get=_fake_http({})[0],
            )
        self.assertEqual(ctx.exception.errno, errno.ELOOP)

    def test_single_instance_lock_skips_when_held(self):
        self._write_cfg({"subscriptions": {"ollama-cloud": {"probe_enabled": True}}})
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            http_get, calls = _fake_http({})
            rc = run_once(
                config_path=self.cfg_path,
                socket_path=self.sock_path,
                lock_path=self.lock_path,
                env={"OLLAMA_API_KEY": "k"},
                http_get=http_get,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(calls, [])
            self.assertIsNone(self._items()["ollama-cloud"]["checked_at"])
        finally:
            os.close(fd)

    def test_per_subscription_isolation(self):
        self._write_cfg({
            "subscriptions": {
                "ollama-cloud": {"probe_enabled": True},
                "opencode-go": {"probe_enabled": True},
            }
        })
        http_get, _ = _fake_http({
            adapters.OLLAMA_URL: RuntimeError("unexpected boom"),
            adapters.GO_URL: (200, {}, json.dumps({"usage": {"rolling": {"status": "ok", "percent": 1}}}).encode()),
        })
        rc = run_once(
            config_path=self.cfg_path,
            socket_path=self.sock_path,
            lock_path=self.lock_path,
            env={"OLLAMA_API_KEY": "k1", "OPENCODE_ZEN_API_KEY": "k2"},
            http_get=http_get,
        )
        self.assertEqual(rc, 0)
        items = self._items()
        self.assertIsNone(items["ollama-cloud"]["checked_at"])
        self.assertTrue(items["opencode-go"]["available"])


def test_socket_reset_retries_and_succeeds(tmp_path):
    sock_path = str(tmp_path / "reset.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(4)
    sleeps: list[float] = []

    def serve():
        for i in range(3):
            conn, _ = srv.accept()
            if i < 2:
                conn.close()
            else:
                conn.recv(1024)
                conn.sendall(b'{"ok":true,"start_seq":7}\n')
                conn.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        client = SocketClient(sock_path, max_retries=3, sleep=sleeps.append)
        resp = client.start("ollama-cloud")
        assert resp == {"ok": True, "start_seq": 7}
        assert len(sleeps) == 2
    finally:
        t.join(2)
        srv.close()


def test_credential_and_upstream_canary_never_leaks(tmp_path, caplog, capsys):
    ollama_key_canary = "CANARY_OLLAMA_KEY_9981"
    go_key_canary = "CANARY_GO_KEY_7734"
    body_canary = "CANARY_UPSTREAM_BODY_4412"
    exc_canary = "CANARY_ADAPTER_EXC_5523"
    cfg_path = str(tmp_path / "checker.json")
    sock_path = str(tmp_path / "avail.sock")
    lock_path = str(tmp_path / "checker.lock")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "subscriptions": {
                    "ollama-cloud": {"probe_enabled": True},
                    "opencode-go": {"probe_enabled": True},
                }
            },
            fh,
        )

    case = RegistryCase(methodName="runTest")
    case.setUp()
    server, thread = start(
        case.service,
        sock_path,
        os.geteuid(),
        grp.getgrgid(os.getgid()).gr_name,
    )
    try:
        # Round 1: 500 on ollama-cloud, 401 on opencode-go
        http_get_err, _ = _fake_http({
            adapters.OLLAMA_URL: (500, {"x-debug": body_canary}, body_canary.encode()),
            adapters.GO_URL: (401, {"www-authenticate": body_canary}, body_canary.encode()),
        })
        # Round 2: adapter raises exception containing canary strings
        http_get_exc, _ = _fake_http({
            adapters.OLLAMA_URL: RuntimeError(f"{exc_canary} {ollama_key_canary} {body_canary}"),
            adapters.GO_URL: ValueError(f"{exc_canary} {go_key_canary}"),
        })
        env = {"OLLAMA_API_KEY": ollama_key_canary, "OPENCODE_ZEN_API_KEY": go_key_canary}
        with caplog.at_level(logging.DEBUG):
            run_once(
                config_path=cfg_path,
                socket_path=sock_path,
                lock_path=lock_path,
                env=env,
                http_get=http_get_err,
            )
            run_once(
                config_path=cfg_path,
                socket_path=sock_path,
                lock_path=lock_path,
                env=env,
                http_get=http_get_exc,
            )
        captured = capsys.readouterr()
        avail_json = json.dumps(case.service.availability())
        with case.service._store.txn() as cur:
            snap_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM availability_snapshots").fetchall()])
            stat_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM availability_probe_stats").fetchall()])
            audit_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM audit").fetchall()])
        for surface in (caplog.text, captured.out, captured.err, avail_json, snap_rows, stat_rows, audit_rows):
            assert ollama_key_canary not in surface
            assert go_key_canary not in surface
            assert body_canary not in surface
            assert exc_canary not in surface
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        case.tearDown()
        case.doCleanups()


def test_auth_diagnostics_are_fixed_tokens_only():
    cases = [
        ((401, {}, b'{"error":{"type":"AuthenticationError"}}'), 401, None),
        (
            (403, {}, b'{"type":"error","error":{"type":"EntitlementError","message":"OpenCode Go subscription required."}}'),
            403,
            "EntitlementError",
        ),
        ((403, {}, b'{"error":{"type":"PermissionError"}}'), 403, "PermissionError"),
        ((403, {}, b'{"error":{"type":"SomethingElse"}}'), 403, "other"),
        ((403, {}, b"<html>forbidden</html>"), 403, "none"),
        ((403, {}, b"[" * 100000), 403, "none"),
    ]
    for response, status, error_type in cases:
        http_get, _ = _fake_http({adapters.GO_URL: response})
        res = adapters.check_go("k-go", http_get=http_get)
        assert res.available is False
        assert res.reason == "auth"
        assert res.cooldown_until is None
        assert res.http_status == status
        assert res.error_type == error_type


def _go_only_round(tmp_path, caplog, name, go_response, env):
    round_dir = tmp_path / name
    round_dir.mkdir()
    cfg_path = str(round_dir / "checker.json")
    sock_path = str(round_dir / "avail.sock")
    lock_path = str(round_dir / "checker.lock")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump({"subscriptions": {"opencode-go": {"probe_enabled": True}}}, fh)
    case = RegistryCase(methodName="runTest")
    case.setUp()
    _enable(case, "opencode-go")
    server, thread = start(
        case.service,
        sock_path,
        os.geteuid(),
        grp.getgrgid(os.getgid()).gr_name,
    )
    try:
        http_get, _ = _fake_http({adapters.GO_URL: go_response})
        with caplog.at_level(logging.INFO):
            run_once(
                config_path=cfg_path,
                socket_path=sock_path,
                lock_path=lock_path,
                env=env,
                http_get=http_get,
            )
        item = {i["id"]: i for i in case.service.availability()["items"]}["opencode-go"]
        return item, caplog.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        case.tearDown()
        case.doCleanups()


def test_journal_line_carries_http_status_and_error_type(tmp_path, caplog):
    env = {"OPENCODE_ZEN_API_KEY": "k-go"}
    item, log = _go_only_round(tmp_path, caplog, "r401", (401, {}, b"{}"), env)
    assert item["reason"] == "auth"
    assert "checker_committed subscription=opencode-go available=false reason=auth http_status=401\n" in log

    caplog.clear()
    item, log = _go_only_round(
        tmp_path,
        caplog,
        "r403ent",
        (403, {}, b'{"type":"error","error":{"type":"EntitlementError","message":"x"}}'),
        env,
    )
    assert item["reason"] == "auth"
    assert "reason=auth http_status=403 error_type=EntitlementError\n" in log

    caplog.clear()
    item, log = _go_only_round(tmp_path, caplog, "r403other", (403, {}, b'{"error":{"type":"Nope"}}'), env)
    assert "reason=auth http_status=403 error_type=other\n" in log

    caplog.clear()
    item, log = _go_only_round(tmp_path, caplog, "r403html", (403, {}, b"<html>"), env)
    assert "reason=auth http_status=403 error_type=none\n" in log


def test_403_message_and_type_canary_never_reach_surfaces(tmp_path, caplog, capsys):
    msg_canary = "CANARY_403_MSG_3319"
    key_canary = "CANARY_GO_KEY_3320"
    type_canary = "CANARY_TYPE_3321"
    msg_body = json.dumps({
        "type": "error",
        "error": {"type": "EntitlementError", "message": f"{msg_canary} {key_canary}"},
    }).encode()
    type_body = json.dumps({"error": {"type": f"{type_canary} {key_canary}"}}).encode()
    env = {"OPENCODE_ZEN_API_KEY": key_canary}
    for name, body in (("msg", msg_body), ("type", type_body)):
        round_dir = tmp_path / name
        round_dir.mkdir()
        cfg_path = str(round_dir / "checker.json")
        sock_path = str(round_dir / "avail.sock")
        lock_path = str(round_dir / "checker.lock")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump({"subscriptions": {"opencode-go": {"probe_enabled": True}}}, fh)
        case = RegistryCase(methodName="runTest")
        case.setUp()
        server, thread = start(
            case.service,
            sock_path,
            os.geteuid(),
            grp.getgrgid(os.getgid()).gr_name,
        )
        try:
            http_get, _ = _fake_http({adapters.GO_URL: (403, {"x-debug": msg_canary}, body)})
            with caplog.at_level(logging.DEBUG):
                run_once(
                    config_path=cfg_path,
                    socket_path=sock_path,
                    lock_path=lock_path,
                    env=env,
                    http_get=http_get,
                )
            captured = capsys.readouterr()
            avail_json = json.dumps(case.service.availability())
            with case.service._store.txn() as cur:
                snap_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM availability_snapshots").fetchall()])
                stat_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM availability_probe_stats").fetchall()])
                audit_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM audit").fetchall()])
            assert "http_status=403" in caplog.text
            for surface in (caplog.text, captured.out, captured.err, avail_json, snap_rows, stat_rows, audit_rows):
                assert msg_canary not in surface
                assert key_canary not in surface
                assert type_canary not in surface
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
            case.tearDown()
            case.doCleanups()
        caplog.clear()


def test_cli_entrypoint_missing_config(tmp_path):
    sock_path = str(tmp_path / "avail.sock")
    lock_path = str(tmp_path / "checker.lock")
    cfg_path = str(tmp_path / "missing.json")
    case = RegistryCase(methodName="runTest")
    case.setUp()
    _enable(case, "opencode-go")
    server, thread = start(
        case.service,
        sock_path,
        os.geteuid(),
        grp.getgrgid(os.getgid()).gr_name,
    )
    try:
        rc = checker_main.main(["--config", cfg_path, "--socket", sock_path, "--lock-file", lock_path])
        assert rc == 0
        items = {item["id"]: item for item in case.service.availability()["items"]}
        # 缺檔不再提交 not_checked：沒有快照的管是樂觀投影（C-2c），也不寫任何列。
        for sub in ("ollama-cloud", "opencode-go"):
            assert items[sub]["available"] is True
            assert items[sub]["checked_at"] is None
            assert items[sub]["source"] == "cooldown"
            assert "reason" not in items[sub]
        with case.service._store.txn() as cur:
            assert cur.execute("SELECT count(*) FROM availability_snapshots").fetchone()[0] == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        case.tearDown()
        case.doCleanups()
