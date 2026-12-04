# Design: 查詢各訂閱的餘額／可用性（LLMGateway#389）

## 1. 查詢介面設計（HTTP、`lgw.client`、`llmgwctl`）

### 1.1 為什麼新增 `GET /v1/availability`，而非直接改動 `GET /v1/usage` 或 `GET /v1/subscriptions`

- `openspec/specs/usage-reporting/spec.md` 鎖定 `GET /v1/usage` 每筆「鍵集恰為十二個」（`id`, `kind`, `status`, `source`, `fetched_at`, `stale`, `reason`, `note`, `session`, `weekly`, `weekly_used_usd`, `weekly_used_usd_fetched_at`），且不含 `pipes` 與冷卻。
- `GET /v1/subscriptions` 與 `GET /v1/resolve` 已有既有消費端與嚴格回歸契約。
- 因此保留所有既有端點逐欄位不變，新增唯讀端點 `GET /v1/availability` 作為人、sidecar、PM 與 `#390` 的統一查詢介面。

### 1.2 HTTP 端點：`GET /v1/availability`

- **方法與路徑**：`GET /v1/availability`（其他 HTTP 方法回 `404 not_found`，與 `/v1/usage` 一致）。
- **Query 參數（皆選填；沿用 `lgwd/http.py:_query` 的 form 解碼規則：空白值＝沒給；已知參數重複出現→ `400 bad_request`；未知參數忽略）**：
  - `subscription`：指定單一訂閱 id。若不在 `policy.subscriptions` 中 → `404 not_found`。
  - `role`：依角色篩選候選訂閱（須同時給 `agent`；若給了 `role` 但未給 `agent` → `400 bad_request` (`missing: ["agent"]`)；若 `role` 不在 `lgwd.policy.ROLES` 或不在 `policy.roles` → `404 not_found`）。
  - `agent`：只在使用 `role` 時有意義（若未給 `role` 卻給了 `agent` → `400 bad_request`）；必須在 `lgwd.policy.AGENTS` 中（否則 `400 bad_request`）。
  - `data`：只在使用 `role` 時有意義（若未給 `role` 卻給了 `data` → `400 bad_request`）；必須在 `lgwd.policy.PRIVACY_LEVELS` 中（否則 `400 bad_request`）；省略時預設 `"real"`，並與 `policy.roles[role].floor` 取較嚴者。
  - `subscription` 與 `role` 互斥：同時提供兩者 → `400 bad_request`。
- **認證與授權**：
  - 預設 `LGWD_AUTH_MODE=off`（#222 期外）時不要求簽章，與既有端點一致。
  - 在 `warn`／`enforce` 模式下，納入 `lgwd/http.py` 的預驗章 framing（`framing.inspect` + 號誌 + `AuthGate.authenticate`）與授權檢查（`lgwd/auth_authz.py:authorize`）。
  - `lgwd/auth_registry.py:OPS` 新增 `"availability"`；授權僅檢查操作權限（`availability in permissions.ops`），不依訂閱或專案設限。未授權時 `enforce` 回 `403 forbidden`（`forbidden_op`），驗章失敗回 `401 unauthorized`、`429 rate_limited`、`503 auth_unavailable`。
- **錯誤碼彙整**：
  - `400 bad_request`：已知參數重複、`agent`/`data` 未搭配 `role`、`role` 缺 `agent`、`subscription` 與 `role` 並用、未知 `agent`、未知 `data`。
  - `404 not_found`：未知 `subscription`、未知 `role`、非 GET 方法。
  - `401 unauthorized` / `403 forbidden` / `429 rate_limited` / `503 auth_unavailable`：僅在 `warn`／`enforce` 模式觸發。
- **背景取用量觸發語意**：
  - 與 `GET /v1/subscriptions` 及 `GET /v1/usage` 相同：查詢路徑只讀記憶體快取與 SQLite `cooldowns`/`model_cooldowns`，**不做同步網路或子行程 I/O**；若該訂閱有啟用且已部署的 fetcher 且快取已過 TTL、不在退避期、無 in-flight，才在背景執行緒非同步觸發一次（single-flight）。

### 1.3 回應 JSON Schema（`schema: 1`）

```json
{
  "schema": 1,
  "as_of": "2026-12-04T23:10:00Z",
  "filter": {
    "subscription": null,
    "role": null,
    "agent": null,
    "data": null
  },
  "buckets": {
    "agy-gemini-shared": {
      "bucket_id": "agy-gemini-shared",
      "scope": "shared_models",
      "subscriptions": ["antigravity-gemini"],
      "shared_account_group": "agy-local-login",
      "note": "antigravity-gemini 內所有允許模型共用同一個 Gemini 5h／週額度桶。",
      "any_cooling": false,
      "cooling_subscriptions": [],
      "cooling_models": []
    }
  },
  "subscriptions": [
    {
      "id": "claude-personal",
      "provider": "anthropic",
      "kind": "claude-subscription",
      "agents": ["claude-code"],
      "priority": 40,
      "privacy": "real",
      "deployed": true,
      "available": true,
      "availability_status": "available",
      "availability_reason": null,
      "bucket_id": "claude-personal",
      "cooldown": null,
      "model_cooldowns": {},
      "available_again_at": null,
      "usage": {
        "status": "ok",
        "source": "claude-statusline",
        "fetched_at": "2026-12-04T23:00:00Z",
        "stale": false,
        "reason": null,
        "note": null,
        "session": {"remaining_percent": 82, "resets_at": "2026-12-05T02:00:00Z"},
        "weekly": {"remaining_percent": 65, "resets_at": "2026-12-08T00:00:00Z"},
        "pipes": [...]
      },
      "weekly_used_usd": null,
      "weekly_used_usd_fetched_at": null,
      "freshness": {
        "fetched_at": "2026-12-04T23:00:00Z",
        "age_seconds": 600,
        "ttl_seconds": 1800,
        "stale": false,
        "source_kind": "gateway_probe"
      }
    }
  ]
}
```

### 1.4 `lgw.client` 與 `llmgwctl` 介面

- **`lgw.client.Client`**：
  - 新增 `availability(subscription: str | None = None, *, role: str | None = None, agent: str | None = None, data: str | None = None) -> Result`，打 `GET /v1/availability[?...]`，走既有 `_send("GET", ...)` 與 SSHSIG 簽章機制。
- **`llmgwctl` 子命令**：
  - 新增 `llmgwctl availability [--subscription ID] [--role ROLE --agent AGENT [--data LEVEL]] [--json]`（實作於 `lgwctl/availability.py`）。
  - 人類可讀表格預設顯示：`id`、`availability_status`（可用／冷卻中／額度用盡／未知）、`bucket_id`、主要餘額／原因、冷卻（含 `until`、`recorded_by`、`raw_text` 摘要）、新鮮度（`age_seconds` / `source_kind`）；帶 `--role` 時前置 `rank` 欄。
  - `--json` 輸出伺服器原樣 JSON，供 `#390` 或腳本直接解析。
  - 既有 `llmgwctl usage` 維持完全不變，確保既有工具與腳本零破壞。

---

## 2. 每訂閱回傳內容與狀態判定規則

### 2.1 `availability_status` 四態判定（嚴格不猜測）

依序判定，第一個命中者生效：

1. `deployed == False`：
   - `availability_status = "unknown"`
   - `availability_reason = "no_key"`
2. 存在有效整把冷卻（`cooldown is not None`，即 `cooldown.until > as_of`）：
   - `availability_status = "cooling"`
   - `availability_reason = "subscription_cooling"`
3. `usage.status == "ok"` 且至少一個有效窗口（`session` 或 `weekly` 之 `resets_at > as_of`）的 `remaining_percent <= 0`（註：`0.2` 不算用盡）：
   - `availability_status = "exhausted"`
   - `availability_reason = "usage_exhausted"`
4. `usage.status == "ok"`（且至少有一個有效窗口 `remaining_percent > 0`，或只有有效 `pipes` 如 OpenRouter `credits` > 0）：
   - `availability_status = "available"`
   - `availability_reason = null`
5. 其他情況（`usage.status` 為 `"unknown"` 或 `"not_applicable"`，且無整把冷卻）：
   - `availability_status = "unknown"`
   - `availability_reason = usage.reason`（例如 `"unavailable"`、`"not_fetched_yet"`、`"disabled"`、`"timeout"`、`"no_windows"` 等）。

> **不猜測原則**：對於 `not_applicable`（如 `antigravity-gemini`、`chatgpt-personal`、`opencode-zen`、`opencode-go`）或 `unknown`（如 `ollama-cloud` 新方案回傳 `no_windows`、或尚未取過 `not_fetched_yet`），只要沒有整把冷卻，**一律回 `"unknown"` 並附原因**，絕不因「沒被登錄冷卻」就假設可用或回報 `100%`。同時保留舊版布林欄位 `available = deployed and (cooldown is None)`，讓消費端可區分「沒有冷卻且已部署」與「已實測有餘額」。

### 2.2 同桶共用關係（`buckets`）

依 `docs/model-rotation.md` 與既有實作定義靜態桶對應（放置於 `lgwd/providers.py` 或 `lgwd/policy.py` 的固定表）：

| `bucket_id` | 成員訂閱 | `scope` | 說明 |
|---|---|---|---|
| `agy-gemini-shared` | `antigravity-gemini` | `shared_models` | 「共用 Gemini 桶」：組內 14 個模型（Neon、Carbon、Hydrogen、Orchestrator）共用同一個 5h／週額度池。 |
| `agy-claude-shared` | `antigravity-claude-oss` | `shared_models` | 「共用 Claude 桶」：組內 6 個 Claude 模型共用同一個 5h／週額度池。 |
| `claude-personal` | `claude-personal` | `subscription` | 獨立帳號桶（`five_hour` + `seven_day`）。 |
| `claude-company` | `claude-company` | `subscription` | 獨立帳號桶（`five_hour` + `seven_day`）。 |
| `openrouter` | `openrouter` | `multi_pipe` | `:free` 模型共用 `free_daily` 每日桶；付費模型共用 `credits` 桶。 |
| `ollama-cloud` | `ollama-cloud` | `subscription` | 帳號級額度桶。 |
| `opencode-zen` | `opencode-zen` | `subscription` | 帳號級額度桶。 |
| `opencode-go` | `opencode-go` | `subscription` | 帳號級額度桶。 |
| `chatgpt-personal` | `chatgpt-personal` | `subscription` | 帳號級額度桶。 |
| `groq` | `groq` | `subscription` | 帳號級免費層桶。 |

註：`antigravity-gemini` 與 `antigravity-claude-oss` 在 `buckets` 中可附選填欄位 `shared_account_group: "agy-local-login"`，提示兩者雖屬不同模型額度桶，但共用同一個本機 `agy` 登入帳號。
當同桶內任一模型有有效 `model_cooldowns` 時，頂層 `buckets[bucket_id].cooling_models` 會列出這些模型，提醒 `#390`「同桶其他模型可能也受共用額度影響」。

### 2.3 冷卻登錄欄位補齊（資料模型、寫入路徑與查詢形狀）

1. **DB Schema 補齊（`lgwd/store.py`）**：
   - `cooldowns` 新增可選欄：`recorded_by TEXT`、`recorded_at TEXT`、`raw_text TEXT`、`signal TEXT`
   - `model_cooldowns` 新增可選欄：`recorded_by TEXT`、`recorded_at TEXT`、`raw_text TEXT`、`signal TEXT`
   - `audit` 新增可選欄：`raw_text TEXT`、`signal TEXT`（`principal`、`os_user`、`cooldown_mode`、`prev_until` 已存在）
   - 同一 `(subscription)` 或 `(subscription, model)` 重複登錄時：只在 `excluded.until > existing.until`（較晚）時更新 `until` 並同步覆寫 `recorded_by`、`recorded_at`、`raw_text`、`signal`（避免較早的無效重複請求蓋掉較晚冷卻的上下文）。
2. **寫入路徑**：
   - `POST /v1/subscriptions/{id}/cooldown`：
     - 既有必填：`until`；選填：`model`。
     - 新增選填：`reporter`（字串，≤ 64 字元）、`raw_text`（字串，≤ 512 字元）、`signal`（字串，≤ 64 字元，對應 `lgw.signals` 訊號碼）。
     - 驗證：`reporter`／`raw_text`／`signal` 若提供但型別不是字串（且非 `null`）或超過長度上限（`reporter`/`signal` > 64、`raw_text` > 512）→ `400 bad_request`。
     - **`recorded_by` 決定規則**：
       - 若有已驗證的 `principal`（`warn`/`enforce` 驗章通過）→ `"principal:" + principal`（或直接存 `principal`，另在 `audit.principal` 寫已驗證身分）。
       - 否則若請求帶有合法 `reporter`（例如 `off` 模式下 sidecar 自報）→ `"reporter:" + reporter`（**絕不寫進 `audit.principal`**，維持 `#222` D3b 不變式）。
       - 否則 → `null`。
     - **`raw_text` 安全過濾**：寫入前套用秘密遮罩（遮罩 `sk-...`、`Bearer ...`、`AIza...`、`xoxb-...` 等常見憑證前綴）並移除控制字元。
   - `llmgwctl cooldown-clear --until ...`（replace 模式）：
     - 寫入 `recorded_by = "cli:" + os_user`、`recorded_at = now`、`raw_text = None`、`signal = None`（clear 模式直接刪列）。
   - `lgw.signals` 與 `lgw.client.Client.cooldown`：
     - `Client.cooldown(id, until, model=None, *, reporter=None, raw_text=None, signal=None)`。
     - `lgw.signals.Signal` 與 `Classification` 支援產生選填 `signal` 與截斷後的安全 `raw_text` 摘要。
3. **查詢形狀**：
   - 在 `/v1/availability` 中，每個有效的 `cooldown`（及 `model_cooldowns[model]`）回傳：
     ```json
     {
       "until": "2026-12-05T03:00:00Z",
       "recorded_by": "reporter:sidecar-w1",
       "recorded_at": "2026-12-04T23:05:00Z",
       "raw_text": "You've hit your session limit · resets 3:00am",
       "signal": "claude_limit"
     }
     ```
   - 既有 `/v1/subscriptions`、`/v1/resolve`、`/v1/roles/{role}` 的 `cooldown` 物件維持 `{"until": "..."}` 不變，確保向後相容。

### 2.4 資料新鮮度（`freshness`）

- 頂層 `as_of`：伺服器產生回應的 UTC 時間（RFC 3339）。
- 每筆訂閱的 `freshness`：
  - `fetched_at`：最近一次成功取得用量的時刻（RFC 3339 UTC 或 `null`）。
  - `age_seconds`：`max(0, int((as_of - fetched_at).total_seconds()))`，無 `fetched_at` 時為 `null`。
  - `ttl_seconds`：該訂閱生效中的 TTL 秒數（無 fetcher 時為 `null`）。
  - `stale`：`bool | null`（同 `usage.stale`）。
  - `source_kind`：
    - `"gateway_probe"`：由 Gateway 主動／被動探測（`claude-personal`、`claude-company`、`openrouter`、`ollama-cloud`）。
    - `"sidecar_report"`：預留給日後 sidecar 主動上報本地額度快照（本次不實作上報端點）。
    - `"manual_cooldown"`：無即時用量探測，但目前存在有效冷卻登錄。
    - `"none"`：無用量探測來源，且無有效冷卻登錄。

---

## 3. 各訂閱用量來源盤點與補齊計畫

| 訂閱 ID | 現行來源 | 缺口 | 探測責任方 | 本次處置 |
|---|---|---|---|---|
| `claude-personal` / `claude-company` | `claude-statusline`（pty 原版 Claude Code） | 無（session + weekly 皆可測；TTL 下限 30m） | Gateway 自己探（`gateway_probe`） | 直接納入 |
| `openrouter` | `openrouter-api-key`（`/api/v1/key`） | 無週重置免費額度（僅每日 UTC 重置與 credits 總額比例） | Gateway 自己探（`gateway_probe`） | 直接納入 |
| `ollama-cloud` | `ollama-api-balance`（`/api/balance`） | **缺口**：新方案改月美元額度後不回 `included.session`/`weekly`，現行解析會回 `no_windows` | Gateway 自己探（`gateway_probe`） | 標「缺口」；另開後續小 PR 補新欄位解析 |
| `opencode-zen` | `not_applicable`（`unavailable`） | **缺口**：無公開 REST 額度 API，僅存在 opencode 本機 server／Console | 短期：sidecar／手動登錄冷卻；中期：sidecar 上報（未實作） | 標「缺口」，狀態回 `unknown` |
| `opencode-go` | `not_applicable`（`unavailable`） | **缺口**：週額度僅在需認證之 opencode 本機 server | 同上 | 標「缺口」，狀態回 `unknown` |
| `antigravity-gemini` | `not_applicable`（`unavailable`） | **缺口**：`local-login` 無憑證進 Gateway；額度僅在本機 `agy /usage`，且同桶共用 | 短期：sidecar／手動登錄冷卻；中期：sidecar 上報（未實作） | 標「缺口」，狀態回 `unknown`＋標示 `agy-gemini-shared` |
| `antigravity-claude-oss` | `not_applicable`（`unavailable`） | **缺口**：同上，共用 `agy-claude-shared` 桶 | 同上 | 標「缺口」，狀態回 `unknown`＋標示 `agy-claude-shared` |
| `chatgpt-personal` | `not_applicable`（`unavailable`） | **缺口**：`local-login`（`codex`），額度僅在 Codex app-server（U0 試用期不讀取） | 短期：sidecar 依 `lgw.signals` 登錄冷卻 | 標「缺口」，狀態回 `unknown` |
| `groq` | `not_applicable` | **缺口**：無查詢端點，僅有 HTTP 回應標頭 `x-ratelimit-*` | 呼叫方從標頭觀測登錄冷卻 | 標「缺口」，狀態回 `unknown` |

---

## 4. 與 `resolve` 及 `#390` 的關係（介面邊界）

1. **不改變 `resolve`**：
   - `GET /v1/availability` 與 `llmgwctl availability` 為純唯讀端點，不影響 `GET /v1/resolve`（含傳統 `?agent=&provider=` 與角色選格 `?role=`）的候選過濾、排序、錯誤碼、回應 schema 與 `audit` 紀錄。
2. **`#390` 消費介面邊界**：
   - `#390`（確定性程式自動換鏈）於選模前或換鏈時呼叫 `Client.availability(role=..., agent=..., data=...)`（或無參數取全表）取得客觀狀態。
   - **Gateway 負責**：回報四態 `availability_status`、已過濾過期的 `cooldown`／`model_cooldowns`、`usage` 窗口與 `freshness`、同桶 `buckets` 資訊。
   - **`#390` 負責**：決定鏈上哪一格可選、遇到 `unknown` 時採樂觀試探或保守跳過、某模型冷卻時是否連帶避開同桶其他模型、以及觸發 429／額度錯誤後呼叫 `Client.cooldown(..., reporter=..., raw_text=..., signal=...)` 回寫冷卻。

---

## 5. 安全與隱私

- **零憑證外洩**：`/v1/availability` 不讀、不組裝、不回傳 `env`、API key、OAuth token、`auth.json`。
- **不意識專案與機器位址**：回應與 `llm.db` 欄位皆不含專案名稱、主機位址、IP、本機檔案路徑。
- **`raw_text` 防護**：限長 512 字元，寫入前移除控制字元並以固定規則遮罩疑似憑證片段（`sk-`、`Bearer `、`AIza` 等），避免呼叫方誤將上游錯誤中的敏感字串存入 `llm.db` 並經唯讀端點回顯。
- **`audit.principal` 鐵律不變**：未經 SSHSIG 驗章通過的 `reporter` 欄位僅存於 `recorded_by`（帶 `reporter:` 前綴），絕不寫入 `audit.principal`。
- **公開 repo 合規**：設計、規格與測試樣本嚴禁出現私人名稱、實際 token 或機器位址。

---

## 6. 相容與遷移

- **HTTP／Schema 相容**：既有端點（`/v1/subscriptions`、`/v1/usage`、`/v1/roles/{role}`、`/v1/resolve`、`/healthz`）零變更；`POST /v1/subscriptions/{id}/cooldown` 維持接受 `{until[, model]}` 並回 `204`。
- **SQLite 遷移（`lgwd/store.py`）**：
  - `Store.__init__` 啟動時透過 `PRAGMA table_info` 檢查並以 `ALTER TABLE ... ADD COLUMN ... TEXT` 補齊：
    - `cooldowns`：`recorded_by`、`recorded_at`、`raw_text`、`signal`
    - `model_cooldowns`：`recorded_by`、`recorded_at`、`raw_text`、`signal`
    - `audit`：`raw_text`、`signal`
  - 與現有 `_migrate_audit()` 相同，捕捉 `duplicate column name` 保冪等；舊資料新欄為 `NULL`。
- **回退（Rollback）方案**：
  - 因僅做 `ADD COLUMN`（不重建表、不改舊欄型別與主鍵），退回舊版 `lgwd` 或 `llmgwctl` 時，舊程式碼依欄位名稱或 `sqlite3.Row` 讀取 `until` 等既有欄位，完全不受新增欄位影響，可零資料遺失直接降級。

---

## 7. 契約清單（`C-1`～`C-15`）

| 編號 | 契約描述 | 可驗測試描述（正向與拒絕條件） |
|---|---|---|
| `C-1` | `GET /v1/availability` 預設全量回傳 | 正向：無參數回 `200`，含 `schema=1`、`as_of`、`buckets`、`subscriptions`（依 `priority, id` 排序）。拒絕：POST/PUT/DELETE 回 `404`。 |
| `C-2` | Query 參數篩選與互斥驗證 | 正向：`?subscription=claude-personal` 只回該筆；`?role=impl&agent=opencode&data=public` 依 `role.order` 篩選並套用較嚴隱私等級。拒絕：`?subscription=nope` 或 `?role=unknown&agent=opencode` 回 `404`；`?role=impl`（缺 agent）、`?agent=opencode`（無 role）、`?data=public`（無 role）、`?subscription=a&role=impl&agent=opencode`、重複參數、未知 `agent`/`data` 皆回 `400 bad_request`。 |
| `C-3` | `availability_status` 四態與不猜測原則 | 正向：已部署＋無冷卻＋有有效窗口>0 → `"available"`；整把冷卻未過期 → `"cooling"`；任一有效窗口 `remaining_percent <= 0` → `"exhausted"`；`not_applicable`（如 `chatgpt-personal`、`antigravity-gemini`）或 `unknown`（如 `not_fetched_yet`）或未部署 → `"unknown"` 且附 `availability_reason`。拒絕：`not_applicable` 不得回 `"available"` 或 `100%`。 |
| `C-4` | 同桶共用關係（`buckets`） | 正向：`antigravity-gemini` 回 `bucket_id="agy-gemini-shared"`，頂層 `buckets["agy-gemini-shared"]` 含 `scope="shared_models"`、`subscriptions=["antigravity-gemini"]`；有模型冷卻時 `cooling_models` 列出該模型。 |
| `C-5` | 資料新鮮度（`freshness`） | 正向：有 fetcher 且已取用時回 `fetched_at`、`age_seconds >= 0`、`ttl_seconds`、`stale`、`source_kind="gateway_probe"`；僅有手動冷卻且無 fetcher 時 `source_kind="manual_cooldown"`；兩者皆無時 `source_kind="none"`、`fetched_at=null`。 |
| `C-6` | 冷卻登錄補齊（寫入與覆寫規則） | 正向：`POST /v1/subscriptions/{id}/cooldown` 帶 `{until, model?, reporter, raw_text, signal}` 回 `204`，`/v1/availability` 讀回對應欄位；較晚 `until` 覆寫欄位。拒絕：較早 `until` 重複登錄不覆寫既有較晚冷卻與其 `raw_text`/`recorded_by`；`raw_text` > 512 字元或型別非字串回 `400`。 |
| `C-7` | `recorded_by` 與 `audit.principal` 信任邊界 | 正向：`off` 模式下傳 `reporter="sidecar-w1"` 時，`recorded_by="reporter:sidecar-w1"`，但 `audit.principal` 仍為 `NULL`；`enforce` 驗章通過時 `audit.principal` 為已驗證身分、`recorded_by="principal:<id>"`。 |
| `C-8` | `raw_text` 秘密遮罩與不洩密 | 正向：`raw_text` 含 `sk-secret123` 或 `Bearer tok` 寫入後，DB 與 `/v1/availability` 回傳皆已被遮罩，且回應無任何憑證、機器位址或專案名。 |
| `C-9` | `llmgwctl cooldown-clear --until` 寫入 `recorded_by` | 正向：執行 `cooldown-clear <id> --until ...` 後，`/v1/availability` 可見 `recorded_by="cli:<os_user>"` 與 `recorded_at`。 |
| `C-10` | 既有端點零破壞相容 | 正向：`GET /v1/subscriptions`、`GET /v1/usage`（12 鍵）、`GET /v1/roles/{role}`、`GET /v1/resolve` 回應結構與既有測試全數不變。 |
| `C-11` | `llm.db` additive 遷移與退版相容 | 正向：對既有無新欄的舊 `llm.db` 開啟 `Store`，自動補齊欄位且舊冷卻列可讀（新欄為 `null`）；重複開啟冪等。 |
| `C-12` | 背景取用量不阻塞查詢 | 正向：fetcher 卡住時，`GET /v1/availability` 仍立即回傳 `200`（不阻塞等待網路／子行程）。 |
| `C-13` | `warn`/`enforce` 認證與 `availability` op 授權 | 正向：名冊含 `ops: ["availability"]` 在 `enforce` 驗章通過回 `200`。拒絕：無簽章回 `401`；名冊無 `"availability"` op 回 `403 forbidden_op`。 |
| `C-14` | `lgw.client.Client.availability` 與 `cooldown` 擴充 | 正向：`Client.availability(...)` 正確編碼 query 並回傳 `Result(ok=True, data=...)`；無 `model`/`reporter` 時不送出多餘鍵。 |
| `C-15` | `llmgwctl availability` CLI 輸出與錯誤碼 | 正向：無參數印表格、帶 `--json` 印合法 JSON；連不上或 401/404 回結束碼 `1`，參數不合法（如 `--role` 缺 `--agent`）回結束碼 `2`。 |

---

## 8. 開放問題與需本人決定的選項（附建議）

| # | 問題 | 選項 | 建議 |
|---|---|---|---|
| Q1 | `LGWD_AUTH_MODE=enforce` 下 `availability` 的授權 `ops` 名稱與名冊更新 | (A) 新增 `"availability"` 至 `OPS`，待切換 `enforce` 時納入名冊；(B) 共用 `"usage"` op。 | **建議 (A)**：語意與權限邊界最清楚（`usage` 與 `availability` 可分開授權），且目前預設為 `off` 不會造成中斷。 |
| Q2 | `antigravity-gemini` 與 `antigravity-claude-oss` 的桶關聯呈現 | (A) 兩個獨立 `bucket_id`（`agy-gemini-shared`、`agy-claude-shared`），並附 `shared_account_group: "agy-local-login"`；(B) 合併成單一 `bucket_id`。 | **建議 (A)**：符合官方 `/usage` 文件（Gemini 組與 Claude/GPT 組分開計額度），同時保留同帳號關聯提示。 |
| Q3 | `ollama-cloud` 新方案（月美金額度）API 解析是否納入 `#389` PR | (A) 本次先標「缺口」，另開 d 級子單實作解析；(B) 納入 `#389` 一併實作。 | **建議 (A)**：需先對真實 `/api/balance` 回應抓樣本確認欄位規格，拆出可避免阻塞 `#389` 與 `#390`。 |
| Q4 | `sidecar_report` 主動上報餘額端點是否於本次實作 | (A) 本次僅預留 `source_kind: "sidecar_report"` 語意，先靠冷卻登錄與既有探測運作；(B) 本次同步新增 `POST /v1/subscriptions/{id}/usage` 上報端點。 | **建議 (A)**：目前 `agy`/`codex`/`opencode` 尚未有穩定的 sidecar 探測器，先預留語意可避免過度設計。 |
