"""客戶端自動切換（#390 PR-2；openspec/changes/auto-switch design「客戶端契約」）。

open_with_fallback：resolve_role → opener(handle) → 失敗分類 → 盡力登記冷卻 →
把本輪的 subscription 加入 exclude → 再 resolve。只用標準函式庫，不改 Gateway 與 HTTP 契約。

- opener 失敗拋 `OpenFailed(agent, text)`；text 只供分類，不進 args、str、repr。
- 其他 `Exception` 視為 unknown：結果只留例外類別名稱，不讀它的訊息或 traceback，
  不登記、仍排除整把 subscription 續試。
- 只捕捉 `Exception`；`BaseException`（如 `KeyboardInterrupt`）直接往外拋。
- `Handle` 帶 env（含憑證）：repr／str 遮蔽，pickle 與 copy 拒絕。
- `FallbackResult` 不含 handle 與 env。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from lgw.cooldown import CooldownThrottler
from lgw.signals import classify

UTC = timezone.utc

#: 頂層 error 碼（design「客戶端契約」）。
ERR_EXHAUSTED = "exhausted_chain"
ERR_MAX_ATTEMPTS = "max_attempts"
ERR_POLICY = "policy_rejected"
ERR_UNREACHABLE = "unreachable"
ERR_OPENER_INVALID = "opener_invalid"

#: Gateway 409 的原始錯誤碼只接受這種形狀（小寫英文與底線），其餘不保留。
#: 用 fullmatch：`$` 會放過結尾的換行。
_GATEWAY_CODE = re.compile(r"[a-z_]{1,40}")

#: 同一個程序內共用的節流器（盡力而為；跨 process 不保證去重）。
_PROCESS_THROTTLER = CooldownThrottler()


class OpenFailed(Exception):
    """opener 的失敗。text 只供分類；args、str、repr 都不含它。"""

    def __init__(self, agent: str, text: str = ""):
        super().__init__()  # args 留空，避免 text 經由 args 外洩
        self.agent = agent
        self._text = text if isinstance(text, str) else ""

    def __str__(self) -> str:
        return "OpenFailed(agent={0!r})".format(self.agent)

    __repr__ = __str__


class Handle:
    """開員所需的資料（env 內有憑證）。repr／str 遮蔽；pickle 與 copy 一律拒絕。"""

    __slots__ = ("agent", "subscription", "model", "slot", "_env")

    def __init__(self, *, agent, subscription, model, slot, env):
        self.agent = agent
        self.subscription = subscription
        self.model = model
        self.slot = slot
        self._env = env

    @property
    def env(self) -> dict:
        return self._env

    def __repr__(self) -> str:
        return "Handle(agent={0!r}, subscription={1!r}, model={2!r}, env=<redacted>)".format(
            self.agent, self.subscription, self.model)

    __str__ = __repr__

    def __reduce_ex__(self, protocol):
        raise TypeError("Handle 含憑證，不可序列化")


@dataclass(frozen=True)
class OpenResult:
    """opener 成功的回傳；info 只能含呼叫者確認不含秘密的 JSON 值。"""

    info: dict


@dataclass(frozen=True)
class FallbackResult:
    """open_with_fallback 的結果；不含 handle 與 env。"""

    ok: bool
    error: str | None = None
    selected: dict | None = None  # 只含 slot、subscription、model、agent
    info: dict | None = None  # opener 成功時的 OpenResult.info
    attempts: int = 0  # 實際呼叫 opener 的次數
    skipped: list = field(default_factory=list)  # 最後一次 resolve 的 skipped
    until: str | None = None  # 409 透傳的 until
    gateway_error: str | None = None  # 409 的 Gateway 原始錯誤碼
    trail: tuple = ()  # 每次失敗的識別資訊、分類碼與登記狀態


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _selected_from(meta) -> dict | None:
    """從 resolve 回傳的 meta 取選中格；subscription／agent 必須是字串，model 拿不到就是 None。"""
    if not isinstance(meta, dict):
        return None
    sub, agent = meta.get("subscription"), meta.get("agent")
    if not isinstance(sub, str) or not isinstance(agent, str):
        return None
    model = meta.get("model")
    slot = meta.get("slot")
    return {
        "slot": slot if isinstance(slot, int) and not isinstance(slot, bool) else None,
        "subscription": sub,
        "model": model if isinstance(model, str) and model else None,
        "agent": agent,
    }


def _json_ok(info) -> bool:
    if not isinstance(info, dict):
        return False
    try:
        json.dumps(info)
    except (TypeError, ValueError):
        return False
    return True


def _aware_now(clock) -> datetime | None:
    """呼叫注入的時鐘；拋例外或回傳非 aware datetime 時回 None（不讓例外外洩）。"""
    try:
        moment = clock()
        if not isinstance(moment, datetime) or moment.utcoffset() is None:
            return None
    except Exception:
        return None
    return moment


def _trail_entry(attempt, at, sub, kind, cls, outcome, exc_name) -> dict:
    entry = {"attempt": attempt, "at": at, "subscription": sub, "kind": kind,
             "scope": cls.scope if cls is not None else None,
             "cooldown": None, "registered": False,
             "cooldown_error": None, "until": None, "exception": exc_name}
    if outcome is not None:
        entry["cooldown"] = outcome.status
        entry["registered"] = outcome.registered
        entry["cooldown_error"] = outcome.error_code
        entry["until"] = _iso(outcome.until)
    return entry


def open_with_fallback(client, role, task_length, opener, *, model=None, data=None,
                       exclude=None, exclude_family=None, ref=None,
                       max_attempts=8, max_ahead=timedelta(hours=24),
                       now_fn=None, throttler=None) -> FallbackResult:
    """依角色 resolve 並開員；失敗時登記冷卻、排除整把 subscription 後重選。

    無效參數（max_attempts 非正整數、max_ahead 非正 timedelta、task_length 缺）在任何
    網路呼叫前拒絕。throttler 預設是程序內共用的節流器；測試可注入新的。
    now_fn 必須回傳 aware datetime 且不拋例外，否則在任何網路呼叫前 TypeError。
    exclude 必須是 subscription 的 list（不接受 str）。
    """
    if task_length is None:
        raise TypeError("open_with_fallback 的 task_length 必填")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
        raise ValueError("max_attempts 必須是正整數")
    if not isinstance(max_ahead, timedelta) or max_ahead <= timedelta(0):
        raise ValueError("max_ahead 必須是正的 timedelta")
    if isinstance(exclude, (str, bytes)):
        raise TypeError("exclude 必須是 subscription 的 list，不可是 str")
    clock = now_fn if now_fn is not None else _utc_now
    if _aware_now(clock) is None:
        raise TypeError("now_fn 必須回傳 aware datetime，且不可拋例外")
    throttle = throttler if throttler is not None else _PROCESS_THROTTLER

    excluded = list(exclude) if exclude else []
    tried: set[str] = set()
    trail: list[dict] = []
    attempts = 0
    last_skipped: list = []

    def stop(error, *, skipped=None, until=None, gateway_error=None):
        return FallbackResult(
            ok=False, error=error, attempts=attempts,
            skipped=last_skipped if skipped is None else skipped,
            until=until, gateway_error=gateway_error, trail=tuple(trail))

    def judge(selected, failure):
        """分類並（必要時）登記冷卻，回傳 (kind, cls, exc_name, outcome)。

        failure 是 (agent, text, exc_name)：OpenFailed 時 exc_name 為 None。
        任何一步拋例外都視為 unknown：只留類別名稱，不登記。
        """
        agent, text, exc_name = failure
        kind, cls, outcome, now = "unknown", None, None, None
        if exc_name is None:
            try:
                now = clock()
                cls = classify(agent, text, now=now)
                kind = cls.kind
            except Exception as exc:
                kind, cls, exc_name = "unknown", None, type(exc).__name__
        if kind in ("exhausted", "transient"):
            try:
                # 登記的 model 一律取 resolve 選中格（Gateway 原樣 id），不用 opener／caller 的值
                outcome = throttle.register(
                    client, selected["subscription"], cls, model=selected["model"],
                    now=now, max_ahead=max_ahead)
            except Exception as exc:
                kind, cls, exc_name, outcome = "unknown", None, type(exc).__name__, None
        return kind, cls, exc_name, outcome

    while True:
        if attempts >= max_attempts:
            return stop(ERR_MAX_ATTEMPTS)

        res = client.resolve_role(role, task_length, exclude=list(excluded),
                                  exclude_family=exclude_family, model=model,
                                  data=data, ref=ref)

        if res.ok:
            meta = res.data.get("meta") if isinstance(res.data, dict) else None
            env = res.data.get("env") if isinstance(res.data, dict) else None
            selected = _selected_from(meta)
            if selected is None or not isinstance(env, dict):
                return stop(ERR_UNREACHABLE)
            skipped = meta.get("skipped")
            last_skipped = skipped if isinstance(skipped, list) else []
            sub = selected["subscription"]
            if sub in tried:
                # 服務重選已試過的 subscription：停止，避免重複開員
                return stop(ERR_EXHAUSTED)
            tried.add(sub)

            handle = Handle(agent=selected["agent"], subscription=sub,
                            model=selected["model"], slot=selected["slot"], env=env)
            attempts += 1
            at = _aware_now(clock)
            try:
                out = opener(handle)
            except OpenFailed as exc:
                failure = (exc.agent, exc._text, None)
            except Exception as exc:  # 只留類別名稱；不讀訊息、不接 traceback
                failure = (None, None, type(exc).__name__)
            else:
                if not (isinstance(out, OpenResult) and _json_ok(out.info)):
                    return stop(ERR_OPENER_INVALID)
                return FallbackResult(
                    ok=True,
                    selected=selected,
                    info=out.info,
                    attempts=attempts,
                    skipped=last_skipped,
                    trail=tuple(trail),
                )

            # 在 except 之外分類與登記，避免新例外的 __context__ 串上 opener 的失敗
            kind, cls, exc_name, outcome = judge(selected, failure)
            trail.append(_trail_entry(attempts, _iso(at), sub, kind, cls, outcome, exc_name))
            # 本輪失敗（含 unknown、model scope）一律排除整把 subscription
            excluded.append(sub)
            continue

        if res.status == 409:
            skipped = res.data.get("skipped") if isinstance(res.data, dict) else None
            until = res.data.get("until") if isinstance(res.data, dict) else None
            gateway_error = res.error if isinstance(res.error, str) and _GATEWAY_CODE.fullmatch(res.error) else None
            return stop(ERR_EXHAUSTED,
                        skipped=skipped if isinstance(skipped, list) else [],
                        until=until if isinstance(until, str) else None,
                        gateway_error=gateway_error)

        if res.status in (400, 401, 403, 404):
            return stop(ERR_POLICY)
        return stop(ERR_UNREACHABLE)


__all__ = [
    "FallbackResult",
    "Handle",
    "OpenFailed",
    "OpenResult",
    "open_with_fallback",
]
