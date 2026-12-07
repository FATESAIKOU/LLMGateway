"""audit 的 `(subscription, action, ts)` 索引（#431）。

availability 提交（帶 probed_at）在交易內查「這把、探測開始後的整管冷卻事件」；audit
原本只有 `seq` 主鍵，查詢是整表掃描。這裡驗證：

- 新庫與舊庫（無索引）啟動後都有索引，且是可重跑的 additive migration（退版安全）；
- `EXPLAIN QUERY PLAN` 對 availability 那條查詢真的走索引，不是 `SCAN audit`；
- 舊版程式（不認得索引、用舊 SQL）讀同一個庫照常，結果不變。

只用暫存 SQLite 與假資料，不碰真資料庫。
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from lgwd.availability_socket import (
    _AUDIT_EVENT_SQL,
    _AUDIT_TS_CANONICAL,
    _AUDIT_TS_SHAPE,
)
from lgwd.store import Store

INDEX_NAME = "audit_subscription_action_ts"

#: v5（gateway-v0）的 audit：沒有 provider／model／principal，也沒有 #431 的索引。
_V5_SCHEMA = """
CREATE TABLE IF NOT EXISTS cooldowns (
    subscription TEXT PRIMARY KEY,
    until TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    subscription TEXT NOT NULL,
    action TEXT NOT NULL,
    agent TEXT,
    until TEXT
);
"""

#: 舊版 lgwd 的 `audit_all` SELECT（指定欄位、不認得新欄位；退版情境）。
_LEGACY_AUDIT_SQL = (
    "SELECT seq, ts, subscription, action, agent, until, provider, model"
    " FROM audit ORDER BY seq"
)

#: 舊版 availability 的冷卻事件查詢（加索引前的原句；退版情境）。
_LEGACY_EVENT_SQL = (
    "SELECT ts FROM audit WHERE subscription=?"
    " AND action IN ('cooldown','cooldown_replace')"
)

PROBE_TS = "2026-10-11T00:05:00Z"


def _index_columns(path: str, name: str) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [row[2] for row in conn.execute(f"PRAGMA index_info({name})")]
    finally:
        conn.close()


def _index_names(path: str) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [row[1] for row in conn.execute("PRAGMA index_list(audit)")]
    finally:
        conn.close()


def _query_plan(store: Store, sql: str, params: tuple) -> str:
    rows = store._conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    return " | ".join(row[3] for row in rows)


class AuditIndexTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "llm.db")

    def _v5_db_with_history(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executescript(_V5_SCHEMA)
            conn.executemany(
                "INSERT INTO audit (ts, subscription, action, agent)"
                " VALUES (?,?,?,?)",
                [
                    ("2026-10-11T00:00:00Z", "claude-personal", "get", "claude-code"),
                    ("2026-10-11T00:01:00Z", "opencode-zen", "cooldown", None),
                ],
            )
            conn.commit()
        finally:
            conn.close()

    def test_fresh_db_gets_the_index(self):
        """新庫一開就有索引，欄位順序是 (subscription, action, ts)。"""
        store = Store(self.db_path)
        self.addCleanup(store.close)

        self.assertIn(INDEX_NAME, _index_names(self.db_path))
        self.assertEqual(_index_columns(self.db_path, INDEX_NAME),
                         ["subscription", "action", "ts"])

    def test_query_plan_uses_the_index(self):
        """availability 的冷卻事件查詢（ts >= 門檻）走索引，不是整表 SCAN。"""
        store = Store(self.db_path)
        self.addCleanup(store.close)

        plan = _query_plan(
            store,
            _AUDIT_EVENT_SQL + _AUDIT_TS_CANONICAL + " AND ts >= ?",
            ("opencode-zen", _AUDIT_TS_SHAPE, PROBE_TS),
        )
        self.assertIn(f"USING INDEX {INDEX_NAME}", plan)
        self.assertIn("subscription=?", plan)
        self.assertIn("action=?", plan)
        self.assertIn("ts>?", plan)
        self.assertNotIn("SCAN audit", plan)

    def test_upgrade_existing_db_adds_index_and_keeps_history(self):
        """舊 DB（無索引）啟動時補索引；歷史列與欄位照舊。"""
        self._v5_db_with_history()
        self.assertNotIn(INDEX_NAME, _index_names(self.db_path))

        store = Store(self.db_path)
        self.addCleanup(store.close)

        self.assertIn(INDEX_NAME, _index_names(self.db_path))
        self.assertEqual(_index_columns(self.db_path, INDEX_NAME),
                         ["subscription", "action", "ts"])
        self.assertEqual(
            [row["action"] for row in store.audit_all()], ["get", "cooldown"])

    def test_second_start_does_not_fail_and_keeps_one_index(self):
        """同一個庫開兩次：不報錯、索引不重複、資料照舊（可重跑）。"""
        first = Store(self.db_path)
        with first.txn() as cur:
            first.audit_add(cur, PROBE_TS, "opencode-zen", "resolve")
        first.close()

        second = Store(self.db_path)
        self.addCleanup(second.close)
        self.assertEqual(_index_names(self.db_path).count(INDEX_NAME), 1)
        self.assertEqual([row["action"] for row in second.audit_all()],
                         ["resolve"])

    def test_recreated_after_old_version_dropped_it(self):
        """退版再升級：舊版若沒有這個索引（這裡用 DROP 模擬），下一次啟動補回。"""
        store = Store(self.db_path)
        with store.txn() as cur:
            store.audit_add(cur, PROBE_TS, "opencode-zen", "cooldown")
        store._conn.execute("DROP INDEX " + INDEX_NAME)
        store._conn.commit()
        store.close()
        self.assertNotIn(INDEX_NAME, _index_names(self.db_path))

        upgraded = Store(self.db_path)
        self.addCleanup(upgraded.close)
        self.assertIn(INDEX_NAME, _index_names(self.db_path))
        self.assertEqual([row["action"] for row in upgraded.audit_all()],
                         ["cooldown"])

    def test_legacy_sql_still_reads_the_indexed_db(self):
        """舊版程式的 SQL（不認得索引與新欄）在同一個庫照常、結果不變。"""
        store = Store(self.db_path)
        with store.txn() as cur:
            store.audit_add(cur, PROBE_TS, "opencode-zen", "cooldown",
                            model=None)
        store.close()
        # 這條測試的前提是「庫裡真的有新索引」：沒有索引就沒驗到退版安全。
        self.assertIn(INDEX_NAME, _index_names(self.db_path))

        conn = sqlite3.connect(self.db_path)
        try:
            legacy_rows = conn.execute(_LEGACY_AUDIT_SQL).fetchall()
            legacy_events = conn.execute(
                _LEGACY_EVENT_SQL, ("opencode-zen",)).fetchall()
        finally:
            conn.close()
        self.assertEqual(len(legacy_rows), 1)
        self.assertEqual(legacy_rows[0][1:4],
                         (PROBE_TS, "opencode-zen", "cooldown"))
        self.assertEqual(legacy_events, [(PROBE_TS,)])


if __name__ == "__main__":
    unittest.main()
