# Proposal: Gateway 內建訂閱用量抓取器與可用性查詢介面（LLMGateway#389 v2）

對應工單：`FATESAIKOU/LLMGateway#389`（層級 b，設計單；本 change 只產出設計與規格，不寫實作程式）。
上層計畫：`MyPMO#637`；相關：`LLMGateway#390`（v1 客戶端以 resolve 與冷卻登錄進行 fallback；後續可用本 change 輸出作為資料來源）。

## Why

12-05 方向調整後，LLMGateway 應盡量**自己處理掉訂閱用量與可用性狀態**，而非長期依賴外部 sidecar 上報：

1. **既有用量端點與憑證模型無法涵蓋全部訂閱**：
   - `lgwd/usage.py` 目前只透過 `KeyStore`（單一 `keys.env` 字串表）驅動 `claude-statusline`、`openrouter-api-key`、`ollama-api-balance` 三個探測器；對於需要目錄／設定檔型 session（如 `codex` `auth.json`、`agy` 本機登入）的訂閱沒有統一的存取參考模型。
   - `ollama-cloud` 新方案改為月美金額度（`included.balance_usd` / `allowance_usd`）後，現有 `lgwd/usage_ollama.py` 只認 `included.session`／`weekly`，回傳 `no_windows`／`parse_error`。
   - `opencode-zen`／`opencode-go`、`antigravity-gemini`／`antigravity-claude-oss`、`chatgpt-personal` 尚未完成逐管技術可行性、ToS 風險與「token vs session／key」選型定案。
2. **需要統一的「抓取器＋訂閱 Map＋Adapter」內部架構**：
   - 由 Gateway 內部執行抓取器（fetcher），輸入為「訂閱 map」（`subscription_id -> 存取資訊的名稱／位置`，不含機密值），每管一個 adapter，輸出統一格式（可用狀態＋用量＋`as_of`＋來源種類＋失敗原因）。
3. **需要單一唯讀輸出面與補齊冷卻上下文**：
   - `GET /v1/availability` 作為統一唯讀輸出面，只讀抓取器快取與 SQLite 冷卻表，不在請求路徑上打上游。
   - 保留 `cooldowns`／`model_cooldowns` 受控結構化欄位補齊（`reporter`／`signal` 白名單與 `writer_gen`／`context_seq` 防 ABA），作為無法主動抓取或即時 429 觸發時的互補機制。

## What Changes

1. **Gateway 內部「抓取器」(Fetcher) 與「訂閱 Map」**：
   - 定義「訂閱 map」（`subscription_map`）設定結構：將訂閱 ID 對應到 Gateway 主機上的存取資訊**名稱／位置**（`env_key`、`file`、`dir`、`systemd_cred`），絕不將憑證值寫入設定、repo、設計或 log。
   - 沿用並重構現有 `lgwd/usage.py`（`UsageService`、`FetchResult`、`ProcessGuard`、`PIPE_TABLE`）與 `lgwd/usage_claude.py`、`lgwd/usage_ollama.py`、`lgwd/usage_openrouter.py` 為統一 Adapter 介面；新增或規劃 `ollama-cloud` 新方案（USD 額度）、`codex`（`codex app-server` `account/rateLimits/read`）與 `opencode-go`（待實測端點）adapter，並明列無法抓取的管線（`agy`、`opencode-zen` 免費額度）與原因。
   - 定義憑證放置於 Gateway 主機的標準步驟（路徑、權限、命名、systemd `LoadCredential`／`keys.env` 讀取、輪替、撤銷與 log 遮罩），凡涉及真機操作皆標記「本人單次授權」。
2. **逐管技術調查與「Token vs Session／Key」建議**：
   - 在 `design.md` 完整記錄 `claude`（個人／公司）、`agy`（Gemini／Claude）、`codex`（`chatgpt-personal`）、`ollama-cloud`、`opencode-zen`／`opencode-go` 的官方／可行取得方式、所需憑證、不可得項目、失效週期、封鎖風險與 ToS 邊界，並標註來源種類（已驗／官方文件／推論／待實測）。
3. **唯讀輸出介面 `GET /v1/availability`、`lgw.client` 與 `llmgwctl availability`**：
   - `GET /v1/availability` 只讀抓取器記憶體快取與 SQLite 冷卻表，輸出 `schema: 1`、`as_of`、`buckets`、`subscriptions`（含 `availability_status`、`pipe_statuses`、`freshness`、`cooldown`）。
   - 保留受控冷卻登錄白名單（`reporter`、`signal`）與 `writer_gen`＋`context_seq` 防 ABA 機制。
4. **定義與 `resolve` 及 `#390` 的介面邊界**：
   - 查詢介面不改變 `GET /v1/resolve` 與既有端點的任何行為；模型鏈格與 v1 客戶端 fallback 屬 `#390`；Gateway 端後續切換設計另行規劃。

## What Does Not Change

- 不修改既有 `GET /v1/subscriptions`、`GET /v1/usage`、`GET /v1/roles/{role}`、`GET /v1/resolve` 的回應 schema、錯誤碼與選把邏輯。
- 不變更 `LGWD_AUTH_MODE` 預設值（維持 `off`，認證切換屬 `#222` 範圍）。
- 不實作 `#390` 的自動換鏈／模型切換演算法。
- 不讓 Gateway 意識專案名、不回傳或儲存任何憑證值進輸出、log、audit 或 repo。
- 本 change 不修改任何程式碼、測試或部署設定。

## Impact

- 需經非作者審查並由本人裁定開放問題（涵蓋先做哪些管、本人放置哪些憑證、以及 Q1～Q5 選項）後，依 `tasks.md` 拆 PR（P1～P5）實作。
- 未來受影響模組：`lgwd/keys.py`、`lgwd/usage.py`、`lgwd/usage_claude.py`、`lgwd/usage_ollama.py`、`lgwd/usage_openrouter.py`、新增 `lgwd/usage_codex.py`／`lgwd/usage_opencode.py`（視裁定）、`lgwd/store.py`、`lgwd/registry.py`、`lgwd/http.py`、`lgwd/providers.py`、`lgwd/auth_registry.py`、`lgwd/auth_authz.py`、`lgw/client.py`、`lgw/signals.py`、`lgwctl/cli.py`、`lgwctl/availability.py`、`lgwctl/cooldown_clear.py`。
