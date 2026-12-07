"""SQLite 細節（design 決定 5b、8、10 與 v5 的決定 8 取代；spec subscription-registry（及拆出的 subscription-cooldown／registry-errors／resolve／resolve-env）、key-vault）。只用標準函式庫。

三張表：
- cooldowns：subscription → until（整把何時能再用；重複登錄取較晚的）；
- model_cooldowns：(subscription, model) → until（單一模型何時能再用；與整把各自獨立、
  重複登錄取較晚的；本版沒有解除，過期列讀時視為無效）；
- audit：只追加。（action='get' 是 #48 移除前的歷史列，留著不動；現行只寫）resolve 記（時刻、
  subscription id、agent、provider、model—— provider／model 是中介資料）；登錄冷卻記
  （時刻、subscription id、until、model——model 是選填的模型 id）。principal 是**已驗證**
  的節點身分（#222 D3b）：只有驗章與授權都通過才寫，off／未驗證／歷史列為 null。
絕不存 key 的值；不記客戶端自稱的 key ID 或其他自稱身分。

單一連線＋RLock；會改變狀態的動作一律經 txn()（BEGIN IMMEDIATE）。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS availability_snapshots (
    subscription TEXT PRIMARY KEY,
    available INTEGER NOT NULL,
    checked_at TEXT NOT NULL,
    source TEXT NOT NULL,
    reason TEXT,
    cooldown_until TEXT
);
CREATE TABLE IF NOT EXISTS availability_probe_stats (
    subscription TEXT NOT NULL, checked_at TEXT NOT NULL, outcome TEXT NOT NULL,
    attempt_count INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL
);
CREATE TABLE IF NOT EXISTS cooldowns (
    subscription TEXT PRIMARY KEY,
    until TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_cooldowns (
    subscription TEXT NOT NULL,
    model TEXT NOT NULL,
    until TEXT NOT NULL,
    PRIMARY KEY (subscription, model)
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    subscription TEXT NOT NULL,
    action TEXT NOT NULL,
    agent TEXT,
    until TEXT,
    provider TEXT,
    model TEXT,
    principal TEXT
);
"""

# v5 schema（gateway-v0）的 audit 沒有的欄位；啟動時以 PRAGMA table_info 檢查、
# ALTER TABLE ADD COLUMN 補上（只增不改；舊資料的新欄位為 null）。
# principal 是 D3b 加的（沒有應用層認證的舊 DB 沒有這一欄）。
# #347 §4.1 的 role 路徑欄位（全 TEXT、additive）也在這裡補；寫入端在後續 PR，舊列為 NULL。
_AUDIT_MIGRATE_COLUMNS = (
    "provider", "model", "principal",
    "role", "slot", "tier", "family", "effort", "exclude_family", "task_length",
    "skipped", "skipped_truncated", "explicit_model", "data", "data_declared",
    "ref", "table_sha", "cooldown_mode", "prev_until", "os_user",
)

# #431：availability 提交（帶 probed_at）在交易內查「這把、探測開始後的整管冷卻事件」，
# 原本只靠 seq 主鍵、整張 audit 全表掃描。索引是 additive 的：舊 DB 啟動時補、可重跑；
# 舊版 lgwd 的 SELECT 指定欄位，多一個索引不影響它（退版安全）。
_AUDIT_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS audit_subscription_action_ts"
    " ON audit (subscription, action, ts)"
)


class Store:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(SCHEMA)
        self._migrate_audit()
        self._lock = threading.RLock()

    def _migrate_audit(self) -> None:
        """additive 遷移：v5 的 audit 少 provider／model 欄、D3b 前的 DB 少 principal 欄就補上。

        CREATE TABLE IF NOT EXISTS 不會補欄位，所以要一次 PRAGMA 檢查＋ALTER TABLE；
        可以重跑（欄位已存在就不動，不重建表、不改既有欄位型別）。舊 lgwd 的 SELECT
        指定欄位，讀到多出的欄位不受影響（支援退版）。

        #431 的索引同樣是 additive：`CREATE INDEX IF NOT EXISTS` 在舊 DB 啟動時補上、
        重跑無副作用；舊版 lgwd 不認得這個索引也不受影響。
        """
        existing = {row["name"] for row in self._conn.execute("PRAGMA table_info(audit)")}
        for column in _AUDIT_MIGRATE_COLUMNS:
            if column not in existing:
                self._add_audit_column(column)
        self._conn.execute(_AUDIT_INDEX_SQL)
        self._conn.commit()

    def _add_audit_column(self, column: str) -> None:
        """補一欄（additive）；兩個行程同時第一次開同一個舊庫時的 duplicate column 不算錯。

        低-1（REPORT-279-archreview）：兩邊都在 PRAGMA 看到欄位不在，後到者的 ALTER
        會丟 `duplicate column name`。lgwd 是單一服務，實際走不到，但吃到這一種
        `OperationalError` 是安全的（欄位已經在了，正是想要的結果）。其他
        `OperationalError` 照樣往外丟，不吞掉真正的失敗。
        """
        try:
            self._conn.execute(
                "ALTER TABLE audit ADD COLUMN {0} TEXT".format(column))
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc):
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextlib.contextmanager
    def txn(self) -> Iterator[sqlite3.Cursor]:
        """一筆 BEGIN IMMEDIATE 交易；成功才 commit；任何例外（含 ApiError）都 rollback。"""
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN IMMEDIATE")
                yield cur
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cur.close()

    # --- 冷卻 ---
    def cooldown_get(self, cur: sqlite3.Cursor, subscription: str) -> sqlite3.Row | None:
        return cur.execute(
            "SELECT * FROM cooldowns WHERE subscription = ?", (subscription,)
        ).fetchone()

    def cooldown_set(self, cur: sqlite3.Cursor, subscription: str, until: str) -> None:
        """寫入；同一 subscription 取較晚的 until（UPSERT 只在新的較晚時更新）。"""
        cur.execute(
            "INSERT INTO cooldowns (subscription, until) VALUES (?, ?)"
            " ON CONFLICT(subscription) DO UPDATE SET until = excluded.until"
            " WHERE excluded.until > cooldowns.until",
            (subscription, until),
        )

    # --- 模型冷卻（與整把各自獨立） ---
    def cooldown_get_model(
        self, cur: sqlite3.Cursor, subscription: str, model: str
    ) -> sqlite3.Row | None:
        return cur.execute(
            "SELECT * FROM model_cooldowns WHERE subscription = ? AND model = ?",
            (subscription, model),
        ).fetchone()

    def cooldown_set_model(
        self, cur: sqlite3.Cursor, subscription: str, model: str, until: str
    ) -> None:
        """寫入；同一（把、模型）取較晚的 until（與整把同一條 SQL 形狀）。"""
        cur.execute(
            "INSERT INTO model_cooldowns (subscription, model, until) VALUES (?, ?, ?)"
            " ON CONFLICT(subscription, model) DO UPDATE SET until = excluded.until"
            " WHERE excluded.until > model_cooldowns.until",
            (subscription, model, until),
        )

    def model_cooldowns_of(
        self, cur: sqlite3.Cursor, subscription: str
    ) -> list[sqlite3.Row]:
        """該把全部的模型冷卻列（含過期的；呼叫方自己判有效）。依 model 排序。"""
        return cur.execute(
            "SELECT subscription, model, until FROM model_cooldowns"
            " WHERE subscription = ? ORDER BY model",
            (subscription,),
        ).fetchall()

    # --- 稽核（只追加） ---
    def audit_add(
        self,
        cur: sqlite3.Cursor,
        ts: str,
        subscription: str,
        action: str,
        agent: str | None = None,
        until: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        principal: str | None = None,
    ) -> None:
        """追加一列；``principal`` 只放已驗證的節點身分（None＝未驗證或舊資料）。"""
        cur.execute(
            "INSERT INTO audit"
            " (ts, subscription, action, agent, until, provider, model, principal)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, subscription, action, agent, until, provider, model, principal),
        )

    def audit_role(self, cur, ts, subscription, slot, index, provider, principal, params, level, sha, skipped):
        rows = list(skipped)
        encoded = json.dumps(rows, ensure_ascii=False, separators=(',', ':'))
        truncated = len(encoded.encode('utf-8')) > 2048
        if truncated:
            while rows and len(json.dumps(rows + [{'truncated': True}], ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > 2048:
                rows.pop()
            encoded = json.dumps(rows + [{'truncated': True}], ensure_ascii=False, separators=(',', ':'))
        cur.execute("INSERT INTO audit (ts, subscription, action, agent, provider, model, principal, role, slot, tier, family, effort, exclude_family, task_length, skipped, skipped_truncated, explicit_model, data, data_declared, ref, table_sha) VALUES (?, ?, 'resolve', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (ts, subscription, slot.agent, provider, slot.model, principal, params['role'], str(index), slot.tier, slot.family, slot.effort, ','.join(params.get('exclude_family', [])), params['task_length'], encoded, '1' if truncated else '0', '1' if 'model' in params else '0', level, params.get('data'), params.get('ref'), sha))

    def audit_all(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, ts, subscription, action, agent, until, provider, model,"
                " principal FROM audit ORDER BY seq"
            ).fetchall()
            return [dict(r) for r in rows]
