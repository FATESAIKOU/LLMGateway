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
   - **路徑 C（Gateway `not_deployed` 早退）**：`lgwd/registry.py:385-392` 取 key 失敗直接回 `409 not_deployed`，未試後續格。歸屬：**Gateway 缺陷**。（待事故原文）
   - **路徑 D（Gateway `authz` 403 早退）**：`lgwd/http.py:533-539` 選格後才驗 `authorize_role_slot`，失敗直接回 `403 forbidden`，未試後續格。歸屬：**Gateway 缺陷**。（待事故原文）
   - **路徑 E（403 `model_not_allowed` / `privacy_not_allowed`）**：呼叫端釘死不支援的 `model` 或 `data` 高於所有格 `privacy`（`lgwd/registry.py:335-339`）。歸屬：**呼叫端／政策**。（待事故原文）

3. **`lgw/signals.py` 與 `lgw/client.py` 現況與缺口**：
   - `classify`、`from_opencode_status`、`from_claude_rate_limit_event` 已能辨識 `claude-code`、`opencode`、`codex`、`openrouter`、`ollama`；`Client.cooldown(id, until, model=None)`（`lgw/client.py:334-346`）已支援整把與單模型冷卻。
   - 缺口：(1) 無 `agent="agy"` 規則；(2) 無 `scope`（`subscription` vs `model`）與 `transient` 短冷卻策略；(3) `Signal.to_cooldown_body()` 未對 `until` 做 Gateway 8 天上限截斷（超過會被 `lgwd/registry.py:478-480` 拒回 `400 until_out_of_range`）；(4) 缺統一失敗分類入口與防風暴節流。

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

@dataclass(frozen=True)
class FallbackResult:
    ok: bool
    resolved: dict | None
    open_output: Any | None
    error: str | None          # "exhausted_chain" | "max_attempts" | "policy_rejected" | "unreachable"
    until: str | None          # 鏈走完時下一格最早解除時刻
    attempts: tuple[AttemptRecord, ...]
    skipped: list[dict]

def open_with_fallback(
    client: Client, role: str, task_length: str,
    opener: Callable[[dict], Any], *,
    model: str | None = None, data: str | None = None,
    exclude: list[str] | None = None, exclude_family: list[str] | None = None,
    ref: str | None = None, max_attempts: int = 8,
    tz=None, now_fn: Callable[[], datetime] | None = None,
) -> FallbackResult: ...
```
- **停止條件**：(1) `opener` 成功 → `ok=True`；(2) `resolve_role` 回 409（`cooling`／`not_deployed`／`no_candidate`）→ 鏈走完，回 `error="exhausted_chain"` 並帶 `until` 與 `skipped`；(3) `resolve_role` 回 400／401／403／404／503 → `error="policy_rejected"`（不重試）；(4) 嘗試次數達 `max_attempts` → `error="max_attempts"`；(5) 同一 `(subscription, model)` 已在本輪試過 → 強制停止不重複試。
- **family 排除**：`open_with_fallback` 預設不帶 `exclude_family`，只在呼叫端明確傳入時轉送。

### D3：失敗分類、冷卻時間來源與防風暴
| 類別 | 範例訊號 | 冷卻範圍 (`scope`) | `until` 來源 | 預設／上限 |
|---|---|---|---|---|
| `exhausted` | `claude_limit`、`codex_limit`、`zen_*_limit`、`ollama_limit`、`agy_quota` | 依規則（預設 `subscription`，單模型限額如 `agy` 特定模型為 `model`） | 原文解析優先；無則預設 | 預設 `now + 3600s`；上限截斷至 `now + 7d23h`（低於 Gateway 8 天上限） |
| `transient` | `at capacity`、`429`、`overloaded`、`in_flight_budget` | 本輪 `exclude` 跳過；可選短冷卻 | 不解析長時刻 | 短冷卻 `120s`（不套 1 小時） |
| `unknown` | 無法分類（設定錯、二進位錯等） | **不登記冷卻** | — | 僅本輪 `exclude` 跳過或中止 |

- **防風暴**：`lgw` 在 process 內快取 `(subscription, model) -> last_until`；若新 `until <= last_until + 30s`，略過 `POST /cooldown`。Gateway 端 `register_cooldown` 維持取較晚 `until`（`lgwd/registry.py:428-439`）。

### D4：可插拔可用性來源（`AvailabilitySource`）
```python
class AvailabilityStatus(NamedTuple):
    state: Literal["available", "cooling", "exhausted", "unknown"]
    until: datetime | None

class AvailabilitySource(Protocol):
    def status(self, subscription: str, model: str, now: datetime) -> AvailabilityStatus: ...
```
- **第一版實作（`LocalStateAvailabilitySource`）**：讀現有 `Store` 的 `cooldown`、`model_cooldowns` 與 `UsageService` 的 `exhausted_until(usage, now)`，依優先序回傳狀態與最晚 `until`。
- **為什麼**：將「冷卻與用量判斷」從 `resolve_role` 內聯邏輯抽成協定，日後 `#389` 抓取器實作同一介面即可接入，本版零外部依賴。

## 3. 安全

- `AttemptRecord`、`FallbackResult`、`lgwd` log 與 audit **只記分類碼（如 `codex_limit`）與 `until`，嚴禁儲存或列印錯誤原文與憑證**。
- 不新增任何上游 HTTP 請求，完全依賴本地冷卻表、既有 `usage` 快取與 `opener` 回傳錯誤。

## 4. 未決與需本人決定的事

| # | 議題 | 選項 | 建議 |
|---|---|---|---|
| 1 | `transient` 錯誤是否登記 120s 短冷卻 | (a) 僅本輪 `exclude` 不登記；(b) 登記 120s 短冷卻 | **(b) 登記 120s 短冷卻**：避免多個 concurrent 開員請求同時撞同一把剛 `429` 的訂閱 |
| 2 | `unknown` 錯誤是否繼續嘗試下一格 | (a) 立即中止；(b) 本輪 `exclude` 跳過但不登記冷卻 | **(b) 跳過但不登記**：部分環境差異只影響特定 agent（如缺某 CLI），讓後續格有機會接手 |
