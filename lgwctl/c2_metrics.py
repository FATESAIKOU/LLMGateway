"""C2 指標層：①② 的分母／分子、``audit`` 配對與資料不足政策（D）。

本檔不讀檔／DB／時鐘，也不組報表 JSON；只收已算好的 ``intents``、``segments``、
``audit_rows`` 與 ``as_of`` 字串。依賴方向：events → metrics → reconcile；本檔不 import 上層。
"""

from __future__ import annotations

from dataclasses import dataclass

from .c2_events import (
    SELECTABLE_ROLES,
    Intent,
    Life,
    cutoff_for,
    day_of,
    event_order,
    intent_incomplete,
    intent_values,
)

#: 選中格／實際啟動逐欄比對的四欄（契約 §4.1 條件 3）。
_CELL_FIELDS = ("agent", "subscription", "model", "effort")

#: ② 的 tier 桶（不是 free/low/normal 一律 ``unknown``）。
OPENED_TIERS = ("free", "low", "normal", "unknown")
_KNOWN_TIERS = ("free", "low", "normal")

#: ``data_insufficient`` 時要歸為 null 的 tier 比率欄位。
_TIER_RATIO_KEYS = (
    "opened_unknown_ratio", "opened_free_low_ratio", "opened_free_low_ratio_known",
    "opened_public_free_low_ratio", "opened_public_unknown_ratio",
    "opened_public_free_low_ratio_known", "opened_unverified_ratio",
)

#: 資料不足理由的固定輸出順序（契約 §4.4）。
EXPORT_REASONS = ("seq_gaps", "rebuild_boundary", "corrupt_lines",
                  "duplicate_conflict", "invalid_events", "unattributable_intent")
DAY_REASONS = ("invalid_role", "unmatched", "incomplete_ratio",
               "audit_missing_columns")

#: incomplete 比例的門檻（契約 §4.4：嚴格大於 5%）。
INCOMPLETE_RATIO_LIMIT = 0.05


# ---------------------------------------------------------------------------
# D. 共用政策小工具（指標與報表共用）
# ---------------------------------------------------------------------------


def ratio(numerator, denominator, insufficient=False):
    """比率：分母 0 或當日 ``data_insufficient`` → ``None``（不是 0）。"""
    if insufficient or not denominator:
        return None
    return numerator / denominator


def export_reasons(meta, *, read_diag=None, used_sources=None,
                   unattributable_intents=0, conflicting_duplicates=0):
    """匯出層級的 ``data_insufficient`` 理由（固定順序；套用到涵蓋的每一天）。"""
    reasons = []
    if meta.get("gaps"):
        reasons.append("seq_gaps")
    declared = meta.get("source_ids") or []
    used = list(used_sources or [])
    if len(declared) > 1 or len(set(used)) > 1:
        reasons.append("rebuild_boundary")
    if (meta.get("corrupt_lines") or 0) > 0:
        reasons.append("corrupt_lines")
    if conflicting_duplicates > 0:
        reasons.append("duplicate_conflict")
    if read_diag is not None and read_diag.get("invalid_rows", 0) > 0:
        reasons.append("invalid_events")
    if unattributable_intents > 0:
        reasons.append("unattributable_intent")
    return reasons


def insufficient(export_reasons_=(), day_reasons=()):
    """組出 ``data_insufficient`` 與排序後的 ``insufficient_reasons``。

    「匯出」理由對每天成立（呼叫端對 ``day_window`` 的每一天套用）；
    「當日」理由由各指標提供。
    """
    export_set = set(export_reasons_)
    day_set = set(day_reasons)
    reasons = [reason for reason in EXPORT_REASONS + DAY_REASONS
               if reason in export_set or reason in day_set]
    return {"data_insufficient": bool(reasons), "insufficient_reasons": reasons}


def incomplete_ratio_exceeded(incomplete_role, denominator_excluding_incomplete):
    """``incomplete_role / (④ 分母 + incomplete_role) > 5%``（契約 §4.4／R8）。"""
    total = incomplete_role + denominator_excluding_incomplete
    if total <= 0:
        return False
    return incomplete_role / total > INCOMPLETE_RATIO_LIMIT


# ---------------------------------------------------------------------------
# D. 指標：① 照表選遵循率、② 開工三級（契約 §4.1、§4.2、C-1057、C-1058）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Segment:
    """某一日的生命段單位：所屬意圖、生命段本身，與該意圖是否 ``incomplete``。

    ``incomplete`` 用該意圖**自己的歸屬日**截止判定（M5：即使意圖日不是本日，
    所屬段也不進 ①② 的分母）。
    """

    intent: Intent
    life: Life
    incomplete: bool


def intent_incomplete_map(intents, as_of, eff):
    """每個可歸日意圖在自己歸屬日截止下是否 ``incomplete``（``{intent_id: bool}``）。"""
    return {
        intent.intent_id: intent_incomplete(
            intent, cutoff_for(intent.attribution_day, as_of), eff)
        for intent in intent_values(intents)
        if intent.attribution_day is not None
    }


def day_segments(intents, units, day, incomplete_by_intent):
    """日 ``day`` 的生命段單位（``open_ok.ts`` 在 ``day`` 且未被當日截止排除）。

    ``open_ok`` 被 ``as_of`` 排除時，該段不算這一天開工（C-1048 (9b)）；因為
    ``eff_ts`` 是 ``seq`` 前綴，``open_ok`` 留下時同段較早的 ``resolve_ok`` 必留。
    沒有 ``intent_open`` 的意圖其段已在 ``day_units`` 被排除，不會進來。
    """
    kept = {event_order(event) for event in units.events}
    segments = []
    for intent in intent_values(intents):
        if intent.attribution_day is None:
            continue
        for life in intent.lives:
            if life.attribution_day != day or life.open_ok is None:
                continue
            if event_order(life.open_ok) not in kept:
                continue
            segments.append(Segment(
                intent=intent, life=life,
                incomplete=incomplete_by_intent.get(intent.intent_id, True)))
    return tuple(sorted(segments, key=lambda seg: (seg.intent.intent_id, seg.life.life_id)))


def audit_index(audit_rows):
    """``{ref: [audit row, ...]}``；只放成功 resolve 且有 ``ref`` 的列。"""
    index = {}
    for row in audit_rows:
        ref = row.get("ref")
        if isinstance(ref, str) and ref:
            index.setdefault(ref, []).append(row)
    return index


def _audit_day(row):
    return day_of(row["ts"]) if row.get("ts") else None


def _match_audit(segment, index, day):
    """該段最後一筆 ``resolve_ok.ref`` 在日窗 ``[day, day+1)`` 的合格 audit 列。

    合格＝``role IS NOT NULL``、``explicit_model == "0"``（C-1057 條件 2）。
    恰一筆才回傳該列；0 筆或多筆回 ``None``（呼叫端計 ``unmatched``）。
    """
    ref = segment.life.last_resolve_ok_ref
    if not isinstance(ref, str) or not ref:
        return None
    rows = [row for row in index.get(ref, ())
            if _audit_day(row) == day
            and row.get("role") is not None
            and row.get("explicit_model") == "0"]
    return rows[0] if len(rows) == 1 else None


def _launched_cell(life):
    launched = (life.open_ok or {}).get("launched")
    if not isinstance(launched, dict):
        launched = {}
    return tuple(launched.get(name) for name in _CELL_FIELDS)


def _audit_cell(row):
    return tuple(row.get(name) for name in _CELL_FIELDS)


def _is_launch_verified(life):
    return (life.open_ok or {}).get("launch_verified") is True


def _launch_mismatch(life):
    return bool((life.open_ok or {}).get("launch_mismatch"))


def follow_metrics(segments, index, day, insufficient=False):
    """① 照表選遵循率與手動指定（契約 §4.1、C-1057）。

    - 分母：``open_ok`` 在 ``day``、角色可選、所屬意圖非 ``incomplete`` 的段
      （``path`` 不拘）；legacy ``role="none"`` 與非法角色另計、不進分母。
    - 分子：分母中 ``path=="role"``、非手動、最後一筆 ``resolve_ok.ref`` 在
      ``[day, day+1)`` 恰一筆合格 audit 列、``launched`` 四欄相同、
      ``launch_mismatch==false`` 且 ``launch_verified==true``。
    """
    denominator = 0
    followed = 0
    manual_override = 0
    unmatched = 0
    unverified = 0
    mismatch = 0
    legacy_unknown = 0
    invalid_role = 0
    for segment in segments:
        intent, life = segment.intent, segment.life
        role = intent.role
        if intent.path == "legacy" and role == "none":
            legacy_unknown += 1
            continue
        if role not in SELECTABLE_ROLES:
            invalid_role += 1
            continue
        if segment.incomplete:
            continue
        denominator += 1
        if intent.path == "legacy" or intent.manual_override is True:
            manual_override += 1
        is_mismatch = _launch_mismatch(life)
        is_verified = _is_launch_verified(life)
        if is_mismatch:
            mismatch += 1
        if not is_verified:
            unverified += 1
        if intent.path != "role":
            continue
        row = _match_audit(segment, index, day)
        if row is None:
            unmatched += 1
            continue
        if intent.manual_override is True or is_mismatch or not is_verified:
            continue
        if _launched_cell(life) == _audit_cell(row):
            followed += 1
    return {
        "denominator": denominator,
        "followed": followed,
        "follow_rate": ratio(followed, denominator, insufficient),
        "manual_override_segments": manual_override,
        "unmatched": unmatched,
        "unverified_launches": unverified,
        "launch_mismatch_segments": mismatch,
        "legacy_unknown_role_segments": legacy_unknown,
        "invalid_role_segments": invalid_role,
        "sample_sufficient": denominator >= 5,
    }


def _empty_tier_buckets():
    return {tier: 0 for tier in OPENED_TIERS}


def tier_metrics(segments, index, day, insufficient=False):
    """② 開工三級與比例（契約 §4.2、C-1058）。

    母體 ``N``＝① 分母中 ``path=="role"`` 的段。找不到 audit → ``unknown`` 並計
    ``unmatched``（不從 ``N`` 移除）；``reported_model`` 與 ``launched.model`` 不符、
    或 ``launched`` 與選中格不同 → ``unknown``。``data`` 取該段最後一筆
    ``resolve_ok.data_effective``。
    """
    population = 0
    matched = 0
    unmatched = 0
    unverified = 0
    opened = _empty_tier_buckets()
    by_data = {}
    for segment in segments:
        intent, life = segment.intent, segment.life
        if intent.path != "role":
            continue
        if intent.role not in SELECTABLE_ROLES or segment.incomplete:
            continue
        population += 1
        open_ok = life.open_ok or {}
        resolve = life.last_resolve_ok or {}
        data_key = resolve.get("data_effective")
        if data_key is None:
            data_key = "null"
        buckets = by_data.setdefault(data_key, _empty_tier_buckets())
        if not _is_launch_verified(life):
            unverified += 1
        row = _match_audit(segment, index, day)
        if row is None:
            unmatched += 1
            tier = "unknown"
        else:
            matched += 1
            launched = open_ok.get("launched")
            if not isinstance(launched, dict):
                launched = {}
            reported = open_ok.get("reported_model")
            audit_tier = row.get("tier")
            resolve_tier = resolve.get("tier")
            if (audit_tier is not None and resolve_tier is not None
                    and audit_tier != resolve_tier):
                tier = "unknown"          # 防禦：兩個 tier 來源互相矛盾
            elif reported is not None and reported != launched.get("model"):
                tier = "unknown"
            elif (_launched_cell(life) == _audit_cell(row)
                  and (reported is None or reported == launched.get("model"))):
                picked = audit_tier if audit_tier is not None else resolve_tier
                tier = picked if picked in _KNOWN_TIERS else "unknown"
            else:
                tier = "unknown"
        opened[tier] += 1
        buckets[tier] += 1
    unknown = opened["unknown"]
    public = by_data.get("public", _empty_tier_buckets())
    public_total = sum(public.values())
    public_unknown = public["unknown"]
    return {
        "population": population,
        "matched": matched,
        "unmatched": unmatched,
        "opened_by_tier": opened,
        "opened_by_data_tier": by_data,
        "opened_unknown_count": unknown,
        "opened_unknown_ratio": ratio(unknown, population, insufficient),
        "opened_free_low_ratio": ratio(
            opened["free"] + opened["low"], population, insufficient),
        "opened_free_low_ratio_known": ratio(
            opened["free"] + opened["low"], population - unknown, insufficient),
        "opened_public_free_low_ratio": ratio(
            public["free"] + public["low"], public_total, insufficient),
        "opened_public_unknown_ratio": ratio(
            public_unknown, public_total, insufficient),
        "opened_public_free_low_ratio_known": ratio(
            public["free"] + public["low"], public_total - public_unknown, insufficient),
        "opened_unverified_count": unverified,
        "opened_unverified_ratio": ratio(unverified, population, insufficient),
        "sample_sufficient": population >= 5,
    }


def null_ratios(follow, tier):
    """``data_insufficient`` 時 ①② 的所有比率欄位為 ``null``（計數保留）。"""
    follow["follow_rate"] = None
    for key in _TIER_RATIO_KEYS:
        tier[key] = None



__all__ = [
    "OPENED_TIERS", "EXPORT_REASONS", "DAY_REASONS", "INCOMPLETE_RATIO_LIMIT",
    "ratio", "export_reasons", "insufficient", "incomplete_ratio_exceeded",
    "Segment", "intent_incomplete_map", "day_segments", "audit_index",
    "follow_metrics", "tier_metrics", "null_ratios",
]
