"""C-1048／C-1050～C-1056：``lgwctl/c2_reconcile.py`` 的讀入、正規化與事件模型。

本檔目前只含 C2 對帳的前半：``(source_id, seq)`` 去重、``eff_ts``、``as_of`` 與
封帳截止、歸屬日、生命段狀態機、``incomplete``／``in_progress``、資料不足骨架、
``export_meta`` 錯誤碼。指標（①②④）與 CLI 的測試在後續變加。

假資料：暫存目錄裡的 JSONL；不連線、不睡、不碰真資料。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from lgwctl import audit_summary
from lgwctl import c2_reconcile as c2
from lgwd.store import Store

REPO_ROOT = Path(__file__).resolve().parent.parent

SOURCE = "src-a"
SOURCE_B = "src-b"
SINCE = "2026-12-04T00:00:00Z"
UNTIL = "2026-12-05T00:00:00Z"
NEXT_DAY = "2026-12-05"
DAY = "2026-12-04"
SEAL = "2026-12-11T06:00:00Z"
AS_OF = SEAL  # DAY 的終算（恰等於封帳點算 final）


def event(kind, seq, ts, *, intent="I1", life=None, source=SOURCE, role="impl",
          path="role", **extra):
    row = {"schema": 1, "source_id": source, "seq": seq, "ts": ts,
           "event": kind, "intent_id": intent, "life_id": life,
           "role": role, "path": path}
    if kind == "intent_open":
        row["manual_override"] = extra.pop("manual_override", False)
    row.update(extra)
    return row


def resolve_ok(seq, ts, *, intent="I1", life="L1", ref=None, source=SOURCE, **extra):
    return event("resolve_ok", seq, ts, intent=intent, life=life, source=source,
                 ref=ref or "{0}.1".format(life), **extra)


def open_ok(seq, ts, *, intent="I1", life="L1", source=SOURCE, **extra):
    launched = {"agent": "opencode", "subscription": "opencode-zen",
                "model": "m-free", "effort": None}
    return event("open_ok", seq, ts, intent=intent, life=life, source=source,
                 launched=launched,
                 reported_model=extra.pop("reported_model", "m-free"),
                 launch_mismatch=extra.pop("launch_mismatch", False),
                 launch_verified=extra.pop("launch_verified", True), **extra)


def meta_row(*, since=SINCE, until=UNTIL, source_ids=(SOURCE,), gaps=(),
             corrupt_lines=0, corrupt_files=()):
    return {"schema": 1, "record_type": "export_meta", "since": since,
            "until": until, "source_ids": list(source_ids), "gaps": list(gaps),
            "corrupt_lines": corrupt_lines, "corrupt_files": list(corrupt_files)}


def full_life(*, intent="I1", life="L1", first_seq=1, source=SOURCE, day=DAY,
              role="impl", path="role"):
    """C-1048 的共同測試資料：單一 source、一個意圖、一個生命段，全部落在 ``day``。"""
    return [
        event("intent_open", first_seq, day + "T11:58:00Z", intent=intent,
              source=source, role=role, path=path, manual_override=False),
        resolve_ok(first_seq + 1, day + "T12:01:00Z", intent=intent, life=life,
                   source=source, role=role, path=path),
        open_ok(first_seq + 2, day + "T11:59:00Z", intent=intent, life=life,
                source=source, role=role, path=path),
        event("first_work", first_seq + 3, day + "T12:05:00Z", intent=intent,
              life=life, source=source, role=role, path=path),
        event("closed", first_seq + 4, day + "T12:10:00Z", intent=intent,
              life=life, source=source, role=role, path=path),
    ]


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def export_file(self, events, meta=None):
        path = os.path.join(self._tmp.name, "events.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            for row in events:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
            if meta is not False:
                handle.write(json.dumps(
                    meta if meta is not None else meta_row(), sort_keys=True) + "\n")
        return path

    def load(self, events, *, meta=None):
        rows, parsed_meta, diag = c2.read_export(self.export_file(events, meta))
        unique, duplicates, conflicts = c2.dedupe_events(rows)
        eff = c2.effective_ts(unique)
        intents = c2.build_intents(unique)
        return SimpleNamespace(rows=rows, meta=parsed_meta, diag=diag,
                               unique=unique, duplicates=duplicates,
                               conflicts=conflicts, eff=eff, intents=intents)

    def day(self, model, day=DAY, as_of=AS_OF):
        return c2.day_units(model.intents, day, as_of, model.eff)

    def reasons(self, model, **overrides):
        kwargs = {"read_diag": model.diag,
                  "used_sources": c2.used_source_ids(model.unique),
                  "unattributable_intents": c2.count_unattributable(model.intents),
                  "conflicting_duplicates": model.conflicts}
        kwargs.update(overrides)
        return c2.export_reasons(model.meta, **kwargs)


def report_life(*, intent="I1", life="L1", first_seq=1, day=DAY, role="impl",
                path="role", manual_override=False, data_effective="real",
                resolve_tier="normal", resolve_model=None,
                reported_model="m-free", launch_verified=True,
                launch_mismatch=False, launched=None):
    """``full_life`` 的報表版：補上 ①② 需要的 tier／data／launch 欄位。"""
    events = [dict(row) for row in full_life(
        intent=intent, life=life, first_seq=first_seq, day=day,
        role=role, path=path)]
    events[0]["manual_override"] = manual_override
    events[1]["tier"] = resolve_tier
    events[1]["data_effective"] = data_effective
    if resolve_model is not None:
        events[1]["model"] = resolve_model
    events[2]["reported_model"] = reported_model
    events[2]["launch_verified"] = launch_verified
    events[2]["launch_mismatch"] = launch_mismatch
    if launched is not None:
        events[2]["launched"] = dict(launched)
    return events


def rejection(seq, ts, *, intent="R1", life="L1", source=SOURCE,
              http_status=409, error="cooling", reject_reason="cooling",
              skipped=(), truncated=False, until=None, **extra):
    """一筆 ``resolve_rejected``；``skipped=None`` 代表整個鍵不出現。"""
    kwargs = {"intent": intent, "life": life, "source": source,
              "http_status": http_status, "error": error,
              "reject_reason": reject_reason, "skipped_truncated": truncated}
    if skipped is not None:
        kwargs["skipped"] = list(skipped)
    if until is not None:
        kwargs["until"] = until
    kwargs.update(extra)
    return event("resolve_rejected", seq, ts, **kwargs)


def reject_events(*, intent="R1", life="L1", first_seq=1, day=DAY,
                  rejections=(), role="impl", path="role",
                  manual_override=None, closed=True):
    """``intent_open`` ＋若干 ``resolve_rejected``（＋ ``closed``）的意圖。"""
    open_extra = {}
    if manual_override is not None:
        open_extra["manual_override"] = manual_override
    rows = [event("intent_open", first_seq, day + "T10:00:00Z", intent=intent,
                  role=role, path=path, **open_extra)]
    seq = first_seq + 1
    for kwargs in rejections:
        rows.append(rejection(seq, "{0}T10:{1:02d}:00Z".format(day, seq),
                              intent=intent, life=life, **kwargs))
        seq += 1
    if closed:
        rows.append(event("closed", seq, "{0}T10:{1:02d}:00Z".format(day, seq),
                          intent=intent, life=life, role=role, path=path))
    return rows


class _ReportBase(_Base):
    """真實 ``lgwd.store.Store`` 的 llm.db ＋真實唯讀連線與 JSONL。"""

    def setUp(self):
        super().setUp()
        self.db_path = os.path.join(self._tmp.name, "llm.db")
        Store(self.db_path).close()

    def add_audit(self, ts, ref=None, *, role="impl", explicit_model="0",
                  tier="normal", agent="opencode",
                  subscription="opencode-zen", model="m-free", effort=None):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO audit"
                " (ts, subscription, action, agent, model, role, tier, effort,"
                " explicit_model, ref)"
                " VALUES (?, ?, 'resolve', ?, ?, ?, ?, ?, ?, ?)",
                (ts, subscription, agent, model, role, tier, effort,
                 explicit_model, ref))
            conn.commit()
        finally:
            conn.close()

    def report(self, events, *, meta=None, since=SINCE, until=UNTIL, as_of=AS_OF):
        path = self.export_file(events, meta)
        conn = audit_summary._open_ro(self.db_path)
        try:
            return c2.summarize_c2(conn, since, until, path, as_of=as_of)
        finally:
            conn.close()


class DedupeAndExportTests(_Base):
    def test_c1048_4_dedupe_same_source_seq(self):
        events = full_life()
        model = self.load(events + [dict(events[2])])
        self.assertEqual(model.duplicates, 1)
        self.assertEqual(model.conflicts, 0)
        self.assertEqual(len(model.unique), 5)
        self.assertEqual(model.diag["rows_read"], 6)
        self.assertEqual(model.diag["invalid_rows"], 0)

        altered = dict(events[2])
        altered["ts"] = events[2]["ts"].replace("11:59:00", "11:58:00")
        model = self.load(events + [altered])
        self.assertEqual(model.duplicates, 1)
        self.assertEqual(model.conflicts, 1)
        self.assertEqual(len(model.unique), 5)
        # §3.2：同鍵重複時保留第一筆，不是後到的那一筆（ts 不同時看保留哪一筆）。
        key = (SOURCE, events[2]["seq"])
        kept = [row for row in model.unique
                if (row["source_id"], row["seq"]) == key]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["ts"], events[2]["ts"])
        self.assertNotEqual(kept[0]["ts"], altered["ts"])
        reasons = self.reasons(model)
        self.assertIn("duplicate_conflict", reasons)
        self.assertTrue(c2.insufficient(reasons)["data_insufficient"])

    def test_c1048_4_same_seq_different_source_not_overwritten(self):
        events = (full_life(intent="I1", life="L1", source=SOURCE)
                  + full_life(intent="I2", life="L2", source=SOURCE_B))
        model = self.load(events, meta=meta_row(source_ids=(SOURCE, SOURCE_B)))
        self.assertEqual(model.duplicates, 0)
        self.assertEqual(len(model.unique), 10)
        self.assertEqual(c2.used_source_ids(model.unique), [SOURCE, SOURCE_B])
        reasons = self.reasons(model)
        self.assertIn("rebuild_boundary", reasons)
        self.assertEqual(len(model.intents), 2)

    def test_c1048_4_gaps_mark_insufficient(self):
        meta = meta_row(gaps=[{"from_seq": 2, "to_seq": 3, "reason": "seq_gap"}])
        model = self.load(full_life(), meta=meta)
        reasons = self.reasons(model)
        self.assertIn("seq_gaps", reasons)
        days = c2.day_window(SINCE, "2026-12-06T00:00:00Z")
        self.assertEqual(days, [DAY, NEXT_DAY])
        for day in days:
            result = c2.insufficient(reasons)
            self.assertTrue(result["data_insufficient"])
            self.assertIn("seq_gaps", result["insufficient_reasons"])

    def test_c1048_4_rebuild_boundary_source_ids(self):
        # meta 宣告兩個 source，事件只用到一個：仍是重建邊界。
        model = self.load(full_life(), meta=meta_row(source_ids=(SOURCE, SOURCE_B)))
        self.assertEqual(c2.used_source_ids(model.unique), [SOURCE])
        self.assertIn("rebuild_boundary", self.reasons(model))
        self.assertEqual(self.day(model).incomplete, 0)
        self.assertEqual(len(model.unique), 5)

        # meta 只宣告一個，事件列實際用到兩個。
        events = (full_life(intent="I1", life="L1", source=SOURCE)
                  + full_life(intent="I2", life="L2", source=SOURCE_B))
        model = self.load(events)
        self.assertEqual(len(c2.used_source_ids(model.unique)), 2)
        self.assertIn("rebuild_boundary", self.reasons(model))

    def test_c1048_4_rebuild_boundary_skips_order_judgment(self):
        # 同一個意圖跨兩個 source_id：seq 不可比，不判順序、不因此判 incomplete。
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z", source="src-z"),
            resolve_ok(2, DAY + "T11:01:00Z", source="src-z"),
            open_ok(1, DAY + "T11:02:00Z", source="src-a"),
            event("closed", 2, DAY + "T11:03:00Z", life="L1", source="src-a"),
        ]
        model = self.load(events, meta=meta_row(source_ids=("src-a", "src-z")))
        intent = model.intents["I1"]
        self.assertEqual(intent.errors, ())
        self.assertIn("rebuild_boundary", self.reasons(model))
        self.assertEqual(self.day(model).incomplete, 0)

    def test_insufficient_reasons_fixed_order(self):
        result = c2.insufficient(
            ["invalid_events", "seq_gaps"], ["unmatched", "invalid_role"])
        self.assertTrue(result["data_insufficient"])
        self.assertEqual(result["insufficient_reasons"],
                         ["seq_gaps", "invalid_events", "invalid_role", "unmatched"])
        self.assertEqual(c2.insufficient([], []),
                         {"data_insufficient": False, "insufficient_reasons": []})

    def test_ratio_policy(self):
        self.assertEqual(c2.ratio(1, 2), 0.5)
        self.assertIsNone(c2.ratio(1, 0))
        follow = {"follow_rate": 0.5}
        tier = {key: 0.5 for key in c2._TIER_RATIO_KEYS}
        reject = {"rejected_redispatch_ratio": 0.5,
                  "unverifiable_cooling_ratio": 0.5}
        c2.null_ratios(follow, tier, reject)
        self.assertIsNone(follow["follow_rate"])
        for key in c2._TIER_RATIO_KEYS:
            self.assertIsNone(tier[key])
        self.assertIsNone(reject["rejected_redispatch_ratio"])
        self.assertIsNone(reject["unverifiable_cooling_ratio"])

    def test_c1048_9d_seq_order_violation_incomplete(self):
        events = [
            event("intent_open", 1, DAY + "T11:58:00Z"),
            open_ok(2, DAY + "T12:00:00Z"),
            resolve_ok(3, DAY + "T12:01:00Z"),
            event("first_work", 4, DAY + "T12:05:00Z", life="L1"),
            event("closed", 5, DAY + "T12:10:00Z", life="L1"),
        ]
        model = self.load(events)
        intent = model.intents["I1"]
        self.assertFalse(intent.valid)
        self.assertIn("life_order:empty->open_ok", intent.errors)
        cutoff = c2.cutoff_for(DAY, AS_OF)
        self.assertTrue(c2.intent_incomplete(intent, cutoff, model.eff))
        day = self.day(model)
        self.assertEqual(day.incomplete, 1)
        self.assertEqual(day.incomplete_role, 1)

    def test_c2_corrupt_lines_mark_all_days(self):
        model = self.load(full_life(), meta=meta_row(corrupt_lines=2))
        reasons = self.reasons(model)
        self.assertIn("corrupt_lines", reasons)
        for day in c2.day_window(SINCE, "2026-12-06T00:00:00Z"):
            result = c2.insufficient(reasons)
            self.assertTrue(result["data_insufficient"])
            self.assertIn("corrupt_lines", result["insufficient_reasons"])

    def test_c2_invalid_event_row_counted_not_crash(self):
        path = os.path.join(self._tmp.name, "bad.jsonl")
        good = full_life()[0]
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(good) + "\n")
            handle.write("{not json}\n")
            handle.write(json.dumps({"schema": 1, "event": "resolve_ok"}) + "\n")
            handle.write(json.dumps(meta_row()) + "\n")
        rows, meta, diag = c2.read_export(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(diag["rows_read"], 3)
        self.assertEqual(diag["invalid_rows"], 2)
        self.assertEqual(meta["since"], SINCE)
        reasons = c2.export_reasons(meta, read_diag=diag)
        self.assertIn("invalid_events", reasons)
        self.assertTrue(c2.insufficient(reasons)["data_insufficient"])

    def test_c2_invalid_event_type_row_counted_not_crash(self):
        # H1：event 不是字串（list／dict／數字／null）也是壞列，不讓讀入丟例外。
        path = os.path.join(self._tmp.name, "bad-event.jsonl")
        good = full_life()[0]
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(good) + "\n")
            for bad_type in ([], {}, 5, None):
                row = dict(good)
                row["event"] = bad_type
                handle.write(json.dumps(row) + "\n")
            handle.write(json.dumps(meta_row()) + "\n")
        rows, meta, diag = c2.read_export(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(diag["rows_read"], 5)
        self.assertEqual(diag["invalid_rows"], 4)
        self.assertIn("invalid_events", c2.export_reasons(meta, read_diag=diag))

    def test_c2_deep_nested_json_line_counted_not_crash(self):
        # M1：單行深層巢狀 JSON 讓 json.loads 丟 RecursionError，也當壞列計數。
        path = os.path.join(self._tmp.name, "deep.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("[" * 100000 + "]" * 100000 + "\n")
            handle.write(json.dumps(full_life()[0]) + "\n")
            handle.write(json.dumps(meta_row()) + "\n")
        rows, meta, diag = c2.read_export(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(diag["rows_read"], 2)
        self.assertEqual(diag["invalid_rows"], 1)
        self.assertIn("invalid_events", c2.export_reasons(meta, read_diag=diag))


class WaitingQuotaAndRetryTests(_Base):
    def test_c1048_11_waiting_quota_same_life_retry_is_valid(self):
        events = [
            event("intent_open", 1, DAY + "T11:50:00Z", intent="I5"),
            event("resolve_rejected", 2, DAY + "T11:51:00Z", intent="I5", life="L5",
                  attempt=1, ref="L5.1", http_status=409, error="cooling",
                  reject_reason="cooling", until=DAY + "T20:00:00Z",
                  skipped=[{"subscription": "s", "model": "m",
                            "reason": "subscription_cooling"}],
                  skipped_truncated=False),
            event("waiting_quota", 3, DAY + "T11:52:00Z", intent="I5", life="L5",
                  until=DAY + "T20:00:00Z"),
            resolve_ok(4, DAY + "T11:53:00Z", intent="I5", life="L5", ref="L5.2",
                       attempt=2),
            open_ok(5, DAY + "T11:53:30Z", intent="I5", life="L5"),
            event("first_work", 6, DAY + "T11:55:00Z", intent="I5", life="L5"),
            event("closed", 7, DAY + "T12:00:00Z", intent="I5", life="L5"),
        ]
        model = self.load(events)
        intent = model.intents["I5"]
        self.assertTrue(intent.valid)
        self.assertEqual(len(intent.lives), 1)
        life = intent.lives[0]
        self.assertEqual(life.last_resolve_ok_ref, "L5.2")
        self.assertEqual(life.terminal, "closed")
        self.assertNotEqual(life.terminal, "waiting_quota")
        self.assertIn("waiting_quota", [row["event"] for row in life.events])
        self.assertFalse(c2.intent_incomplete(intent, c2.cutoff_for(DAY, AS_OF), model.eff))
        self.assertEqual(self.day(model).incomplete, 0)

        # waiting_quota.life_id 改成 null → 掛到同一個 L5，結果相同。
        without_life = json.loads(json.dumps(events))
        without_life[2]["life_id"] = None
        model = self.load(without_life)
        intent = model.intents["I5"]
        self.assertTrue(intent.valid)
        self.assertEqual(len(intent.lives), 1)
        self.assertEqual(intent.lives[0].life_id, "L5")
        self.assertEqual(intent.lives[0].last_resolve_ok_ref, "L5.2")
        self.assertEqual(self.day(model).incomplete, 0)

    def test_waiting_quota_null_life_attaches_to_last_life(self):
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z", intent="I1"),
            event("resolve_rejected", 2, DAY + "T11:01:00Z", intent="I1", life="L1",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("waiting_quota", 3, DAY + "T11:02:00Z", intent="I1", life=None,
                  until=DAY + "T20:00:00Z"),
            event("closed", 4, DAY + "T11:03:00Z", intent="I1", life=None),
            # 第二個意圖：waiting 之後接 resolve_*（同 life 的下一次 attempt）。
            event("intent_open", 10, DAY + "T12:00:00Z", intent="I2"),
            event("resolve_rejected", 11, DAY + "T12:01:00Z", intent="I2", life="L2",
                  attempt=1, ref="L2.1", http_status=409, error="cooling",
                  reject_reason="cooling", skipped=[], skipped_truncated=False),
            event("waiting_quota", 12, DAY + "T12:02:00Z", intent="I2", life=None,
                  until=DAY + "T20:00:00Z"),
            event("resolve_ok", 13, DAY + "T12:03:00Z", intent="I2", life=None,
                  ref="L2.2", attempt=2),
            open_ok(14, DAY + "T12:03:30Z", intent="I2", life="L2"),
            event("closed", 15, DAY + "T12:04:00Z", intent="I2", life="L2"),
        ]
        model = self.load(events)
        first = model.intents["I1"]
        self.assertTrue(first.valid)
        life = first.lives[0]
        self.assertEqual(life.life_id, "L1")
        self.assertEqual([row["event"] for row in life.events],
                         ["resolve_rejected", "waiting_quota", "closed"])
        self.assertEqual(life.terminal, "closed")

        second = model.intents["I2"]
        self.assertTrue(second.valid)
        self.assertEqual(len(second.lives), 1)
        self.assertEqual(second.lives[0].life_id, "L2")
        self.assertEqual(second.lives[0].last_resolve_ok_ref, "L2.2")
        self.assertFalse(c2.intent_incomplete(second, c2.cutoff_for(DAY, AS_OF), model.eff))

    def test_waiting_quota_with_life_id_is_not_terminal(self):
        events = [
            # resolve_rejected → waiting → resolve_* → open_ok → closed
            event("intent_open", 1, DAY + "T11:00:00Z", intent="I1"),
            event("resolve_rejected", 2, DAY + "T11:01:00Z", intent="I1", life="L1",
                  attempt=1, ref="L1.1", http_status=409, error="cooling",
                  reject_reason="cooling", skipped=[], skipped_truncated=False),
            event("waiting_quota", 3, DAY + "T11:02:00Z", intent="I1", life="L1",
                  until=DAY + "T20:00:00Z"),
            event("resolve_ok", 4, DAY + "T11:03:00Z", intent="I1", life="L1",
                  ref="L1.2", attempt=2),
            open_ok(5, DAY + "T11:03:30Z", intent="I1", life="L1"),
            event("closed", 6, DAY + "T11:04:00Z", intent="I1", life="L1"),
            # waiting → closed（沒有 open_ok）也是合法終局
            event("intent_open", 10, DAY + "T12:00:00Z", intent="I2"),
            event("resolve_rejected", 11, DAY + "T12:01:00Z", intent="I2", life="L2",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("waiting_quota", 12, DAY + "T12:02:00Z", intent="I2", life="L2",
                  until=DAY + "T20:00:00Z"),
            event("closed", 13, DAY + "T12:03:00Z", intent="I2", life="L2"),
            # waiting → open_failed 也是合法終局
            event("intent_open", 20, DAY + "T13:00:00Z", intent="I3"),
            event("resolve_rejected", 21, DAY + "T13:01:00Z", intent="I3", life="L3",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("waiting_quota", 22, DAY + "T13:02:00Z", intent="I3", life="L3",
                  until=DAY + "T20:00:00Z"),
            event("open_failed", 23, DAY + "T13:03:00Z", intent="I3", life="L3",
                  reason="driver_error"),
        ]
        model = self.load(events)
        self.assertEqual(model.intents["I1"].lives[0].terminal, "closed")
        self.assertEqual(model.intents["I2"].lives[0].terminal, "closed")
        self.assertEqual(model.intents["I3"].lives[0].terminal, "open_failed")
        for intent in model.intents.values():
            self.assertTrue(intent.valid)
            self.assertFalse(c2.intent_incomplete(intent, c2.cutoff_for(DAY, AS_OF),
                                                  model.eff))
        self.assertEqual(self.day(model).incomplete, 0)

    def test_same_life_retries_use_last_resolve_ok_ref(self):
        events = [
            event("intent_open", 1, DAY + "T11:50:00Z"),
            event("resolve_rejected", 2, DAY + "T11:51:00Z", life="L5", attempt=1,
                  ref="L5.1", http_status=409, error="cooling",
                  reject_reason="cooling", skipped=[], skipped_truncated=False),
            resolve_ok(3, DAY + "T11:52:00Z", life="L5", ref="L5.2", attempt=2),
            open_ok(4, DAY + "T11:53:00Z", life="L5"),
            event("first_work", 5, DAY + "T11:55:00Z", life="L5"),
            event("closed", 6, DAY + "T12:00:00Z", life="L5"),
        ]
        model = self.load(events)
        intent = model.intents["I1"]
        self.assertTrue(intent.valid)
        self.assertEqual(len(intent.lives), 1)
        self.assertEqual(intent.lives[0].last_resolve_ok_ref, "L5.2")
        self.assertEqual(intent.lives[0].last_resolve_ok["attempt"], 2)

    def test_waiting_quota_only_at_seal_is_incomplete(self):
        # M2：intent_open → resolve_rejected → waiting_quota，封帳點仍無終局 → incomplete。
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z"),
            event("resolve_rejected", 2, DAY + "T11:01:00Z", life="L1",
                  attempt=1, ref="L1.1", http_status=409, error="cooling",
                  reject_reason="cooling", skipped=[], skipped_truncated=False),
            event("waiting_quota", 3, DAY + "T11:02:00Z", life="L1",
                  until=DAY + "T20:00:00Z"),
        ]
        model = self.load(events)
        intent = model.intents["I1"]
        self.assertTrue(intent.valid)
        cutoff = c2.cutoff_for(DAY, AS_OF)
        self.assertTrue(c2.intent_incomplete(intent, cutoff, model.eff))
        day = self.day(model)
        self.assertEqual(day.settlement, "final")
        self.assertEqual(day.incomplete, 1)

        # 暫算（未到封帳點）不判 incomplete。
        provisional = self.day(model, as_of=DAY + "T23:00:00Z")
        self.assertEqual(provisional.settlement, "provisional")
        self.assertEqual(provisional.incomplete, 0)


class AttributionTests(_Base):
    def test_d3_open_ok_delayed_120s_uses_event_ts_and_flag(self):
        events = [
            event("intent_open", 1, DAY + "T23:57:00Z"),
            resolve_ok(2, DAY + "T23:58:30Z"),
            open_ok(3, NEXT_DAY + "T00:00:29Z"),  # 實際啟動 23:58:30，晚 119 秒寫
            event("first_work", 4, NEXT_DAY + "T00:04:00Z", life="L1"),
            event("swap", 5, NEXT_DAY + "T00:05:00Z", life="L1", cause="manual",
                  before_first_work=True, next_life_id="L2"),
        ]
        model = self.load(events)
        life = model.intents["I1"].lives[0]
        self.assertEqual(life.attribution_day, NEXT_DAY)
        self.assertEqual(len(c2.day_units(model.intents, DAY, AS_OF, model.eff).lives), 0)
        self.assertEqual(len(c2.day_units(model.intents, NEXT_DAY, AS_OF, model.eff).lives), 1)
        # before_first_work 用事件的 bool，不由 ts／first_work 重算。
        self.assertIs(life.swaps[0]["before_first_work"], True)

    def test_d4_closed_without_open_ok_stays_in_reject_denominator(self):
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z"),
            event("resolve_rejected", 2, DAY + "T11:01:00Z", life="L1",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("closed", 3, DAY + "T11:02:00Z", life="L1"),
        ]
        model = self.load(events)
        intent = model.intents["I1"]
        self.assertTrue(intent.valid)
        self.assertFalse(intent.lives[0].has_open_ok)
        self.assertFalse(c2.intent_incomplete(intent, c2.cutoff_for(DAY, AS_OF), model.eff))
        day = self.day(model)
        self.assertEqual(day.incomplete, 0)
        self.assertEqual([item.intent_id for item in day.intents], ["I1"])

        # closed 沒有 life_id：掛到最近的生命段，仍合法。
        without_life = json.loads(json.dumps(events))
        without_life[2]["life_id"] = None
        model = self.load(without_life)
        self.assertTrue(model.intents["I1"].valid)
        self.assertEqual(model.intents["I1"].lives[0].terminal, "closed")

    def test_d4_resolve_ok_closed_is_terminal(self):
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z"),
            resolve_ok(2, DAY + "T11:01:00Z"),
            event("closed", 3, DAY + "T11:02:00Z", life="L1"),
        ]
        model = self.load(events)
        intent = model.intents["I1"]
        self.assertTrue(intent.valid)
        self.assertEqual(intent.lives[0].terminal, "closed")
        self.assertFalse(intent.lives[0].has_open_ok)
        self.assertFalse(c2.intent_incomplete(intent, c2.cutoff_for(DAY, AS_OF), model.eff))
        self.assertEqual(self.day(model).incomplete, 0)

    def test_events_without_intent_open_mark_insufficient(self):
        events = [
            resolve_ok(1, DAY + "T12:01:00Z"),
            open_ok(2, DAY + "T12:02:00Z"),
            event("closed", 3, DAY + "T12:03:00Z", life="L1"),
        ]
        model = self.load(events)
        intent = next(iter(model.intents.values()))
        self.assertTrue(intent.unattributable)
        self.assertIsNone(intent.attribution_day)
        self.assertEqual(c2.count_unattributable(model.intents), 1)
        reasons = self.reasons(model)
        self.assertIn("unattributable_intent", reasons)
        self.assertTrue(c2.insufficient(reasons)["data_insufficient"])
        self.assertEqual(self.day(model).intents, ())

    def test_unattributable_intent_lives_not_in_any_day(self):
        # A1（§3.5）：沒有 intent_open 的意圖不進任何日，其生命段與事件也不進任何日。
        events = [
            resolve_ok(1, DAY + "T12:01:00Z"),
            open_ok(2, DAY + "T12:02:00Z"),
        ]
        model = self.load(events)
        self.assertIsNone(next(iter(model.intents.values())).attribution_day)
        self.assertEqual(c2.count_unattributable(model.intents), 1)
        for day in (DAY, NEXT_DAY):
            units = c2.day_units(model.intents, day, AS_OF, model.eff)
            self.assertEqual(units.intents, ())
            self.assertEqual(units.lives, ())
            self.assertEqual(units.events, ())
        self.assertIn("unattributable_intent", self.reasons(model))


class TimeBoundaryTests(_Base):
    def test_day_units_events_order_by_source_and_seq(self):
        a = full_life(intent="I1", life="L1", source=SOURCE)
        b = full_life(intent="I2", life="L2", source=SOURCE)
        c = full_life(intent="I3", life="L3", source=SOURCE_B)
        for row, seq in zip(a, (1, 3, 5, 7, 11)):
            row["seq"] = seq
        for row, seq in zip(b, (2, 4, 6, 8, 10)):
            row["seq"] = seq
        events = [c[3], a[4], b[0], c[0], a[2], b[4], c[4], a[0],
                  b[2], c[2], a[3], b[1], c[1], a[1], b[3]]
        units = self.day(self.load(events, meta=meta_row(source_ids=(SOURCE, SOURCE_B))))
        self.assertEqual([(row["source_id"], row["seq"]) for row in units.events],
                         [(SOURCE, 1), (SOURCE, 2), (SOURCE, 3), (SOURCE, 4),
                          (SOURCE, 5), (SOURCE, 6), (SOURCE, 7), (SOURCE, 8),
                          (SOURCE, 10), (SOURCE, 11), (SOURCE_B, 1), (SOURCE_B, 2),
                          (SOURCE_B, 3), (SOURCE_B, 4), (SOURCE_B, 5)])

    def test_eff_ts_prefix_and_as_of_cutoff(self):
        events = [
            event("intent_open", 1, DAY + "T12:00:00Z"),
            resolve_ok(2, DAY + "T12:01:00Z"),
            open_ok(3, DAY + "T11:59:00Z"),
            event("first_work", 4, DAY + "T12:05:00Z", life="L1"),
        ]
        model = self.load(events)
        eff = model.eff
        key = lambda row: (row["source_id"], row["seq"])  # noqa: E731
        self.assertEqual([eff[key(row)] for row in events],
                         [DAY + "T12:00:00Z", DAY + "T12:01:00Z",
                          DAY + "T12:01:00Z", DAY + "T12:05:00Z"])

        def kept(as_of):
            cutoff = c2.cutoff_for(DAY, as_of)
            return [row["seq"] for row in events if cutoff.keeps(eff[key(row)])]

        self.assertEqual(kept(DAY + "T12:00:00Z"), [1])
        self.assertEqual(kept(DAY + "T12:01:00Z"), [1, 2, 3])
        self.assertEqual(kept(DAY + "T12:05:00Z"), [1, 2, 3, 4])
        # ts 逆序只計診斷，不觸發 insufficient。
        day = self.day(model)
        self.assertEqual(day.ts_inversion_events, 1)
        self.assertEqual(day.incomplete, 0)

        # 跨 source 各自一條鏈：不同 source_id 的 seq 不可比。
        across = [
            event("intent_open", 1, DAY + "T12:00:00Z", intent="I1", source=SOURCE),
            event("intent_open", 1, DAY + "T12:30:00Z", intent="I2", source=SOURCE_B),
        ]
        unique = c2.dedupe_events(across)[0]
        eff = c2.effective_ts(unique)
        self.assertEqual(eff[(SOURCE, 1)], DAY + "T12:00:00Z")
        self.assertEqual(eff[(SOURCE_B, 1)], DAY + "T12:30:00Z")

    def test_seal_boundary_and_late_after_seal_count(self):
        self.assertEqual(c2.seal_ts(DAY), SEAL)
        events = [
            event("intent_open", 1, DAY + "T12:00:00Z"),
            event("resolve_rejected", 2, "2026-12-11T06:01:00Z", life="L2",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("closed", 3, "2026-12-11T05:59:00Z", life="L2"),
        ]
        model = self.load(events)
        day = self.day(model, as_of=SEAL)  # 恰等於封帳點算 final
        self.assertEqual(day.settlement, "final")
        self.assertEqual(day.late_after_seal, 2)
        self.assertEqual(day.incomplete, 1)
        self.assertEqual([row["seq"] for row in day.events], [1])

        later = self.day(model, as_of="2026-12-12T00:00:00Z")
        self.assertEqual(later.events, day.events)
        self.assertEqual(later.late_after_seal, 2)
        self.assertEqual(later.incomplete, 1)

        # 封帳點上的等號也被排除（final 條件是 eff_ts 嚴格小於 seal）。
        at_seal = json.loads(json.dumps(events))
        at_seal[1]["ts"] = SEAL
        model = self.load(at_seal)
        day = self.day(model, as_of=SEAL)
        self.assertEqual(day.late_after_seal, 2)
        self.assertEqual(day.incomplete, 1)

        provisional = self.day(self.load(events), as_of="2026-12-10T00:00:00Z")
        self.assertEqual(provisional.settlement, "provisional")
        self.assertEqual(provisional.late_after_seal, 0)
        self.assertEqual(provisional.incomplete, 0)


class SequenceMachineTests(_Base):
    def test_life_sequence_state_machine(self):
        events = [
            # I1：被拒 → waiting → 重試成功 → closed（合法）
            event("intent_open", 1, DAY + "T11:00:00Z", intent="I1"),
            event("resolve_rejected", 2, DAY + "T11:01:00Z", intent="I1", life="L1",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("waiting_quota", 3, DAY + "T11:02:00Z", intent="I1", life="L1",
                  until=DAY + "T20:00:00Z"),
            event("resolve_ok", 4, DAY + "T11:03:00Z", intent="I1", life="L1",
                  ref="L1.2", attempt=2),
            open_ok(5, DAY + "T11:04:00Z", intent="I1", life="L1"),
            event("first_work", 6, DAY + "T11:05:00Z", intent="I1", life="L1"),
            event("closed", 7, DAY + "T11:06:00Z", intent="I1", life="L1"),
            # I2：open_ok 在最前面（沒有 resolve）→ 不合法
            event("intent_open", 10, DAY + "T12:00:00Z", intent="I2"),
            open_ok(11, DAY + "T12:01:00Z", intent="I2", life="L2"),
            event("closed", 12, DAY + "T12:02:00Z", intent="I2", life="L2"),
            # I3：resolve_ok（尚無 open_ok）→ swap → 不合法
            event("intent_open", 20, DAY + "T13:00:00Z", intent="I3"),
            resolve_ok(21, DAY + "T13:01:00Z", intent="I3", life="L3"),
            event("swap", 22, DAY + "T13:02:00Z", intent="I3", life="L3",
                  cause="quota_hit", before_first_work=True, next_life_id="L4"),
            # I4：waiting_quota → swap → 不合法
            event("intent_open", 30, DAY + "T14:00:00Z", intent="I4"),
            event("resolve_rejected", 31, DAY + "T14:01:00Z", intent="I4", life="L5",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("waiting_quota", 32, DAY + "T14:02:00Z", intent="I4", life="L5",
                  until=DAY + "T20:00:00Z"),
            event("swap", 33, DAY + "T14:03:00Z", intent="I4", life="L5",
                  cause="quota_hit", before_first_work=True, next_life_id="L6"),
            # I5：終局後再有事件 → 不合法
            event("intent_open", 40, DAY + "T15:00:00Z", intent="I5"),
            resolve_ok(41, DAY + "T15:01:00Z", intent="I5", life="L7"),
            event("closed", 42, DAY + "T15:02:00Z", intent="I5", life="L7"),
            event("resolve_ok", 43, DAY + "T15:03:00Z", intent="I5", life="L7",
                  ref="L7.2", attempt=2),
            # I6：孤兒 waiting_quota（前面沒有任何 life）→ 不合法
            event("intent_open", 50, DAY + "T16:00:00Z", intent="I6"),
            event("waiting_quota", 51, DAY + "T16:01:00Z", intent="I6", life=None,
                  until=DAY + "T20:00:00Z"),
            # I7：first_work 出現兩次 → 不合法
            event("intent_open", 60, DAY + "T17:00:00Z", intent="I7"),
            resolve_ok(61, DAY + "T17:01:00Z", intent="I7", life="L8"),
            open_ok(62, DAY + "T17:02:00Z", intent="I7", life="L8"),
            event("first_work", 63, DAY + "T17:03:00Z", intent="I7", life="L8"),
            event("first_work", 64, DAY + "T17:04:00Z", intent="I7", life="L8"),
            event("closed", 65, DAY + "T17:05:00Z", intent="I7", life="L8"),
            # I8：open_ok → closed（沒有 first_work，合法）
            event("intent_open", 70, DAY + "T18:00:00Z", intent="I8"),
            resolve_ok(71, DAY + "T18:01:00Z", intent="I8", life="L9"),
            open_ok(72, DAY + "T18:02:00Z", intent="I8", life="L9"),
            event("closed", 73, DAY + "T18:03:00Z", intent="I8", life="L9"),
            # I9：兩筆 intent_open → 不合法
            event("intent_open", 80, DAY + "T19:00:00Z", intent="I9"),
            event("intent_open", 81, DAY + "T19:01:00Z", intent="I9"),
            resolve_ok(82, DAY + "T19:02:00Z", intent="I9", life="L10"),
            open_ok(83, DAY + "T19:03:00Z", intent="I9", life="L10"),
            event("closed", 84, DAY + "T19:04:00Z", intent="I9", life="L10"),
            # I10：intent_open 不是第一筆 → 不合法
            resolve_ok(90, DAY + "T20:00:00Z", intent="I10", life="L11"),
            event("intent_open", 91, DAY + "T20:01:00Z", intent="I10"),
            open_ok(92, DAY + "T20:02:00Z", intent="I10", life="L11"),
            event("closed", 93, DAY + "T20:03:00Z", intent="I10", life="L11"),
        ]
        model = self.load(events)
        validity = {intent_id: intent.valid
                    for intent_id, intent in model.intents.items()}
        self.assertEqual(validity, {"I1": True, "I2": False, "I3": False, "I4": False,
                                    "I5": False, "I6": False, "I7": False, "I8": True,
                                    "I9": False, "I10": False})
        self.assertEqual(model.intents["I6"].errors.count("orphan_event"), 1)
        self.assertIn("intent_open_count", model.intents["I9"].errors)
        self.assertIn("intent_open_not_first", model.intents["I10"].errors)

    def test_swap_requires_open_ok(self):
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z", intent="I1"),
            resolve_ok(2, DAY + "T11:01:00Z", intent="I1", life="L1"),
            event("swap", 3, DAY + "T11:02:00Z", intent="I1", life="L1",
                  cause="quota_hit", before_first_work=True, next_life_id="L2"),
            event("intent_open", 10, DAY + "T12:00:00Z", intent="I2"),
            event("resolve_rejected", 11, DAY + "T12:01:00Z", intent="I2", life="L3",
                  http_status=409, error="cooling", reject_reason="cooling",
                  skipped=[], skipped_truncated=False),
            event("waiting_quota", 12, DAY + "T12:02:00Z", intent="I2", life="L3",
                  until=DAY + "T20:00:00Z"),
            event("swap", 13, DAY + "T12:03:00Z", intent="I2", life="L3",
                  cause="quota_hit", before_first_work=True, next_life_id="L4"),
            event("intent_open", 20, DAY + "T13:00:00Z", intent="I3"),
            resolve_ok(21, DAY + "T13:01:00Z", intent="I3", life="L5"),
            open_ok(22, DAY + "T13:02:00Z", intent="I3", life="L5"),
            event("swap", 23, DAY + "T13:03:00Z", intent="I3", life="L5",
                  cause="quota_hit", before_first_work=True, next_life_id="L6"),
        ]
        model = self.load(events)
        self.assertEqual({intent_id: intent.valid
                          for intent_id, intent in model.intents.items()},
                         {"I1": False, "I2": False, "I3": True})
        day = self.day(model)
        self.assertEqual(day.incomplete, 2)
        cutoff = c2.cutoff_for(DAY, AS_OF)
        self.assertFalse(c2.intent_incomplete(model.intents["I3"], cutoff, model.eff))

    def test_resolve_ok_then_waiting_quota_is_invalid(self):
        # L1（§3.6 表）：resolve_ok（尚無 open_ok）→ waiting_quota 不允許。
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z"),
            resolve_ok(2, DAY + "T11:01:00Z", life="L1"),
            event("waiting_quota", 3, DAY + "T11:02:00Z", life="L1",
                  until=DAY + "T20:00:00Z"),
        ]
        model = self.load(events)
        intent = model.intents["I1"]
        self.assertFalse(intent.valid)
        self.assertIn("life_order:resolve_ok->waiting_quota", intent.errors)
        self.assertTrue(c2.intent_incomplete(intent, c2.cutoff_for(DAY, AS_OF),
                                             model.eff))
        self.assertEqual(self.day(model).incomplete, 1)

    def test_incomplete_requires_no_terminal_at_seal(self):
        events = [
            # I1：封帳點仍只有 intent_open + resolve → incomplete
            event("intent_open", 1, DAY + "T11:00:00Z", intent="I1"),
            resolve_ok(2, DAY + "T11:01:00Z", intent="I1", life="L1"),
            # I2：有 open_ok、未終局 → 進行中，不判 incomplete
            event("intent_open", 10, DAY + "T12:00:00Z", intent="I2"),
            resolve_ok(11, DAY + "T12:01:00Z", intent="I2", life="L2"),
            open_ok(12, DAY + "T12:02:00Z", intent="I2", life="L2"),
        ]
        model = self.load(events)
        day = self.day(model, as_of=SEAL)
        self.assertEqual(day.incomplete, 1)
        self.assertEqual(day.incomplete_role, 1)
        self.assertEqual(day.in_progress_lives, 1)

        provisional = self.day(model, as_of=DAY + "T23:00:00Z")
        self.assertEqual(provisional.incomplete, 0)
        self.assertEqual(provisional.in_progress_lives, 1)

    def test_incomplete_ratio_threshold_skeleton(self):
        # 分母＝④ 分母 + incomplete_role；恰 5% 不算超過，> 5% 才算。
        self.assertFalse(c2.incomplete_ratio_exceeded(1, 19))
        self.assertTrue(c2.incomplete_ratio_exceeded(1, 18))
        self.assertFalse(c2.incomplete_ratio_exceeded(0, 0))


class ExportMetaTests(_Base):
    def test_c1051_meta_missing_exit_1(self):
        path = self.export_file(full_life(), meta=False)
        with self.assertRaises(c2.C2Error) as caught:
            c2.read_export(path)
        self.assertEqual(caught.exception.exit_code, 1)

    def test_c1051_meta_duplicate_exit_1(self):
        path = os.path.join(self._tmp.name, "dup.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(meta_row()) + "\n")
            handle.write(json.dumps(meta_row()) + "\n")
        with self.assertRaises(c2.C2Error) as caught:
            c2.read_export(path)
        self.assertEqual(caught.exception.exit_code, 1)

    def test_c1051_meta_required_key_missing_exit_1(self):
        for key in ("since", "until", "source_ids", "gaps"):
            meta = meta_row()
            del meta[key]
            with self.subTest(key=key):
                path = self.export_file(full_life(), meta=meta)
                with self.assertRaises(c2.C2Error) as caught:
                    c2.read_export(path)
                self.assertEqual(caught.exception.exit_code, 1)

    def test_c1051_meta_window_mismatch_exit_2(self):
        model = self.load(full_life())
        with self.assertRaises(c2.C2Error) as caught:
            c2.check_export_window(model.meta, "2026-12-03T00:00:00Z", UNTIL)
        self.assertEqual(caught.exception.exit_code, 2)
        c2.check_export_window(model.meta, SINCE, UNTIL)  # 同窗不丟例外

    def test_read_export_ignores_blank_lines_and_normalizes_ts(self):
        path = os.path.join(self._tmp.name, "spaced.jsonl")
        row = dict(full_life()[0])
        row["ts"] = DAY + "T11:58:00+00:00"
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n")
            handle.write(json.dumps(row) + "\n")
            handle.write("   \n")
            handle.write(json.dumps(meta_row(since=SINCE.replace("Z", "+00:00"))) + "\n")
        rows, meta, diag = c2.read_export(path)
        self.assertEqual(rows[0]["ts"], DAY + "T11:58:00Z")
        self.assertEqual(meta["since"], SINCE)
        self.assertEqual(diag["rows_read"], 1)


class CrossDayReportTests(_ReportBase):
    def test_c1048_1_cross_midnight_intent_and_life_attribution(self):
        prev = "2026-12-03T00:00:00Z"
        events = [dict(row) for row in full_life()]
        events[0]["ts"] = "2026-12-03T11:58:00Z"
        events[1]["ts"] = "2026-12-03T12:01:00Z"
        events[1]["tier"] = "normal"
        events[1]["data_effective"] = "real"
        # audit 列在整段窗內，但不在 D 的日窗 [D, D+1)。
        self.add_audit("2026-12-03T12:01:00Z", "L1.1", tier="normal")
        result = self.report(
            events, meta=meta_row(since=prev, until=UNTIL), since=prev, until=UNTIL)
        before = result["days"]["2026-12-03"]
        day = result["days"][DAY]
        self.assertEqual(before["follow"]["denominator"], 0)
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["unmatched"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertIsNone(day["follow"]["follow_rate"])
        self.assertTrue(day["data_insufficient"])
        self.assertIn("unmatched", day["insufficient_reasons"])
        self.assertEqual(day["tier"]["population"], 1)
        self.assertEqual(day["tier"]["matched"], 0)
        self.assertEqual(day["tier"]["unmatched"], 1)
        self.assertEqual(day["tier"]["opened_by_tier"]["unknown"], 1)
        self.assertIsNone(day["tier"]["opened_unknown_ratio"])
        self.assertEqual(result["sample"]["insufficient_days"], [DAY])

    def test_c1048_2_long_life_in_progress_not_incomplete(self):
        events = [
            event("intent_open", 1, DAY + "T12:00:00Z"),
            resolve_ok(2, DAY + "T12:01:00Z", tier="normal", data_effective="real"),
            open_ok(3, DAY + "T12:02:00Z"),
            event("swap", 4, "2026-12-06T12:00:00Z", life="L1", cause="manual",
                  before_first_work=False, next_life_id="L2"),
        ]
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        result = self.report(events, as_of="2026-12-05T06:00:00Z")
        day = result["days"][DAY]
        self.assertEqual(day["settlement"], "provisional")
        self.assertEqual(day["incomplete"], 0)
        self.assertEqual(day["in_progress_lives"], 1)
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 1)
        self.assertEqual(day["follow"]["follow_rate"], 1.0)
        self.assertFalse(day["data_insufficient"])

    def test_371_in_progress_lives_only_counts_visible_open_ok(self):
        # #371：open_ok 在 as_of 之後才算開工；暫算時 in_progress_lives 不看被
        # 截掉的 open_ok，與 ① 分母（follow.denominator）同一套可見性。
        events = [
            event("intent_open", 1, DAY + "T10:00:00Z"),
            resolve_ok(2, DAY + "T12:30:00Z", tier="normal",
                       data_effective="real"),
            open_ok(3, DAY + "T13:00:00Z"),
        ]
        before = self.report(events, as_of=DAY + "T12:00:00Z")["days"][DAY]
        self.assertEqual(before["settlement"], "provisional")
        self.assertEqual(before["in_progress_lives"], 0)
        self.assertEqual(before["follow"]["denominator"], 0)

        after = self.report(events, as_of=DAY + "T23:59:00Z")["days"][DAY]
        self.assertEqual(after["settlement"], "provisional")
        self.assertEqual(after["in_progress_lives"], 1)
        self.assertEqual(after["follow"]["denominator"], 1)

    def test_371_in_progress_lives_excludes_terminal_life(self):
        # #371：open_ok 可見但已終局（closed）時不算進行中。
        events = [
            event("intent_open", 1, DAY + "T10:00:00Z"),
            resolve_ok(2, DAY + "T12:30:00Z", tier="normal",
                       data_effective="real"),
            open_ok(3, DAY + "T13:00:00Z"),
            event("closed", 4, DAY + "T14:00:00Z", life="L1"),
        ]
        day = self.report(events, as_of=DAY + "T23:59:00Z")["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["in_progress_lives"], 0)


class TierRuleTests(_ReportBase):
    def test_c1048_5_launched_equals_selected_uses_tier(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(report_life())["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 1)
        self.assertEqual(day["follow"]["follow_rate"], 1.0)
        self.assertEqual(day["tier"]["population"], 1)
        self.assertEqual(day["tier"]["matched"], 1)
        self.assertEqual(day["tier"]["unmatched"], 0)
        self.assertEqual(day["tier"]["opened_by_tier"],
                         {"free": 0, "low": 0, "normal": 1, "unknown": 0})
        self.assertEqual(day["tier"]["opened_unknown_count"], 0)
        self.assertEqual(day["tier"]["opened_unknown_ratio"], 0.0)
        self.assertEqual(day["tier"]["opened_free_low_ratio"], 0.0)
        self.assertEqual(day["tier"]["opened_free_low_ratio_known"], 0.0)
        self.assertIsNone(day["tier"]["opened_public_free_low_ratio"])
        self.assertIsNone(day["tier"]["opened_public_unknown_ratio"])
        self.assertIsNone(day["tier"]["opened_public_free_low_ratio_known"])
        self.assertEqual(day["tier"]["opened_unverified_count"], 0)
        self.assertEqual(day["tier"]["opened_by_data_tier"],
                         {"real": {"free": 0, "low": 0, "normal": 1, "unknown": 0}})
        self.assertFalse(day["data_insufficient"])

    def test_c1048_5_launched_differs_unknown(self):
        launched = {"agent": "opencode", "subscription": "opencode-zen",
                    "model": "m-other", "effort": None}
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(report_life(
            launched=launched, reported_model="m-other",
            launch_mismatch=True))["days"][DAY]
        self.assertEqual(day["tier"]["opened_by_tier"]["unknown"], 1)
        self.assertEqual(day["tier"]["opened_unknown_count"], 1)
        self.assertEqual(day["tier"]["opened_unknown_ratio"], 1.0)
        self.assertEqual(day["tier"]["opened_free_low_ratio"], 0.0)
        self.assertIsNone(day["tier"]["opened_free_low_ratio_known"])
        self.assertEqual(day["tier"]["matched"], 1)
        self.assertEqual(day["tier"]["unmatched"], 0)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["launch_mismatch_segments"], 1)
        self.assertEqual(day["follow"]["follow_rate"], 0.0)
        self.assertFalse(day["data_insufficient"])

    def test_c1048_5_launched_cell_differs_not_followed(self):
        # launched 四欄與 audit 列不同（只有 effort 差）：不是 mismatch 旗標擋的，
        # 四欄比對是 followed 不增加的唯一原因。
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal", effort="high")
        day = self.report(report_life())["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["follow"]["unverified_launches"], 0)
        self.assertEqual(day["follow"]["launch_mismatch_segments"], 0)
        self.assertEqual(day["tier"]["opened_by_tier"]["unknown"], 1)

    def test_c1048_5_reported_model_differs_unknown(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(report_life(
            reported_model="m-other", launch_verified=False,
            launch_mismatch=True))["days"][DAY]
        self.assertEqual(day["tier"]["opened_by_tier"]["unknown"], 1)
        self.assertEqual(day["tier"]["opened_unverified_count"], 1)
        self.assertEqual(day["tier"]["opened_unverified_ratio"], 1.0)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unverified_launches"], 1)
        self.assertEqual(day["follow"]["follow_rate"], 0.0)

    def test_c1048_5_missing_reported_model_unverified(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(report_life(
            reported_model=None, launch_verified=False))["days"][DAY]
        self.assertEqual(day["tier"]["opened_by_tier"]["normal"], 1)
        self.assertEqual(day["tier"]["opened_unknown_count"], 0)
        self.assertEqual(day["tier"]["opened_unverified_count"], 1)
        self.assertEqual(day["tier"]["opened_unverified_ratio"], 1.0)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unverified_launches"], 1)
        self.assertEqual(day["follow"]["follow_rate"], 0.0)
        self.assertFalse(day["data_insufficient"])

    def test_c1048_5_tier_ignores_launch_mismatch_flag(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(report_life(launch_mismatch=True))["days"][DAY]
        self.assertEqual(day["tier"]["opened_by_tier"]["normal"], 1)
        self.assertEqual(day["tier"]["opened_unknown_count"], 0)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["launch_mismatch_segments"], 1)
        self.assertEqual(day["follow"]["follow_rate"], 0.0)
        self.assertFalse(day["data_insufficient"])

    def test_c1048_5_empty_audit_marks_unmatched(self):
        day = self.report(report_life())["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["unmatched"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertIsNone(day["follow"]["follow_rate"])
        self.assertTrue(day["data_insufficient"])
        self.assertIn("unmatched", day["insufficient_reasons"])
        self.assertEqual(day["tier"]["population"], 1)
        self.assertEqual(day["tier"]["unmatched"], 1)
        self.assertEqual(day["tier"]["opened_by_tier"]["unknown"], 1)
        self.assertIsNone(day["tier"]["opened_unknown_ratio"])
        for key in c2._TIER_RATIO_KEYS:
            self.assertIsNone(day["tier"][key])

    def test_c1048_5_duplicate_ref_is_unmatched(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        self.add_audit(DAY + "T12:02:00Z", "L1.1", tier="normal")
        day = self.report(report_life())["days"][DAY]
        self.assertEqual(day["follow"]["unmatched"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertIsNone(day["follow"]["follow_rate"])
        self.assertEqual(day["tier"]["unmatched"], 1)
        self.assertEqual(day["tier"]["matched"], 0)

    def test_c1048_5_tier_falls_back_to_resolve_ok_tier(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier=None)
        day = self.report(report_life(resolve_tier="free"))["days"][DAY]
        self.assertEqual(day["tier"]["opened_by_tier"]["free"], 1)
        self.assertEqual(day["tier"]["opened_unknown_count"], 0)

    def test_c1048_5_conflicting_tier_sources_are_unknown(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(report_life(resolve_tier="free"))["days"][DAY]
        self.assertEqual(day["tier"]["opened_by_tier"]["unknown"], 1)
        self.assertEqual(day["tier"]["opened_unknown_count"], 1)
        # ① 只看四欄與 launch 旗標，tier 衝突不影響分子。
        self.assertEqual(day["follow"]["followed"], 1)

    def test_c1048_6_unknown_ratio_and_known_ratio(self):
        launched_other = {"agent": "opencode", "subscription": "opencode-zen",
                          "model": "m-other", "effort": None}
        events = (
            report_life(intent="I1", life="L1", first_seq=1,
                        data_effective="public", resolve_tier="normal")
            + report_life(intent="I2", life="L2", first_seq=10,
                          data_effective="public", resolve_tier="normal",
                          launched=launched_other, reported_model="m-other",
                          launch_mismatch=True)
            + report_life(intent="I3", life="L3", first_seq=20,
                          data_effective="public", resolve_tier="free")
            + report_life(intent="I4", life="L4", first_seq=30,
                          data_effective="real", resolve_tier="low"))
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        self.add_audit(DAY + "T12:01:00Z", "L2.1", tier="normal")
        self.add_audit(DAY + "T12:01:00Z", "L3.1", tier="free")
        self.add_audit(DAY + "T12:01:00Z", "L4.1", tier="low")
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 4)
        self.assertEqual(day["follow"]["followed"], 3)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["follow"]["follow_rate"], 0.75)
        self.assertEqual(day["tier"]["population"], 4)
        self.assertEqual(day["tier"]["opened_by_tier"],
                         {"free": 1, "low": 1, "normal": 1, "unknown": 1})
        self.assertEqual(day["tier"]["opened_unknown_count"], 1)
        self.assertEqual(day["tier"]["opened_unknown_ratio"], 0.25)
        self.assertEqual(day["tier"]["opened_free_low_ratio"], 0.5)
        self.assertEqual(day["tier"]["opened_free_low_ratio_known"], 2 / 3)
        self.assertEqual(day["tier"]["opened_public_free_low_ratio"], 1 / 3)
        self.assertEqual(day["tier"]["opened_public_unknown_ratio"], 1 / 3)
        self.assertEqual(day["tier"]["opened_public_free_low_ratio_known"], 0.5)
        self.assertEqual(day["tier"]["opened_by_data_tier"]["public"],
                         {"free": 1, "low": 0, "normal": 1, "unknown": 1})
        self.assertEqual(day["tier"]["opened_by_data_tier"]["real"],
                         {"free": 0, "low": 1, "normal": 0, "unknown": 0})
        self.assertFalse(day["data_insufficient"])


class LegacyAndRoleTests(_ReportBase):
    def test_c1048_8_legacy_unknown_role_segments(self):
        events = (
            report_life(intent="I1", life="L1", first_seq=1, path="legacy",
                        role="none", manual_override=True, resolve_tier=None,
                        data_effective=None)
            + report_life(intent="I2", life="L2", first_seq=10, path="legacy",
                          role="impl", manual_override=True, resolve_tier=None,
                          data_effective=None))
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["legacy_unknown_role_segments"], 1)
        self.assertEqual(day["follow"]["manual_override_segments"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["follow"]["follow_rate"], 0.0)
        self.assertEqual(day["tier"]["population"], 0)
        self.assertIsNone(day["tier"]["opened_unknown_ratio"])
        self.assertFalse(day["data_insufficient"])

    def test_d1_legacy_placeholders_not_used_for_matching(self):
        none_events = report_life(
            intent="I1", life="L1", first_seq=1, path="legacy", role="none",
            manual_override=True, resolve_tier=None, data_effective=None)
        none_events[0]["data_declared"] = "real"
        none_events[0]["task_length"] = "long"
        impl_events = report_life(
            intent="I2", life="L2", first_seq=10, path="legacy", role="impl",
            manual_override=True, resolve_tier=None, data_effective=None)
        impl_events[0]["data_declared"] = "public"
        impl_events[0]["task_length"] = "short"
        day = self.report(none_events + impl_events)["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["legacy_unknown_role_segments"], 1)
        self.assertEqual(day["follow"]["manual_override_segments"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertFalse(day["data_insufficient"])

    def test_d2_legacy_mode_role_request_is_manual_override(self):
        day = self.report(report_life(
            path="legacy", manual_override=True, resolve_tier=None,
            data_effective=None))["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["manual_override_segments"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["follow"]["follow_rate"], 0.0)
        self.assertEqual(day["tier"]["population"], 0)
        self.assertFalse(day["data_insufficient"])

    def test_d2_role_path_manual_override_not_followed(self):
        # 手工指定不限 legacy：role 路徑且 manual_override==true 也算。
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(report_life(
            path="role", manual_override=True))["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["manual_override_segments"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unmatched"], 0)
        # 手動指定只擋 ① 的分子，不把 role 段踢出 ②。
        self.assertEqual(day["tier"]["population"], 1)
        self.assertEqual(day["tier"]["opened_by_tier"]["normal"], 1)

    def test_legacy_model_placeholder_unknown_not_matched(self):
        events = report_life(
            path="legacy", manual_override=True, resolve_tier=None,
            data_effective=None, resolve_model="unknown")
        self.assertEqual(events[1]["model"], "unknown")
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["tier"]["population"], 0)
        self.assertFalse(day["data_insufficient"])

    def test_c2_invalid_role_marks_insufficient(self):
        day = self.report(report_life(role="PMO"))["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 0)
        self.assertEqual(day["follow"]["invalid_role_segments"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertIsNone(day["follow"]["follow_rate"])
        self.assertTrue(day["data_insufficient"])
        self.assertEqual(day["insufficient_reasons"], ["invalid_role"])
        self.assertEqual(day["tier"]["population"], 0)
        self.assertIsNone(day["tier"]["opened_unknown_ratio"])

    def test_invalid_role_on_incomplete_segment_still_marks_day(self):
        # 低-4：legacy／invalid_role 是段的分類診斷，先於 incomplete 計數；
        # incomplete 只排除 ①② 的分子與分母，不抑制這兩個診斷。
        events = [
            event("intent_open", 1, DAY + "T11:58:00Z", role="PMO"),
            open_ok(2, DAY + "T12:00:00Z", role="PMO"),
            resolve_ok(3, DAY + "T12:01:00Z", role="PMO", tier="normal",
                       data_effective="real"),
            event("first_work", 4, DAY + "T12:05:00Z", life="L1", role="PMO"),
            event("closed", 5, DAY + "T12:10:00Z", life="L1", role="PMO"),
        ]
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["incomplete"], 1)
        self.assertEqual(day["follow"]["invalid_role_segments"], 1)
        self.assertEqual(day["follow"]["denominator"], 0)
        self.assertTrue(day["data_insufficient"])
        # 4c：incomplete 的 role 意圖讓當日 incomplete_ratio 超過 5%（§4.4／R8）。
        self.assertEqual(day["insufficient_reasons"],
                         ["invalid_role", "incomplete_ratio"])

    def test_follow_match_ignores_audit_row_without_role(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", role=None)
        day = self.report(report_life())["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["unmatched"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertTrue(day["data_insufficient"])

    def test_follow_match_ignores_explicit_model_row(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", explicit_model="1")
        day = self.report(report_life())["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["unmatched"], 1)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertTrue(day["data_insufficient"])

    def test_c1048_9d_incomplete_segment_not_in_follow_or_tier(self):
        events = [
            event("intent_open", 1, DAY + "T11:58:00Z"),
            open_ok(2, DAY + "T12:00:00Z"),
            resolve_ok(3, DAY + "T12:01:00Z", tier="normal",
                       data_effective="real"),
            event("first_work", 4, DAY + "T12:05:00Z", life="L1"),
            event("closed", 5, DAY + "T12:10:00Z", life="L1"),
        ]
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["incomplete"], 1)
        self.assertEqual(day["follow"]["denominator"], 0)
        self.assertEqual(day["follow"]["followed"], 0)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertIsNone(day["follow"]["follow_rate"])
        self.assertEqual(day["tier"]["population"], 0)
        self.assertIsNone(day["tier"]["opened_unknown_ratio"])


class AttemptRetryReportTests(_ReportBase):
    def test_c1048_11_waiting_quota_same_life_retry_report(self):
        events = [
            event("intent_open", 1, DAY + "T11:50:00Z", intent="I5"),
            event("resolve_rejected", 2, DAY + "T11:51:00Z", intent="I5",
                  life="L5", attempt=1, ref="L5.1", http_status=409,
                  error="cooling", reject_reason="cooling",
                  until=DAY + "T20:00:00Z",
                  skipped=[{"subscription": "s", "model": "m",
                            "reason": "subscription_cooling"}],
                  skipped_truncated=False),
            event("waiting_quota", 3, DAY + "T11:52:00Z", intent="I5",
                  life="L5", until=DAY + "T20:00:00Z"),
            resolve_ok(4, DAY + "T11:53:00Z", intent="I5", life="L5",
                       ref="L5.2", attempt=2, tier="normal",
                       data_effective="real"),
            open_ok(5, DAY + "T11:53:30Z", intent="I5", life="L5"),
            event("first_work", 6, DAY + "T11:55:00Z", intent="I5", life="L5"),
            event("closed", 7, DAY + "T12:00:00Z", intent="I5", life="L5"),
        ]
        # audit 只有 L5.2 一列；L5.1 是 409，Gateway 不寫 audit。
        self.add_audit(DAY + "T11:53:00Z", "L5.2", tier="normal")
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["incomplete"], 0)
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 1)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["follow"]["follow_rate"], 1.0)
        self.assertEqual(day["tier"]["population"], 1)
        self.assertEqual(day["tier"]["opened_by_tier"]["normal"], 1)
        self.assertEqual(day["tier"]["opened_unverified_count"], 0)
        self.assertFalse(day["data_insufficient"])

    def test_same_life_retries_use_last_resolve_ok_ref_in_report(self):
        events = [
            event("intent_open", 1, DAY + "T11:50:00Z"),
            event("resolve_rejected", 2, DAY + "T11:51:00Z", life="L5",
                  attempt=1, ref="L5.1", http_status=409, error="cooling",
                  reject_reason="cooling", skipped=[], skipped_truncated=False),
            resolve_ok(3, DAY + "T11:52:00Z", life="L5", ref="L5.2", attempt=2,
                       tier="normal", data_effective="real"),
            open_ok(4, DAY + "T11:53:00Z", life="L5"),
            event("first_work", 5, DAY + "T11:55:00Z", life="L5"),
            event("closed", 6, DAY + "T12:00:00Z", life="L5"),
        ]
        self.add_audit(DAY + "T11:52:00Z", "L5.2", tier="normal")
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 1)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["tier"]["opened_by_tier"]["normal"], 1)
        self.assertFalse(day["data_insufficient"])


    def test_same_life_multiple_resolve_ok_uses_last_ref(self):
        events = [
            event("intent_open", 1, DAY + "T11:48:00Z"),
            resolve_ok(2, DAY + "T11:49:00Z", life="L5", ref="L5.1",
                       attempt=1, tier="normal", data_effective="real"),
            resolve_ok(3, DAY + "T11:52:00Z", life="L5", ref="L5.2",
                       attempt=2, tier="normal", data_effective="real"),
            open_ok(4, DAY + "T11:53:00Z", life="L5"),
            event("first_work", 5, DAY + "T11:55:00Z", life="L5"),
            event("closed", 6, DAY + "T12:00:00Z", life="L5"),
        ]
        # audit 只有最後一筆 resolve_ok（L5.2）的列；用第一筆配對會 unmatched。
        self.add_audit(DAY + "T11:52:00Z", "L5.2", tier="normal")
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 1)
        self.assertEqual(day["follow"]["unmatched"], 0)
        self.assertEqual(day["tier"]["opened_by_tier"]["normal"], 1)
        self.assertFalse(day["data_insufficient"])


class ReportShapeTests(_ReportBase):
    def test_c2_output_shape_and_null_ratios(self):
        model = self.load([])
        result = c2.build_report(model.rows, model.meta, [], [], model.diag,
                                 SINCE, UNTIL, AS_OF)
        self.assertEqual(set(result), {"schema", "as_of", "export", "days", "sample"})
        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["as_of"], AS_OF)
        self.assertEqual(result["export"], {
            "since": SINCE, "until": UNTIL, "declared_source_ids": [SOURCE],
            "used_source_ids": [], "gaps": [], "corrupt_lines": 0,
            "corrupt_files": [], "rows_read": 0, "rows_used": 0,
            "duplicate_rows": 0, "conflicting_duplicates": 0, "invalid_rows": 0,
            "unattributable_intents": 0,
        })
        self.assertEqual(set(result["sample"]), {
            "days", "follow_denominator_sum", "reject_denominator_sum",
            "insufficient_days", "follow_week_sufficient",
            "reject_week_sufficient",
        })
        self.assertEqual(result["sample"]["days"], 1)
        self.assertEqual(result["sample"]["follow_denominator_sum"], 0)
        self.assertEqual(result["sample"]["reject_denominator_sum"], 0)
        self.assertEqual(result["sample"]["insufficient_days"], [])
        self.assertFalse(result["sample"]["follow_week_sufficient"])
        self.assertFalse(result["sample"]["reject_week_sufficient"])
        day = result["days"][DAY]
        self.assertEqual(set(day), {
            "settlement", "seal_ts", "data_insufficient", "insufficient_reasons",
            "incomplete", "incomplete_role", "in_progress_lives",
            "late_after_seal", "ts_inversion_events", "follow", "tier", "reject",
        })
        self.assertEqual(day["settlement"], "final")
        self.assertEqual(day["seal_ts"], SEAL)
        self.assertFalse(day["data_insufficient"])
        self.assertEqual(day["insufficient_reasons"], [])
        self.assertEqual(day["follow"], {
            "denominator": 0, "followed": 0, "follow_rate": None,
            "manual_override_segments": 0, "unmatched": 0,
            "unverified_launches": 0, "launch_mismatch_segments": 0,
            "legacy_unknown_role_segments": 0, "invalid_role_segments": 0,
            "sample_sufficient": False,
        })
        self.assertEqual(day["tier"], {
            "population": 0, "matched": 0, "unmatched": 0,
            "opened_by_tier": {"free": 0, "low": 0, "normal": 0, "unknown": 0},
            "opened_by_data_tier": {},
            "opened_unknown_count": 0, "opened_unknown_ratio": None,
            "opened_free_low_ratio": None, "opened_free_low_ratio_known": None,
            "opened_public_free_low_ratio": None,
            "opened_public_unknown_ratio": None,
            "opened_public_free_low_ratio_known": None,
            "opened_unverified_count": 0, "opened_unverified_ratio": None,
            "sample_sufficient": False,
        })
        self.assertEqual(set(day["reject"]), {
            "denominator", "rejected_redispatch_intents",
            "rejected_redispatch_ratio", "by_cause",
            "confirmed_exhausted_intents", "confirmed_exhausted",
            "unverifiable_cooling_intents", "unverifiable_cooling_ratio",
            "short_only_intents", "not_deployed_intents",
            "roles_unavailable_intents", "sample_sufficient",
        })
        self.assertEqual(day["reject"]["by_cause"],
                         {name: 0 for name in c2.REJECT_CAUSES})
        self.assertEqual(day["reject"]["denominator"], 0)
        # ④ 零分母 → 比率 None（不是 0）。
        self.assertIsNone(day["reject"]["rejected_redispatch_ratio"])
        self.assertIsNone(day["reject"]["unverifiable_cooling_ratio"])
        self.assertFalse(day["reject"]["sample_sufficient"])
        # 純函式：同樣輸入必得同樣輸出。
        self.assertEqual(result, c2.build_report(
            model.rows, model.meta, [], [], model.diag, SINCE, UNTIL, AS_OF))

    def test_c2_audit_missing_columns_marks_insufficient(self):
        old_db = os.path.join(self._tmp.name, "old.db")
        conn = sqlite3.connect(old_db)
        try:
            conn.executescript(
                "CREATE TABLE audit (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                " ts TEXT NOT NULL, subscription TEXT NOT NULL,"
                " action TEXT NOT NULL, agent TEXT, until TEXT, provider TEXT,"
                " model TEXT, principal TEXT);")
            conn.execute(
                "INSERT INTO audit (ts, subscription, action, agent, model)"
                " VALUES (?, 'opencode-zen', 'resolve', 'opencode', 'm-free')",
                (DAY + "T12:01:00Z",))
            conn.commit()
        finally:
            conn.close()
        path = self.export_file(report_life())
        ro = audit_summary._open_ro(old_db)
        try:
            result = c2.summarize_c2(ro, SINCE, UNTIL, path, as_of=AS_OF)
        finally:
            ro.close()
        day = result["days"][DAY]
        self.assertTrue(day["data_insufficient"])
        self.assertIn("audit_missing_columns", day["insufficient_reasons"])
        self.assertIsNone(day["follow"]["follow_rate"])
        for key in c2._TIER_RATIO_KEYS:
            self.assertIsNone(day["tier"][key])

        ro = audit_summary._open_ro(old_db)
        try:
            rows, missing = c2.load_audit_rows(ro, SINCE, UNTIL)
        finally:
            ro.close()
        self.assertEqual(missing, ["role", "ref", "explicit_model", "tier", "effort"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ts"], DAY + "T12:01:00Z")
        self.assertIsNone(rows[0]["role"])
        self.assertIsNone(rows[0]["ref"])

    def test_c2_audit_missing_query_columns_marks_insufficient(self):
        # 低-2：WHERE／ORDER BY 依賴的 ts／action／seq 缺任一欄 → 不查詢、回
        # ([], missing)，不拋 OperationalError；呼叫端仍標 audit_missing_columns。
        definitions = ["seq INTEGER PRIMARY KEY AUTOINCREMENT",
                       "ts TEXT NOT NULL", "subscription TEXT NOT NULL",
                       "action TEXT NOT NULL", "agent TEXT", "tier TEXT",
                       "effort TEXT", "explicit_model TEXT", "ref TEXT",
                       "model TEXT"]
        value = {"seq": 1, "ts": DAY + "T12:01:00Z",
                 "subscription": "opencode-zen", "action": "resolve",
                 "agent": "opencode", "tier": "normal", "effort": None,
                 "explicit_model": "0", "ref": "L1.1", "model": "m-free"}
        for missing_column in ("ts", "action", "seq"):
            with self.subTest(column=missing_column):
                names = [item.split()[0] for item in definitions
                         if item.split()[0] != missing_column]
                old_db = os.path.join(
                    self._tmp.name, "old-without-{0}.db".format(missing_column))
                conn = sqlite3.connect(old_db)
                try:
                    conn.execute("CREATE TABLE audit ({0});".format(
                        ", ".join(item for item in definitions
                                  if item.split()[0] != missing_column)))
                    conn.execute(
                        "INSERT INTO audit ({0}) VALUES ({1})".format(
                            ", ".join(names), ", ".join("?" for _ in names)),
                        [value[name] for name in names])
                    conn.commit()
                finally:
                    conn.close()
                path = self.export_file(report_life())
                ro = audit_summary._open_ro(old_db)
                try:
                    rows, missing = c2.load_audit_rows(ro, SINCE, UNTIL)
                    self.assertEqual(rows, [])
                    self.assertIn(missing_column, missing)
                    result = c2.summarize_c2(ro, SINCE, UNTIL, path, as_of=AS_OF)
                finally:
                    ro.close()
                day = result["days"][DAY]
                self.assertTrue(day["data_insufficient"])
                self.assertIn("audit_missing_columns",
                              day["insufficient_reasons"])
                self.assertIsNone(day["follow"]["follow_rate"])
                for key in c2._TIER_RATIO_KEYS:
                    self.assertIsNone(day["tier"][key])

    def test_c2_audit_missing_columns_marks_every_day(self):
        # 低-5：缺欄是整張表的屬性，這份匯出涵蓋的每一天都標。
        until = "2026-12-06T00:00:00Z"
        old_db = os.path.join(self._tmp.name, "old-two-days.db")
        conn = sqlite3.connect(old_db)
        try:
            conn.executescript(
                "CREATE TABLE audit (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                " ts TEXT NOT NULL, subscription TEXT NOT NULL,"
                " action TEXT NOT NULL, agent TEXT, until TEXT, provider TEXT,"
                " model TEXT, principal TEXT);")
            conn.commit()
        finally:
            conn.close()
        path = self.export_file(report_life(), meta_row(until=until))
        ro = audit_summary._open_ro(old_db)
        try:
            result = c2.summarize_c2(ro, SINCE, until, path, as_of=AS_OF)
        finally:
            ro.close()
        self.assertEqual(sorted(result["days"]), [DAY, NEXT_DAY])
        for name in (DAY, NEXT_DAY):
            with self.subTest(day=name):
                day = result["days"][name]
                self.assertTrue(day["data_insufficient"])
                self.assertIn("audit_missing_columns",
                              day["insufficient_reasons"])
        self.assertEqual(result["sample"]["insufficient_days"], [DAY, NEXT_DAY])


class RejectClassificationUnitTests(unittest.TestCase):
    def test_classify_409_cooling_m3_priority(self):
        # M3：保留項的 null／空 reason 先判 rejected_with_available，與截斷無關。
        self.assertEqual(
            c2.classify_409_cooling(
                {"skipped": [{"reason": None}], "skipped_truncated": True}),
            "rejected_with_available")
        self.assertEqual(
            c2.classify_409_cooling(
                {"skipped": [{"reason": ""}], "skipped_truncated": True}),
            "rejected_with_available")
        # 沒有 null 項才看截斷／空集合／缺鍵／非 object／未知 reason → unverifiable。
        self.assertEqual(
            c2.classify_409_cooling(
                {"skipped": [{"reason": "subscription_cooling"}],
                 "skipped_truncated": True}), "unverifiable")
        for skipped in ([], None, ["oops"], [{"reason": "unknown-value"}]):
            with self.subTest(skipped=skipped):
                self.assertEqual(
                    c2.classify_409_cooling(
                        {"skipped": skipped, "skipped_truncated": False}),
                    "unverifiable")
        # 全已知且至少一格冷卻／usage → confirmed；已知但全非冷卻 → unverifiable。
        self.assertEqual(
            c2.classify_409_cooling(
                {"skipped": [{"reason": "excluded"},
                             {"reason": "model_cooling"}],
                 "skipped_truncated": False}), "confirmed_exhausted")
        self.assertEqual(
            c2.classify_409_cooling(
                {"skipped": [{"reason": "excluded"}],
                 "skipped_truncated": False}), "unverifiable")

    def test_classify_409_cooling_non_string_reason_unverifiable(self):
        # 非字串 reason（list／dict／數字）不是契約列出的 reason，歸 unverifiable
        # 且不拋 TypeError（unhashable 的 list／dict 也要能過）。
        for bad in (["x"], {"a": 1}, 7):
            with self.subTest(reason=bad):
                self.assertEqual(
                    c2.classify_409_cooling(
                        {"skipped": [{"reason": bad}],
                         "skipped_truncated": False}), "unverifiable")
        # 已知 usage reason 與一個 list reason 混合 → 整筆 unverifiable。
        self.assertEqual(
            c2.classify_409_cooling(
                {"skipped": [{"reason": "usage_exhausted"},
                             {"reason": ["x"]}],
                 "skipped_truncated": False}), "unverifiable")


class RejectReportTests(_ReportBase):
    """C-1048 (7)：409 ``cooling`` 三分類與 ④ 分子（契約 §4.3、C-1059）。"""

    def test_c1048_7_rejected_with_available_counts_failure(self):
        events = reject_events(rejections=[
            {"skipped": [{"subscription": "s", "model": "m", "reason": None}]}])
        day = self.report(events)["days"][DAY]
        reject = day["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 1)
        self.assertEqual(reject["rejected_redispatch_ratio"], 1.0)
        self.assertEqual(reject["by_cause"]["rejected_with_available"], 1)
        self.assertEqual(reject["confirmed_exhausted_intents"], 0)
        self.assertEqual(reject["unverifiable_cooling_intents"], 0)
        self.assertFalse(day["data_insufficient"])

    def test_c1048_7_confirmed_exhausted_not_failure(self):
        until = DAY + "T20:00:00Z"
        events = reject_events(rejections=[
            {"skipped": [{"subscription": "s", "model": "m",
                          "reason": "excluded"},
                         {"subscription": "s2", "model": "m2",
                          "reason": "subscription_cooling"}],
             "until": until}])
        day = self.report(events)["days"][DAY]
        reject = day["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)
        self.assertEqual(reject["rejected_redispatch_ratio"], 0.0)
        self.assertEqual(reject["confirmed_exhausted_intents"], 1)
        self.assertEqual(reject["confirmed_exhausted"], [{
            "intent_id": "R1", "until": until,
            "skip_reason_counts": {"excluded": 1, "subscription_cooling": 1},
        }])
        self.assertEqual(reject["unverifiable_cooling_intents"], 0)

    def test_c1048_7_unverifiable_truncated_and_empty(self):
        cases = (
            {"skipped": [{"reason": "subscription_cooling"}], "truncated": True},
            {"skipped": []},
            {"skipped": None},
        )
        for case in cases:
            with self.subTest(case=case):
                day = self.report(reject_events(rejections=[case]))["days"][DAY]
                reject = day["reject"]
                self.assertEqual(reject["denominator"], 1)
                self.assertEqual(reject["rejected_redispatch_intents"], 0)
                self.assertEqual(reject["confirmed_exhausted_intents"], 0)
                self.assertEqual(reject["unverifiable_cooling_intents"], 1)
                self.assertEqual(reject["unverifiable_cooling_ratio"], 1.0)

    def test_c1048_7_truncated_with_null_is_failure(self):
        # M3：截斷但保留項有 null → 仍算 rejected_with_available。
        day = self.report(reject_events(rejections=[
            {"skipped": [{"reason": None}], "truncated": True}]))["days"][DAY]
        reject = day["reject"]
        self.assertEqual(reject["by_cause"]["rejected_with_available"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 1)
        self.assertEqual(reject["unverifiable_cooling_intents"], 0)

    def test_c1048_7_unknown_reason_unverifiable(self):
        day = self.report(reject_events(rejections=[
            {"skipped": [{"reason": "not_a_known_reason"}]}]))["days"][DAY]
        reject = day["reject"]
        self.assertEqual(reject["unverifiable_cooling_intents"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)

    def test_c1048_7_non_string_reason_unverifiable(self):
        # 非字串 reason（list／dict／數字）→ unverifiable；build_report 不拋例外。
        for bad in (["x"], {"a": 1}, 7):
            with self.subTest(reason=bad):
                reject = self.report(reject_events(rejections=[
                    {"skipped": [{"reason": bad}]}]))["days"][DAY]["reject"]
                self.assertEqual(reject["unverifiable_cooling_intents"], 1)
                self.assertEqual(reject["rejected_redispatch_intents"], 0)
                self.assertEqual(reject["confirmed_exhausted_intents"], 0)
        # 混合：已知 usage reason 加一個 list reason → 整筆 unverifiable。
        reject = self.report(reject_events(rejections=[
            {"skipped": [{"reason": "usage_exhausted"},
                         {"reason": ["x"]}]}]))["days"][DAY]["reject"]
        self.assertEqual(reject["unverifiable_cooling_intents"], 1)
        self.assertEqual(reject["confirmed_exhausted_intents"], 0)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)

    def test_c1048_7_quota_hit_requires_before_first_work(self):
        def events(before_first_work):
            return [
                event("intent_open", 1, DAY + "T11:00:00Z", intent="I1"),
                resolve_ok(2, DAY + "T11:01:00Z", intent="I1", life="L1"),
                open_ok(3, DAY + "T11:02:00Z", intent="I1", life="L1"),
                event("swap", 4, DAY + "T11:03:00Z", intent="I1", life="L1",
                      cause="quota_hit",
                      before_first_work=before_first_work, next_life_id="L2"),
            ]

        # 不是首輪前撞限 → 不算（分子 0）。
        reject = self.report(events(False))["days"][DAY]["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["by_cause"]["quota_hit_before_first_work"], 0)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)

        # 首輪前撞限 → 算 1。
        reject = self.report(events(True))["days"][DAY]["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["by_cause"]["quota_hit_before_first_work"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 1)

    def test_c1048_9b_as_of_cutoff_excludes_later_409(self):
        events = [
            event("intent_open", 1, DAY + "T10:00:00Z", intent="R1"),
            rejection(2, DAY + "T12:00:00Z", intent="R1", life="L1",
                      skipped=[{"reason": None}]),
            event("closed", 3, DAY + "T12:01:00Z", intent="R1", life="L1"),
        ]
        # as_of 切在 409 之前：暫算時該 409 不在截止內，不進 ④ 的任何計數。
        reject = self.report(
            events, as_of=DAY + "T11:00:00Z")["days"][DAY]["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)
        self.assertEqual(reject["by_cause"]["rejected_with_available"], 0)
        self.assertEqual(reject["rejected_redispatch_ratio"], 0.0)
        # as_of 切在之後：納入。
        reject = self.report(
            events, as_of=DAY + "T13:00:00Z")["days"][DAY]["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 1)
        self.assertEqual(reject["by_cause"]["rejected_with_available"], 1)
        self.assertEqual(reject["rejected_redispatch_ratio"], 1.0)

    def test_c1048_7_multiple_rejections_precedence(self):
        # 同一意圖：任一 rejected_with_available 蓋過 unverifiable。
        day = self.report(reject_events(rejections=[
            {"skipped": []},
            {"skipped": [{"reason": None}]},
        ]))["days"][DAY]
        reject = day["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 1)
        self.assertEqual(reject["by_cause"]["rejected_with_available"], 1)
        self.assertEqual(reject["unverifiable_cooling_intents"], 0)
        self.assertEqual(reject["confirmed_exhausted_intents"], 0)

    def test_c1048_7_no_candidate_family_and_excluded_counted(self):
        # 同一意圖命中類 1 的兩個值：by_cause 各 1，分子只算 1 個意圖。
        events = reject_events(rejections=[
            {"error": "no_candidate", "reject_reason": "no_candidate_family",
             "skipped": [{"reason": "excluded_family"}]},
            {"error": "no_candidate", "reject_reason": "no_candidate_excluded",
             "skipped": [{"reason": "excluded"}]},
        ])
        day = self.report(events)["days"][DAY]
        reject = day["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 1)
        self.assertEqual(reject["by_cause"]["no_candidate_family"], 1)
        self.assertEqual(reject["by_cause"]["no_candidate_excluded"], 1)

    def test_c1048_7_short_only_not_deployed_roles_unavailable_listed(self):
        events = (
            reject_events(intent="R1", first_seq=1, rejections=[
                {"error": "no_candidate",
                 "reject_reason": "no_candidate_short_only",
                 "skipped": [{"reason": "short_only"}]}])
            + reject_events(intent="R2", first_seq=10, rejections=[
                {"error": "not_deployed", "reject_reason": "not_deployed",
                 "skipped": [{"reason": "not_deployed"}]}])
            + reject_events(intent="R3", first_seq=20, rejections=[
                {"http_status": 503, "error": "roles_unavailable",
                 "reject_reason": "roles_unavailable", "skipped": []}])
        )
        day = self.report(events)["days"][DAY]
        reject = day["reject"]
        self.assertEqual(reject["denominator"], 3)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)
        self.assertEqual(reject["short_only_intents"], 1)
        self.assertEqual(reject["not_deployed_intents"], 1)
        self.assertEqual(reject["roles_unavailable_intents"], 1)

    def test_c1048_11_reject_denominator_confirmed_exhausted(self):
        # (11)：同 life 被拒 → waiting_quota → 成功；該 409 屬 confirmed，不算失敗。
        events = [
            event("intent_open", 1, DAY + "T11:50:00Z", intent="I5"),
            rejection(2, DAY + "T11:51:00Z", intent="I5", life="L5",
                      skipped=[{"subscription": "s", "model": "m",
                                "reason": "subscription_cooling"}],
                      until=DAY + "T20:00:00Z"),
            event("waiting_quota", 3, DAY + "T11:52:00Z", intent="I5",
                  life="L5", until=DAY + "T20:00:00Z"),
            resolve_ok(4, DAY + "T11:53:00Z", intent="I5", life="L5",
                       ref="L5.2", attempt=2, tier="normal",
                       data_effective="real"),
            open_ok(5, DAY + "T11:53:30Z", intent="I5", life="L5"),
            event("first_work", 6, DAY + "T11:55:00Z", intent="I5", life="L5"),
            event("closed", 7, DAY + "T12:00:00Z", intent="I5", life="L5"),
        ]
        self.add_audit(DAY + "T11:53:00Z", "L5.2", tier="normal")
        reject = self.report(events)["days"][DAY]["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)
        self.assertEqual(reject["confirmed_exhausted_intents"], 1)
        self.assertEqual(reject["unverifiable_cooling_intents"], 0)


class RejectLifecycleTests(_ReportBase):
    """D-4：沒有 ``open_ok`` 的結束意圖留在 ④ 分母。"""

    def test_d4_reject_denominator_closed_without_open_ok(self):
        day = self.report(reject_events(rejections=[
            {"skipped": []}]))["days"][DAY]
        self.assertEqual(day["incomplete"], 0)
        self.assertEqual(day["reject"]["denominator"], 1)
        self.assertEqual(day["reject"]["unverifiable_cooling_intents"], 1)
        self.assertEqual(day["follow"]["denominator"], 0)
        self.assertEqual(day["tier"]["population"], 0)

    def test_d4_resolve_ok_closed_terminal_in_reject_denominator(self):
        events = [
            event("intent_open", 1, DAY + "T11:00:00Z"),
            resolve_ok(2, DAY + "T11:01:00Z", tier="normal",
                       data_effective="real"),
            event("closed", 3, DAY + "T11:02:00Z", life="L1"),
        ]
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["incomplete"], 0)
        self.assertEqual(day["reject"]["denominator"], 1)
        self.assertEqual(day["follow"]["denominator"], 0)
        self.assertEqual(day["tier"]["population"], 0)


class RejectCrossDayTests(_ReportBase):
    """C-1048 (1) 跨日 supersedes（M4）：在整個匯出閉包內找，截止用舊意圖日 D。"""

    def _events(self, new_open_ts):
        return [
            event("intent_open", 1, DAY + "T10:00:00Z", intent="I1"),
            event("closed", 2, DAY + "T10:01:00Z", intent="I1"),
            event("intent_open", 3, new_open_ts, intent="I2",
                  supersedes="I1", supersede_reason="same_family"),
        ]

    def test_c1048_1_cross_midnight_supersedes_m4(self):
        prev = "2026-12-03T00:00:00Z"
        end = "2026-12-06T00:00:00Z"
        result = self.report(
            self._events(NEXT_DAY + "T00:30:00Z"),
            meta=meta_row(since=prev, until=end), since=prev, until=end,
            as_of="2026-12-06T00:00:00Z")
        day = result["days"][DAY]
        self.assertEqual(day["reject"]["denominator"], 1)
        self.assertEqual(day["reject"]["by_cause"]["same_family_supersede"], 1)
        self.assertEqual(day["reject"]["rejected_redispatch_intents"], 1)
        nxt = result["days"][NEXT_DAY]
        self.assertEqual(nxt["reject"]["denominator"], 1)
        self.assertEqual(nxt["reject"]["rejected_redispatch_intents"], 0)

        # 新意圖 opening 移到 seal(D) 之後、as_of = seal(D) → D 不計同一類。
        result = self.report(
            self._events("2026-12-11T06:30:00Z"),
            meta=meta_row(since=prev, until=end), since=prev, until=end,
            as_of=SEAL)
        day = result["days"][DAY]
        self.assertEqual(day["reject"]["denominator"], 1)
        self.assertEqual(day["reject"]["by_cause"]["same_family_supersede"], 0)
        self.assertEqual(day["reject"]["rejected_redispatch_intents"], 0)

    def test_c1048_10_legacy_supersede_source_not_counted(self):
        def events(new_path):
            role = "none" if new_path == "legacy" else "impl"
            return [
                event("intent_open", 1, DAY + "T10:00:00Z", intent="R1"),
                rejection(2, DAY + "T10:01:00Z", intent="R1", life="L1",
                          skipped=[{"reason": "usage_exhausted"}]),
                event("closed", 3, DAY + "T10:02:00Z", intent="R1", life="L1"),
                event("intent_open", 10, DAY + "T10:03:00Z", intent="R2",
                      path=new_path, role=role,
                      supersedes="R1", supersede_reason="same_family"),
                resolve_ok(11, DAY + "T10:03:30Z", intent="R2", life="L2",
                           path=new_path, role=role),
                event("closed", 12, DAY + "T10:04:00Z", intent="R2", life="L2",
                      path=new_path, role=role),
            ]

        # legacy 新意圖 supersede role 意圖 → 不進 ④ 的任何計數（含 supersede 來源）。
        reject = self.report(events("legacy"))["days"][DAY]["reject"]
        self.assertEqual(reject["denominator"], 1)
        self.assertEqual(reject["by_cause"]["same_family_supersede"], 0)
        self.assertEqual(reject["rejected_redispatch_intents"], 0)
        self.assertEqual(reject["confirmed_exhausted_intents"], 1)

        # role 新意圖 supersede 同一個 role 意圖 → 分子 1（過濾沒有誤殺）。
        reject = self.report(events("role"))["days"][DAY]["reject"]
        self.assertEqual(reject["denominator"], 2)
        self.assertEqual(reject["by_cause"]["same_family_supersede"], 1)
        self.assertEqual(reject["rejected_redispatch_intents"], 1)


class C1048NineTests(_ReportBase):
    """C-1048 (9a)(9b)(9c)：``ts`` 逆序、``as_of`` 前綴與封帳點。"""

    def test_c1048_9a_ts_inversion_full_input(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(full_life())["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 1)
        self.assertEqual(day["tier"]["population"], 1)
        self.assertEqual(day["tier"]["opened_by_tier"]["normal"], 1)
        self.assertEqual(day["reject"]["denominator"], 1)
        self.assertEqual(day["reject"]["rejected_redispatch_intents"], 0)
        self.assertEqual(day["incomplete"], 0)
        self.assertFalse(day["data_insufficient"])
        self.assertEqual(day["ts_inversion_events"], 1)

    def test_c1048_9b_as_of_prefix_eff_ts(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        day = self.report(full_life(), as_of=DAY + "T12:00:00Z")["days"][DAY]
        # eff_ts：resolve_ok（12:01）與 open_ok（前綴 12:01）都被排除。
        self.assertEqual(day["reject"]["denominator"], 1)
        self.assertEqual(day["reject"]["rejected_redispatch_intents"], 0)
        self.assertEqual(day["follow"]["denominator"], 0)
        self.assertEqual(day["tier"]["population"], 0)
        self.assertEqual(day["incomplete"], 0)
        self.assertEqual(day["ts_inversion_events"], 0)

        day = self.report(full_life(), as_of=DAY + "T12:01:00Z")["days"][DAY]
        self.assertEqual(day["follow"]["denominator"], 1)
        self.assertEqual(day["follow"]["followed"], 1)
        self.assertEqual(day["reject"]["denominator"], 1)

    def test_c1048_9c_seal_boundary_and_equality(self):
        def events(late_ts):
            return [
                event("intent_open", 1, DAY + "T10:00:00Z", intent="I2"),
                rejection(2, late_ts, intent="I2", skipped=[]),
                event("closed", 3, "2026-12-11T05:59:00Z", intent="I2"),
            ]

        day = self.report(events(SEAL[:11] + "06:01:00Z"))["days"][DAY]
        self.assertEqual(day["settlement"], "final")
        self.assertEqual(day["late_after_seal"], 2)
        self.assertEqual(day["incomplete"], 1)
        self.assertEqual(day["reject"]["denominator"], 0)
        self.assertEqual(day["reject"]["rejected_redispatch_intents"], 0)
        self.assertTrue(day["data_insufficient"])
        self.assertIn("incomplete_ratio", day["insufficient_reasons"])

        # 等號：把 409 的 ts 改成恰為 seal → 結果相同。
        day = self.report(events(SEAL))["days"][DAY]
        self.assertEqual(day["late_after_seal"], 2)
        self.assertEqual(day["incomplete"], 1)
        self.assertEqual(day["reject"]["rejected_redispatch_intents"], 0)

        # 更晚重算終算：數字不變。
        day = self.report(events(SEAL),
                          as_of="2026-12-20T00:00:00Z")["days"][DAY]
        self.assertEqual(day["late_after_seal"], 2)
        self.assertEqual(day["incomplete"], 1)

    def test_c2_incomplete_ratio_denominator_includes_reject_denominator(self):
        def complete_intent(index):
            base = index * 10 + 1
            return [
                event("intent_open", base, DAY + "T10:00:00Z",
                      intent="C{0}".format(index)),
                resolve_ok(base + 1, DAY + "T10:01:00Z",
                           intent="C{0}".format(index),
                           life="L{0}".format(index), tier="normal",
                           data_effective="real"),
                event("closed", base + 2, DAY + "T10:02:00Z",
                      intent="C{0}".format(index),
                      life="L{0}".format(index)),
            ]

        def events(complete_count):
            rows = [event("intent_open", 900, DAY + "T10:00:00Z", intent="INC")]
            for index in range(complete_count):
                rows.extend(complete_intent(index))
            return rows

        # ④ 分母 19 + incomplete 1 = 20 → 恰 5%，嚴格大於才算超過（不觸發）。
        day = self.report(events(19))["days"][DAY]
        self.assertEqual(day["incomplete_role"], 1)
        self.assertEqual(day["reject"]["denominator"], 19)
        self.assertFalse(day["data_insufficient"])
        self.assertNotIn("incomplete_ratio", day["insufficient_reasons"])

        # ④ 分母 18 + incomplete 1 = 19 → 1/19 > 5%，觸發。
        day = self.report(events(18))["days"][DAY]
        self.assertEqual(day["incomplete_role"], 1)
        self.assertEqual(day["reject"]["denominator"], 18)
        self.assertTrue(day["data_insufficient"])
        self.assertIn("incomplete_ratio", day["insufficient_reasons"])


class LegacyRejectTests(_ReportBase):
    def test_c1048_10_legacy_rejections_not_counted(self):
        events = (
            reject_events(intent="I3", first_seq=1, path="legacy",
                          manual_override=True, role="none", rejections=[
                              {"reject_reason": "legacy_no_subscription",
                               "skipped": []}])
            + reject_events(intent="I4", first_seq=10, path="legacy",
                            manual_override=True, role="none", rejections=[
                                {"reject_reason": "cooling",
                                 "skipped": []}])
        )
        day = self.report(events)["days"][DAY]
        self.assertEqual(day["reject"]["denominator"], 0)
        self.assertEqual(day["reject"]["rejected_redispatch_intents"], 0)
        self.assertEqual(day["reject"]["confirmed_exhausted_intents"], 0)
        self.assertEqual(day["reject"]["unverifiable_cooling_intents"], 0)
        self.assertEqual(day["reject"]["short_only_intents"], 0)
        self.assertEqual(day["reject"]["not_deployed_intents"], 0)
        self.assertEqual(day["reject"]["roles_unavailable_intents"], 0)
        self.assertEqual(day["follow"]["denominator"], 0)
        self.assertEqual(day["incomplete"], 0)
        self.assertFalse(day["data_insufficient"])


class SevenDayTests(_ReportBase):
    DAYS = ("2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07",
            "2026-12-08", "2026-12-09", "2026-12-10")

    def test_c2_seven_day_run_equals_sum_of_daily_runs(self):
        events = []
        for index, day in enumerate(self.DAYS):
            events.extend(report_life(intent="I{0}".format(index),
                                      life="L{0}".format(index),
                                      first_seq=index * 10 + 1, day=day))
            self.add_audit(day + "T12:01:00Z", "L{0}.1".format(index),
                           tier="normal")
        as_of = "2026-12-20T00:00:00Z"
        whole = self.report(
            events, meta=meta_row(since=self.DAYS[0] + "T00:00:00Z",
                                  until="2026-12-11T00:00:00Z"),
            since=self.DAYS[0] + "T00:00:00Z",
            until="2026-12-11T00:00:00Z", as_of=as_of)
        self.assertEqual(whole["sample"]["days"], 7)
        self.assertEqual(whole["sample"]["follow_denominator_sum"], 7)
        self.assertEqual(whole["sample"]["reject_denominator_sum"], 7)
        self.assertEqual(whole["sample"]["insufficient_days"], [])
        for day in self.DAYS:
            since = day + "T00:00:00Z"
            next_day = "{0}-{1:02d}-{2:02d}".format(
                day[:4], int(day[5:7]), int(day[8:10]) + 1)
            daily = self.report(
                events, meta=meta_row(since=since, until=next_day + "T00:00:00Z"),
                since=since, until=next_day + "T00:00:00Z", as_of=as_of)
            self.assertEqual(whole["days"][day], daily["days"][day])
            self.assertFalse(daily["days"][day]["data_insufficient"])
            self.assertEqual(daily["days"][day]["reject"]["denominator"], 1)


class CliWiringTests(_ReportBase):
    def _run(self, *extra):
        cmd = [sys.executable, "-m", "lgwctl", "audit-summary",
               "--since", SINCE, "--until", UNTIL, "--db", self.db_path]
        cmd.extend(extra)
        return subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True,
                              text=True, timeout=60)

    def test_cli_help_lists_sidecar_events_and_as_of(self):
        from lgwctl.cli import build_parser
        args = build_parser().parse_args([
            "audit-summary", "--since", SINCE, "--until", UNTIL,
            "--sidecar-events", "events.jsonl", "--as-of", AS_OF])
        self.assertEqual(args.sidecar_events, "events.jsonl")
        self.assertEqual(args.as_of, AS_OF)
        proc = subprocess.run(
            [sys.executable, "-m", "lgwctl", "audit-summary", "--help"],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--sidecar-events", proc.stdout)
        self.assertIn("--as-of", proc.stdout)
        self.assertIn("只對 c2", proc.stdout)

    def test_cli_flag_off_c2_null_unchanged(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertIsNone(result["c2"])
        conn = audit_summary._open_ro(self.db_path)
        try:
            expected = audit_summary._null_keys(
                audit_summary.summarize(conn, SINCE, UNTIL))
        finally:
            conn.close()
        self.assertEqual(result, expected)

    def test_cli_end_to_end_c2(self):
        self.add_audit(DAY + "T12:01:00Z", "L1.1", tier="normal")
        path = self.export_file(report_life())
        proc = self._run("--sidecar-events", path, "--as-of", AS_OF)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        c2_doc = json.loads(proc.stdout)["c2"]
        self.assertEqual(c2_doc["days"][DAY]["follow"]["followed"], 1)
        self.assertEqual(c2_doc["days"][DAY]["reject"]["denominator"], 1)

    def test_cli_bad_as_of_exit_2(self):
        for bad in ("2026-12-04T00:00:00.5Z", "2026-12-04T00:00:00z",
                    "2026-12-03T00:00:00Z"):
            with self.subTest(as_of=bad):
                proc = self._run("--as-of", bad)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertTrue(proc.stderr.strip())

    def test_cli_as_of_without_sidecar_events_exit_2(self):
        # --as-of 只裁 c2；沒有事件匯出時不靜默忽略。
        proc = self._run("--as-of", AS_OF)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("--as-of 需要 --sidecar-events", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cli_missing_events_file_exit_1(self):
        proc = self._run("--sidecar-events",
                         os.path.join(self._tmp.name, "nope.jsonl"),
                         "--as-of", AS_OF)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(proc.stderr.strip())
        self.assertNotIn("Traceback", proc.stderr)

    def test_cli_export_range_mismatch_exit_2(self):
        path = self.export_file(
            report_life(), meta_row(since="2026-12-03T00:00:00Z"))
        proc = self._run("--sidecar-events", path, "--as-of", AS_OF)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cli_meta_missing_exit_1(self):
        path = self.export_file(report_life(), meta=False)
        proc = self._run("--sidecar-events", path, "--as-of", AS_OF)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)

    def test_c2_read_only_db_and_file(self):
        path = self.export_file(report_life())
        before = (os.stat(path).st_mtime_ns, os.path.getsize(path))
        conn = audit_summary._open_ro(self.db_path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE c2_probe (x INTEGER)")
            c2.summarize_c2(conn, SINCE, UNTIL, path, as_of=AS_OF)
            tables = {row[0] for row in
                      conn.execute("SELECT name FROM sqlite_master")}
        finally:
            conn.close()
        self.assertNotIn("c2_probe", tables)
        self.assertEqual(before, (os.stat(path).st_mtime_ns,
                                  os.path.getsize(path)))


if __name__ == "__main__":
    unittest.main()
