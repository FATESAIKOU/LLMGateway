"""Tests for lgwd.checker: adapters, security boundaries, lock, isolation, and socket integration."""

from __future__ import annotations

import datetime as dt
import fcntl
import grp
import json
import logging
import os
import socket
import tempfile
import threading
import unittest

import pytest

from lgwd.availability_socket import start
from lgwd.checker import __main__ as checker_main
from lgwd.checker import adapters
from lgwd.checker.client import SocketClient
from lgwd.checker.runner import run_once
from lgwd.clock import to_rfc3339
from tests.test_registry import RegistryCase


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


class CheckerIntegrationTests(RegistryCase):
    def setUp(self):
        super().setUp()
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

        # Register cooldown on opencode-go, then disable probe_enabled -> disabled without clearing cooldown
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
        run_once(
            config_path=self.cfg_path,
            socket_path=self.sock_path,
            lock_path=self.lock_path,
            env=env,
            http_get=http_get2,
        )
        self.assertEqual(len(calls2), 1)
        items2 = self._items()
        self.assertFalse(items2["opencode-go"]["available"])
        self.assertEqual(items2["opencode-go"]["reason"], "disabled")
        self.assertIsNotNone(items2["opencode-go"]["cooldown_until"])
        with self.service._store.txn() as cur:
            audit_after = cur.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        self.assertEqual(audit_after, audit_before)

    def test_missing_or_corrupt_config_commits_not_checked(self):
        self._write_cfg("{corrupt-json")
        http_get, calls = _fake_http({})
        rc = run_once(
            config_path=self.cfg_path,
            socket_path=self.sock_path,
            lock_path=self.lock_path,
            env={},
            http_get=http_get,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        items = self._items()
        self.assertFalse(items["ollama-cloud"]["available"])
        self.assertEqual(items["ollama-cloud"]["reason"], "not_checked")
        self.assertFalse(items["opencode-go"]["available"])
        self.assertEqual(items["opencode-go"]["reason"], "not_checked")
        self.assertIsNone(items["opencode-zen"]["checked_at"])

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


def test_credential_and_upstream_canary_never_leaks(tmp_path, caplog):
    key_canary = "CANARY_SECRET_KEY_9981"
    body_canary = "CANARY_UPSTREAM_BODY_4412"
    cfg_path = str(tmp_path / "checker.json")
    sock_path = str(tmp_path / "avail.sock")
    lock_path = str(tmp_path / "checker.lock")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump({"subscriptions": {"ollama-cloud": {"probe_enabled": True}}}, fh)

    case = RegistryCase(methodName="runTest")
    case.setUp()
    server, thread = start(
        case.service,
        sock_path,
        os.geteuid(),
        grp.getgrgid(os.getgid()).gr_name,
    )
    try:
        http_get, _ = _fake_http({
            adapters.OLLAMA_URL: (500, {"x-debug": body_canary}, body_canary.encode()),
        })
        with caplog.at_level(logging.DEBUG):
            run_once(
                config_path=cfg_path,
                socket_path=sock_path,
                lock_path=lock_path,
                env={"OLLAMA_API_KEY": key_canary},
                http_get=http_get,
            )
        avail_json = json.dumps(case.service.availability())
        with case.service._store.txn() as cur:
            snap_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM availability_snapshots").fetchall()])
            stat_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM availability_probe_stats").fetchall()])
            audit_rows = json.dumps([dict(r) for r in cur.execute("SELECT * FROM audit").fetchall()])
        for surface in (caplog.text, avail_json, snap_rows, stat_rows, audit_rows):
            assert key_canary not in surface
            assert body_canary not in surface
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        case.tearDown()
        case.doCleanups()


def test_cli_entrypoint_missing_config(tmp_path):
    sock_path = str(tmp_path / "avail.sock")
    lock_path = str(tmp_path / "checker.lock")
    cfg_path = str(tmp_path / "missing.json")
    case = RegistryCase(methodName="runTest")
    case.setUp()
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
        assert items["ollama-cloud"]["reason"] == "not_checked"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        case.tearDown()
        case.doCleanups()
