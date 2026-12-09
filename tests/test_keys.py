"""KeyStore 的測試：讀檔、重讀、空字串、格式錯誤保留舊值、不含值保證。只用假資料。"""

import tempfile
import unittest
from pathlib import Path

from lgwd.keys import KEY_NAMES, KeyFileError, KeyStore

# 假資料：絕不是真的 key
CANARY = "canary-4d2c8a-value-never-real"
OTHER = "canary-other-fake-value"


def _write(path, text):
    Path(path).write_text(text, encoding="utf-8")


class KeyStoreBasicTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = str(Path(self.tmpdir.name) / "keys.env")

    def test_get_and_deployed(self):
        _write(self.path, f"OLLAMA_API_KEY={CANARY}\n# 註解\n\nOPENCODE_ZEN_API_KEY={OTHER}\n")
        store = KeyStore(self.path)
        self.assertEqual(store.get("ollama-cloud"), CANARY)
        self.assertTrue(store.deployed("ollama-cloud"))
        self.assertTrue(store.deployed("opencode-zen"))
        self.assertIsNone(store.last_reload_error)

    def test_empty_string_counts_as_not_deployed(self):
        _write(self.path, "OLLAMA_API_KEY=\n")
        store = KeyStore(self.path)
        self.assertIsNone(store.get("ollama-cloud"))
        self.assertFalse(store.deployed("ollama-cloud"))

    def test_missing_key_counts_as_not_deployed(self):
        _write(self.path, "# 空檔，只剩註解\n")
        store = KeyStore(self.path)
        self.assertIsNone(store.get("ollama-cloud"))
        self.assertFalse(store.deployed("ollama-cloud"))

    def test_unknown_subscription_raises(self):
        _write(self.path, "")
        store = KeyStore(self.path)
        with self.assertRaises(KeyFileError):
            store.get("ghost")
        with self.assertRaises(KeyFileError):
            store.deployed("ghost")

    def test_missing_file_raises(self):
        with self.assertRaises(KeyFileError):
            KeyStore(str(Path(self.tmpdir.name) / "no-such-file.env"))

    def test_key_names_cover_all_subscriptions_with_keys(self):
        # 集合斷言不變（只改名字）：有憑證的訂閱都在 KEY_NAMES。antigravity 是沒有
        # 憑證的訂閱（kind local-login），不在這裡、也沒有新增任何鍵名。
        # #443 移除 openrouter、opencode-go；zen 仍用 OPENCODE_ZEN_API_KEY。
        self.assertEqual(
            set(KEY_NAMES),
            {"claude-personal", "claude-company", "opencode-zen",
             "groq", "ollama-cloud"},
        )

    def test_zen用自己的鍵名(self):
        self.assertEqual(KEY_NAMES["opencode-zen"], "OPENCODE_ZEN_API_KEY")
        _write(self.path, f"OPENCODE_ZEN_API_KEY={CANARY}\n")
        store = KeyStore(self.path)
        self.assertEqual(store.get("opencode-zen"), CANARY)
        self.assertTrue(store.deployed("opencode-zen"))


class GroqKeyTests(unittest.TestCase):
    """#88：groq 用自己的鍵名 GROQ_API_KEY，值紀律與其他把相同（值不進 repr／錯誤）。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = str(Path(self.tmpdir.name) / "keys.env")

    def test_鍵名與讀值(self):
        self.assertEqual(KEY_NAMES["groq"], "GROQ_API_KEY")
        _write(self.path, f"GROQ_API_KEY={CANARY}\n")
        store = KeyStore(self.path)
        self.assertEqual(store.get("groq"), CANARY)
        self.assertTrue(store.deployed("groq"))
        # 沒有共用的鍵名：只寫 GROQ 不會讓其他把變成已部署
        self.assertIsNone(store.get("opencode-zen"))
        self.assertFalse(store.deployed("opencode-zen"))

    def test_值不進repr與錯誤訊息(self):
        _write(self.path, f"GROQ_API_KEY={CANARY}\n")
        store = KeyStore(self.path)
        self.assertEqual(repr(store), "<KeyStore>")
        self.assertNotIn(CANARY, repr(store))
        # 重複鍵：錯誤訊息只有行號與種類，不含值
        _write(self.path, f"GROQ_API_KEY={CANARY}\nGROQ_API_KEY={OTHER}\n")
        try:
            store.reload()
        except KeyFileError as exc:
            self.assertNotIn(CANARY, str(exc))
            self.assertNotIn(OTHER, str(exc))
        else:
            self.fail("expected KeyFileError")
        self.assertNotIn(CANARY, store.last_reload_error or "")
        self.assertNotIn(OTHER, store.last_reload_error or "")


class KeyStoreReloadTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = str(Path(self.tmpdir.name) / "keys.env")
        _write(self.path, f"OLLAMA_API_KEY={CANARY}\n")
        self.store = KeyStore(self.path)

    def test_reload_replaces_values(self):
        _write(self.path, f"OLLAMA_API_KEY={OTHER}\nOPENCODE_ZEN_API_KEY={CANARY}\n")
        self.store.reload()
        self.assertEqual(self.store.get("ollama-cloud"), OTHER)
        self.assertEqual(self.store.get("opencode-zen"), CANARY)
        self.assertIsNone(self.store.last_reload_error)

    def test_bad_format_keeps_old_values(self):
        _write(self.path, "這行沒有等號\n")
        with self.assertRaises(KeyFileError):
            self.store.reload()
        self.assertEqual(self.store.get("ollama-cloud"), CANARY)
        self.assertIsNotNone(self.store.last_reload_error)
        self.assertNotIn(CANARY, self.store.last_reload_error)

    def test_unknown_key_keeps_old_values(self):
        _write(self.path, f"NOPE_NOT_A_KEY={CANARY}\n")
        with self.assertRaises(KeyFileError) as ctx:
            self.store.reload()
        self.assertEqual(self.store.get("ollama-cloud"), CANARY)
        self.assertNotIn(CANARY, str(ctx.exception))

    def test_duplicate_key_rejected(self):
        _write(self.path, f"OLLAMA_API_KEY={CANARY}\nOLLAMA_API_KEY={OTHER}\n")
        with self.assertRaises(KeyFileError):
            self.store.reload()
        self.assertEqual(self.store.get("ollama-cloud"), CANARY)

    def test_unreadable_file_keeps_old_values(self):
        Path(self.path).unlink()  # 檔被拿掉，模擬部署中斷
        with self.assertRaises(KeyFileError):
            self.store.reload()
        self.assertEqual(self.store.get("ollama-cloud"), CANARY)

    def test_whitespace_and_comments_ignored(self):
        _write(self.path, f"  OLLAMA_API_KEY  =  {CANARY}  \n# c\n\n")
        self.store.reload()
        self.assertEqual(self.store.get("ollama-cloud"), CANARY)

    def test_no_values_in_repr_or_errors(self):
        self.assertEqual(repr(self.store), "<KeyStore>")
        self.assertNotIn(CANARY, repr(self.store))
        _write(self.path, f"BOGUS={CANARY}\n")
        try:
            self.store.reload()
        except KeyFileError as exc:
            self.assertNotIn(CANARY, str(exc))
        else:
            self.fail("expected KeyFileError")
        self.assertNotIn(CANARY, self.store.last_reload_error or "")

    def test_legacy_key_logged_once_per_process(self):
        import lgwd.keys as keys_mod

        keys_mod._reset_legacy_log_for_tests()
        try:
            _write(self.path, f"OPENROUTER_API_KEY={CANARY}\nOLLAMA_API_KEY={OTHER}\n")
            with self.assertLogs("lgwd.keys", level="INFO") as cm:
                self.store.reload()
                self.store.reload()
            self.assertEqual(len(cm.output), 1)
            self.assertIn("removed key(s)", cm.output[0])
            self.assertNotIn(CANARY, cm.output[0])
        finally:
            keys_mod._reset_legacy_log_for_tests()
