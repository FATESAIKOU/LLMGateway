"""C2 事件層：sidecar 事件匯出的讀入（A）、正規化（B）與事件模型（C）。

本檔只依 stdlib 與 ``lgwd.clock``；不算指標、不組報表、不碰 audit DB。
依賴方向：events → metrics → reconcile；本檔是最底層，不 import 上層。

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

#: 封帳點：事件日 D 之後第 7 日 06:00Z（契約 §7.2.4）。
SEAL_DAYS = 7
SEAL_HOUR = 6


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


def event_order(event):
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
        key = event_order(row)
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
    for event in sorted(events, key=event_order):
        chain = (event["intent_id"], event["source_id"])
        current = best.get(chain)
        value = event["ts"] if current is None or event["ts"] > current else current
        best[chain] = value
        eff[event_order(event)] = value
    return eff


def day_of(ts):
    return from_rfc3339(ts).date().isoformat()


def day_start(day):
    return _dt.datetime.combine(_dt.date.fromisoformat(day), _dt.time(0, 0, 0), tzinfo=UTC)


def seal_ts(day):
    """事件日 ``day`` 的封帳點：``day + 7 天 06:00Z``。"""
    return to_rfc3339(day_start(day) + _dt.timedelta(days=SEAL_DAYS, hours=SEAL_HOUR))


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
        attribution_day=(day_of(open_ok["ts"]) if open_ok else None),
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
        attribution_day=(day_of(open_event["ts"]) if open_event else None),
    )


def build_intents(events):
    """把去重後的事件分成意圖與生命段（回傳 ``{intent_id: Intent}``）。

    排序與狀態機只看 ``(source_id, seq)``。同一個意圖或生命段跨多個 ``source_id``
    時 ``seq`` 不可比，照重建邊界處理：不判順序、不因此判 ``incomplete``（該日本來就
    ``data_insufficient``）。
    """
    groups = collections.OrderedDict()
    for event in sorted(events, key=event_order):
        groups.setdefault(event["intent_id"], []).append(event)
    return {intent_id: _build_intent(intent_id, intent_events)
            for intent_id, intent_events in groups.items()}


def _kept_events(events, cutoff, eff):
    return [event for event in events if cutoff.keeps(eff[event_order(event)])]


def _stopped(life, cutoff, eff):
    return any(event["event"] in STOP_EVENTS
               for event in _kept_events(life.events, cutoff, eff))


def open_ok_kept(life, kept_keys):
    """該生命段的 ``open_ok`` 是否還在當日截止內（① 分母與 ``in_progress_lives`` 共用）。

    ``kept_keys`` 是該日截止後保留的事件 ``(source_id, seq)`` 集合（``day_units``
    的 ``kept_keys``、``day_segments`` 的 ``units.events`` 都是同一個集合）。
    """
    return life.open_ok is not None and event_order(life.open_ok) in kept_keys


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


def intent_values(intents):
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
      所屬意圖不是 ``incomplete``、``open_ok`` 在當日截止內仍可見、截止後尚未終局）。
    """
    cutoff = cutoff_for(day, as_of)
    values = intent_values(intents)
    by_key = {}
    for intent in values:
        for event in intent.events:
            by_key[event_order(event)] = event
    day_intents = [intent for intent in values if intent.attribution_day == day]
    day_lives = [(intent, life)
                 for intent in values
                 if intent.attribution_day is not None
                 for life in intent.lives
                 if life.attribution_day == day]
    keys = set()
    for intent in day_intents:
        keys.update(event_order(event) for event in intent.events)
    for _, life in day_lives:
        keys.update(event_order(event) for event in life.events)
    kept_keys = sorted((key for key in keys if cutoff.keeps(eff[key])))
    events = tuple(by_key[key] for key in kept_keys)
    late_after_seal = 0
    if cutoff.settlement == "final":
        late_after_seal = sum(1 for key in keys if eff[key] >= cutoff.seal_ts)
    inversions = sum(1 for event in events if event["ts"] < eff[event_order(event)])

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
        if not open_ok_kept(life, kept_keys) or _stopped(life, cutoff, eff):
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
    return sum(1 for intent in intent_values(intents) if intent.unattributable)


def used_source_ids(events):
    """事件列實際用到的 ``source_id``（排序後）。"""
    return sorted({event["source_id"] for event in events})



__all__ = [
    "C2Error", "EVENT_TYPES", "LIFE_EVENTS", "STOP_EVENTS", "TERMINAL_EVENTS",
    "SELECTABLE_ROLES", "SEAL_DAYS", "SEAL_HOUR", "normalize_ts", "read_export",
    "check_export_window", "event_order", "dedupe_events", "effective_ts",
    "day_of", "day_start", "seal_ts", "day_window", "Cutoff", "cutoff_for",
    "Life", "Intent", "build_intents", "intent_incomplete", "open_ok_kept",
    "DayUnits",
    "intent_values", "day_units", "count_unattributable", "used_source_ids",
]
