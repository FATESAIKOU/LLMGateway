"""C-1048／C-1050～C-1056：``lgwctl/c2_reconcile.py`` 的讀入、正規化與事件模型。

本檔目前只含 C2 對帳的前半：``(source_id, seq)`` 去重、``eff_ts``、``as_of`` 與
封帳截止、歸屬日、生命段狀態機、``incomplete``／``in_progress``、資料不足骨架、
``export_meta`` 錯誤碼。指標（①②④）與 CLI 的測試在後續變加。

假資料：暫存目錄裡的 JSONL；不連線、不睡、不碰真資料。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from lgwctl import c2_reconcile as c2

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
        self.assertIsNone(c2.ratio(1, 2, insufficient=True))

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


if __name__ == "__main__":
    unittest.main()
