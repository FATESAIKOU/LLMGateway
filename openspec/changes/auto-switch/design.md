# LLMGateway#390 自動模型切換設計（auto-switch）

## 1. 現況查證

1. **Gateway 角色選格（`lgwd/registry.py:324-404` `resolve_role`）**：
   - 先驗 `role`（排除 `PM`／`PMO` 回 400 `role_not_selectable`）、`table`（503 `roles_unavailable` / 404 `not_found`）、`model`（403 `model_not_allowed`）、`privacy`（403 `privacy_not_allowed`）。
   - 依序走 `slots`（線上輪換表：免費 → `codex` → `agy` → `ollama-cloud` → `claude`），每格在 `evaluate()`（`lgwd/registry.py:343-364`）依序檢查 9 項：`model_mismatch`、`privacy_not_allowed`、`short_only`、`excluded`、`excluded_family`、`not_deployed`、`subscription_cooling`、`model_cooling`、`usage_exhausted`。
   - 全排光時（`lgwd/registry.py:373-380`）依序回 `409 cooling`（帶 `until=min(x['until'] for x in cooling), skipped=skipped`）、`409 not_deployed`（帶 `skipped`）、`409 no_candidate`（帶 `until=min((x['until'] for x in excluded), default=None), skipped`）。（註：`lgwd/errors.py:30-32` 仍殘留舊 `resolve()` 註解「沒有冷卻相關的錯誤碼」，實際上 `resolve_role` 會回 `409 cooling`。）
   - **早退缺陷**：選出第一個 `reason is None` 的 slot 後才檢查 `authz(slot.agent)`（`lgwd/registry.py:382-383`、`lgwd/http.py:533-539`）與 `self._keys.get(sub.name)`（`lgwd/registry.py:385-392`）。若 `authz` 失敗直接回 `403 forbidden`；若 `key is None`（非 `local-login`）則把剩餘 slots 填進 `skipped` 就直接回 `409 not_deployed`，**兩者皆不會繼續嘗試後續可用 slot**。
   - `lgw/client.py:285-315`（`Client.resolve_role`）：以 `error_data=True` 呼叫 `GET /v1/resolve?role=...`，409 的 `until` 與 `skipped` 透傳在 `Result.data`。

2. **已知事故路徑清單**（背景：codex 冷卻、Ollama 用盡，開審查隊員被拒而非落到 agy Claude 管；PM 唯讀探測見 `chatgpt-personal` 冷卻至 `03:55Z`、`antigravity-claude-oss` 冷卻至 `03:58Z`、`ollama-cloud` `usage_exhausted` 至 `12-07`）：
   - **路徑 A（Gateway 409 `cooling`）**：`chatgpt-personal`（`subscription_cooling`）與 `antigravity-claude-oss`（`subscription_cooling`／`model_cooling`）均已在 Gateway 登錄冷卻、`ollama-cloud` `usage_exhausted`，若剩餘 `claude` 格被 `excluded_family`（假設 a：`exclude_family=anthropic` 連同 `claude-personal` 排光）或 `privacy_not_allowed`／`not_deployed`／`short_only` 跳過，即回 `409 cooling`。歸屬：**呼叫端參數策略**（過度使用 `exclude_family`）或 **呼叫端冷卻解析/登錄過長**（假設 b：`03:58Z` 與實際不符）。（待事故原文確認 `skipped`）
   - **路徑 B（呼叫端 open 失敗未登記冷卻＋重試，假設 c）**：`resolve_role` 回 200 後，sidecar 開員失敗但未分類錯誤、未呼叫 `cooldown()`、未帶 `exclude` 重新 `resolve_role`，直接向 PM 報被拒。歸屬：**呼叫端（sidecar）**。（待事故原文）
   - **路徑 C（Gateway `not_deployed` 早退）**：`lgwd/registry.py:385-392` 取 key 失敗直接回 `409 not_deployed`，未試後續格。`evaluate()` 的 `deployed`（`keys.deployed()`）與 `keys.get()` 判斷條件相同（`lgwd/keys.py:87-94`），故**僅 keys reload 競態可達；不列為事故成因**（除非事故原文顯示）。修復仍做（防禦性），優先序低；測試以 stub 注入 `get()` 回 `None`。
   - **路徑 D（Gateway `authz` 403 早退）**：`lgwd/http.py:533-539` 選格後才驗 `authorize_role_slot`，失敗直接回 `403 forbidden`，未試後續格。歸屬：**Gateway 缺陷，線上可達**。範圍：僅 `enforce` 模式且請求帶 principal（`pending` 為 None 的 off／warn 不觸發）。（待事故原文）
   - **路徑 E（403 `model_not_allowed` / `privacy_not_allowed`）**：呼叫端釘死不支援的 `model` 或 `data` 高於所有格 `privacy`（`lgwd/registry.py:335-339`）。歸屬：**呼叫端／政策**。（待事故原文）

3. **`lgw/signals.py` 與 `lgw/client.py` 現況與缺口**：
   - `classify`、`from_opencode_status`、`from_claude_rate_limit_event` 已能辨識 `claude-code`、`opencode`、`codex`、`openrouter`、`ollama`；`Client.cooldown(id, until, model=None)`（`lgw/client.py:334-346`）已支援整把與單模型冷卻。
   - 缺口：(1) 無 `agent="agy"` 規則；(2) 無 `scope`（`subscription` vs `model`）與 `transient` 短冷卻策略；(3) `Signal.to_cooldown_body()` 未對 `until` 做 Gateway 上限截斷（現值 `until_max_ahead_seconds`＝691200，8 天）（超過會被 `lgwd/registry.py:478-480` 拒回 `400 until_out_of_range`）；(4) 缺統一失敗分類入口與防風暴節流。

## 2. 設計決定與理由

### D1：切換器放置與邊界（雙層分工）
- **決定**：Gateway（`lgwd`）負責「確定性選格與可插拔可用性判斷（含修復早退）」；`lgw` 函式庫負責「`open_with_fallback` 迴圈（`resolve_role → opener → 分類 → 登記冷卻 → exclude 重試`）」；sidecar（MLP repo）只負責提供 `opener` callback。
- **為什麼**：Gateway 不啟動 agent 行程，無法得知拿到 `env` 後開員是否失敗，因此開員後失敗的 fallback 迴圈必須在呼叫端；寫在 `lgw` 可讓所有呼叫端共用同一套確定性狀態機與防風暴邏輯，不把重試邏輯散落在各 sidecar。
- **被放棄的選項**：(1) 全放 Gateway（無法感知開員失敗）；(2) 全放 sidecar（各呼叫端重複實作且容易漏掉冷卻登記或無限重試）。

### D2：`open_with_fallback` 介面與停止條件
```python
@dataclass(frozen=True)
class AttemptRecord:
    slot: int
    subscription: str
    model: str
    outcome: str               # "ok" | "open_failed" | "resolve_rejected"
    classification: str | None # 分類碼，不含原文
    cooldown_registered: bool
    until: str | None          # RFC 3339 UTC

class OpenFailed(Exception):
    """opener 失敗的唯一契約：拋出此例外。text 只供 classify，不進 AttemptRecord／log／repr。"""
    def __init__(self, agent: str, text: str): ...
    def __repr__(self): ...      # 不含 text

@dataclass(frozen=True)
class SlotInfo:                  # 不含 env／金鑰
    slot: int
    subscription: str
    model: str
    agent: str

@dataclass(frozen=True)
class FallbackResult:
    ok: bool
    selected: SlotInfo | None  # 只回 subscription／model／slot／agent；env 由 opener 取用，不進結果
    open_output: Any | None
    error: str | None          # "exhausted_chain" | "max_attempts" | "policy_rejected" | "unreachable"
    until: str | None          # 鏈走完時下一格最早解除時刻
    attempts: tuple[AttemptRecord, ...]
    skipped: list[dict]

def open_with_fallback(
    client: Client, role: str, task_length: str,
    opener: Callable[[ResolvedHandle], Any], *,
    model: str | None = None, data: str | None = None,
    exclude: list[str] | None = None, exclude_family: list[str] | None = None,
    ref: str | None = None, max_attempts: int = 8,
    tz=None, now_fn: Callable[[], datetime] | None = None,
) -> FallbackResult: ...
```
- **`opener` 契約**：`opener(handle)` 收到 `ResolvedHandle`（持有 `resolve_role` 回傳的 env；`__repr__`／`__str__`／`__reduce__`／`json` 序列化一律拒絕或遮蔽，對齊 #389 `CredentialMaterial`），只有 opener 內部能取 env。成功＝正常回傳（值放 `open_output`）；失敗＝拋 `OpenFailed(agent, text)`；其他例外視為 `unknown`（不登記冷卻、本輪排除該 `(subscription, model)`），且不讀其訊息。
- **停止條件**：(1) `opener` 成功 → `ok=True`；(2) `resolve_role` 回 409（`cooling`／`not_deployed`／`no_candidate`）→ 鏈走完，回 `error="exhausted_chain"` 並帶 `until` 與 `skipped`；(3) `resolve_role` 回 400／401／403／404／503 → `error="policy_rejected"`（不重試）；(4) 嘗試次數達 `max_attempts` → `error="max_attempts"`；(5) 同一 `(subscription, model)` 已在本輪試過 → 強制停止不重複試。
- **排除粒度**：`exhausted` 且 `scope=subscription` → `exclude` 加整把訂閱；`scope=model`、`transient`、`unknown` → 本輪只排除該 `(subscription, model)`，經 `resolve_role` 新增的 `exclude_model` 參數（見 D5）；避免 agy 單模型限額把同訂閱其他模型一起排掉。
- **family 排除**：`open_with_fallback` 預設不帶 `exclude_family`，只在呼叫端明確傳入時轉送。

### D3：失敗分類、冷卻時間來源與防風暴
| 類別 | 範例訊號 | 冷卻範圍 (`scope`) | `until` 來源 | 預設／上限 |
|---|---|---|---|---|
| `exhausted` | `claude_limit`、`codex_limit`、`zen_*_limit`、`ollama_limit`、`agy_quota`（內部分類碼） | 依規則（預設 `subscription`，單模型限額如 `agy` 特定模型為 `model`） | 原文解析優先；無則預設 | 預設 `now + 3600s`；上限＝Gateway 提供的 `cooldown_max_ahead_seconds` 減 3600s（見下「上限來源」），不寫死 |
| `transient` | `at capacity`、`429`、`overloaded`、`in_flight_budget` | 固定 `model`（單模型；登記 `POST /cooldown` 帶 `model`） | 不解析長時刻 | **定案**：登記單模型 `120s` 短冷卻（不套 1 小時） |
| `unknown` | 無法分類（設定錯、二進位錯等） | **不登記冷卻** | — | **定案**：本輪 `exclude_model` 跳過該 `(subscription, model)`，不登記冷卻 |

- **上限來源**：`GET /v1/resolve` 角色回應與 409 本體新增加性欄位 `cooldown_max_ahead_seconds`（取自政策 `until_max_ahead_seconds`）；`lgw` 取最近一次回應的值，截斷至 `now + (值 − 3600s)`；`signals.to_cooldown_body(..., max_ahead_seconds=None)` 亦可由呼叫端注入。取不到值時不送長冷卻，退回預設 `3600s`。政策改小（如 1 天）時截斷隨之改小。
- **訊號白名單映射（對齊 #389）**：送進 `cooldown(signal=...)` 的值只能是 #389 白名單。`agy_quota` 映射為 `other_quota_signal`（**選定此法**，不要求 #389 增項）；`transient`／`unknown` 不是 signal，不送 `signal`。
- **防風暴**：`lgw` 在 process 內快取 `(subscription, model) -> (last_until, cached_at)`；**相同窗口**（`new_until <= last_until + 30s`，不比較錯誤分類）且 `now - cached_at < 60s`（TTL）時略過 `POST /cooldown`；超過 TTL 即失效並重送，使外部 `cooldown-clear` 後不長期遮蔽。Gateway 端 `register_cooldown` 維持取較晚 `until`（`lgwd/registry.py:428-439`）。

### D4：可插拔可用性來源（`AvailabilitySource`）
```python
class AvailabilityStatus(NamedTuple):
    state: Literal["available", "cooling", "exhausted", "unknown"]
    until: datetime | None
    reason: Literal["subscription_cooling", "model_cooling", "usage_exhausted"] | None
    # reason 與 evaluate() 現行字串逐字相同；available／unknown 時為 None

class AvailabilitySource(Protocol):
    def status(self, subscription: str, model: str, now: datetime) -> AvailabilityStatus: ...
```
- **第一版實作（`LocalStateAvailabilitySource`）**：讀現有 `Store` 的 `cooldown`、`model_cooldowns` 與 `UsageService` 的 `exhausted_until(usage, now)`，依優先序回傳狀態與最晚 `until`。
- **reason 契約**：`skipped[].reason` 與 409 `cooling`／`no_candidate` 的分桶一律取自 `AvailabilityStatus.reason`，字串與現行 `lgwd/registry.py:354-381` 逐字相同（`lgwctl/audit_summary.py`、`lgwctl/c2_metrics.py`、`tests/test_n13a_*.py` 依賴）。
- **為什麼**：將「冷卻與用量判斷」從 `resolve_role` 內聯邏輯抽成協定，本版零外部依賴。

### D5：`resolve_role` 逐格迴圈與 `exclude_model`
- 新增選填參數 `exclude_model`（`GET /v1/resolve?exclude_model=<subscription>/<model>`，可重複；以第一個 `/` 切分）；命中該格記 `skipped` reason `excluded_model`（僅使用此參數時才出現，既有 reason 不變）。
- 迴圈偽碼（取代現行「選出第一個可用格後才檢查 key／authz」）：
```
skipped = []
for n, slot in enumerate(slots):
    reason = evaluate(slot)          # 含 excluded_model；reason 取自 AvailabilityStatus
    if reason: skipped.append(n, slot, reason); continue
    key = None if local-login else keys.get(slot.subscription)
    if key is None and not local-login: skipped.append(n, slot, "not_deployed"); continue
    if not authz(slot.agent):         # 僅 enforce 且有 principal 才可能 False
        skipped.append(n, slot, "forbidden"); continue   # reason 不洩漏權限細節
    return selected(n, slot, key)
raise 409/403 依 skipped 分桶（全排光才回；cooling／not_deployed／no_candidate 規則不變；
    若所有格僅因 forbidden 排除則 403）
```

### D6：與 #389 的關係（X1／X2／X3）
- **兩個概念不同粒度**：#389 的 availability 是 bucket 粒度、唯讀輸出面（`GET /v1/availability`）；#390 的 `AvailabilitySource` 是 `(subscription, model)` 粒度，供 resolve 內部使用。
- **資料流**：#389 抓取器是 `AvailabilitySource` 的一個**資料來源**——寫入同一份快取／冷卻表（受控冷卻寫入，#389 P3）；#390 的 `LocalStateAvailabilitySource` 讀同一份快取與冷卻表，不重複抓取。#389 不需實作 `AvailabilitySource` 介面。
- **resolve 變更歸屬**：#389 本身不改 `resolve`；#390 的 `resolve_role` 改動是唯一動 resolve 的 change（#389 design §5 的承諾改為此說法；#389 側對應文字由其作者同步）。
- **`Signal` 欄位先後**：#390 PR-2（`scope`＋統一分類入口）**先**，#389 5.1（白名單 `signal` 欄位）**後**；兩邊 tasks 寫依存；`Client.cooldown` body 組裝由後者 rebase。

## 3. 安全

- `AttemptRecord`、`FallbackResult`、`lgwd` log 與 audit **只記分類碼（如 `codex_limit`）與 `until`，嚴禁儲存或列印錯誤原文與憑證**。
- 不新增任何上游 HTTP 請求，完全依賴本地冷卻表、既有 `usage` 快取與 `opener` 回傳錯誤。

## 4. 未決與需本人決定的事

（#1、#2 已定案，保留表供追溯。）

| # | 議題 | 選項 | 建議 |
|---|---|---|---|
| 1（已定案 b） | `transient` 錯誤是否登記 120s 短冷卻 | (a) 僅本輪 `exclude` 不登記；(b) 登記 120s 短冷卻 | **(b) 登記 120s 短冷卻**：避免多個 concurrent 開員請求同時撞同一把剛 `429` 的訂閱 |
| 2（已定案 b） | `unknown` 錯誤是否繼續嘗試下一格 | (a) 立即中止；(b) 本輪 `exclude` 跳過但不登記冷卻 | **(b) 跳過但不登記**：部分環境差異只影響特定 agent（如缺某 CLI），讓後續格有機會接手 |

## 5. 與 MyPMO#634 對應

| # | 坑 | Gateway 側（本 repo） | 轉單（非本 repo） |
|---|---|---|---|
| 1 | 私有 repo 誤標 `data:public` 而挑到免費模型 | 核對：`lgwd/registry.py:337` `params.get("data") or "real"`，缺省＝`real`（最嚴）已成立，且與 role floor 取較嚴者；Gateway 不意識專案（本人 12-03）。可做：`skipped`／audit 已記 `data_effective`、`data_declared`（`lgwd/store.py:190-191`），保留不改；tasks 加一條缺省測試 A-14。 | sidecar／Atelier：依 repo 能見度（私有→`real`）帶 `data`，不靠 PM 記得；列 PR-3 轉單 3.4 |
| 2 | role open 的 agy 隊員 harness 回「沒有未完成的工作」不做事 | 無（非 Gateway） | sidecar／harness 轉單。我方觀察：審查隊員被限流換模型後掉任務脈絡（換把重開時任務簡報未帶入）；列 PR-3 轉單 3.5 |
| 3 | 審查者 effort 與 `review_eligible_models` 對不上（agy 審查者被開成 `gemini-4-hydrogen-high`） | 核對：`policy/role-rotation.default.json` 的 rev 鏈 agy 格 model 已帶後綴（`gemini-4-hydrogen-medium`、`gemini-4-neon-low`、`claude-sonnet-5-5-high`），`effort` 必為 `null`（`lgwd/roletable.py:61` 對 agy 拒絕非 null）；載入時已驗 model 符合訂閱 `models.allow`（`roletable.py:73`）。故 resolve 回傳的 model 已是完整 id，**不該再附 effort 後綴**；`-high` 來自 sidecar 的 `<model>-<effort>` 轉換。`review_eligible_models` 不在本 repo（未核對其內容）。Gateway 可加：表載入驗證「rev 鏈每格 model ∈ 審查可用清單」需先有清單來源（未決）；resolve 回應已帶 `effort`／`model`，不另改。 | sidecar：agy 隊員以 Gateway 回傳 model 原樣開，不再套 `<model>-<effort>`（agy 的 effort 已在 model 內）；MLP 的 `review_eligible_models` 與輪換表 rev 鏈對齊，列 PR-3 轉單 3.6 |
