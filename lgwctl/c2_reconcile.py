"""C2 報表殼與公開入口（E）：``load_audit_rows``、``build_report``、``summarize_c2``。

A/B/C 在 ``c2_events.py``、D 在 ``c2_metrics.py``，本檔只留 E 與 re-export；
公開入口仍是本模組的 ``summarize_c2``／``build_report``／``C2Error``（契約 C-1050、
C-1060），內部模組可再搬而不動 ``audit_summary``／``cli``。

本檔不重複事件解析與指標實作；``build_report`` 是純函式，只有 ``summarize_c2`` /
``load_audit_rows`` 碰傳入的唯讀連線與事件檔。
"""

from __future__ import annotations

import datetime as _dt

from lgwd.clock import to_rfc3339

from .c2_events import (
    C2Error,
    EVENT_TYPES,
    LIFE_EVENTS,
    SELECTABLE_ROLES,
    SEAL_DAYS,
    SEAL_HOUR,
    STOP_EVENTS,
    TERMINAL_EVENTS,
    Cutoff,
    DayUnits,
    Intent,
    Life,
    build_intents,
    check_export_window,
    count_unattributable,
    cutoff_for,
    day_of,
    day_start,
    day_units,
    day_window,
    dedupe_events,
    effective_ts,
    event_order,
    intent_incomplete,
    intent_values,
    normalize_ts,
    read_export,
    seal_ts,
    used_source_ids,
)
from .c2_metrics import (
    DAY_REASONS,
    EXPORT_REASONS,
    INCOMPLETE_RATIO_LIMIT,
    OPENED_TIERS,
    REJECT_CAUSES,
    COOLING_REASONS,
    Segment,
    audit_index,
    classify_409_cooling,
    day_segments,
    export_reasons,
    follow_metrics,
    incomplete_ratio_exceeded,
    insufficient,
    intent_incomplete_map,
    null_ratios,
    ratio,
    reject_metrics,
    tier_metrics,
    _TIER_RATIO_KEYS,  # 既有測試用；不是 facade 介面。
)

#: ``WHERE``／``ORDER BY`` 依賴的欄位；缺任一 → 不查詢、回 ``([], missing)``。
AUDIT_QUERY_COLUMNS = ("ts", "action", "seq")

#: audit 列的配對資料欄（C-1057／C-1058）；缺 → 照舊查詢、補 ``None``、列 missing。
AUDIT_COLUMNS = ("role", "ref", "explicit_model", "tier",
                 "agent", "subscription", "model", "effort")


# ---------------------------------------------------------------------------
# E. 報表：audit 讀取、組 JSON 與唯一對外轉接
# ---------------------------------------------------------------------------


def load_audit_rows(conn, since, until):
    """讀 ``[since, until)`` 碰到之 UTC 日的成功 resolve 列。

    回傳 ``(rows, missing_columns)``：``rows`` 每筆都有 ``AUDIT_COLUMNS`` 的鍵
    （缺欄補 ``None``）與正規化後的 ``ts``；``missing_columns`` 依
    ``AUDIT_QUERY_COLUMNS + AUDIT_COLUMNS`` 的順序列出實際缺的欄位（呼叫端據此
    讓每一天標 ``audit_missing_columns``）。缺 ``AUDIT_QUERY_COLUMNS`` 任一欄時
    不查詢、直接回 ``([], missing)``（缺 ``action`` 會讀到非 resolve 列，缺
    ``ts``／``seq`` 會讓 WHERE／ORDER BY 失敗）。讀整個日界的原因是 ①② 的配對窗
    是 ``[D, D+1)``（契約 §4.1），半日窗的最後一天仍有整日的 audit 可配對。
    連線由呼叫端以唯讀開好。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(audit)")}
    missing = [name for name in AUDIT_QUERY_COLUMNS + AUDIT_COLUMNS
               if name not in columns]
    if not columns:
        return [], missing
    if any(name not in columns for name in AUDIT_QUERY_COLUMNS):
        return [], missing
    try:
        days = day_window(since, until)
        cover_since = to_rfc3339(day_start(days[0]))
        cover_until = to_rfc3339(
            day_start(days[-1]) + _dt.timedelta(days=1))
    except (ValueError, IndexError):
        cover_since, cover_until = since, until
    selected = [name for name in AUDIT_QUERY_COLUMNS + AUDIT_COLUMNS
                if name in columns]
    cursor = conn.execute(
        "SELECT {0} FROM audit WHERE action = 'resolve' AND ts >= ? AND ts < ?"
        " ORDER BY seq".format(", ".join(selected)), (cover_since, cover_until))
    names = [item[0] for item in cursor.description]
    rows = []
    for raw in cursor:
        row = dict(raw) if hasattr(raw, "keys") else dict(zip(names, raw))
        for name in AUDIT_COLUMNS:
            row.setdefault(name, None)
        try:
            normalized = normalize_ts(row.get("ts"))
        except (TypeError, ValueError):
            normalized = None
        row["ts"] = normalized
        if normalized is None or not (cover_since <= normalized < cover_until):
            continue
        rows.append(row)
    return rows, missing


def build_report(events, meta, audit_rows, missing_columns, read_diag,
                 since, until, as_of):
    """C2 報表的純核心（C-1050）：同樣輸入必得同樣輸出，不讀檔／DB／時鐘。

    輸出 ``schema``／``as_of``／``export``／``days``／``sample``（契約 §5）；
    ``days[D]`` 的 ``follow``／``tier``／``reject`` 由對應的指標函式算出。``days``
    的比率在分母 0 或當日 ``data_insufficient`` 時為 ``null``，計數照常輸出。
    """
    unique, duplicate_rows, conflicts = dedupe_events(events)
    eff = effective_ts(unique)
    intents = build_intents(unique)
    used_sources = used_source_ids(unique)
    unattributable = count_unattributable(intents)
    export_level = export_reasons(
        meta, read_diag=read_diag, used_sources=used_sources,
        unattributable_intents=unattributable, conflicting_duplicates=conflicts)
    index = audit_index(audit_rows)
    missing = list(missing_columns or ())
    incomplete_by_intent = intent_incomplete_map(intents, as_of, eff)

    days = {}
    for day in day_window(since, until):
        units = day_units(intents, day, as_of, eff)
        segments = day_segments(intents, units, day, incomplete_by_intent)
        follow = follow_metrics(segments, index, day)
        tier = tier_metrics(segments, index, day)
        reject = reject_metrics(units.intents, intents, eff,
                                cutoff_for(day, as_of), incomplete_by_intent)
        day_reasons = []
        if follow["invalid_role_segments"] > 0:
            day_reasons.append("invalid_role")
        if follow["unmatched"] > 0:
            day_reasons.append("unmatched")
        # ``incomplete_ratio`` 的分母是「④ 分母 + incomplete_role」（§4.4／R8）。
        if incomplete_ratio_exceeded(units.incomplete_role, reject["denominator"]):
            day_reasons.append("incomplete_ratio")
        # 缺欄是整張表的屬性，對這份匯出涵蓋的每一天都標記。
        if missing:
            day_reasons.append("audit_missing_columns")
        result = insufficient(export_level, day_reasons)
        if result["data_insufficient"]:
            null_ratios(follow, tier, reject)
        days[day] = {
            "settlement": units.settlement,
            "seal_ts": units.seal_ts,
            "data_insufficient": result["data_insufficient"],
            "insufficient_reasons": result["insufficient_reasons"],
            "incomplete": units.incomplete,
            "incomplete_role": units.incomplete_role,
            "in_progress_lives": units.in_progress_lives,
            "late_after_seal": units.late_after_seal,
            "ts_inversion_events": units.ts_inversion_events,
            "follow": follow,
            "tier": tier,
            "reject": reject,
        }

    follow_sum = sum(entry["follow"]["denominator"] for entry in days.values())
    reject_sum = sum(entry["reject"]["denominator"] for entry in days.values())
    insufficient_days = [day for day, entry in days.items()
                         if entry["data_insufficient"]]
    sample = {
        "days": len(days),
        "follow_denominator_sum": follow_sum,
        "reject_denominator_sum": reject_sum,
        "insufficient_days": insufficient_days,
        "follow_week_sufficient": (
            len(days) == 7 and follow_sum >= 20 and not insufficient_days),
        "reject_week_sufficient": (
            len(days) == 7 and reject_sum >= 20 and not insufficient_days),
    }
    return {
        "schema": 1,
        "as_of": as_of,
        "export": {
            "since": meta["since"],
            "until": meta["until"],
            "declared_source_ids": list(meta.get("source_ids") or ()),
            "used_source_ids": used_sources,
            "gaps": list(meta.get("gaps") or ()),
            "corrupt_lines": meta.get("corrupt_lines", 0),
            "corrupt_files": list(meta.get("corrupt_files") or ()),
            "rows_read": (read_diag or {}).get("rows_read", 0),
            "rows_used": len(unique),
            "duplicate_rows": duplicate_rows,
            "conflicting_duplicates": conflicts,
            "invalid_rows": (read_diag or {}).get("invalid_rows", 0),
            "unattributable_intents": unattributable,
        },
        "days": days,
        "sample": sample,
    }


def summarize_c2(conn, since, until, events_path, *, as_of):
    """唯一的對外轉接（C-1050）：讀匯出＋audit，呼叫純核心 ``build_report``。

    ``as_of`` 必須是已正規化的時間字串（``now`` 只在 ``audit_summary.run`` 取；
    本模組不取時鐘）。連線由呼叫端以 ``mode=ro`` 開好，本函式不寫任何檔／DB。
    """
    rows, meta, read_diag = read_export(events_path)
    check_export_window(meta, since, until)
    audit_rows, missing = load_audit_rows(conn, since, until)
    return build_report(rows, meta, audit_rows, missing, read_diag,
                        since, until, as_of)


__all__ = [
    "AUDIT_COLUMNS", "load_audit_rows", "build_report", "summarize_c2",
    "C2Error", "EVENT_TYPES", "LIFE_EVENTS", "STOP_EVENTS", "TERMINAL_EVENTS",
    "SELECTABLE_ROLES", "SEAL_DAYS", "SEAL_HOUR", "normalize_ts", "read_export",
    "check_export_window", "event_order", "dedupe_events", "effective_ts",
    "day_of", "day_start", "seal_ts", "day_window", "Cutoff", "cutoff_for",
    "Life", "Intent", "build_intents", "intent_incomplete", "DayUnits",
    "intent_values", "day_units", "count_unattributable", "used_source_ids",
    "OPENED_TIERS", "EXPORT_REASONS", "DAY_REASONS", "INCOMPLETE_RATIO_LIMIT",
    "REJECT_CAUSES", "COOLING_REASONS",
    "ratio", "export_reasons", "insufficient", "incomplete_ratio_exceeded",
    "Segment", "intent_incomplete_map", "day_segments", "audit_index",
    "follow_metrics", "tier_metrics", "null_ratios",
    "classify_409_cooling", "reject_metrics",
]
