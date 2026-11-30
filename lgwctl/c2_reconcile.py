"""C2 ①②④ 的對帳模型：sidecar 事件匯出的讀入、正規化、事件序列與報表。

本檔是 ``llmgwctl audit-summary --sidecar-events`` 對帳的唯一實作位置（契約
C-1050～C-1063）。A（檔案轉接）、B（正規化）、C（事件模型）與 D 的 ①②、E 的
報表殼在本檔；④ 的 ``reject`` 段由後續變更加入，因此目前不輸出 ``reject`` 鍵。
本檔不寫檔、不開網路、不取時鐘；``build_report`` 是純函式，只有
``summarize_c2`` / ``load_audit_rows`` 碰傳入的唯讀連線與事件檔。

區塊：

- A. 檔案轉接：``read_export``、``check_export_window``。
- B. 正規化：``normalize_ts``、``dedupe_events``、``effective_ts``、``day_window``、
  ``seal_ts``、``cutoff_for``。
- C. 事件模型：``build_intents``、``intent_incomplete``、``day_units``、
  ``count_unattributable``、``used_source_ids``。
- D. 指標：``follow_metrics``（①）、``tier_metrics``（②）、``audit_index``。
- E. 報表：``load_audit_rows``、``build_report``、``summarize_c2``。

時間一律是 UTC 嚴格格式（``YYYY-MM-DDTHH:MM:SSZ`` 或 ``+00:00``，整秒），
讀入時把 ``+00:00`` 正規化成 ``Z``；比較只做字串比較（正規化後同構於時間先後）。
"""

from __future__ import annotations

import collections
import datetime as _dt
import json
import os
import re
from dataclasses import dataclass

from lgwd.clock import UTC, from_rfc3339, to_rfc3339

#: 嚴格時間格式（契約 §4.2）；與 ``audit-summary`` 的閘門相同，但不 import 該模組。
_TIME_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:Z|\+00:00)")

#: 事件枚舉（契約 §7.2.1）。不在這個集合的列算壞列。
EVENT_TYPES = frozenset({
    "intent_open", "resolve_ok", "resolve_rejected", "open_ok",
    "open_failed", "first_work", "swap", "waiting_quota", "closed",
})

#: 屬於生命段的事件（其餘是意圖層）。
LIFE_EVENTS = frozenset({
    "resolve_ok", "resolve_rejected", "open_ok", "open_failed",
    "first_work", "swap", "waiting_quota", "closed",
})

#: 生命段的終局事件；也用在「封帳點仍無終局事件 → incomplete」。
STOP_EVENTS = frozenset({"swap", "closed", "open_failed"})

#: 封帳點仍無終局事件的判定對象（契約 §3.6／C-1055，3m 不含 ``waiting_quota``）。
TERMINAL_EVENTS = frozenset({"open_ok", "closed", "open_failed"})

#: ① 分母可用的角色（契約 §4.1）；其他值代表 producer bug。
SELECTABLE_ROLES = ("impl", "rev", "qa", "arch")

#: audit 列需要的最小欄位（C-1057／C-1058）；缺任一欄 → 該日 ``audit_missing_columns``。
AUDIT_COLUMNS = ("role", "ref", "explicit_model", "tier",
                 "agent", "subscription", "model", "effort")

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

#: 封帳點：事件日 D 之後第 7 日 06:00Z（契約 §7.2.4）。
SEAL_DAYS = 7
SEAL_HOUR = 6

#: 資料不足理由的固定輸出順序（契約 §4.4）。
EXPORT_REASONS = ("seq_gaps", "rebuild_boundary", "corrupt_lines",
                  "duplicate_conflict", "invalid_events", "unattributable_intent")
DAY_REASONS = ("invalid_role", "unmatched", "incomplete_ratio",
               "audit_missing_columns")

#: incomplete 比例的門檻（契約 §4.4：嚴格大於 5%）。
INCOMPLETE_RATIO_LIMIT = 0.05

#: 生命段狀態機（契約 §3.6）。鍵是目前的狀態，值是「允許的下一個事件 → 新狀態」。
_LIFE_TRANSITIONS = {
    "empty": {"resolve_ok": "resolve_ok", "resolve_rejected": "resolve_rejected"},
    "resolve_ok": {"resolve_ok": "resolve_ok", "resolve_rejected": "resolve_rejected",
                   "open_ok": "open_ok", "open_failed": "terminal", "closed": "terminal"},
    "resolve_rejected": {"resolve_rejected": "resolve_rejected", "resolve_ok": "resolve_ok",
                         "waiting_quota": "waiting_quota", "closed": "terminal",
                         "open_failed": "terminal"},
    "waiting_quota": {"resolve_ok": "resolve_ok", "resolve_rejected": "resolve_rejected",
                      "closed": "terminal", "open_failed": "terminal"},
    "open_ok": {"first_work": "first_work", "swap": "terminal", "closed": "terminal"},
    "first_work": {"swap": "terminal", "closed": "terminal"},
    "terminal": {},
}


class C2Error(Exception):
    """C2 對帳的輸入／檔案錯誤；``exit_code`` 供 CLI 對應結束碼。

    - 參數或窗不符（例如 ``export_meta`` 的 ``since``／``until`` 與 CLI 不同）→ 2。
    - 檔案或 meta 問題（不存在、開不了、缺／重複 meta、必填鍵缺）→ 1。
    """

    def __init__(self, message, *, exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


def normalize_ts(text):
    """嚴格解析 UTC 整秒時間，回傳 ``...Z``；格式不合丟 ``ValueError``。

    只接受契約 §4.2 的格式（``Z`` 或 ``+00:00``，整秒，無小數、無空白），
    且必須是有效日曆時刻；日界一律以 UTC 計算。
    """
    match = _TIME_RE.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise ValueError("時間格式必須是 YYYY-MM-DDTHH:MM:SSZ 或 +00:00（整秒、無小數、無空白）")
    try:
        moment = _dt.datetime(*(int(part) for part in match.groups()), tzinfo=UTC)
    except ValueError:
        raise ValueError("時間不是有效的日曆時刻：{0}".format(text)) from None
    return to_rfc3339(moment)


def _is_int(value):
    """bool 是 int 的子類；事件的 ``seq``／``schema`` 不接受 bool。"""
    return type(value) is int


# ---------------------------------------------------------------------------
# A. 檔案轉接
# ---------------------------------------------------------------------------


def _parse_meta(record):
    """驗證 ``export_meta``；不合法丟 ``C2Error(exit_code=1)``。"""
    if not _is_int(record.get("schema")) or record.get("schema") != 1:
        raise C2Error("export_meta.schema 必須是 1")
    for key in ("since", "until", "source_ids", "gaps"):
        if key not in record:
            raise C2Error("export_meta 缺少必填鍵 {0}".format(key))
    try:
        since = normalize_ts(record["since"])
        until = normalize_ts(record["until"])
    except ValueError:
        raise C2Error("export_meta 的 since／until 格式不合") from None
    source_ids = record["source_ids"]
    if (not isinstance(source_ids, list)
            or not all(isinstance(item, str) and item for item in source_ids)):
        raise C2Error("export_meta.source_ids 必須是非空字串的清單")
    gaps = record["gaps"]
    if not isinstance(gaps, list):
        raise C2Error("export_meta.gaps 必須是清單")
    corrupt_lines = record.get("corrupt_lines", 0)
    if not _is_int(corrupt_lines) or corrupt_lines < 0:
        raise C2Error("export_meta.corrupt_lines 必須是非負整數")
    corrupt_files = record.get("corrupt_files", [])
    if not isinstance(corrupt_files, list):
        raise C2Error("export_meta.corrupt_files 必須是清單")
    return {"schema": 1, "record_type": "export_meta", "since": since, "until": until,
            "source_ids": list(source_ids), "gaps": list(gaps),
            "corrupt_lines": corrupt_lines, "corrupt_files": list(corrupt_files)}


def _parse_event(record):
    """驗證事件列並把 ``ts`` 正規化；壞列回 ``None``（讀入時計 ``invalid_rows``）。"""
    if not _is_int(record.get("schema")) or record.get("schema") != 1:
        return None
    event_type = record.get("event")
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        return None
    source_id = record.get("source_id")
    if not isinstance(source_id, str) or not source_id:
        return None
    seq = record.get("seq")
    if not _is_int(seq) or seq < 1:
        return None
    try:
        ts = normalize_ts(record.get("ts"))
    except ValueError:
        return None
    intent_id = record.get("intent_id")
    if not isinstance(intent_id, str) or not intent_id:
        return None
    life_id = record.get("life_id")
    if life_id is not None and (not isinstance(life_id, str) or not life_id):
        return None
    role = record.get("role")
    if not isinstance(role, str) or not role:
        return None
    if record.get("path") not in ("role", "legacy"):
        return None
    if event_type == "intent_open" and not isinstance(
            record.get("manual_override"), bool):
        return None
    event = dict(record)
    event["ts"] = ts
    return event


def read_export(path):
    """讀入一份 sidecar 事件匯出。

    回傳 ``(events, meta, read_diag)``：``events`` 是通過驗證的列（``ts`` 已正規化）、
    ``meta`` 是正規化後的 ``export_meta``、``read_diag`` 至少含 ``rows_read``
    （非 meta 的非空行數，含壞列）與 ``invalid_rows``（被丟棄的壞列數）。

    - 檔案不存在／是目錄／開不了、缺 ``export_meta``、多於一筆、必填鍵缺或型別錯
      → ``C2Error(exit_code=1)``。
    - 壞的事件列不讓程式爆掉：丟棄該列、``invalid_rows`` 加一。
    """
    if not os.path.isfile(path):
        raise C2Error("找不到 sidecar 事件檔")
    try:
        handle = open(path, "r", encoding="utf-8", errors="replace")
    except OSError as exc:
        raise C2Error("開不了 sidecar 事件檔（{0}）".format(type(exc).__name__)) from None
    events = []
    meta = None
    rows_read = 0
    invalid_rows = 0
    with handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                record = json.loads(text)
            except (ValueError, RecursionError):
                rows_read += 1
                invalid_rows += 1
                continue
            if not isinstance(record, dict):
                rows_read += 1
                invalid_rows += 1
                continue
            if record.get("record_type") == "export_meta":
                if meta is not None:
                    raise C2Error("事件檔有多筆 export_meta")
                meta = _parse_meta(record)
                continue
            rows_read += 1
            event = _parse_event(record)
            if event is None:
                invalid_rows += 1
            else:
                events.append(event)
    if meta is None:
        raise C2Error("事件檔缺少 export_meta")
    return events, meta, {"rows_read": rows_read, "invalid_rows": invalid_rows}


def check_export_window(meta, since, until):
    """``export_meta`` 的窗必須與本次報表相同（C-1051；不同丟 ``C2Error(2)``）。"""
    try:
        wanted_since = normalize_ts(since)
        wanted_until = normalize_ts(until)
    except ValueError:
        raise C2Error("--since／--until 格式不合", exit_code=2) from None
    if meta["since"] != wanted_since or meta["until"] != wanted_until:
        raise C2Error("事件檔的 since／until 與本次報表區間不同", exit_code=2)


# ---------------------------------------------------------------------------
# B. 正規化
# ---------------------------------------------------------------------------


def _order(event):
    """排序鍵：只看 ``(source_id, seq)``，不看 ``ts``（契約 §7.2.1）。"""
    return (event["source_id"], event["seq"])


def dedupe_events(rows):
    """以 ``(source_id, seq)`` 去重，保留第一筆。

    回傳 ``(unique, duplicate_rows, conflicting_duplicates)``；同鍵內容不同時
    保留第一筆並計入 ``conflicting_duplicates``（呼叫端據此標 ``duplicate_conflict``）。
    """
    unique = []
    seen = {}
    duplicate_rows = 0
    conflicts = set()
    for row in rows:
        key = _order(row)
        if key in seen:
            duplicate_rows += 1
            if row != seen[key]:
                conflicts.add(key)
            continue
        seen[key] = row
        unique.append(row)
    return unique, duplicate_rows, len(conflicts)


def effective_ts(events):
    """``eff_ts(e)`` ＝ 同 ``intent_id``、同 ``source_id``、``seq <= e.seq`` 的 ``ts`` 最大值。

    回傳 ``{(source_id, seq): "....Z"}``；不同 ``source_id`` 各自一條鏈（重建邊界
    下的 ``seq`` 不可比）。同一意圖同 source 內 ``eff_ts`` 隨 ``seq`` 不減，因此
    ``as_of`` 切下去留下的必是 ``seq`` 前綴。
    """
    best = {}
    eff = {}
    for event in sorted(events, key=_order):
        chain = (event["intent_id"], event["source_id"])
        current = best.get(chain)
        value = event["ts"] if current is None or event["ts"] > current else current
        best[chain] = value
        eff[_order(event)] = value
    return eff


def _day_of(ts):
    return from_rfc3339(ts).date().isoformat()


def _day_start(day):
    return _dt.datetime.combine(_dt.date.fromisoformat(day), _dt.time(0, 0, 0), tzinfo=UTC)


def seal_ts(day):
    """事件日 ``day`` 的封帳點：``day + 7 天 06:00Z``。"""
    return to_rfc3339(_day_start(day) + _dt.timedelta(days=SEAL_DAYS, hours=SEAL_HOUR))


def day_window(since, until):
    """``[since, until)`` 碰到的每一個 UTC 日（``YYYY-MM-DD``，遞增）。"""
    until_dt = from_rfc3339(until)
    day = from_rfc3339(since).date()
    days = []
    while _dt.datetime.combine(day, _dt.time(0, 0, 0), tzinfo=UTC) < until_dt:
        days.append(day.isoformat())
        day += _dt.timedelta(days=1)
    return days


@dataclass(frozen=True)
class Cutoff:
    """某一日的有效截止：暫算含等號、終算嚴格小於封帳點。"""

    day: str
    settlement: str      # "provisional" | "final"
    limit_ts: str
    seal_ts: str
    inclusive: bool

    def keeps(self, eff_ts_text):
        if self.inclusive:
            return eff_ts_text <= self.limit_ts
        return eff_ts_text < self.limit_ts


def cutoff_for(day, as_of):
    """由 ``as_of`` 決定 ``day`` 的暫算／終算；``as_of >= seal`` 即終算（含等號）。"""
    seal = seal_ts(day)
    if as_of >= seal:
        return Cutoff(day=day, settlement="final", limit_ts=seal, seal_ts=seal,
                      inclusive=False)
    return Cutoff(day=day, settlement="provisional", limit_ts=as_of, seal_ts=seal,
                  inclusive=True)


# ---------------------------------------------------------------------------
# C. 事件模型
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Life:
    """一個生命段（``life_id``）在 ``(source_id, seq)`` 順序下的驗證結果。"""

    life_id: str
    events: tuple
    errors: tuple
    has_open_ok: bool
    terminal: str | None
    last_resolve_ok_ref: str | None
    last_resolve_ok: dict | None
    open_ok: dict | None
    first_work: dict | None
    swaps: tuple
    attribution_day: str | None

    @property
    def valid(self):
        return not self.errors


@dataclass(frozen=True)
class Intent:
    """一個意圖（``intent_id``）：意圖層事件、生命段與歸屬日。"""

    intent_id: str
    events: tuple
    open_event: dict | None
    path: str | None
    role: str | None
    manual_override: bool | None
    lives: tuple
    errors: tuple
    unattributable: bool
    attribution_day: str | None

    @property
    def valid(self):
        return not self.errors


def _build_life(life_id, events, judge=True):
    errors = []
    state = "empty"
    terminal = None
    for event in events:
        kind = event["event"]
        allowed = _LIFE_TRANSITIONS.get(state, {})
        if kind in allowed:
            state = allowed[kind]
            if state == "terminal":
                terminal = kind
        elif judge:
            errors.append("life_order:{0}->{1}".format(state, kind))
    opens = [e for e in events if e["event"] == "open_ok"]
    resolves = [e for e in events if e["event"] == "resolve_ok"]
    first_work = next((e for e in events if e["event"] == "first_work"), None)
    open_ok = opens[0] if opens else None
    return Life(
        life_id=life_id,
        events=tuple(events),
        errors=tuple(errors),
        has_open_ok=bool(opens),
        terminal=terminal,
        last_resolve_ok_ref=(resolves[-1].get("ref") if resolves else None),
        last_resolve_ok=(resolves[-1] if resolves else None),
        open_ok=open_ok,
        first_work=first_work,
        swaps=tuple(e for e in events if e["event"] == "swap"),
        attribution_day=(_day_of(open_ok["ts"]) if open_ok else None),
    )


def _build_intent(intent_id, events):
    """把同一個意圖的事件排好、掛生命段並判順序。

    ``events`` 已依 ``(source_id, seq)`` 排序。``waiting_quota`` 的 ``life_id``
    為 null 時掛到「在它之前最近一個有 ``life_id`` 的事件」所屬生命段（契約
    §7.2.1）。``resolve_*`` 的 ``life_id`` 為 null 時，用 ``ref`` 的
    ``<life_id>.<attempt>`` 前綴補上（防禦；契約規定兩個欄位都會有）。
    ``closed``／``open_failed`` 沒有 ``life_id`` 時掛到最近的生命段，沒有生命段
    就當意圖層終局（D-4 的「沒有 ``open_ok`` 的 ``closed``」）；其他生命段事件
    沒有 ``life_id`` 視為孤兒。
    """
    opens = [event for event in events if event["event"] == "intent_open"]
    open_event = opens[0] if opens else None
    source_ids = {event["source_id"] for event in events}
    single_source = len(source_ids) == 1
    errors = []
    if single_source:
        if len(opens) != 1:
            errors.append("intent_open_count")
        elif opens[0] is not events[0]:
            errors.append("intent_open_not_first")

    grouped = collections.OrderedDict()
    orphans = []
    last_life = None
    for event in events:
        kind = event["event"]
        if kind == "intent_open":
            continue
        life_id = event.get("life_id")
        if life_id is None and kind == "waiting_quota":
            life_id = last_life
            if life_id is None:
                orphans.append(event)
                continue
            event = dict(event)
            event["life_id"] = life_id
        elif life_id is None and kind in ("resolve_ok", "resolve_rejected"):
            ref = event.get("ref")
            if isinstance(ref, str) and "." in ref:
                life_id = ref.split(".", 1)[0]
                event = dict(event)
                event["life_id"] = life_id
            else:
                orphans.append(event)
                continue
        elif life_id is None:
            if kind in ("closed", "open_failed") and last_life is not None:
                life_id = last_life
                event = dict(event)
                event["life_id"] = life_id
            elif kind in ("closed", "open_failed"):
                continue
            else:
                orphans.append(event)
                continue
        grouped.setdefault(life_id, []).append(event)
        last_life = life_id

    lives = []
    for life_id, life_events in grouped.items():
        life_sources = {event["source_id"] for event in life_events}
        lives.append(_build_life(life_id, life_events,
                                 judge=len(life_sources) == 1))
    if single_source and orphans:
        errors.append("orphan_event")
    errors.extend(error for life in lives for error in life.errors)
    path = open_event.get("path") if open_event else None
    role = open_event.get("role") if open_event else None
    manual_override = open_event.get("manual_override") if open_event else None
    return Intent(
        intent_id=intent_id,
        events=tuple(events),
        open_event=open_event,
        path=path,
        role=role,
        manual_override=manual_override,
        lives=tuple(lives),
        errors=tuple(errors),
        unattributable=open_event is None,
        attribution_day=(_day_of(open_event["ts"]) if open_event else None),
    )


def build_intents(events):
    """把去重後的事件分成意圖與生命段（回傳 ``{intent_id: Intent}``）。

    排序與狀態機只看 ``(source_id, seq)``。同一個意圖或生命段跨多個 ``source_id``
    時 ``seq`` 不可比，照重建邊界處理：不判順序、不因此判 ``incomplete``（該日本來就
    ``data_insufficient``）。
    """
    groups = collections.OrderedDict()
    for event in sorted(events, key=_order):
        groups.setdefault(event["intent_id"], []).append(event)
    return {intent_id: _build_intent(intent_id, intent_events)
            for intent_id, intent_events in groups.items()}


def _kept_events(events, cutoff, eff):
    return [event for event in events if cutoff.keeps(eff[_order(event)])]


def _stopped(life, cutoff, eff):
    return any(event["event"] in STOP_EVENTS
               for event in _kept_events(life.events, cutoff, eff))


def intent_incomplete(intent, cutoff, eff):
    """意圖在「它自己的歸屬日截止」下是否 ``incomplete``（契約 §3.6／C-1055）。

    - 順序不合法（狀態機、``intent_open``、孤兒事件）→ ``True``。
    - 終算且截止後的當日事件集合完全沒有 ``open_ok``／``closed``／``open_failed``
      → ``True``；只有 ``waiting_quota`` 不算終局（3m）。
    - 還在進行中（有 ``open_ok``、尚無終局）不是 ``incomplete``。
    """
    if intent.unattributable:
        return True
    if intent.errors:
        return True
    if cutoff.settlement != "final":
        return False
    kept = _kept_events(intent.events, cutoff, eff)
    return not any(event["event"] in TERMINAL_EVENTS for event in kept)


@dataclass(frozen=True)
class DayUnits:
    """某一日的單位與診斷（契約 §3.5；指標在後續變加）。"""

    day: str
    settlement: str
    seal_ts: str
    intents: tuple
    lives: tuple
    events: tuple
    late_after_seal: int
    ts_inversion_events: int
    incomplete: int
    incomplete_role: int
    in_progress_lives: int


def _intent_values(intents):
    return list(intents.values())


def day_units(intents, day, as_of, eff):
    """日 ``day`` 的意圖單位、生命段單位、事件集合與診斷計數。

    - 意圖單位：``intent_open.ts`` 在 ``day`` 的意圖；生命段單位：``open_ok.ts``
      在 ``day`` 的生命段（不用 ``eff_ts``，也不用 ``resolve_ok.ts``，D-3）。
      沒有 ``intent_open`` 的意圖不進任何日（§3.5）：它既不是意圖單位，其生命段
      也不進任何日的生命段單位（仍計 ``unattributable_intents``）。
    - 事件集合：上述單位的全部事件，依 ``(source_id, seq)`` 去重後再用該日截止
      過濾；窗外事件可以進來（ID 閉包）。
    - ``late_after_seal`` 只在終算日可能非 0；``ts_inversion_events`` 只數未被
      截止排除的事件。``in_progress_lives`` 只數 ① 分母內的生命段（角色可選、
      所屬意圖不是 ``incomplete``、有 ``open_ok``、截止後尚未終局）。
    """
    cutoff = cutoff_for(day, as_of)
    values = _intent_values(intents)
    by_key = {}
    for intent in values:
        for event in intent.events:
            by_key[_order(event)] = event
    day_intents = [intent for intent in values if intent.attribution_day == day]
    day_lives = [(intent, life)
                 for intent in values
                 if intent.attribution_day is not None
                 for life in intent.lives
                 if life.attribution_day == day]
    keys = set()
    for intent in day_intents:
        keys.update(_order(event) for event in intent.events)
    for _, life in day_lives:
        keys.update(_order(event) for event in life.events)
    kept_keys = sorted((key for key in keys if cutoff.keeps(eff[key])))
    events = tuple(by_key[key] for key in kept_keys)
    late_after_seal = 0
    if cutoff.settlement == "final":
        late_after_seal = sum(1 for key in keys if eff[key] >= cutoff.seal_ts)
    inversions = sum(1 for event in events if event["ts"] < eff[_order(event)])

    incomplete_by_intent = {}
    for intent in values:
        if intent.attribution_day is None:
            continue
        own_cutoff = cutoff_for(intent.attribution_day, as_of)
        incomplete_by_intent[intent.intent_id] = intent_incomplete(intent, own_cutoff, eff)
    incomplete_intents = [intent for intent in day_intents
                          if incomplete_by_intent.get(intent.intent_id, True)]
    in_progress = 0
    for intent, life in day_lives:
        if intent.role not in SELECTABLE_ROLES:
            continue
        if incomplete_by_intent.get(intent.intent_id, True):
            continue
        if not life.has_open_ok or _stopped(life, cutoff, eff):
            continue
        in_progress += 1
    return DayUnits(
        day=day,
        settlement=cutoff.settlement,
        seal_ts=cutoff.seal_ts,
        intents=tuple(day_intents),
        lives=tuple(life for _, life in day_lives),
        events=events,
        late_after_seal=late_after_seal,
        ts_inversion_events=inversions,
        incomplete=len(incomplete_intents),
        incomplete_role=sum(1 for intent in incomplete_intents if intent.path == "role"),
        in_progress_lives=in_progress,
    )


def count_unattributable(intents):
    """沒有可用 ``intent_open``（無法歸日）的意圖數。"""
    return sum(1 for intent in _intent_values(intents) if intent.unattributable)


def used_source_ids(events):
    """事件列實際用到的 ``source_id``（排序後）。"""
    return sorted({event["source_id"] for event in events})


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
        for intent in _intent_values(intents)
        if intent.attribution_day is not None
    }


def day_segments(intents, units, day, incomplete_by_intent):
    """日 ``day`` 的生命段單位（``open_ok.ts`` 在 ``day`` 且未被當日截止排除）。

    ``open_ok`` 被 ``as_of`` 排除時，該段不算這一天開工（C-1048 (9b)）；因為
    ``eff_ts`` 是 ``seq`` 前綴，``open_ok`` 留下時同段較早的 ``resolve_ok`` 必留。
    沒有 ``intent_open`` 的意圖其段已在 ``day_units`` 被排除，不會進來。
    """
    kept = {_order(event) for event in units.events}
    segments = []
    for intent in _intent_values(intents):
        if intent.attribution_day is None:
            continue
        for life in intent.lives:
            if life.attribution_day != day or life.open_ok is None:
                continue
            if _order(life.open_ok) not in kept:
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
    return _day_of(row["ts"]) if row.get("ts") else None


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


def _null_ratios(follow, tier):
    """``data_insufficient`` 時 ①② 的所有比率欄位為 ``null``（計數保留）。"""
    follow["follow_rate"] = None
    for key in _TIER_RATIO_KEYS:
        tier[key] = None


# ---------------------------------------------------------------------------
# E. 報表：audit 讀取、組 JSON 與唯一對外轉接
# ---------------------------------------------------------------------------


def load_audit_rows(conn, since, until):
    """讀 ``[since, until)`` 碰到之 UTC 日的成功 resolve 列。

    回傳 ``(rows, missing_columns)``：``rows`` 每筆都有 ``AUDIT_COLUMNS`` 的鍵
    （缺欄補 ``None``）與正規化後的 ``ts``；``missing_columns`` 依
    ``AUDIT_COLUMNS`` 的順序列出實際缺的欄位（呼叫端據此讓該日標
    ``audit_missing_columns``）。讀整個日界的原因是 ①② 的配對窗是
    ``[D, D+1)``（契約 §4.1），半日窗的最後一天仍有整日的 audit 可配對。
    連線由呼叫端以唯讀開好。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(audit)")}
    missing = [name for name in AUDIT_COLUMNS if name not in columns]
    if not columns:
        return [], missing
    try:
        days = day_window(since, until)
        cover_since = to_rfc3339(_day_start(days[0]))
        cover_until = to_rfc3339(
            _day_start(days[-1]) + _dt.timedelta(days=1))
    except (ValueError, IndexError):
        cover_since, cover_until = since, until
    selected = [name for name in ("ts", "action") + AUDIT_COLUMNS if name in columns]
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
    ``reject`` 段由 ④ 的變更加入，目前不輸出。``days`` 的比率在分母 0 或當日
    ``data_insufficient`` 時為 ``null``，計數照常輸出。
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
        day_reasons = []
        if follow["invalid_role_segments"] > 0:
            day_reasons.append("invalid_role")
        if follow["unmatched"] > 0:
            day_reasons.append("unmatched")
        # ``incomplete_ratio`` 的分母含 ④ 分母，與 reject 段一起在 4c 加入。
        if missing:
            day_reasons.append("audit_missing_columns")
        result = insufficient(export_level, day_reasons)
        if result["data_insufficient"]:
            _null_ratios(follow, tier)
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
        }

    follow_sum = sum(entry["follow"]["denominator"] for entry in days.values())
    insufficient_days = [day for day, entry in days.items()
                         if entry["data_insufficient"]]
    sample = {
        "days": len(days),
        "follow_denominator_sum": follow_sum,
        "insufficient_days": insufficient_days,
        "follow_week_sufficient": (
            len(days) == 7 and follow_sum >= 20 and not insufficient_days),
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
