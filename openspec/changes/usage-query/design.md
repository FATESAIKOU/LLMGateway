# Design: Gateway 內建訂閱用量抓取器與可用性查詢介面（LLMGateway#389 v2）

## 1. 總覽與核心架構：Gateway 內建抓取器（Fetcher）、訂閱 Map 與 Adapter 模式

### 1.1 核心設計轉向

本版設計將主體確立為 **LLMGateway 內部運行的抓取器（Fetcher）**：

```
[訂閱 Map (subscription_id -> CredentialRef)]   (僅含名稱／路徑，不含值)
                 │
                 ▼
     [UsageService (Fetcher 排程／快取／退避)]
        ├── ClaudeUsageAdapter     (沿用 lgwd/usage_claude.py)
        ├── OpenRouterUsageAdapter (沿用 lgwd/usage_openrouter.py)
        ├── OllamaUsageAdapter     (沿用＋擴充 lgwd/usage_ollama.py)
        ├── CodexUsageAdapter      (新增：codex app-server RPC，待實測)
        ├── OpenCodeGoUsageAdapter (新增：/inference/go/v1/usage，官方文件，第一梯隊候選)
        └── UnsupportedAdapter     (agy / opencode-zen 免費 / groq：回傳 not_applicable)
                 │ (寫入記憶體快取，single-flight、失敗隔離)
                 ▼
     [記憶體快取] + [SQLite cooldowns / model_cooldowns]
                 │ (純唯讀組裝，零上游 I/O)
                 ▼
     GET /v1/availability  ──▶  lgw.client / llmgwctl availability
```

- **請求路徑零上游 I/O**：`GET /v1/availability` 只讀記憶體快取與 SQLite `cooldowns`／`model_cooldowns`，不在請求路徑上同步打上游或起子行程；快取過期或首次查詢時在背景執行緒以 single-flight 非同步觸發對應 adapter（亦可選配背景定期輪詢已啟用管線），確保任何上游慢或故障都不拖累查詢回應。
- **沿用既有 `lgwd/usage*.py`，Adapter 化而非重寫**：
  - `lgwd/usage.py` 已具備 `UsageService`、`FetchResult`、`ProcessGuard`、`PIPE_TABLE`、`build_usage`、指數退避（`max(TTL * 2^(failures-1), Retry-After)`）與記憶體快取機制。
  - 既有 `lgwd/usage_claude.py`（`ClaudeUsageFetcher`）、`lgwd/usage_openrouter.py`（`OpenRouterUsageFetcher`）、`lgwd/usage_ollama.py`（`OllamaUsageFetcher`）直接轉為對應訂閱的 Adapter，保留其已驗證的解析與子行程隔離邏輯。

### 1.2 「訂閱 Map」與命名慣例（最小提案）

- **既有命名慣例查證結果**：本人另有私有的憑證命名慣例，其內容不在本 repo；經搜尋本 repo 所有程式碼與 `docs/` 文件，**查無該慣例的記載**，故本設計不假設其細節，僅提出與 `lgwd/keys.py` 相容的最小命名，由本人對照既有慣例確認或調整。
- **最小命名提案（相容既有 `lgwd/keys.py`）**：
  - `lgwd/keys.py:KEY_NAMES` 現行採用 **全大寫蛇形鍵名（`UPPER_SNAKE_CASE`）**，例如 `CLAUDE_PERSONAL_OAUTH_TOKEN`、`CLAUDE_COMPANY_OAUTH_TOKEN`、`OPENROUTER_API_KEY`、`OPENCODE_ZEN_API_KEY`、`OLLAMA_API_KEY`、`GROQ_API_KEY`。
  - 對於**目錄／檔案型登入憑證**（如 `codex` `auth.json`、`agy` 登入目錄），延用同風格的環境參考鍵名與小寫 kebab-case 插槽名（slot name）：
    - systemd `LoadCredential`（**尚未實作**，見 tasks 1.1）／`/etc/llmgateway/credentials/` 插槽名：`kebab-case`（如 `claude-personal-oauth`、`codex-chatgpt-personal`、`agy-local-login`）。
    - 訂閱 Map 設定鍵名：`UPPER_SNAKE_CASE`（如 `CODEX_PERSONAL_AUTH_DIR`、`AGY_LOGIN_DIR`）。
- **訂閱 Map（`subscription_map`）結構**：
  - 訂閱 Map 是純設定參考表（可置於政策檔或專用設定檔），**只記錄「哪一管對應哪一份存取資訊的名稱或路徑」**，絕不存放任何 token、key 或密碼實際值。
  - 每個訂閱對應一個 `CredentialRef`：
    - `kind`: `"env_key"`（讀 `KeyStore` 記憶體內對應鍵） | `"systemd_cred"`（讀 `$CREDENTIALS_DIRECTORY/<slot>`） | `"file"`（讀受控路徑唯讀檔案） | `"dir"`（指定 CLI 獨立 state/home 目錄） | `"none"`（無憑證）。
    - `name` / `path`: 鍵名（如 `OLLAMA_API_KEY`）或相對於 `/etc/llmgateway/credentials/`（或 `$CREDENTIALS_DIRECTORY`）的插槽名（禁止 `..` 路徑穿越與任意絕對路徑，除非明確列於設定白名單）。
  - 預設映射表（對應 `policy/default.json` 與 `lgwd/keys.py`）：

| 訂閱 ID | 建議 `CredentialRef.kind` | 存取資訊名稱／插槽（不含值） | 備註 |
|---|---|---|---|
| `claude-personal` | `env_key`（或 `systemd_cred`） | `CLAUDE_PERSONAL_OAUTH_TOKEN` | 1 年期 `setup-token` |
| `claude-company` | `env_key`（或 `systemd_cred`） | `CLAUDE_COMPANY_OAUTH_TOKEN` | 1 年期 `setup-token`（依官方文件預期不吐 `rate_limits`，實測為確認） |
| `openrouter` | `env_key` | `OPENROUTER_API_KEY` | Bearer API key |
| `ollama-cloud` | `env_key` | `OLLAMA_API_KEY` | Bearer API key |
| `opencode-zen` | `env_key` | `OPENCODE_ZEN_API_KEY` | 僅推論用；免費額度無查詢 API |
| `opencode-go` | `env_key` | `OPENCODE_ZEN_API_KEY`（現行 `KEY_NAMES` 已對應；若改獨立 `OPENCODE_GO_API_KEY`，須先改 `lgwd/keys.py`，見 tasks 1.1） | 官方端點 `inference/go/v1/usage`（以實測確認授權） |
| `chatgpt-personal` | `dir`（或 `none`） | `codex-chatgpt-personal`（獨立 `CODEX_HOME`） | 建議不與 worker 共用同份 `auth.json`（保守操作建議，理由為避免兩處同時 refresh，屬推論，見 §2.2） |
| `antigravity-gemini` / `antigravity-claude-oss` | `none`（短期） / `dir`（若做探活） | `agy-local-login`（兩者共用） | 嚴禁抽 OAuth token；無官方用量 API |

### 1.3 Adapter 統一介面與統一輸出格式

- **Adapter 介面（擴充 `lgwd/usage.py`）**：
  - 屬性：`source: str`、`default_ttl: float`、`min_ttl: float`、`default_enabled: bool`、`reports_weekly_usd: bool = False`。
  - 方法：`fetch(cred: CredentialMaterial, guard: ProcessGuard) -> FetchResult`。
    - `CredentialMaterial` 為僅存於記憶體、不可序列化且 `__repr__` 恆回 `"<CredentialMaterial>"` 的封裝物件（可提供 `secret_str()` 或 `cred_dir()`）。
  - 錯誤隔離：Adapter 內部所有網路、逾時、解析或子行程例外皆捕捉轉為 `FetchResult(windows=None, reason=<固定碼>)`；例外訊息與 log 嚴禁帶入任何憑證內容或原始上游回應本文。
- **統一輸出格式**：由 `GET /v1/availability` 輸出（詳見 §4），每管統一包含：
  - `availability_status`（`"available"` | `"cooling"` | `"exhausted"` | `"unknown"`）＋ `availability_reason`
  - `pipe_statuses`（逐管 `"available"` | `"exhausted"` | `"unobserved"`）
  - `usage`（`status`、`source`、`fetched_at`、`stale`、`reason`、`note`、`session`、`weekly`、`pipes`）＋ `weekly_used_usd`
  - `as_of`（頂層產生時間）＋ `freshness`（`fetched_at`、`age_seconds`、`ttl_seconds`、`stale`、`source_kind`）
  - `cooldown`／`model_cooldowns`

---

## 2. 逐管可行性調查與「Token vs Session／Key」建議

> **調查方法限制聲明**：本節結論僅依據官方公開文件／網頁、本 repo 現有程式（`lgwd/usage*.py`）與研究文件（`docs/research/usage-data-sources.md`、`docs/research/quota-signals.md`、`docs/model-rotation.md`）整理。未讀取任何本機憑證／登入檔，未執行任何互動登入或以真憑證打上游請求。

### 2.1 逐管調查總表

| 管線（訂閱） | 官方／實際可行取得方式 | 所需存取資訊 | 拿得到什麼 / 拿不到什麼 | 「Token 還是 Session/Key」建議 | 失效週期／封鎖風險／ToS | 來源與狀態標記 |
|---|---|---|---|---|---|---|
| **Claude 個人** (`claude-personal`) | 跑未修改原版 `claude` CLI（pty + `--settings` statusLine 讀 `rate_limits`） | `CLAUDE_CODE_OAUTH_TOKEN`（`claude setup-token` 產出） | **拿到**：`five_hour`、`seven_day` 已用 % 與 `resets_at`。<br>**拿不到**：官方文件未提獨立公開 REST 額度端點（只能說文件未提，不能證明不存在）。 | **建議 `setup-token`（LLM OAuth token 放 `keys.env`）**；優於互動 `/login` session（無須頻繁 refresh）。 | **效期**：1 年。<br>**風險／ToS**：官方設計給 CI/headless 使用，透過未修改 CLI 執行風險低；每次探測是否消耗額度、耗多少，官方文件未提（推論：會有少量消耗；建議 TTL ≥ 30m，屬保守建議）；「風險低」亦為推論。 | **已驗**：`lgwd/usage_claude.py` 測試；2026-10-25 pty 探測的證據位置在 repo 內未找到（出處待補，視為未驗）。<br>**官方文件**：`code.claude.com/docs/en/authentication`、`statusline`（2026-12-05 讀取）。<br>**待實測**：`setup-token` 在真機 `rate_limits` 是否完整吐出（由本人放憑證後在主機做）。 |
| **Claude 公司** (`claude-company`) | 同上（`claude` pty + statusLine） | `CLAUDE_CODE_OAUTH_TOKEN`（公司帳號 `setup-token`） | **依文件預期拿不到**：官方 `statusline` 文件寫 `rate_limits` 只在 claude.ai Pro、Max、Ultra 訂閱者（或有 spend limit 的 Claude apps gateway 後）才有；Team／Enterprise 不在列，預期回 `no_windows`。實測僅為確認。 | **建議 `setup-token`（同個人管）**；列為高機率不可行，不吐 `rate_limits` 時退路為 `no_windows` + `manual_cooldown`（`source_kind="manual_cooldown"`）。 | **效期**：1 年（組織政策是否可提前撤銷，官方頁未提，無法證實）。<br>**風險／ToS**：須遵守公司組織允許使用 `setup-token` 之規範。 | **官方文件**：`code.claude.com/docs/en/authentication`、`statusline`（2026-12-05 讀取；`costs` 頁未提 `rate_limits`，不作為來源）。<br>**待實測（確認用）**：Team/Enterprise `setup-token` 實機是否回報 `rate_limits`（由本人放憑證後在主機做）。 |
| **agy Gemini 管** (`antigravity-gemini`) | 官方文件未見用量 API；`/usage` 官方頁描述為互動 TUI 面板（官方 headless 頁寫 `stream-json` 受支援，但 `/usage` 在 headless 下是否可用**未確認**，**推論**不可用，列待實測）。僅可執行未修改 `agy -p` 試打探活（耗額度且只知過或不過）。 | 本機 `agy` 登入目錄（`agy auth login`） | **推論拿不到（待實測）**：官方 `/usage` 頁只說面板顯示各模型群組的剩餘額度，未說是否為百分比、有無重置時間；`gemini-pro-orchestrator*` 扣除倍數未知。<br>**僅可得**：發生限流時由呼叫端回報 `RESOURCE_EXHAUSTED`／`Resets in ...` 登錄冷卻。 | **必須用本機 `agy` 登入目錄（若要探活），絕不抽 OAuth token**。短期建議**不放登入到 Gateway 主機**，維持 `manual_cooldown`／`sidecar_report`。 | **效期**：依 Google OAuth session。<br>**風險／ToS**：Antigravity 附加條款第 6 條**明確禁止**抽取 OAuth token 給第三方軟體或跨人共用／彙整配額，違規可停權 Antigravity 存取（是否影響一般 Google 帳號，條款未寫，無法證實）。 | **官方文件**：`antigravity.google/docs/cli/commands/usage/`、`headless/`、Additional Terms §6（2026-12-05 讀取）；`docs/model-rotation.md`。<br>**推論**：PTY 螢幕擷取 `/usage` 脆弱且未驗證，不建議納入正式 adapter；headless `/usage` 可用性與面板內容列入待實測。 |
| **agy Claude 管** (`antigravity-claude-oss`) | 同上（與 Gemini 管共用同一個本機 `agy` 登入，但配額桶獨立為 `agy-claude-shared`） | 同上（共用 `agy-local-login`） | **推論拿不到（待實測）**：同上。 | 同上：**絕不抽 OAuth token**；維持 `manual_cooldown`／`sidecar_report`。 | 同上（Antigravity 附加條款第 6 條）。 | 同上（2026-12-05 讀取）。 |
| **Codex** (`chatgpt-personal`) | 透過 `codex app-server --listen stdio://` 呼叫 JSON-RPC `account/rateLimits/read` | `CODEX_HOME/auth.json`（`codex login` 產出） | **方法名為官方文件（`account/rateLimits/read`）；回應欄位（`rateLimits`／`rateLimitsByLimitId`、`primary`／`secondary` 之 `usedPercent`、`windowDurationMins`、`resetsAt`）官方頁未定義，屬推論、待實測。**<br>**注意**：不同模型是否共用單一桶不可推定。 | **僅可用獨立的 `CODEX_HOME/auth.json`（session 目錄）**，無獨立 API key 可替代訂閱額度。**保守操作建議：不要把同一份 `auth.json` 同時複製給 Gateway 與 worker 使用**（理由：避免兩處同時 refresh，屬推論）。 | **效期與風險（推論，未證實）**：有說法稱 `auth.json` 的 `refresh_token` 為單次輪替、約 8 天、共用會出現 `"Your refresh token was already used"`，但官方 app-server 頁與 pricing 頁**皆找不到**這些內容（官方只寫 Codex 自行處理 OAuth 並自動 refresh）；故僅視為未驗的風險假設，不作為拒絕任何方案的依據。ToS 對跨機共用的規定亦未查證。 | **官方文件**：`learn.chatgpt.com/docs/app-server`（方法名；`pricing` 頁僅說明 Codex 與 ChatGPT 共用 limits，不支撐本列 token 輪替與欄位）（2026-12-05 讀取）；`docs/research/usage-data-sources.md`。<br>**推論／待實測**：實際 ChatGPT 帳號 `account/rateLimits/read` 回傳欄位與 refresh 隔離可行性（由本人放憑證後在主機做）。 |
| **Ollama Cloud** (`ollama-cloud`) | 官方 REST API：`GET https://ollama.com/api/balance`（10 req/min） | Bearer API Key（`OLLAMA_API_KEY`） | **legacy 方案（已支援）**：`included.session`、`included.weekly`（`remaining_percent`、`resets_at`）。<br>**新方案（待擴充）**：`included.balance_usd`、`allowance_usd`、`period.{from,until}`、`purchased.balance_usd`。 | **API Key (`OLLAMA_API_KEY`)**，直接放 `keys.env`／`LoadCredential`。 | **效期**：無自動過期（可手動撤銷）。<br>**風險／ToS**：官方公開 REST API，10 req/min 內無封鎖風險。 | **已驗**：`lgwd/usage_ollama.py`（legacy 欄位）。<br>**官方文件**：`docs.ollama.com/api/balance`（2026-12-05 讀取）。<br>**待實測**：新方案真實 API 回應 JSON 細節（由本人放憑證後在主機做）。 |
| **OpenCode Zen** (`opencode-zen`) | **官方 Zen 頁未見公開 REST 餘額／免費額度 API**（Console 的 `/console/api/v2/usage/export`、`/console/api/v1/budgets/members` 出自非官方整理，官方 Zen 頁無此內容，無法證實；免費 `-free` 模型的 `User-Agent` anti-abuse 閘門出自非官方 issue） | Inference API Key（`OPENCODE_ZEN_API_KEY`，`oc_sk_...`） | **拿不到**：免費模型剩餘次數與 Zen 預付剩餘額度（用 inference key 無公開查詢端點）。<br>**可得**：呼叫端遇 429 `FreeUsageLimitError`（附 `retry-after`）或 402 `CreditLimitExceeded` 時登錄冷卻（此二錯誤碼來源為非官方 issue，見 `docs/research/quota-signals.md`，非官方文件）。 | **API Key (`OPENCODE_ZEN_API_KEY`)**（僅供派發；不建議用來主動試打免費模型）。 | **效期**：手動管理。<br>**風險／ToS**：非官方 `User-Agent` 試打免費模型會直接被 anti-abuse 擋 429（最長鎖 24h），故禁止探測試打。 | **官方文件**：`opencode.ai/docs/zen/`（2026-12-05 讀取，僅確認未列餘額端點）。<br>**非官方 issue**：429／402 錯誤碼與 UA 閘門（`docs/research/quota-signals.md`、`usage-data-sources.md`，`anomalyco/opencode/issues/42074`）。 |
| **OpenCode Go** (`opencode-go`) | **官方文件列有** `GET https://opencode.ai/inference/go/v1/usage`（Bearer，與 Go 推論同一把 key），回 `rolling`（5 小時）／`weekly`／`monthly` 三個 meter，各含 `status`、`percent`（0–100）、`resetsAt`；另有未查的本機 server `GET /api/experimental/usage/limits`（外部 repo，無法證實） | API Key（現行 `OPENCODE_ZEN_API_KEY`；官方頁寫「use the same key you use for Go」，缺 key 回 401；`oc_sk_` 前綴未證實） | **官方文件可得**：5 小時（月額度 20%）、週（50%，UTC 週一 00:00 重置）、月（100%）三個 meter 的使用百分比與 `resetsAt`；實機授權與欄位以實測確認，若拒訪則退回 `unavailable` + `manual_cooldown`。 | **API Key (`oc_sk_...`)**。 | **效期**：手動管理。<br>**風險／ToS**：端點已列於官方 `docs/go`，但官方未載穩定性承諾，仍須容忍變更或 403/404（退路 `manual_cooldown`）。 | **官方文件**：`opencode.ai/docs/go`（端點、meter 欄位、5h/週/月比例規則，2026-12-05 讀取；註：`opencode.ai/inference/go` 本身回 404，勿引用）。<br>**待實測（確認用）**：實機回應與授權（由本人放憑證後在主機做）。 |
| **OpenRouter** (`openrouter`) *(參考)* | 官方 REST API：`GET https://openrouter.ai/api/v1/key` | Bearer API Key（`OPENROUTER_API_KEY`） | **已拿到**：`free_model_daily_requests`（`free_daily`）、`limit`/`limit_remaining`（`credits`）、`usage_weekly`（`weekly_used_usd`）。 | **API Key (`OPENROUTER_API_KEY`)**。 | **風險／ToS**：官方文件明確支援，低風險。 | **已驗**：`lgwd/usage_openrouter.py`。<br>**官方文件**：`openrouter.ai/docs/api-reference/limits`（2026-12-05 讀取）。 |

### 2.2 回答本人「Token 還是 Session／Key」的核心結論

1. **API Key 管（`ollama-cloud`、`openrouter`、`opencode-go`；`opencode-zen` 僅供派發，無查詢端點）**：一律使用 **API Key**，安全、無輪替碰撞問題，直接由 Gateway 集中管理與輪替。
2. **Claude 管（`claude-personal`、`claude-company`）**：使用 **`claude setup-token` 產出的 1 年期 `CLAUDE_CODE_OAUTH_TOKEN`（Token 形式）** 交給 Gateway 執行未修改 `claude` CLI。比複製互動式 `/login` session 穩定得多，也不會與 worker 互相踢掉 refresh token。
3. **Codex 管（`chatgpt-personal`）**：沒有訂閱用 API key，只能用 **`auth.json`（Session 目錄）**。**保守操作建議**：**避免讓 Gateway 與 worker 共用同一份 `auth.json`**，理由為避免兩處同時 refresh（**推論**；`refresh_token` 單次輪替等說法未在官方文件找到，見 §2.1）。若要讓 Gateway 主動跑 `codex app-server`，Gateway 主機必須持有**獨立登入**的 `auth.json`（或僅單一主機持有並負責派發／查詢）；否則應維持由 worker sidecar 主動登錄冷卻。
4. **agy 管（`antigravity-gemini`、`antigravity-claude-oss`）**：**嚴禁抽取 OAuth token**（違反 Antigravity ToS 第 6 條，已證實）。因為官方文件未見用量 API，且 headless 下 `/usage` 是否可用未確認（推論不可用，待實測），短期建議**不放 `agy` 憑證進 Gateway 主機**，維持 `manual_cooldown`／`sidecar_report`。

---

## 3. 憑證放 Gateway 主機的方式與安全操作程序（本人放、AI 不碰值）

> **安全原則**：所有憑證值皆由**本人**在 Gateway 主機放置；AI 代理、公開 repo、`design.md`、HTTP 回應、log 與 SQLite `audit` 永遠不接觸、不紀錄、不回顯任何憑證值。凡涉及真機操作步驟標註 **`[本人單次授權]`**。

### 3.1 檔案系統路徑、權限與命名規範

沿用既有 `docs/deploy.md` 的系統帳號 `llmgw` 隔離架構：

| 憑證類型 | Gateway 主機路徑 | 擁有者與權限 | 檔名／鍵名規範 | 適用管線 |
|---|---|---|---|---|
| **Key / Token 環境檔**（既有） | `/var/lib/llmgateway/keys.env`（或加密來源：私有鍵庫 + `/etc/llmgateway/keys.pass`） | `llmgw:llmgw` `0600`（`keys.pass` 為 `root:llmgw` `0640`） | `UPPER_SNAKE_CASE`（對齊 `lgwd/keys.py:KEY_NAMES`） | `claude-personal`、`claude-company`、`ollama-cloud`、`openrouter`、`opencode-zen`、`opencode-go` |
| **獨立檔案／Session 目錄**（新增） | `/etc/llmgateway/credentials/<slot>/` 或 `/var/lib/llmgateway/credentials/<slot>/` | 目錄 `root:llmgw` `0750`（若 CLI 需寫入 refresh token 如 `codex`，則為 `llmgw:llmgw` `0700`）；內含檔案 `0600` | `<slot>` 採小寫 `kebab-case`，如 `codex-chatgpt-personal` | `chatgpt-personal`（`CODEX_HOME`）、選配 `agy-local-login` |
| **systemd `LoadCredential` 來源**（選配，推薦給只讀單檔憑證） | `/etc/llmgateway/cred-store/<slot>` | `root:root` `0600` | `<slot>` 與訂閱 Map 一致 | 任何唯讀單一 key/token 檔 |

### 3.2 systemd 讀取方式

- **方式 A（`keys.env`，相容現行 `deploy/llmgateway-run`）**：
  - `llmgwd` 啟動參數 `--keys /var/lib/llmgateway/keys.env`，由 `KeyStore` 讀入記憶體並支援 `keysync` 原子換檔重載。
- **方式 B（systemd `LoadCredential=`，最小權限唯讀單檔；**尚未實作**：`deploy/units/llmgateway.service` 目前只有 `keys.pass`，`systemd_cred` 的 `CredentialRef` 為 tasks 1.1 新增）**：
  - 於 `/etc/systemd/system/llmgateway.service.d/credentials.conf` 加入：
    ```ini
    [Service]
    LoadCredential=claude-personal-oauth:/etc/llmgateway/cred-store/claude-personal-oauth
    ```
  - systemd 在啟動 `llmgateway.service` 時會將憑證掛載於唯讀的 `$CREDENTIALS_DIRECTORY/<slot>`，只有該服務行程可讀，服務外 `llmgw` 帳號無權直接讀取 `/etc/llmgateway/cred-store/`。
- **方式 C（Session 目錄型，如 `codex`）**：
  - `CODEX_HOME` 寫成 systemd 環境設定（drop-in 的 `Environment=CODEX_HOME=/var/lib/llmgateway/credentials/codex-chatgpt-personal`），此目錄值是路徑而非秘密；`lgwd` 執行子行程時透過白名單環境變數傳入目錄路徑，**絕不**把 `auth.json` 內容讀入 HTTP 回應或拼進 CLI argv。

### 3.3 本人放置、輪替與撤銷逐步驟

1. **初次放置憑證 `[本人單次授權]`**：
   - API Key / `setup-token`：透過私有鍵庫（`keys.env.enc`）新增對應鍵值後於 Gateway 主機執行金鑰同步，或直接以 `root` 寫入 `/etc/llmgateway/cred-store/<slot>`（`chmod 0600`）並設定 systemd drop-in。
   - 若啟用 `codex`（`chatgpt-personal`）：**[本人單次授權]** 在 Gateway 主機先以 `sudo install -d -o llmgw -g llmgw -m 0700 /var/lib/llmgateway/credentials/codex-chatgpt-personal` 建目錄，再以 `sudo -u llmgw env CODEX_HOME=/var/lib/llmgateway/credentials/codex-chatgpt-personal codex login` 親自登入；此路徑須與服務的 `CODEX_HOME` 一致。驗證僅檢查 `sudo -u llmgw test -s /var/lib/llmgateway/credentials/codex-chatgpt-personal/auth.json` 的結果（存在且非空），不讀取或回顯憑證。建議不從 worker 複製 `auth.json`。
   - 設定訂閱 Map 並執行驗證（如 `llmgwctl check` 與實機單次探測檢查 `[本人單次授權]`）。
2. **輪替（Rotation）`[本人單次授權]`**：
   - 更新 `keys.env`（原子替換後 `KeyStore.reload()` 自動生效）或更新 `/etc/llmgateway/cred-store/<slot>` 後 `systemctl restart llmgateway.service`；對 `setup-token` 建議於到期前（< 1 年）重新執行 `claude setup-token` 替換。
3. **撤銷（Revocation）`[本人單次授權]`**：
   - 上游平台撤銷 token／key，並將 Gateway 主機對應鍵設為空字串或移除目錄檔案（`rm -f`）；`KeyStore`／Fetcher 下次檢查即視為 `no_key`（`deployed=False`），`availability_status` 轉為 `unknown (no_key)`，不留舊快取。

### 3.4 抓取器只讀不印、Log 遮罩與失敗回報規則

- **只讀不印**：
  - `KeyStore`、`CredentialMaterial` 實作 `__repr__` 恆回傳 `"<KeyStore>"`／`"<CredentialMaterial>"`。
  - Token／Key 只透過子行程白名單環境變數（如 `CLAUDE_CODE_OAUTH_TOKEN`）或 HTTP `Authorization` header 傳遞，**嚴禁**放入 CLI `argv`（防止 `ps` 洩漏）、`stdout`、`stderr` 或暫存檔案（除非原版 CLI 本身需要目錄如 `CODEX_HOME`）。
- **Log 遮罩與不洩漏**：
  - 捕捉網路、子行程與 JSON 解析例外時，**只記錄固定 `reason` 碼與例外型別名稱（`type(exc).__name__`）**，絕不記錄 `str(exc)`、HTTP header、request/response body 或子行程 stdout/stderr 原文。
  - 若有任何防護性日誌組裝，對常見憑證前綴（`sk-`、`oc_sk_`、`Bearer `、`eyJ`）強制套用遮罩函式替換為 `***REDACTED***`。
- **失敗回報而不洩漏**：
  - 驗證或憑證讀取失敗時，對外僅回傳固定 `reason` 列舉碼（`no_key`、`upstream_error`、`rate_limited`、`timeout`、`parse_error`、`no_windows`、`stale_expired`、`internal`、`unavailable`、`not_fetched_yet`）與目標 `subscription_id`，不附帶路徑、帳號名或原始錯誤字串。

---

## 4. `GET /v1/availability` 介面、狀態分類與冷卻補齊

### 4.1 為什麼保留 `GET /v1/availability` 作為輸出面

- `GET /v1/usage` 鎖定 12 鍵精簡格式（`openspec/specs/usage-reporting/spec.md`），不含 `pipes`、冷卻、同桶關係與 `freshness`。
- `GET /v1/subscriptions` 與 `GET /v1/resolve` 已有既有消費端與嚴格回歸契約，維持零變更。
- 因此保留 `GET /v1/availability`（以及 `lgw.client.Client.availability`、`llmgwctl availability`）作為抓取器快取與冷卻狀態的統一唯讀輸出面。

### 4.2 HTTP 端點與認證授權規則

- **方法與路徑**：`GET /v1/availability`（其他方法回 `404 not_found`）。
- **Query 參數**（皆選填；`""` 視為未給、空白字元視為非空字串；已知參數重複回 `400 bad_request`；未知參數忽略）：
  - `subscription`（與 `role` 互斥；不在 `policy.subscriptions` 回 `404`）
  - `role`（須同時帶 `agent`；不在 `ROLES`/`policy.roles` 回 `404`；成員集合與 `GET /v1/roles/{role}` 相同，`rank` 為 `1..n`）
  - `agent`（僅帶 `role` 時合法；須在 `AGENTS` 中）
  - `data`（僅帶 `role` 時合法；須在 `PRIVACY_LEVELS` 中，預設 `"real"` 與 `policy.roles[role].floor` 取較嚴者）
- **驗證順序**：framing → 驗章 →（`PASS` 時）解析 query 形狀並執行 `authorize` → 授權拒絕先於 query 形狀 `400` → service 層檢查（`400` 先於 `404`）。
- **認證三模式（暫定 Q1 方案 A：新增 `"availability"` op 至 `OPS`）**：
  - `off`（預設）：不驗章直接回結果；
  - `warn`：記認證事件後 continue（body 未讀完除外）；
  - `enforce`：依序回 `401 unauthorized` / `403 forbidden` / `429 rate_limited` / `503 auth_unavailable`。

### 4.3 回應 JSON 結構（`schema: 1`）

- **頂層**：`schema`（`1`）、`as_of`（RFC 3339 UTC）、`filter`（`subscription`, `role`, `agent`, `data`）、`buckets`（`set(buckets.keys()) == {s["bucket_id"] for s in subscriptions}`）、`subscriptions`。
- **每個桶物件**：`bucket_id`、`scope`（`"shared_models"` | `"subscription"` | `"multi_pipe"` | `"unknown"`）、`subscriptions`、`shared_account_group`（`agy-gemini-shared` 與 `agy-claude-shared` 為 `"agy-local-login"`，其餘 `null`）、`note`、`any_cooling`、`cooling_subscriptions`、`cooling_models`。
- **每個訂閱物件**：
  - 基本：`id`、`provider`、`kind`、`agents`、`priority`、`privacy`、`rank`、`deployed`、`available`
  - 狀態：`availability_status`（`"available"` | `"cooling"` | `"exhausted"` | `"unknown"`）、`availability_reason`、`pipe_statuses`（逐管 `"available"` | `"exhausted"` | `"unobserved"`）、`bucket_id`
  - 冷卻：`cooldown`（`{"until", "recorded_by", "recorded_at", "signal"} | null`）、`model_cooldowns`、`available_again_at`
  - 用量與新鮮度：`usage`（9 鍵，與 `/v1/subscriptions` 一致）、`weekly_used_usd`、`weekly_used_usd_fetched_at`、`freshness`（`fetched_at`, `age_seconds`, `ttl_seconds`, `stale`, `source_kind` = `"gateway_probe"` | `"sidecar_report"` | `"manual_cooldown"` | `"none"`）。

### 4.4 `pipe_statuses` 與保守 `availability_status` 判定規則

Go 的 `PIPE_TABLE` 新增來源 `opencode-go-api-usage`，三個 pipe ID 為 `rolling`、`weekly`、`monthly`，皆 `models=["*"]`、`models_except=[]`；內部窗口鍵同 ID，須擴充 `FetchResult`／組裝以保留第三窗，既有 `/v1/usage` 12 鍵不變。官方 [docs/go](https://opencode.ai/docs/go/) 定義 `percent` 為已用量（0–100 整數），各窗 `remaining_percent = 100 - percent`，`resetsAt` 映射 `resets_at`；缺窗為 `unobserved`。三窗均約束同一訂閱，桶 scope 為 `subscription`、非 `multi_pipe`；任一已觀測窗歸零即 `exhausted`，否則缺窗回 `unknown (partial_windows)`。

1. **`pipe_statuses` 獨立計算**：
   - `usage.source` 不在 `PIPE_TABLE` → `{}`。
   - `usage.status != "ok"` 或 `usage.stale == True` → `PIPE_TABLE[source]` 全部應有管線皆標 `"unobserved"`。
   - 否則逐管比對：`remaining_percent <= 0` → `"exhausted"`；`> 0`（含 `0.2`）→ `"available"`；缺失或已過重置時刻 → `"unobserved"`。
2. **`availability_status` 保守四態（第一個命中生效）**：
   - 定義 `is_multi_pipe(sub) := (bucket_for(sub).scope == "multi_pipe")`（未列於固定表之訂閱 fallback 為 `bucket_id = "sub:" + id`、`scope = "unknown"`，故 `is_multi_pipe` 為 `False`）。
   - (1) `deployed == False` → `"unknown"`（`no_key`）
   - (2) 存在有效整把冷卻（`cooldown is not None`）→ `"cooling"`（`subscription_cooling`）
   - (3) `usage.status != "ok"` → `"unknown"`（`usage.reason`）
   - (4) `usage.stale == True` → `"unknown"`（`stale_usage`）
   - (5a) `pipe_statuses` 為空 → `"unknown"`（`no_pipes`）
   - (5b) 存在任一 `"unobserved"` 管線：若 `not is_multi_pipe(sub)` 且至少一管 `"exhausted"` → `"exhausted"`（`usage_exhausted`）；其餘含 `"unobserved"` → `"unknown"`（`partial_pipes` 或 `partial_windows`）
   - (5c) 全管已觀測：`multi_pipe` 全零回 `"exhausted"`、混合回 `"available"`（`partial_pipe_exhausted`）、全正回 `"available"`；非 `multi_pipe` 任一零回 `"exhausted"`（`usage_exhausted`）、全正回 `"available"`。

### 4.5 受控冷卻登錄補齊（互補機制，精簡保留）

針對無法透過 Gateway 主動取得餘額（如 `agy`、`opencode-zen` 免費）或請求中途突發 429 的情境，保留受控冷卻登錄補齊：

- `POST /v1/subscriptions/{id}/cooldown` 新增選填白名單欄位（不收自由文字，非白名單一律 `400 bad_request`）：
  - `reporter`: `("sidecar", "pm", "pmo", "operator", "other")`
  - `signal`: `("claude_limit", "zen_free_limit", "zen_go_limit", "credit_limit", "codex_limit", "openrouter_limit", "ollama_limit", "manual", "other_quota_signal")`（`cli_replace` 僅供 CLI 內部使用）
- **信任邊界**：有已驗證 `principal` → `recorded_by = "principal:" + principal`（寫入 `audit.principal`）；無已驗證 `principal` → `audit.principal = NULL`，有合法 `reporter` 時 `recorded_by = "claimed:" + reporter`；CLI `--until` → `"cli:" + os_user`（不合 `^[a-zA-Z0-9._-]{1,64}$` 降級為 uid）。
- **防 ABA 機制（`writer_gen` + `context_seq`）**：
  - `cooldowns`／`model_cooldowns` additive 新增 `recorded_by`、`recorded_at`、`signal`、`context_seq`；`audit` 新增 `signal`、`claimed_reporter`、`writer_gen` 與索引 `idx_audit_sub_action_seq`。
  - 新版寫入 `audit` 恆設 `writer_gen = "v2"`，狀態表僅在較晚 `until`（或無列／replace）更新並綁定 `context_seq = audit.seq`。
  - 讀取必須在同一個 `Store.txn()`（或單句 SQL 快照）內檢查：若 `context_seq IS NULL` 或 `EXISTS (seq > context_seq AND subscription = S AND 目標匹配 AND action IN ('cooldown','cooldown_replace','cooldown_clear') AND writer_gen IS NULL)`，則將過時上下文投影為 `null`。保留 `Store.model_cooldowns_of` 3 欄投影給舊端點。
- `lgw.client.Client` 新增 `availability(...)` 與 `cooldown(..., reporter=None, signal=None)`；`lgw/signals.py` 的 `Signal` 新增選填白名單 `signal`；新增 `llmgwctl availability`。

---

## 5. 與 `resolve` 及 `#390` 的邊界、安全邊界與部署順序

- **`resolve` 分工**：#389 不改 resolve；抓取器只寫自己的記憶體用量快取，不寫冷卻表。冷卻登錄仍經 `POST /v1/subscriptions/{id}/cooldown`，含 §4.5 的欄位補齊。`GET /v1/availability` 與 `llmgwctl availability` 為純唯讀。
- **`#390` 邊界**：#390 v1 的 `open_with_fallback` 只用 resolve 與 cooldown POST，不讀 `/v1/availability`。該端點只提供訂閱／管線／桶層級客觀事實，不提供模型鏈格。#389 的 `/v1/availability` 與抓取器快取日後可作為 #390 後續 change 的 `AvailabilitySource` 資料來源；Gateway 逐格容錯、`exclude_model` 與來源介面均屆時另行設計。
- **升級與退版順序**：先升級 `lgwd`（DB additive 遷移 → Fetcher/Adapter → Service → HTTP `"availability"` op），再安裝含 `"availability"` op 的新版認證名冊與 `client`/`llmgwctl`；退版前必須先安裝移除 `"availability"` 且更高世代的名冊再降級 `lgwd`。

---

## 6. 契約清單（`C-1`～`C-19`，含拒絕條件）

| 編號 | 契約描述 | 可驗測試描述（正向、拒絕與邊界條件） |
|---|---|---|
| `C-1` | `GET /v1/availability` 預設全量回傳 | 正向：無參數回 `200`，含 `schema=1`、`as_of`、`filter`（全 `null`）、`buckets`、`subscriptions`（依 `priority, id` 排序，`rank=null`）。拒絕：`POST`/`PUT`/`DELETE` 回 `404`。 |
| `C-2` | Query 參數篩選、空字串、互斥與反向一致性 | 正向：`?subscription=claude-personal` 只回該筆；`?role=impl&agent=opencode&data=public` 依 `order` 排序附 `rank=1..n`；`?subscription=` 視為未給；未知參數忽略；`set(buckets.keys()) == {s["bucket_id"] for s in subscriptions}`。拒絕：`?subscription=%20` → `404`；未知 `subscription`/`role` → `404`；缺 `agent`、無 `role` 帶 `agent`/`data`、互斥、重複參數、未知 `agent`/`data` → `400`；空結果回 `[]`/`{}`。 |
| `C-3` | `pipe_statuses` 三態與保守 `availability_status` | 正向：`deployed=true`＋無冷卻＋`stale=false`＋全管 `available` → `available`；整把冷卻 → `cooling`；`multi_pipe` 混合 → `available (partial_pipe_exhausted)`；全零 → `exhausted`；非 `multi_pipe` 任一歸零 → `exhausted (usage_exhausted)`。拒絕／邊界：`deployed=false` → `unknown (no_key)`；`not_applicable` → `unknown (unavailable)`；`stale=true` → `unknown (stale_usage)` 且 `pipe_statuses` 全 `unobserved`；無 `PIPE_TABLE` → `unknown (no_pipes)`；未觀測完整且無已觀測 `exhausted` → `unknown (partial_pipes / partial_windows)`；`0.2` 不算用盡。 |
| `C-4` | 同桶共用關係、命名空間 fallback 與反向一致性 | 正向：`antigravity-gemini` 回 `agy-gemini-shared`、`antigravity-claude-oss` 回 `agy-claude-shared`（皆帶 `shared_account_group="agy-local-login"`），模型冷卻列於 `cooling_models`；`chatgpt-personal` 回 `scope="unknown"`。拒絕／邊界：未收錄固定表之新訂閱 fallback 為 `bucket_id="sub:<id>"`、`scope="unknown"`，絕不與固定桶碰撞。 |
| `C-5` | 資料新鮮度（`freshness`） | 正向：`gateway_probe` 有效快取時 `age_seconds >= 0`、`ttl_seconds > 0`、`stale=false`；無 fetcher 但有有效冷卻時 `source_kind="manual_cooldown"`、`fetched_at=null`。負例：無 fetcher 且無冷卻（或已過期）→ `source_kind="none"`、`age_seconds=null`、`ttl_seconds=null`、`stale=null`。 |
| `C-6` | 受控冷卻欄位寫入與驗證順序 | 正向：`POST /cooldown` 帶合法 `{until, reporter, signal}` 回 `204`；純 `{until}` 仍回 `204`。拒絕：未知 id 先回 `404`；缺 `until` 回 `400`；壞 `until` 先於壞 `signal`；非白名單 `reporter`/`signal` 回 `400 bad_request`；較早 `until` 不覆寫較晚上下文但寫入 `audit`。 |
| `C-7` | `recorded_by`、`audit.principal` 與 `claimed_reporter` | 正向：`enforce` 驗章通過帶 `reporter` 時 `audit.principal="<id>"`、`recorded_by="principal:<id>"`、`claimed_reporter` 記該值。負例：`off` 或 `warn` 無簽／壞簽時 `audit.principal=NULL`、`recorded_by="claimed:<reporter>"`。 |
| `C-8` | 憑證與敏感字串不進輸出／log／audit（拒絕條件） | 正向：合法白名單寫入與正常抓取運作正常。拒絕：(a) 傳入 `sk-secret`／`10.0.0.1`／路徑／控制字元進 `reporter`/`signal` 一律 `400` 不落盤；(b) 模擬 adapter 拋含金鑰字串的例外、或回應含疑似 token 字串，確認 HTTP 回應、DB `audit`、log 與 CLI 輸出皆**絕不**含任何憑證或測試 canary 字串。 |
| `C-9` | `llmgwctl cooldown-clear` 與防 ABA（`writer_gen` + `context_seq`） | 正向：`cooldown-clear --until` 寫入 `cli:<os_user>`（不合字元集降級 uid）、`signal="cli_replace"`、`writer_gen="v2"`、`context_seq`。負例：模擬舊版（`writer_gen=NULL`）`A→B→A`、同值 `A→A`、併發注入，同 `Store.txn()` 快照下上下文投影為 `null`；同訂閱 `resolve` 列或別的訂閱／模型舊寫入不得使本筆失效。 |
| `C-10` | 既有端點零破壞與讀取投影分離 | 寫入新冷卻欄位與新增 adapter 後，`GET /v1/subscriptions`、`GET /v1/usage`（仍恰 12 鍵）、`GET /v1/roles/{role}`、`GET /v1/resolve` 與 `Store.model_cooldowns_of` 輸出結構與鍵集完全不變。 |
| `C-11` | `llm.db` additive 遷移與冪等 | 舊 `llm.db` 自動補欄且舊列可讀（上下文 `null`）；重複開 `Store` 冪等；唯讀／毀損 DB 正常失敗不吞錯。 |
| `C-12` | Adapter 失敗隔離與快取過期處理 | 正向：快取未過期時命中記憶體快取不觸發背景執行緒。負例／故障：(a) 單一 adapter 阻塞逾時、拋例外、或回非 `FetchResult` 時，`GET /v1/availability` 仍立即回 `200`，該管落為 `unknown`（`timeout` / `internal` / `not_fetched_yet`），其餘訂閱完全不受影響；(b) 快取超過 TTL 後 `freshness.stale=true`、`pipe_statuses` 轉 `unobserved`、`availability_status` 轉 `unknown (stale_usage)`，超過 6h 轉 `stale_expired`。 |
| `C-13` | `off` / `warn` / `enforce` 三模式與名冊退版 | `off` 無簽 `200`；`warn` 記事件續跑；`enforce` 驗 `401`／`403`（`403` 先於 query `400` 且不呼叫 service）／`429`／`503`；舊版 `lgwd` 拒載含 `"availability"` 之名冊。 |
| `C-14` | `lgw.client.Client` 與 `lgw.signals` 擴充 | `Client.availability(...)` 正確編碼 query；`Client.cooldown` 無多餘鍵；`signals` 工廠填預設白名單 `signal`；對舊 server 回 404。 |
| `C-15` | `llmgwctl availability` CLI 輸出與結束碼 | 表格與 `--json` 正常回 `0`；參數錯誤回 `2`；連線／401／404 回 `1`。 |
| `C-16` | 訂閱 Map 驗證與路徑安全（拒絕條件） | 正向：`env_key`／`systemd_cred`／`dir` 合法映射正確解析並傳入 `CredentialMaterial`（`repr` 不含值）。拒絕：含 `..` 路徑穿越、指向不在允許前綴的任意路徑、或指向不存在憑證檔時，啟動或重載拒絕載入該筆（該管標 `no_key` 或啟動檢查失敗），絕不讀取越權檔案。 |
| `C-17` | `OllamaUsageAdapter` 新方案月 USD 額度解析 | 正向：含 `included.balance_usd`、`allowance_usd`、`period.until` 時，正確計算剩餘百分比並保留 `purchased.balance_usd` 判斷；舊版 `session`/`weekly` 格式維持相容。負例：`allowance_usd <= 0`、負數、非有限 float 或型別錯誤回 `parse_error`，不推測 100%。 |
| `C-18` | `OpenCodeGoUsageAdapter` 契約 | mock HTTP：rolling/weekly/monthly 的已用百分比 30/40/50 映射剩餘 70/60/50、reset 時間保留，狀態 `available`；任一窗 100 → `exhausted`；缺窗且其他窗未耗盡 → `unobserved`、`unknown (partial_windows)`。未部署或缺 key → `unknown (no_key)`；403/404 → 固定 `upstream_error` 並退避，不輸出上游內容或 key。 |
| `C-19` | 選配 `CodexUsageAdapter` 契約（僅啟用時） | mock 子行程：`account/rateLimits/read` 解析 `primary`/`secondary`（欄位待實測）；逾時、非 0 退出或憑證過期回固定失敗碼並退避，不輸出 `auth.json` 或 token。未啟用時維持 `not_applicable`，不阻擋 Go 驗收。 |

---

## 7. 開放問題與需本人決定的選項

> **注意**：以下開放問題須待本人裁定後，才依 `tasks.md` 進入實作；若本人變更選擇，須同步更新對應的 `spec.md`、`tasks.md` 與本設計文件。

| # | 問題 | 選項與代價 | 建議與實作優先序 |
|---|---|---|---|
| **P-Order** | **哪些管先做？**（實作分期） | **第一梯隊（立即可做、官方有文件）**：`claude-personal`（沿用）、`openrouter`（沿用）、`ollama-cloud`（擴充新方案 USD 解析）、`opencode-go`（官方文件列有 `inference/go/v1/usage`；只需放 key 實測確認，adapter 優先級提高）。<br>**第二梯隊（須本人放憑證並實機驗證後納入）**：`chatgpt-personal`（驗獨立 `auth.json` + `codex app-server`，欄位為推論）。<br>**高機率不可行（實測為確認）**：`claude-company`（依官方文件 Team／Enterprise 不吐 `rate_limits`，退路 `manual_cooldown`）。<br>**維持被動冷卻**：`antigravity-gemini`、`antigravity-claude-oss`、`opencode-zen`（免費）。 | **建議分兩梯隊**：P1/P2 先做訂閱 Map＋Fetcher 重構＋`ollama-cloud` USD＋`opencode-go`；第二梯隊依實機測試結果決定開啟。 |
| **Cred-Host** | **本人要在 Gateway 主機放哪些憑證？** | 1. `CLAUDE_PERSONAL_OAUTH_TOKEN`（`setup-token`）與 `CLAUDE_COMPANY_OAUTH_TOKEN`（放 `keys.env`）<br>2. `OLLAMA_API_KEY`、`OPENROUTER_API_KEY`、`OPENCODE_ZEN_API_KEY`（放 `keys.env`）<br>3. `chatgpt-personal`：是否要在 Gateway 主機獨立做一次 `codex login`（**注意：建議不複製 worker 的 `auth.json`**，避免兩處同時 refresh，推論），還是維持由 worker sidecar 回報？<br>4. `agy`：建議**不放**進 Gateway 主機（無用量 API 且 ToS 嚴禁抽 token）。 | **建議**：1、2 放 `keys.env`；3 視本人是否願意為 Gateway 獨立登入（否則維持 sidecar 冷卻）；4 不放。 |
| **Q1** | `LGWD_AUTH_MODE=enforce` 下 `availability` 的授權 `ops` 名稱 | **(A) 新增 `"availability"` 至 `OPS`**：權限邊界清楚，升級須先升 `lgwd` 再裝新名冊，退版須先裝移除名冊再降級 `lgwd`。<br>**(B) 共用 `"usage"` op**：無名冊退版風險，但無法分開授權 `/v1/usage` 與 `/v1/availability`。 | **暫定 (A)** |
| **Q2** | `antigravity-gemini` 與 `antigravity-claude-oss` 的桶關聯呈現 | **(A) 兩個獨立 `bucket_id` 並附 `shared_account_group: "agy-local-login"`**：對齊官方分組又提示同帳號。<br>**(B) 合併為單一 `bucket_id`**：簡化但與官方分組不符。 | **暫定 (A)** |
| **Q3** | `ollama-cloud` 新方案（月美金額度）API 解析是否納入 `#389` | **(A) 納入本次 `#389` 後續實作梯隊（P2）**：`docs.ollama.com/api/balance` 官方文件已載明 `included.balance_usd`／`allowance_usd`／`period` 與 `purchased.balance_usd`，可直接納入 `OllamaUsageAdapter`。<br>**(B) 另開子單**：延後支援新方案。 | **暫定 (A)（隨 v2 抓取器一併納入）** |
| **Q4** | `sidecar_report` 主動上報餘額端點是否納入 `#389` | **(A) 僅預留 `source_kind: "sidecar_report"` 語意**：主體改為 Gateway 內建抓取器後，大多數可探測管線由 Gateway 自己抓，無需另開未驗證餘額上報端點，無法探測者（`agy`、`opencode-zen` 免費）走受控冷卻登錄即可。<br>**(B) 同步新增 `POST /v1/subscriptions/{id}/usage`**：增加寫入面與信任邊界複雜度。 | **暫定 (A)** |
