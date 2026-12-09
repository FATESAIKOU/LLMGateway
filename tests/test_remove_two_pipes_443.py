"""#443：移除 openrouter／opencode-go 的相容契約（假資料、暫存目錄、無牆鐘）。

覆蓋：舊 policy 檔含兩管仍可載入、舊 checker.json 含兩管鍵仍可載入且被忽略、
DB 有兩管的舊快照／冷卻列時各端點不報錯、`weekly_used_usd` 兩鍵仍為 null。
"""
from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lgwd.checker.config import load_checker_config
from lgwd.checker.runner import run_once
from lgwd.clock import to_rfc3339
from lgwd.policy import PolicyError, load_policy
from tests.test_registry import RegistryCase


class LegacyPolicyTest(unittest.TestCase):
    def test_舊policy含兩管仍可載入並忽略(self):
        obj = {
            "subscriptions": {
                "claude-personal": {
                    "priority": 10, "agents": ["claude-code"],
                    "models": {"allow": ["*"], "default": None},
                },
                "openrouter": {
                    "priority": 20, "agents": ["opencode"],
                    "models": {"allow": ["*:free", "openrouter/free"],
                               "default": "openrouter/free"},
                },
                "opencode-go": {
                    "priority": 15, "agents": ["opencode"],
                    "models": {"allow": ["beam-free"], "default": "beam-free"},
                },
                "ollama-cloud": {
                    "priority": 30, "agents": ["opencode"],
                    "models": {"allow": ["*"], "default": None},
                },
            },
            "roles": {
                "impl": {"floor": "public",
                         "order": ["openrouter", "opencode-go", "ollama-cloud"]},
                "rev": {"floor": "public", "order": ["openrouter"]},
            },
            "usage": {"openrouter": {"enabled": False},
                      "opencode-go": {"enabled": True},
                      "ollama-cloud": {"enabled": True}},
            "until_max_ahead_seconds": 691200,
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps(obj), encoding="utf-8")
            with self.assertLogs("lgwd.policy", level="INFO") as logs:
                policy = load_policy(str(path))
        self.assertEqual(set(policy.subscriptions), {"claude-personal", "ollama-cloud"})
        self.assertEqual(policy.roles["impl"].order, ("ollama-cloud",))
        # 只剩兩管的角色整段忽略。
        self.assertNotIn("rev", policy.roles)
        self.assertEqual(set(policy.usage), {"ollama-cloud"})
        self.assertEqual(len(logs.output), 1)
        self.assertIn("opencode-go", logs.output[0])
        self.assertIn("openrouter", logs.output[0])

    def test_兩管以外的未知鍵仍拒收(self):
        obj = {
            "subscriptions": {
                "ollama-cloud": {
                    "priority": 30, "agents": ["opencode"],
                    "models": {"allow": ["*"], "default": None},
                },
                "something-else": {
                    "priority": 1, "agents": ["opencode"],
                    "models": {"allow": ["*"], "default": None},
                },
            },
            "until_max_ahead_seconds": 691200,
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps(obj), encoding="utf-8")
            with self.assertRaises(PolicyError):
                load_policy(str(path))


class LegacyCheckerConfigTest(unittest.TestCase):
    def test_舊checker_json含兩管鍵可載入(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "checker.json"
            path.write_text(json.dumps({"subscriptions": {
                "ollama-cloud": {"probe_enabled": False},
                "openrouter": {"probe_enabled": True},
                "opencode-go": {"probe_enabled": True},
            }}), encoding="utf-8")
            subs = load_checker_config(str(path))
        self.assertEqual(set(subs), {"ollama-cloud", "openrouter", "opencode-go"})

    def test_舊checker_json的兩管鍵被忽略(self):
        calls = []
        sock_calls = []

        class RecordingClient:
            def start(self, sub):
                sock_calls.append(sub)
                return {"ok": True, "start_seq": 0}

            def commit_result(self, *args, **kwargs):
                sock_calls.append("commit")
                return {"ok": True}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "checker.json"
            lock = Path(tmp) / "checker.lock"
            cfg.write_text(json.dumps({"subscriptions": {
                "openrouter": {"probe_enabled": True},
                "opencode-go": {"probe_enabled": True},
            }}), encoding="utf-8")

            def http_get(url, headers, timeout):
                calls.append(url)
                raise AssertionError("removed subscriptions must not be probed")

            from lgwd.checker import runner
            with mock.patch.object(runner, "_check_one", wraps=runner._check_one) as checked, \
                 mock.patch.object(runner, "read_handoff", return_value=[]):
                rc = run_once(config_path=str(cfg), socket_path=str(Path(tmp) / "avail.sock"),
                              lock_path=str(lock), env={}, http_get=http_get,
                              client=RecordingClient())
            self.assertEqual({call.args[0] for call in checked.call_args_list}, {"openrouter", "opencode-go"})
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertEqual(sock_calls, [])


class LegacyDbRowsTest(RegistryCase):
    def _insert_removed_rows(self):
        stamp = to_rfc3339(self.clock.now())
        until = to_rfc3339(self.clock.now() + dt.timedelta(seconds=300))
        with self.service._store.txn() as cur:
            for name in ("openrouter", "opencode-go"):
                cur.execute(
                    "INSERT OR REPLACE INTO availability_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                    (name, 1, stamp, "api", None, None))
                cur.execute("INSERT OR REPLACE INTO cooldowns VALUES (?, ?)", (name, until))
                cur.execute(
                    "INSERT OR REPLACE INTO model_cooldowns VALUES (?, ?, ?)",
                    (name, "some-model", until))

    def test_舊DB列不讓各端點報錯(self):
        self._insert_removed_rows()
        listed = {x["id"] for x in self.list_items()}
        self.assertNotIn("openrouter", listed)
        self.assertNotIn("opencode-go", listed)
        self.assertIn("ollama-cloud", listed)
        # 其他讀取端點也不受影響。
        available_ids = {x["id"] for x in self.service.availability()["items"]}
        self.assertNotIn("openrouter", available_ids)
        self.assertNotIn("opencode-go", available_ids)
        self.assertEqual(self.service.availability()["schema"], 1)
        summary = self.service.list_usage_summary()
        self.assertEqual(summary["schema"], 1)
        roles = self.service.role_candidates("impl", "opencode", "public")
        for result in (self.service.list_subscriptions(), self.service.availability(), summary, roles):
            for legacy in ("openrouter", "opencode-go"):
                self.assertNotIn(legacy, json.dumps(result))
        self.assertIn("ollama-cloud",
                      {c["id"] for c in self.service.role_candidates(
                          "impl", "opencode", "public")["candidates"]})
        payload = self.resolve("opencode", "ollama-cloud")
        self.assertEqual(payload["meta"]["subscription"], "ollama-cloud")
        for legacy in ("openrouter", "opencode-go"):
            self.assertNotIn(legacy, json.dumps(payload))
        # 舊列沒有被清掉、也沒有被讀進來。
        with self.service._store.txn() as cur:
            for table in ("availability_snapshots", "cooldowns", "model_cooldowns"):
                self.assertEqual(cur.execute(
                    f"SELECT count(*) FROM {table} WHERE subscription IN ('openrouter','opencode-go')"
                ).fetchone()[0], 2)


class UsageSummaryNullTest(RegistryCase):
    def test_weekly_used_usd兩鍵恆為null且十二鍵(self):
        expected = {"id", "kind", "status", "source", "fetched_at", "stale",
                    "reason", "note", "session", "weekly",
                    "weekly_used_usd", "weekly_used_usd_fetched_at"}
        for row in self.service.list_usage_summary()["subscriptions"]:
            with self.subTest(row["id"]):
                self.assertEqual(set(row), expected)
                self.assertIsNone(row["weekly_used_usd"])
                self.assertIsNone(row["weekly_used_usd_fetched_at"])



class LegacyKeyFileTest(unittest.TestCase):
    """#443 修正：key 檔含已移除的舊鍵名時整行忽略，不能要求人工先改檔。"""

    CANARY = "canary-443-legacy-openrouter-value"

    def setUp(self):
        from lgwd.keys import _reset_legacy_log_for_tests
        _reset_legacy_log_for_tests()

    def tearDown(self):
        from lgwd.keys import _reset_legacy_log_for_tests
        _reset_legacy_log_for_tests()

    def _write(self, root, text):
        path = root / "keys.env"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_key檔含舊鍵仍可載入且其他鍵正常(self):
        from lgwd.keys import KeyStore
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp),
                               f"OPENROUTER_API_KEY={self.CANARY}\n"
                               "OLLAMA_API_KEY=ollama-value\n"
                               "OPENCODE_ZEN_API_KEY=zen-value\n")
            with self.assertLogs("lgwd.keys", level="INFO") as logs:
                store = KeyStore(path)
        self.assertEqual(store.get("ollama-cloud"), "ollama-value")
        self.assertEqual(store.get("opencode-zen"), "zen-value")
        self.assertIsNone(store.last_reload_error)
        # 舊鍵不載入、值不進 log／repr／例外。
        with self.assertRaises(Exception):
            store.get("openrouter")
        self.assertNotIn(self.CANARY, repr(store))
        self.assertNotIn(self.CANARY, "\n".join(logs.output))
        self.assertIn("removed key", "\n".join(logs.output))

    def test_重讀時舊鍵仍被忽略(self):
        import lgwd.keys as keys_mod
        from lgwd.keys import KeyStore
        keys_mod._legacy_key_logged = False
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = self._write(Path(tmp), "OLLAMA_API_KEY=old\n")
                store = KeyStore(path)
                Path(path).write_text(
                    f"OPENROUTER_API_KEY={self.CANARY}\nOLLAMA_API_KEY=new\n",
                    encoding="utf-8")
                with self.assertLogs("lgwd.keys", level="INFO"):
                    store.reload()
            self.assertEqual(store.get("ollama-cloud"), "new")
            self.assertIsNone(store.last_reload_error)
        finally:
            keys_mod._legacy_key_logged = False

    def test_其他未知鍵仍拒收(self):
        from lgwd.keys import KeyFileError, KeyStore
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp),
                               "OPENROUTER_API_KEY=x\nNOT_A_REAL_KEY=y\n")
            with self.assertRaises(KeyFileError):
                KeyStore(path)

    def test_migrate的key驗證也容忍舊鍵(self):
        from lgwctl.migrate import _keys_env_valid
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.env"
            good.write_text(
                f"OPENROUTER_API_KEY={self.CANARY}\nOLLAMA_API_KEY=x\n",
                encoding="utf-8")
            self.assertTrue(_keys_env_valid(str(good)))
            only_legacy = root / "only-legacy.env"
            only_legacy.write_text(f"OPENROUTER_API_KEY={self.CANARY}\n",
                                   encoding="utf-8")
            # 只有被忽略的舊鍵＝沒有任何可用 key，仍視為不完整。
            self.assertFalse(_keys_env_valid(str(only_legacy)))


class LegacyEnvFileTest(unittest.TestCase):
    def test_checker環境含舊鍵不報錯且值不外洩(self):
        from lgwd.checker import runner
        from lgwd.checker.probe import probe
        canary = "canary-443-env-openrouter-value"
        starts, calls = [], []

        class Client:
            def start(self, sub):
                starts.append(sub)
                return {"ok": True, "start_seq": 1}

            def commit_result(self, *args, **kwargs):
                return {"ok": True, "available": True}

        def http_get(url, headers, timeout):
            calls.append(url)
            return 200, {}, b'{"balance": 10}'

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "checker.json"
            cfg.write_text(json.dumps({"subscriptions": {
                "ollama-cloud": {"probe_enabled": True},
                "opencode-zen": {"probe_enabled": True},
            }}), encoding="utf-8")
            with mock.patch.object(runner, "read_handoff", return_value=[]), \
                 mock.patch.object(runner, "probe", side_effect=lambda *a, **kw: probe(*a, **kw, zen=lambda key: (True, "ok"), clock=lambda: "2026-01-01T00:00:00Z")), \
                 self.assertLogs("lgwd.checker.runner", level="INFO") as logs:
                rc = run_once(config_path=str(cfg), socket_path=str(root / "avail.sock"),
                              lock_path=str(root / "checker.lock"),
                              env={"OPENROUTER_API_KEY": canary, "OLLAMA_API_KEY": "fake",
                                   "OPENCODE_ZEN_API_KEY": "fake"},
                              http_get=http_get, client=Client())
        self.assertEqual(rc, 0)
        self.assertEqual(set(starts), {"ollama-cloud", "opencode-zen"})
        self.assertEqual(len(calls), 1)
        self.assertNotIn("checker_subscription_error", "\n".join(logs.output))
        self.assertNotIn(canary, repr((rc, calls, logs.output)))
