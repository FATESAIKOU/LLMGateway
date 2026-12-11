"""Subscription registry 的服務邏輯（design 決定 6、7、8、10 與 v5 的決定 8 取代；spec subscription-registry（及拆出的 subscription-cooldown／registry-errors／resolve／resolve-env））。

- list_subscriptions()：所有 subscription 的共通 JSON，依 priority，不含 key；另帶 usage／available_again_at（#60）；
- list_usage_summary()：GET /v1/usage 的精簡一覽（usage-overview；id、kind 與 usage 的八個鍵，不含 pipes；
  另加 weekly_used_usd／weekly_used_usd_fetched_at 兩鍵，恆為 null（#443 移除金額來源後對外介面不變））；
- kind 為 local-login 的訂閱（#107）沒有憑證：部署由 kind 判定（恆已部署，不讀 key 檔）；
  list／resolve／roles 都不碰它的 key（key 檔不認得它）。
- 單筆取回（get，含 key）已於 #48 移除（不再有 get_subscription）。
- role_candidates(role, agent, data)：角色的候選投影（#100；spec role-allocation）。照政策
  roles.<role>.order 篩 agents 與 privacy（不低於 data 與 floor 取較嚴者），回
  {schema, role, data, agent, candidates}；每筆 {id, provider, rank, privacy, available,
  cooldown, model_cooldowns}，不含 key／usage／available_again_at、不觸發取用量。
  冷卻、用量與 available 不影響成員與順序（Gateway 不代選）。
- resolve(agent, provider[, model, subscription, exclude, data])：照政策選把後回
  {schema, env_schema, meta, env}（meta 含 cooldown／model_cooldowns，是提示；不含
  available／available_again_at，帶 usage；另帶 data＝請求值原樣、沒給時 null；env
  依 agent 組成）。資料等級只有呼叫方宣告了（data 有給）才參與，缺省完全不過濾
  （#102；第二層：宣告了就在發憑證的邊界擋）。
  選把集中在這裡（design 決定 3）：純規則在 _pick（釘住先限縮成那把 → provider＋
  agent → privacy 不低於 data → allow 涵蓋／能推導模型 → exclude），resolve 再接
  已部署 → priority→id；**冷卻不參與選把**（不排除、也不是排序鍵），隱私也不參與
  排序；錯誤 precedence＝輸入形狀 400 → 查無 404 → 政策 403／no_model → 候選狀態 409。
  每次成功 resolve 記一筆只追加的稽核（provider／model 是中介資料；不記 data；
  principal 是已驗證的節點身分，未驗證為 null——#222 D3b）。
- register_cooldown(id, body)：登錄冷卻，body {"until": RFC 3339 UTC[, "model": 模型 id]}
  （過去或超過上限拒絕；同一筆重複登錄取較晚的 until；到時自動解除）。有 model 時只
  冷卻那個模型，沒有（或 null）時冷卻整把；整把與模型兩層各自獨立、互不刪除。
- 登錄冷卻也記一筆只追加的稽核。（get 已於 #48 移除；歷史上 action='get' 的列留在 audit 裡，不刪、不遷移。）
- 所有時刻經注入的 Clock；對外是 RFC 3339 UTC。
- 環境變數的組成在 providers.build_env（design 決定 2）；這裡只選把與聚合回覆。

HTTP 層把 ApiError 轉成狀態碼與 JSON；這裡不碰 HTTP。
"""

from __future__ import annotations

import datetime as _dt
import fnmatch
import logging

from .clock import Clock, from_rfc3339, to_rfc3339
from .errors import (
    ApiError,
    agent_not_allowed,
    bad_request,
    invalid_until,
    model_not_allowed,
    no_candidate,
    no_model,
    not_deployed,
    not_found,
    privacy_not_allowed,
    roles_unavailable,
    unknown_family,
    unknown_role,
    until_out_of_range,
)
from .keys import KeyStore
from .policy import AGENTS, PRIVACY_LEVELS, ROLES, SELECTABLE_ROLES, Policy, SubscriptionPolicy
from .providers import CredentialProvider, provider_for
from .store import Store
from .usage import UsageService, available_again_at, internal_usage, exhausted_until

_LOG = logging.getLogger("lgwd.registry")

SCHEMA_VERSION = 1

# #471：exclude_family 的「已知 family」＝目前輪換表所有格的 family ∪ 這份固定清單。
# 固定清單存在的原因：作者常是 Claude 模型線（PMO 以 claude-opus 開審查者時要排除自己的家族），
# 而輪換表不一定有該線的格；排除一個表內沒有的家族只是 no-op，不該被 400 擋掉。
# 何時要加名字：新的模型線進輪換表、或常被當作者家族使用時（同步更新 docs/model-rotation.md）。
KNOWN_MODEL_FAMILIES_EXTRA = frozenset({"claude-haiku", "claude-sonnet", "claude-opus", "claude-fable"})

# resolve 回覆形狀的版本（與 list 的 SCHEMA_VERSION 各自獨立；design 決定 1）：
# 不相容變更（移除／改名／改語意）才 bump；只新增 meta 欄位不 bump（消費端忽略新欄位）。
RESOLVE_SCHEMA_VERSION = 1

# env 組成（鍵集與鍵的語意）的版本（design 決定 1、2）：新增／移除 env 鍵或改變
# 鍵的語意時 MUST bump；同一個 env_schema 內不改變鍵集。
ENV_SCHEMA_VERSION = 1

# GET /v1/usage 每筆取 usage 的哪些鍵（spec usage-reporting；不含 pipes）。
USAGE_SUMMARY_KEYS = ("status", "source", "fetched_at", "stale", "reason", "note",
                      "session", "weekly")

# 登錄冷卻的 model 長度上限（Unicode 字元數；design 決定 1）：allow 是 ["*"] 的
# 把什麼字串都收，過期列又不刪，所以把誤送或亂送的長字串擋在寫入之前。
_MODEL_MAX_CHARS = 200

# 可用性讀取投影（#419 批 1；design C-1～C-3；#441 加 usage 耗盡 C-9）：
# 非 manual 快照的有效窗口為閉區間 [now-3600s, now+60s]；Zen manual 不因時間失效。
_AVAILABILITY_PAST = _dt.timedelta(seconds=3600)
_AVAILABILITY_FUTURE = _dt.timedelta(seconds=60)
# 無 until 的真實失敗 false 最多保持這麼久，之後才轉冷卻推算（C-2；單一常數可調）。
STALE_FALSE_MAX_AGE = 86400
# 舊 checker／socket 的特殊列不再外露；遇到就當作沒有有效快照。
_LEGACY_SPECIAL_REASONS = frozenset({"not_checked", "disabled", "stale"})
# 對外唯一的 reason 白名單（真實失敗）；其他字串一律投影為 unknown。
_FAILURE_REASONS = frozenset({
    "auth", "network", "timeout", "parse", "rate_limit", "upstream_error", "unknown",
})


def _has_wildcard(pattern: str) -> bool:
    """樣式含 fnmatch 的萬用字元（*、?、[；任何位置的 [ 都算）即不可推導。"""
    return any(ch in pattern for ch in ("*", "?", "["))


def _covered(patterns: tuple[str, ...], model: str) -> bool:
    """model 被任一 allow 樣式涵蓋（與政策 loader 同一個 fnmatch）。

    fnmatch 的 `*` 會匹配 `/` 等副作用與分開控制做法見 docs/deploy.md 5.8。
    """
    return any(fnmatch.fnmatchcase(model, pattern) for pattern in patterns)


def _recovery_fields(until: str | None, relaxed: list[str]) -> dict:
    """409 的加性恢復欄位：``available_again_at`` 與頂層 ``until`` 同值；``until_if_unexcluded``
    只在有放寬後的時刻時給。沒有 ``until`` 時兩者都省略（頂層 ``until`` 由呼叫端照舊給）。"""
    if until is None:
        return {}
    fields = {'available_again_at': until}
    if relaxed:
        fields['until_if_unexcluded'] = min(relaxed)
    return fields


def _stricter_privacy(left: str, right: str) -> str:
    """兩個隱私等級取較嚴者（public < general < real；spec role-allocation）。"""
    return left if PRIVACY_LEVELS.index(left) >= PRIVACY_LEVELS.index(right) else right


def _derive_model(sub: SubscriptionPolicy, kind: str) -> tuple[bool, str | None]:
    """model 省略時能不能從該把推導，以及推導出的值（design 決定 4）。

    default 非 null 用 default；claude-subscription 恒算能推導（default null 時用
    agent 自己的預設、合法 200）；其他 kind 用 allow 第一個不含萬用字元的項。
    (False, None)＝推不出，步驟 4 據此回 400 no_model。
    """
    if sub.models_default is not None:
        return True, sub.models_default
    if kind == "claude-subscription":
        return True, None
    for pattern in sub.models_allow:
        if not _has_wildcard(pattern):
            return True, pattern
    return False, None


class RegistryService:
    def __init__(
        self,
        db_path: str,
        policy: Policy,
        keys: KeyStore,
        clock: Clock,
        usage: UsageService | None = None,
        *, roles_provider=None, roster_provider=None,
    ):
        self._roles_provider = roles_provider
        self._roster_provider = roster_provider
        self._store = Store(db_path)
        self._policy = policy
        self._keys = keys
        self._clock = clock
        # 沒注入＝沒有任何取用量實作（所有 subscription 都是 not_applicable）；
        # 真正的取用量由 main.Gateway 組裝後注入（#60）。
        self._usage = usage if usage is not None else UsageService(clock)

    def close(self) -> None:
        self._store.close()

    # --- 介面 ---
    def availability(self) -> dict:
        """唯讀的二元可用性投影（#419 批 1；spec usage-query；#441 加 usage 耗盡）。

        只讀快照、冷卻與既有 usage 快取，不觸發上游；`availability_enabled` 為 false
        的管不輸出。有效快照（C-1）優先，
        其次過期真實失敗 false（C-2b），其餘依未到期的整管／模型／snapshot 冷卻
        推算（C-2c）。任何列若有 usage 耗盡窗口（C-9：remaining_percent ≤ 0 且
        resets_at 在未來）→ `available=false`（有效 manual 列除外，與 C-3 一致）；
        無有效快照時該列 `source="usage"`，否則沿用快照的 source。`cooldown_until`
        一律輸出未到期的整管／模型／snapshot／耗盡時間的最大值（有效 manual 列除外）。
        usage 讀不到或 status 不是 ok 不降級（fail-open）。
        """
        now = self._clock.now()
        items = []
        with self._store.txn() as cur:
            for sub in self._policy.in_priority_order():
                if not sub.availability_enabled:
                    continue
                row = cur.execute(
                    "SELECT * FROM availability_snapshots WHERE subscription = ?", (sub.name,)
                ).fetchone()
                usage = self._cached_usage(sub.name, now)
                items.append(self._availability_item(cur, sub.name, row, now, usage))
        return {"schema": 1, "items": items}

    def _cached_usage(self, subscription: str, now: _dt.datetime) -> dict | None:
        """可用性投影用的 usage（#441）：只讀快取、不觸發取用量；讀不到回 None。

        沒有取用量實作（not_applicable）也會回一個 usage 物件，`exhausted_until`
        對它不是 ok 一律回 None，所以這裡不需要分辨。任何例外都當作沒有資料
        （fail-open：不降級），只記型別名。
        """
        try:
            return self._usage.cached_usage(subscription, now)
        except Exception as exc:
            _LOG.warning("usage unavailable for %s: %s", subscription, type(exc).__name__)
            return None

    def _availability_item(self, cur, name: str, row, now: _dt.datetime,
                           usage: dict | None = None) -> dict:
        """單一管的可用性投影（C-1～C-3、C-9）；同一交易內讀快照與整管冷卻。"""
        manual = row is not None and row["source"] == "manual"
        exhausted = exhausted_until(usage, now) if usage is not None else None
        whole = self._cooldown(cur, name, now)
        whole_until = from_rfc3339(whole["until"]) if whole else None
        model_untils = [
            from_rfc3339(v["until"])
            for v in self._model_cooldowns(cur, name, now).values()
        ]
        snapshot_until = None
        raw_snapshot_until = row["cooldown_until"] if row is not None else None
        if raw_snapshot_until is not None:
            try:
                parsed = from_rfc3339(raw_snapshot_until)
            except (ValueError, TypeError, AttributeError):
                parsed = None
            if parsed is not None and parsed > now:
                snapshot_until = parsed
        checked = None
        if row is not None:
            try:
                checked = from_rfc3339(row["checked_at"])
            except (ValueError, TypeError, AttributeError):
                checked = None
        row_reason = row["reason"] if row is not None else None
        # 真實失敗＝false 且 reason 不是舊的特殊列（not_checked／disabled／stale）。
        real_failure = row is not None and not bool(row["available"]) \
            and row_reason is not None and row_reason not in _LEGACY_SPECIAL_REASONS
        in_window = checked is not None and (
            now - _AVAILABILITY_PAST <= checked <= now + _AVAILABILITY_FUTURE)
        valid = row is not None and row_reason not in _LEGACY_SPECIAL_REASONS \
            and (manual or in_window)
        zen_manual = manual and valid

        if valid:
            available = bool(row["available"])
            reason = None
            if not available and row_reason is not None:
                reason = row_reason if row_reason in _FAILURE_REASONS else "unknown"
            # C-3：有效非 manual true 遇未到期整管冷卻時投影 false（不讀 audit；模型冷卻不觸發）。
            if not manual and available and whole_until is not None:
                available = False
            # C-9：usage 耗盡（remaining_percent ≤ 0、resets_at 在未來）一律 false，
            # 有效探測成功也一樣；source／checked_at 仍取快照原值。
            # 有效 manual 列除外（與 C-3 一致：手動控制的列不被 usage 降級，#445）。
            if exhausted is not None and not manual:
                available = False
            item = {
                "id": name,
                "available": available,
                "checked_at": row["checked_at"],
                "source": row["source"],
            }
            if reason is not None:
                item["reason"] = reason
        elif real_failure and checked is not None and checked < now - _AVAILABILITY_PAST:
            # C-2b：過期真實失敗 false 保持 false，直到上限到期（無 until 用 24 小時）。
            if row["cooldown_until"] is None:
                keep = checked + _dt.timedelta(seconds=STALE_FALSE_MAX_AGE) > now
            else:
                keep = snapshot_until is not None or whole_until is not None
            if keep:
                item = {
                    "id": name,
                    "available": False,
                    "checked_at": row["checked_at"],
                    "source": row["source"],
                    "reason": row_reason if row_reason in _FAILURE_REASONS else "unknown",
                }
            else:
                item = self._availability_projection(name, whole_until, snapshot_until, exhausted)
        else:
            # C-2c：無有效快照（含過期 true、壞時間、舊特殊列、超過上限的無 until false）。
            item = self._availability_projection(name, whole_until, snapshot_until, exhausted)
        if not zen_manual:
            times = list(model_untils)
            if whole_until is not None:
                times.append(whole_until)
            if snapshot_until is not None:
                times.append(snapshot_until)
            if exhausted is not None:
                times.append(exhausted)
            if times:
                item["cooldown_until"] = to_rfc3339(max(times))
        # 有效 manual 列（含 Zen manual）不輸出 cooldown_until（C-3），耗盡也不加成。
        return item

    @staticmethod
    def _availability_projection(name: str, whole_until, snapshot_until,
                                exhausted=None) -> dict:
        """C-2c／C-9：無有效快照時依未到期的整管／snapshot 冷卻與 usage 耗盡推算。

        模型冷卻不翻 false。耗盡窗口存在時 `source="usage"`（不是 cooldown 推算），
        `checked_at=null`。
        """
        if exhausted is not None:
            return {
                "id": name,
                "available": False,
                "checked_at": None,
                "source": "usage",
            }
        return {
            "id": name,
            "available": whole_until is None and snapshot_until is None,
            "checked_at": None,
            "source": "cooldown",
        }

    def list_subscriptions(self) -> dict:
        """GET /v1/subscriptions：{schema, subscriptions:[…]}，依 priority，不含 key。"""
        now = self._clock.now()
        with self._store.txn() as cur:
            subs = [
                self._item(cur, sub.name, now)
                for sub in self._policy.in_priority_order()
            ]
        # 用量欄位在交易外合入（只讀快取與觸發判斷，不做 I/O；壞了只影響該筆的 usage）。
        # _item 只回共通欄位；usage／available_again_at 由這裡在交易外合入（list 專屬）。
        for item in subs:
            usage, again = self._usage_fields(item, now)
            item["available_again_at"] = again
            item["usage"] = usage
        return {"schema": SCHEMA_VERSION, "subscriptions": subs}

    def list_usage_summary(self) -> dict:
        """GET /v1/usage：用量一覽（spec usage-reporting「用量一覽（GET /v1/usage）」；C-5、C-6、C-9）。

        每筆取 id、kind、usage 的八個欄位（不含 pipes），再加 weekly_used_usd 兩鍵（恆 null；共十二鍵）。
        usage 經 _usage_fields 組裝，與 list 同一條路徑，所以同一快取狀態下逐值相等；
        順序依 priority；冷卻只為了 _usage_fields 算 available_again_at，那個值在這裡丟掉。
        """
        now = self._clock.now()
        with self._store.txn() as cur:
            rows = [
                (sub.name, self._cooldown(cur, sub.name, now))
                for sub in self._policy.in_priority_order()
            ]
        subs = []
        for name, cooldown in rows:
            usage, _ = self._usage_fields({"id": name, "cooldown": cooldown}, now)
            usd = {"weekly_used_usd": None, "weekly_used_usd_fetched_at": None}
            subs.append({
                "id": name,
                "kind": provider_for(name).kind,
                **{key: usage[key] for key in USAGE_SUMMARY_KEYS},
                **usd,
            })
        return {"schema": SCHEMA_VERSION, "subscriptions": subs}

    def role_candidates(self, role: str, agent: str | None,
                        data: str | None = None) -> dict:
        """GET /v1/roles/{role}：角色的候選投影（spec role-allocation）。

        生效等級＝data（缺省 real，最嚴）與該角色 floor 取較嚴者；candidates 依
        roles.<role>.order，只含 agents 含 agent 且 privacy 不低於生效等級的訂閱，
        rank 為篩選後的 1..n。冷卻、用量與 available 不影響成員與順序（Gateway 不代選）。

        驗證 precedence 同 resolve：輸入形狀 400（缺 agent／未知 agent／未知 data）
        → 查無 404（角色不在五個之內，或不在政策檔的 roles 段）。不含 key、usage、
        available_again_at，也不觸發取用量。
        """
        if not isinstance(agent, str) or not agent:
            raise bad_request(missing=["agent"])
        if agent not in AGENTS:
            raise bad_request()
        if data is not None and data not in PRIVACY_LEVELS:
            raise bad_request()
        role_policy = self._policy.roles.get(role)
        if role not in ROLES or role_policy is None:
            raise not_found()
        level = _stricter_privacy(data or "real", role_policy.floor)

        now = self._clock.now()
        candidates = []
        with self._store.txn() as cur:
            for name in role_policy.order:
                sub = self._policy.subscriptions[name]
                if agent not in sub.agents:
                    continue
                if PRIVACY_LEVELS.index(sub.privacy) < PRIVACY_LEVELS.index(level):
                    # privacy 低於生效等級：篩掉，不降級（floor 也不會被請求放寬）
                    continue
                cooldown = self._cooldown(cur, name, now)
                candidates.append({
                    "id": name,
                    "provider": provider_for(name).provider,
                    "rank": len(candidates) + 1,
                    "privacy": sub.privacy,
                    "available": self._deployed(name) and cooldown is None,
                    "cooldown": cooldown,
                    "model_cooldowns": self._model_cooldowns(cur, name, now),
                })
        return {
            "schema": SCHEMA_VERSION,
            "role": role,
            "data": level,
            "agent": agent,
            "candidates": candidates,
        }

    def roster_list(self) -> dict:
        """GET /v1/roster：整份角色名冊（C-13）。

        順序沿名冊檔陣列；每筆只有 ``role``、``single``、``default_harness``、
        ``harness_required`` 四個白名單欄位，不回 ``name`` 或原始 JSON 的其他內容。
        沒有有效名冊快照回 503 ``roles_unavailable``；不受輪換表是否存在影響。
        """
        roster = self._roster_provider() if self._roster_provider is not None else None
        if roster is None:
            raise roles_unavailable()
        return {"schema": SCHEMA_VERSION,
                "roles": [item.as_dict() for item in roster.roles]}

    def roster_item(self, role: str) -> dict:
        """GET /v1/roster/{role}：單一角色（C-8、C-9）。

        先判快照（沒有就 503 ``roles_unavailable``），再精確、區分大小寫查角色；
        有快照但查無角色才回 404 ``unknown_role``。
        """
        roster = self._roster_provider() if self._roster_provider is not None else None
        if roster is None:
            raise roles_unavailable()
        item = roster.find(role)
        if item is None:
            raise unknown_role()
        return item.as_dict()

    def rotation(self) -> dict:
        """GET /v1/rotation：選模實際使用的完整輪換表快照（C-14）。

        唯一來源是 ``resolve?role=`` 使用的同一個 ``RoleTable``（``roles_provider``），
        不重讀原始 keys／私庫、不重新選格、不按候選或呼叫者篩選。角色鍵按
        ``SELECTABLE_ROLES`` 順序序列化，每個 slot 保持快照順序並明列八個欄位
        （``short_only``／``unscored`` 缺省為 false）。沒有有效表回 503
        ``roles_unavailable``。
        """
        table = self._roles_provider() if self._roles_provider is not None else None
        if table is None:
            raise roles_unavailable()
        roles = {}
        for role in SELECTABLE_ROLES:
            slots = table.roles.get(role, ())
            roles[role] = [
                {
                    "agent": slot.agent,
                    "subscription": slot.subscription,
                    "model": slot.model,
                    "effort": slot.effort,
                    "tier": slot.tier,
                    "family": slot.family,
                    "short_only": slot.short_only,
                    "unscored": slot.unscored,
                }
                for slot in slots
            ]
        return {"schema": SCHEMA_VERSION, "roles": roles}

    def resolve(
        self,
        agent: str | None,
        provider: str | None,
        model: str | None = None,
        subscription: str | None = None,
        exclude: str | None = None,
        data: str | None = None,
        *,
        principal: str | None = None,
    ) -> dict:
        """GET /v1/resolve：選把後回 {schema, env_schema, meta, env}。

        subscription 是釘住（有給時只看該把，不代換另一把）；exclude 是逗號分隔的
        id 清單（不在政策檔的 id 忽略），只在沒有釘住時套用。錯誤照 design 決定 3
        的步驟與 precedence 斷在最前面的一層。成功才記一筆 resolve 稽核。

        ``principal`` 只能以關鍵字傳入（C-913）：只放**已驗證**的節點身分（C-911），
        HTTP 層只在驗章 PASS 且授權通過時傳；其他呼叫方（測試、未經 HTTP 的用法）
        不傳就是 None，稽核該欄為 null。它不影響選把、也不進回覆。

        data 是選填的資料等級宣告（#102）：不在三個等級之內是形狀錯 400；有給時
        候選限於 privacy 不低於它，一個都不剩回 403 privacy_not_allowed（步驟 3.5，
        先於 exclude 的 409 與 key 未部署的 409）。data 沒給＝完全不看 privacy（行為
        與這個參數加入前相同）；它不參與 priority／id 排序，也沒有 role 的 floor。

        冷卻只是提示：不參與候選，也不參與排序（design 決定 2）；選中的那把的
        cooldown／model_cooldowns 只在 meta 裡附上（design 決定 3）。
        """
        # 形狀驗證與步驟 1～5（純規則）在 _pick；這裡只做 key、挑選、附資訊與回覆。
        candidates = self._pick(agent, provider, model, subscription, exclude, data)

        # 步驟 6：key 未部署的候選排除；全部未部署 → 409。
        # kind 為 local-login 的訂閱恆算已部署，這裡 MUST NOT 讀它的 key（key 檔不認得
        # 它，讀了會丟 KeyFileError）；它的 key 欄位留 None，build_env 照樣回 {}。
        # 每把只在這裡讀一次 key（None＝未部署），後面沿用同一份值：deployed() 與
        # keys.get() 分兩次讀的話，中間換檔會讓 200 帶 null 憑證（TOCTOU）。
        candidates = [
            (sub, info, value,
             None if info.kind == "local-login" else self._keys.get(sub.name))
            for sub, info, value in candidates
        ]
        candidates = [item for item in candidates
                      if item[3] is not None or item[1].kind == "local-login"]
        if not candidates:
            raise not_deployed()

        with self._store.txn() as cur:
            now = self._clock.now()
            # 步驟 7：priority 最小；同分按 id。冷卻不參與（不是排序鍵）。
            selected, provider_info, model_value, key = min(
                candidates, key=lambda item: (item[0].priority, item[0].name))
            # 冷卻資訊只在回覆裡（提示）：選中的那一把的整把與各模型。
            cooldown = self._cooldown(cur, selected.name, now)
            model_cooldowns = self._model_cooldowns(cur, selected.name, now)
            # env 依（provider、kind、agent）組成（providers.build_env）；
            # key 是步驟 6 讀到的那份（非 null）。env 的憑證值只在這裡出現。
            env = provider_info.build_env(agent, key, model_value)
            self._store.audit_add(
                cur, to_rfc3339(now), selected.name, "resolve",
                agent=agent, provider=provider_info.provider, model=model_value,
                principal=principal,
            )

        meta = {
            "subscription": selected.name,
            "provider": provider_info.provider,
            "kind": provider_info.kind,
            "agent": agent,
            "model": model_value,
            "models": {
                "allow": list(selected.models_allow),
                "default": selected.models_default,
            },
            "endpoint": provider_info.endpoint,
            "priority": selected.priority,
            "data": data,
            "cooldown": cooldown,
            "model_cooldowns": model_cooldowns,
            "usage": self._safe_usage(selected.name),
        }
        return {
            "schema": RESOLVE_SCHEMA_VERSION,
            "env_schema": ENV_SCHEMA_VERSION,
            "meta": meta,
            "env": env,
        }

    def resolve_role(self, params, *, principal=None, authz=None):
        role = params["role"]
        if role in ("PM", "PMO"):
            raise ApiError(400, "role_not_selectable")
        table = self._roles_provider() if self._roles_provider is not None else None
        if table is None:
            raise ApiError(503, "roles_unavailable")
        # #471：exclude_family 的名字必須是輪換表任何格的 family（不是 provider 名）；未知名不無聲忽略
        known_families = {slot.family for slots in table.roles.values() for slot in slots} | KNOWN_MODEL_FAMILIES_EXTRA
        if any(name not in known_families for name in params.get("exclude_family", [])):
            raise unknown_family(known_families)
        if role not in ROLES or role not in table.roles:
            raise not_found()
        slots = table.roles[role]
        model = params.get("model")
        if model is not None and not any(s.model == model for s in slots):
            raise model_not_allowed()
        level = _stricter_privacy(params.get("data") or "real", self._policy.roles[role].floor)
        if not any((model is None or s.model == model) and PRIVACY_LEVELS.index(self._policy.subscriptions[s.subscription].privacy) >= PRIVACY_LEVELS.index(level) for s in slots):
            raise privacy_not_allowed()
        now = self._clock.now()
        skipped = []
        selected = None
        def evaluate(cur, n, slot):
            sub = self._policy.subscriptions[slot.subscription]
            cd = self._cooldown(cur, sub.name, now)
            mcds = self._model_cooldowns(cur, sub.name, now)
            mcd = mcds.get(slot.model)
            usage = self._safe_usage(sub.name, now)
            times = [from_rfc3339(x["until"]) for x in (cd, mcd) if x]
            ut = exhausted_until(usage, now)
            if ut is not None:
                times.append(ut)
            lift = to_rfc3339(max(times)) if times else None
            deployed = self._deployed(sub.name)
            checks = ((model is not None and slot.model != model, "model_mismatch"),
                      (PRIVACY_LEVELS.index(sub.privacy) < PRIVACY_LEVELS.index(level), "privacy_not_allowed"),
                      (slot.short_only and params["task_length"] == "long", "short_only"),
                      (sub.name in params.get("exclude", []), "excluded"),
                      (slot.family in params.get("exclude_family", []), "excluded_family"),
                      (not deployed, "not_deployed"), (bool(cd), "subscription_cooling"),
                      (bool(mcd), "model_cooling"), (ut is not None, "usage_exhausted"))
            reason = next((reason for cond, reason in checks if cond), None)
            record = {"slot": n, "subscription": sub.name, "model": slot.model, "reason": reason, "until": lift}
            return record, (n, slot, sub, cd, mcds, usage)

        with self._store.txn() as cur:
            for n, slot in enumerate(slots, 1):
                record, candidate = evaluate(cur, n, slot)
                if record["reason"] is None:
                    selected = candidate
                    break
                skipped.append(record)
        if selected is None:
            cooling = [x for x in skipped if x['reason'] in ('subscription_cooling', 'model_cooling', 'usage_exhausted')]
            excluded = [x for x in skipped if x['reason'] in ('short_only', 'excluded', 'excluded_family') and x['until']]
            # 放寬 exclude／exclude_family 後最早有格的時刻：冷卻類格，加上被排除、本身在冷卻且已部署的格
            # （excluded 格的 until 已含冷卻／耗盡時刻；未部署的格放寬後仍不會被選）
            relaxed = [x['until'] for x in skipped if x['until'] and (
                x['reason'] in ('subscription_cooling', 'model_cooling', 'usage_exhausted')
                or (x['reason'] in ('excluded', 'excluded_family') and self._deployed(x['subscription'])))]
            if cooling:
                raise ApiError(409, 'cooling', until=min(x['until'] for x in cooling), skipped=skipped,
                               **_recovery_fields(min(x['until'] for x in cooling), relaxed))
            if any(x['reason'] == 'not_deployed' for x in skipped):
                raise ApiError(409, 'not_deployed', skipped=skipped)
            until = min((x['until'] for x in excluded), default=None)
            raise ApiError(409, 'no_candidate', until=until, skipped=skipped, **_recovery_fields(until, relaxed))
        n, slot, sub, cd, mcds, usage = selected
        if authz is not None:
            authz(slot.agent)
        info = provider_for(sub.name)
        key = None if info.kind == 'local-login' else self._keys.get(sub.name)
        if key is None and info.kind != 'local-login':
            skipped.append({'slot': n, 'subscription': sub.name, 'model': slot.model, 'reason': 'not_deployed', 'until': None})
            with self._store.txn() as cur:
                for index, remaining in enumerate(slots[n:], n + 1):
                    record, _ = evaluate(cur, index, remaining)
                    skipped.append(record)
            raise ApiError(409, 'not_deployed', skipped=skipped)
        env = info.build_env(slot.agent, key, slot.model)
        with self._store.txn() as cur:
            self._store.audit_role(cur, to_rfc3339(now), sub.name, slot, n, info.provider,
                                   principal, params, level, table.table_sha, skipped)
        meta = {'subscription': sub.name, 'provider': info.provider, 'kind': info.kind,
                'agent': slot.agent, 'model': slot.model, 'models': {'allow': list(sub.models_allow), 'default': sub.models_default},
                'endpoint': info.endpoint, 'priority': sub.priority, 'data': params.get('data'),
                'cooldown': cd, 'model_cooldowns': mcds, 'usage': usage, 'role': role, 'slot': n,
                'effort': slot.effort, 'tier': slot.tier, 'family': slot.family,
                'short_only': slot.short_only, 'unscored': slot.unscored, 'data_effective': level,
                'task_length': params['task_length'], 'table_sha': table.table_sha, 'skipped': skipped}
        return {'schema': RESOLVE_SCHEMA_VERSION, 'env_schema': ENV_SCHEMA_VERSION, 'meta': meta, 'env': env}

    def register_cooldown(self, subscription: str, body: dict, *,
                          principal: str | None = None) -> None:
        """POST /v1/subscriptions/{id}/cooldown {until[, model]}：成功為 None（HTTP 204）。

        未知欄位忽略；同一筆重複登錄取較晚的 until。有 model（且不是 null）時只冷卻
        那個模型；沒有或 null 時冷卻整把；兩層各自獨立、互不刪除。驗證順序照舊：
        未知 id 404 → 缺 until 400 → until 格式／範圍 400 → model 400。

        ``principal`` 只能以關鍵字傳入（C-913）；語意與 ``resolve`` 相同（C-911）：
        只在驗章 PASS 且授權通過時由 HTTP 層傳入，否則為 None（稽核該欄 null）。
        """
        if subscription not in self._policy.subscriptions:
            raise not_found()
        if "until" not in body:
            raise bad_request(missing=["until"])
        now = self._clock.now()
        until = self._cooldown_until(body["until"], now)
        model = self._cooldown_model(
            self._policy.subscriptions[subscription], body.get("model"))
        stamp = to_rfc3339(now)
        with self._store.txn() as cur:
            if model is None:
                prev = self._store.cooldown_get(cur, subscription)
                effective = until
                if prev is not None and from_rfc3339(prev["until"]) > until:
                    effective = from_rfc3339(prev["until"])
                self._store.cooldown_set(cur, subscription, to_rfc3339(effective))
            else:
                prev = self._store.cooldown_get_model(cur, subscription, model)
                effective = until
                if prev is not None and from_rfc3339(prev["until"]) > until:
                    effective = from_rfc3339(prev["until"])
                self._store.cooldown_set_model(
                    cur, subscription, model, to_rfc3339(effective))
            self._store.audit_add(
                cur, stamp, subscription, "cooldown",
                until=to_rfc3339(effective), model=model, principal=principal,
            )
            cur.execute("UPDATE audit SET cooldown_mode = ?, prev_until = ? WHERE seq = last_insert_rowid()", ("extend", prev["until"] if prev is not None and from_rfc3339(prev["until"]) > now else None))

    def _cooldown_model(self, sub: SubscriptionPolicy, model) -> str | None:
        """驗登錄冷卻的選填 model；回有效的模型 id，或 None（沒給／null＝整把）。

        有給（而且不是 null）就必須是供應商自己的模型 id：非空字串、≤200 字元、不帶
        `<agent>/` 前綴（allow 的 `*` 會匹配 `/`，只靠 allow 擋不到）、不含 fnmatch
        萬用字元、且被該把的 models.allow 涵蓋。任何一件不成立都是 400 bad_request
        （不是 403 model_not_allowed）；不正規化（不去前綴、不改大小寫）。
        """
        if model is None:
            return None
        if not isinstance(model, str) or not model:
            raise bad_request()
        if len(model) > _MODEL_MAX_CHARS:
            raise bad_request()
        if any(model.startswith(agent + "/") for agent in AGENTS):
            raise bad_request()
        if _has_wildcard(model):
            raise bad_request()
        if not _covered(sub.models_allow, model):
            raise bad_request()
        return model

    def _cooldown_until(self, until, now: _dt.datetime) -> _dt.datetime:
        """驗 until 並回 UTC datetime；型別／格式不對丟 invalid_until，過去或超過上限丟 until_out_of_range。"""
        if not isinstance(until, str):
            raise invalid_until()
        try:
            moment = from_rfc3339(until)
        except ValueError:
            raise invalid_until() from None
        if moment < now:
            raise until_out_of_range()
        max_ahead = _dt.timedelta(seconds=self._policy.until_max_ahead_seconds)
        if moment > now + max_ahead:
            raise until_out_of_range()
        return moment

    # --- 內部 ---
    def _is_local_login(self, subscription: str) -> bool:
        """沒有憑證的訂閱（kind local-login）：部署由 kind 判定，MUST NOT 讀 key 檔。"""
        return provider_for(subscription).kind == "local-login"

    def _deployed(self, subscription: str) -> bool:
        """該把是否已部署：local-login 恆為已部署，其餘照 keys.deployed（#107）。"""
        if self._is_local_login(subscription):
            return True
        return self._keys.deployed(subscription)

    def _safe_usage(self, subscription: str, now: _dt.datetime | None = None) -> dict:
        """usage 的唯一組裝點，list 與 resolve meta 共用：任何錯誤都回 unknown／internal，不拖累回覆（#60）。"""
        try:
            return self._usage.usage_for(subscription, now)
        except Exception as exc:
            _LOG.warning("usage unavailable for %s: %s", subscription, type(exc).__name__)
            return internal_usage(self._source_of(subscription))

    def _source_of(self, subscription: str) -> str | None:
        try:
            return self._usage.source_of(subscription)
        except Exception:
            return None

    def _usage_fields(self, item: dict, now: _dt.datetime) -> tuple[dict, str | None]:
        """list 用：回 (usage, available_again_at)。usage 經 _safe_usage：usage_for 拋例外時回 internal_usage，之後仍依冷卻時間算 available_again_at；其餘步驟拋例外時整筆回 internal＋null。"""
        try:
            usage = self._safe_usage(item["id"], now)
            cooldown = item["cooldown"]
            until = from_rfc3339(cooldown["until"]) if cooldown else None
            return usage, available_again_at(usage, until, now, self._deployed(item["id"]))
        except Exception as exc:
            _LOG.warning("usage unavailable for %s: %s", item["id"], type(exc).__name__)
            return internal_usage(self._source_of(item["id"])), None

    def _pick(
        self,
        agent: str | None,
        provider: str | None,
        model: str | None,
        subscription: str | None,
        exclude: str | None,
        data: str | None = None,
    ) -> list[tuple[SubscriptionPolicy, CredentialProvider, str | None]]:
        """形狀驗證與步驟 1～5（純規則）：回候選 [(sub, provider_info, model)]。

        不碰 keys／DB；每個候選的 provider_info 只解析一次。錯誤照 design 決定 3
        的步驟與 precedence：400 → 404 → 403／no_model → 409 no_candidate。
        """
        # 形狀驗證（400 先於 404；訊息固定字串、不回顯請求值）。
        missing = [
            name for name, value in (("agent", agent), ("provider", provider))
            if not value
        ]
        if missing:
            raise bad_request(missing=missing)
        if agent not in AGENTS:
            raise bad_request()
        if data is not None and data not in PRIVACY_LEVELS:
            # 與 roles 同一條規則：#102 起 data 有給但不在等級表內是形狀錯，不是 403。
            raise bad_request()
        if subscription is not None and exclude:
            # 釘住與排除是兩個互斥的意圖；此檢查先於 id 存在與 provider 一致。
            raise bad_request()

        if subscription is not None:
            # 步驟 1：釘住＝候選先限縮為這一把；後續每一步只在這一把上判斷。
            sub = self._policy.subscriptions.get(subscription)
            if sub is None:
                raise not_found()
            provider_info = provider_for(subscription)
            if provider_info.provider != provider:
                raise bad_request()
            candidates = [(sub, provider_info)]
        else:
            # 步驟 2：provider 查無 → 404（先於步驟 3 的政策拒絕）。
            candidates = []
            for sub in self._policy.in_priority_order():
                provider_info = provider_for(sub.name)
                if provider_info.provider == provider:
                    candidates.append((sub, provider_info))
            if not candidates:
                raise not_found()

        # 步驟 3：agent 不被任何候選允許 → 403（釘住時只看該把）。
        candidates = [(sub, info) for sub, info in candidates if agent in sub.agents]
        if not candidates:
            raise agent_not_allowed()

        # 步驟 3.5：有宣告 data 時，候選限於 privacy 不低於它；一個都不剩 → 403。
        # 在步驟 4（model）之前（agent → privacy → model 的 403 順序），也在步驟 5
        # 的 exclude 409 與 resolve 步驟 6 的 key 未部署 409 之前：隱私不足時回 403，
        # 不會被 exclude 救成 409，也不會因為剛好沒部署 key 變成 409。沒給 data 時
        # 完全不過濾（#102 的缺省 B：不帶＝不擋，與加參數前相同）。
        if data is not None:
            level = PRIVACY_LEVELS.index(data)
            candidates = [(sub, info) for sub, info in candidates
                          if PRIVACY_LEVELS.index(sub.privacy) >= level]
            if not candidates:
                raise privacy_not_allowed()

        # 步驟 4：model 守門（403）／能推導模型（400）；在 priority 之前過濾，
        # 避免「最高 priority 的候選推不出、下一個可以」直接 400（design 決定 3）。
        if model is not None:
            picked = [(sub, info, model) for sub, info in candidates
                      if _covered(sub.models_allow, model)]
            if not picked:
                raise model_not_allowed()
        else:
            picked = []
            for sub, info in candidates:
                ok, derived = _derive_model(sub, info.kind)
                if ok:
                    picked.append((sub, info, derived))
            if not picked:
                raise no_model()

        if subscription is None:
            # 步驟 5（沒有釘住）：排除 exclude 的 id；不在政策檔的 id 自然不命中。
            excluded = set(exclude.split(",")) if exclude else set()
            picked = [item for item in picked if item[0].name not in excluded]
            if not picked:
                raise no_candidate()
        return picked

    def _item(self, cur, subscription: str, now: _dt.datetime) -> dict:
        """共通 JSON schema（design 決定 7）；不放任何環境變數名，也不放 key。"""
        sub_policy = self._policy.subscriptions[subscription]
        provider = provider_for(subscription)
        cooldown = self._cooldown(cur, subscription, now)
        model_cooldowns = self._model_cooldowns(cur, subscription, now)
        deployed = self._deployed(subscription)
        item = {
            "schema": SCHEMA_VERSION,
            "id": subscription,
            "provider": provider.provider,
            "kind": provider.kind,
            "agents": list(sub_policy.agents),
            "priority": sub_policy.priority,
            "models": {
                "allow": list(sub_policy.models_allow),
                "default": sub_policy.models_default,
            },
            "endpoint": provider.endpoint,
        }
        item["cooldown"] = cooldown
        item["model_cooldowns"] = model_cooldowns
        # available 仍是「部署＋整把冷卻」的粗提示；模型冷卻不影響它（design 決定 5）。
        item["available"] = deployed and cooldown is None
        return item

    def _cooldown(self, cur, subscription: str, now: _dt.datetime) -> dict | None:
        """{"until": …} 或 null；過了 until（含相等）自動解除。"""
        row = self._store.cooldown_get(cur, subscription)
        if row is not None and from_rfc3339(row["until"]) > now:
            return {"until": row["until"]}
        return None

    def _model_cooldowns(self, cur, subscription: str, now: _dt.datetime) -> dict:
        """{模型 id: {"until": …}}；只列還沒過的（過了含相等即不列），沒有時 {}。"""
        result = {}
        for row in self._store.model_cooldowns_of(cur, subscription):
            if from_rfc3339(row["until"]) > now:
                result[row["model"]] = {"until": row["until"]}
        return result
