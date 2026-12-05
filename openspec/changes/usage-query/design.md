# Design: 查詢各訂閱的餘額／可用性（LLMGateway#389）

## 1. 查詢介面設計（HTTP、`lgw.client`、`llmgwctl`）

### 1.1 為什麼新增 `GET /v1/availability`，而非直接改動 `GET /v1/usage` 或 `GET /v1/subscriptions`

- `openspec/specs/usage-reporting/spec.md` 鎖定 `GET /v1/usage` 每筆「鍵集恰為十二個」（`id`, `kind`, `status`, `source`, `fetched_at`, `stale`, `reason`, `note`, `session`, `weekly`, `weekly_used_usd`, `weekly_used_usd_fetched_at`），且不含 `pipes` 與冷卻。
- `GET /v1/subscriptions` 與 `GET /v1/resolve` 已有既有消費端與嚴格回歸契約。
- 因此保留所有既有端點逐欄位不變，新增唯讀端點 `GET /v1/availability` 作為人、sidecar、PM 與 `#390` 的統一查詢介面。

### 1.2 HTTP 端點：`GET /v1/availability`

- **方法與路徑**：`GET /v1/availability`（其他 HTTP 方法回 `404 not_found`，與 `/v1/usage` 一致）。
- **Query 參數（皆選填；沿用 `lgwd/http.py:_query` 的 form 解碼規則：空字串值 `""` 視為沒給（空白字元仍為非空字串）；已知參數重複出現→ `400 bad_request`；未知參數忽略）**：
  - `subscription`：指定單一訂閱 id。若不在 `policy.subscriptions` 中 → `404 not_found`。
  - `role`：依角色篩選候選訂閱（須同時給 `agent`；若給了 `role` 但未給 `agent` → `400 bad_request` (`missing: ["agent"]`)；若 `role` 不在 `lgwd.policy.ROLES` 或不在 `policy.roles` → `404 not_found`）。
  - `agent`：只在使用 `role` 時有意義（若未給 `role` 卻給了 `agent` → `400 bad_request`）；必須在 `lgwd.policy.AGENTS` 中（否則 `400 bad_request`）。
  - `data`：只在使用 `role` 時有意義（若未給 `role` 卻給了 `data` → `400 bad_request`）；必須在 `lgwd.policy.PRIVACY_LEVELS` 中（否則 `400 bad_request`）；省略時預設 `"real"`，並與 `policy.roles[role].floor` 取較嚴者。
  - `subscription` 與 `role` 互斥：同時提供兩者 → `400 bad_request`。
- **業務錯誤碼彙整**：
  - `400 bad_request`：已知參數重複、`agent`/`data` 未搭配 `role`、`role` 缺 `agent`、`subscription` 與 `role` 並用、未知 `agent`、未知 `data`。
  - `404 not_found`：未知 `subscription`、未知 `role`、非 GET 方法。
  - 驗證 precedence：HTTP 層先驗 query 形狀（`400`）且不判授權（維持 `C-902` 與 `lgwd/http.py:460-464` 一致）→ 路由授權（`enforce` 時為 `403`）→ service 層參數檢查（`400` 先於 `404`）。
- **認證與授權（三模式行為表，暫定 Q1 方案 A：新增 `"availability"` op）**：
  - `lgwd/auth_registry.py:OPS` 暫定新增 `"availability"`；`lgwd/auth_authz.py:authorize` 僅檢查 `"availability" in permissions.ops`（不依訂閱或專案設限）。
  - 依 `lgwd/auth.py:403-412` 與 `lgwd/http.py:357-487`，三模式行為如下：

| 情境 | `off`（預設） | `warn` | `enforce` |
|---|---|---|---|
| 正常通過（`pass`） | 不建 gate、不驗章、不記認證事件；回業務 `200`/`400`/`404` | 記 `outcome=pass`；回業務 `200`/`400`/`404` | 記 `outcome=pass`；回業務 `200`/`400`/`404` |
| 無簽／壞簽／重放／framing 錯（`deny`） | 不適用（無驗章） | 記 `mode=warn outcome=deny` 後 **continue**，回業務結果 | 記 `outcome=deny`；回 `401 unauthorized`（固定 body，無 `WWW-Authenticate`） |
| 簽章通過但 `ops` 缺 `"availability"`（`forbidden_op`） | 不適用 | 記 `mode=warn outcome=forbidden` 後 **continue**，回業務結果（若為寫入端點，依 `lgwd/http.py:474-483` 仍傳已驗證 `principal`） | 記 `outcome=forbidden`；回 `403 forbidden` |
| 超過 per-key 上限（`rate_limited`） | 不適用 | 記 `mode=warn outcome=rate_limited` 後 **continue**，回業務結果 | 記 `outcome=rate_limited`；回 `429 rate_limited` + `Retry-After` |
| 驗章不可判定／號誌忙（`unavailable`） | 不適用 | 記 `mode=warn outcome=unavailable` 後 **continue**；唯一例外是 body 未讀完（`close_on_warn=True`）直接關閉連線 | 記 `outcome=unavailable`；回 `503 auth_unavailable` |
| Query 形狀錯（如重複已知參數 `400`） | 回 `400` | 不判授權（`C-902`）；若驗章階段被記 `deny` 仍 continue 回 `400` | 若驗章通過，不判授權直接回 `400`；若驗章未過先回 `401`/`429`/`503` |

- **背景取用量觸發語意**：
  - 與 `GET /v1/subscriptions` 及 `GET /v1/usage` 相同：查詢路徑只讀記憶體快取與 SQLite `cooldowns`/`model_cooldowns`，**不做同步網路或子行程 I/O**；若該訂閱有啟用且已部署的 fetcher 且快取已過 TTL、不在退避期、無 in-flight，才在背景執行緒非同步觸發一次（single-flight）。

### 1.3 回應 JSON Schema（`schema: 1`）

以下為合法 JSON 完整形狀規範（所有欄位皆為固定鍵名，不得省略）：

- 頂層物件：
  - `schema`: `integer`（固定 `1`）
  - `as_of`: `string`（RFC 3339 UTC）
  - `filter`: `{"subscription": string|null, "role": string|null, "agent": string|null, "data": string|null}`（無 `--role` 時 `data` 為 `null`；有 `--role` 時為生效等級 `public|general|real`）
  - `buckets`: `object`（鍵為 `bucket_id`，值為桶物件；**僅包含出現在本次回傳 `subscriptions` 內的 `bucket_id`**；若篩選後 `subscriptions` 為 `[]`，則 `buckets` 為 `{}`）
    - 每個桶物件：`{"bucket_id": string, "scope": "shared_models"|"subscription"|"multi_pipe"|"unknown", "subscriptions": [string, ...], "shared_account_group": string|null, "note": string, "any_cooling": boolean, "cooling_subscriptions": [string, ...], "cooling_models": [string, ...]}`
  - `subscriptions`: `array`（無 `role` 時依 `(priority, id)` 升冪；有 `role` 時依 `roles.<role>.order` 篩選後的順序，與 `GET /v1/roles/{role}` 相同）
- 每個訂閱物件欄位型別：
  - `id`: `string`
  - `provider`: `string`
  - `kind`: `string`（`"claude-subscription"` | `"api-key"` | `"local-login"`）
  - `agents`: `array[string]`
  - `priority`: `integer`
  - `privacy`: `"public" | "general" | "real"`
  - `rank`: `integer | null`（僅在使用 `role` 篩選時為 `1..n`；未帶 `role` 時為 `null`）
  - `deployed`: `boolean`
  - `available`: `boolean`（沿用既有定義：`deployed and cooldown is None`）
  - `availability_status`: `"available" | "cooling" | "exhausted" | "unknown"`（**訂閱層級保守提示**）
  - `availability_reason`: `string | null`
  - `pipe_statuses`: `object`（鍵為 `pipe.id`，值為 `"available" | "exhausted"`；無有效 pipes 時為 `{}`）
  - `bucket_id`: `string`
  - `cooldown`: `CooldownInfo | null`（`{"until": string, "recorded_by": string|null, "recorded_at": string|null, "signal": string|null}`）
  - `model_cooldowns`: `object`（鍵為模型 id，值為 `CooldownInfo`；只列 `until > as_of` 者，無則 `{}`）
  - `available_again_at`: `string | null`（沿用 `lgwd/usage.py:available_again_at`）
  - `usage`: `object`（與 `GET /v1/subscriptions` 的九鍵 `usage` 逐值相等）
  - `weekly_used_usd`: `number | null`
  - `weekly_used_usd_fetched_at`: `string | null`
  - `freshness`: `{"fetched_at": string|null, "age_seconds": integer|null, "ttl_seconds": integer|null, "stale": boolean|null, "source_kind": "gateway_probe"|"sidecar_report"|"manual_cooldown"|"none"}`

完整合法 JSON 範例：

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
      "note": "官方文件載明 Gemini 模型共用同一個 5h／週配額組；gemini-pro-orchestrator* 屬組合管線，扣除倍數未明示。",
      "any_cooling": false,
      "cooling_subscriptions": [],
      "cooling_models": []
    },
    "claude-personal": {
      "bucket_id": "claude-personal",
      "scope": "subscription",
      "subscriptions": ["claude-personal"],
      "shared_account_group": null,
      "note": "獨立帳號額度桶（five_hour、seven_day）。",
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
      "rank": null,
      "deployed": true,
      "available": true,
      "availability_status": "available",
      "availability_reason": null,
      "pipe_statuses": {
        "five_hour": "available",
        "seven_day": "available"
      },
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
        "pipes": [
          {"id": "five_hour", "models": ["*"], "models_except": [], "remaining_percent": 82, "resets_at": "2026-12-05T02:00:00Z"},
          {"id": "seven_day", "models": ["*"], "models_except": [], "remaining_percent": 65, "resets_at": "2026-12-08T00:00:00Z"}
        ]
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
  - 人類可讀表格預設顯示：`id`、`availability_status`（可用／冷卻中／額度用盡／未知）、`bucket_id`、主要餘額／原因、冷卻（含 `until`、`recorded_by`、`signal`）、新鮮度（`age_seconds` / `source_kind`）；帶 `--role` 時前置 `rank` 欄。
  - `--json` 輸出伺服器原樣 JSON，供 `#390` 或腳本直接解析。
  - 既有 `llmgwctl usage` 維持完全不變，確保既有工具與腳本零破壞。

---

## 2. 每訂閱回傳內容與保守狀態判定規則

### 2.1 `availability_status` 四態完整互斥判定（訂閱層級保守提示）

`availability_status` 為**訂閱層級的保守提示**（呼叫方依特定模型或管線選格時，須再結合 `model_cooldowns` 與 `pipe_statuses`）。依序判定，第一個命中者生效（完全互斥、覆蓋 0 pipe、混合 pipe、stale 與缺窗）：

1. **`deployed == False`**：
   - `availability_status = "unknown"`
   - `availability_reason = "no_key"`
2. **存在有效整把冷卻（`cooldown is not None`，即 `cooldown.until > as_of`）**：
   - `availability_status = "cooling"`
   - `availability_reason = "subscription_cooling"`
3. **`usage.status != "ok"`（即 `"not_applicable"` 或 `"unknown"`）**：
   - `availability_status = "unknown"`
   - `availability_reason = usage.reason`（例如 `"unavailable"`、`"not_fetched_yet"`、`"disabled"`、`"timeout"`、`"no_windows"`、`"parse_error"`、`"stale_expired"`）
4. **`usage.status == "ok"` 且 `usage.stale == True`**：
   - `availability_status = "unknown"`
   - `availability_reason = "stale_usage"`（保守原則：過期快取不代表當前實測可用，但保留 `usage` 數值、`pipe_statuses` 與 `freshness.stale=true` 供呼叫方判讀）
5. **`usage.status == "ok"` 且 `usage.stale == False`**（此時必有至少一個有效窗口或有效 `pipe`；先對 `usage.pipes` 計算每個 pipe 的 `pipe_statuses[pipe.id] = "exhausted" if pipe.remaining_percent <= 0 else "available"`）：
   - **5a. `bucket.scope == "multi_pipe"`（目前為 `openrouter`：`free_daily` 與 `credits` 分屬不同模型群）**：
     - 若**所有**現有 `pipe_statuses` 皆為 `"exhausted"`（包含僅有 `credits=0` 而無 `free_daily`、或 `free_daily=0` 且 `credits=0`）→ `availability_status = "exhausted"`，`availability_reason = "usage_exhausted"`。
     - 若**部分** pipe 為 `"exhausted"` 且至少一個 pipe 為 `"available"`（例：`free_daily=0` 但 `credits=80`）→ `availability_status = "available"`，`availability_reason = "partial_pipe_exhausted"`（提示訂閱仍有可用管線，呼叫方依目標模型對應 `pipe_statuses` 判讀）。
     - 若現有 `pipe_statuses` 全部為 `"available"` → `availability_status = "available"`，`availability_reason = null`。
   - **5b. 非 `multi_pipe`（共享時間窗模型，如 `claude-personal`、`ollama-cloud`）**：
     - 取有效窗口（`session`、`weekly` 中非 `null` 者）：
       - 若任一有效窗口 `remaining_percent <= 0`（註：`0.2` 不算用盡）→ `availability_status = "exhausted"`，`availability_reason = "usage_exhausted"`（因核心時間窗歸零會阻擋整把模型）。
       - 若期望雙窗來源（如 `claude-statusline`、`ollama-api-balance`）僅讀到單一窗口（另一窗為 `null` 且非 `multi_pipe`）→ 保守視為缺窗：`availability_status = "unknown"`，`availability_reason = "partial_windows"`。
       - 否則（所有有效窗口皆 `> 0` 且無缺窗）→ `availability_status = "available"`，`availability_reason = null`。

> **不猜測原則**：`not_applicable`、`unknown`、未部署、或 `stale=true` 且無整把冷卻時一律回 `"unknown"` 並附原因，絕不猜測可用或補 `100%`。

### 2.2 同桶共用關係（`buckets`，閉合與證據邊界）

依 `docs/model-rotation.md` 與官方文件實證建立靜態桶表（僅標註有證據者，未證實與新增訂閱走明確 fallback）：

| `bucket_id` | 成員訂閱 | `scope` | 證據與說明 |
|---|---|---|---|
| `agy-gemini-shared` | `antigravity-gemini` | `shared_models` | 官方 `/docs/plans` 與 `/usage` 載明 Gemini 模型（Neon、Carbon、Hydrogen）共用 5h／週配額組；`gemini-pro-orchestrator*` 屬組合管線，扣除倍數未明示。 |
| `agy-claude-shared` | `antigravity-claude-oss` | `shared_models` | 官方 `/usage` 載明 Claude／GPT 模型組共用 5h／週配額組。 |
| `claude-personal` | `claude-personal` | `subscription` | 實測 `claude-statusline` 回報帳號級 `five_hour`、`seven_day`。 |
| `claude-company` | `claude-company` | `subscription` | 同上。 |
| `openrouter` | `openrouter` | `multi_pipe` | 官方 `/api/v1/key`：`*:free`／`openrouter/free` 走 `free_daily`，付費模型走 `credits` 桶。 |
| `ollama-cloud` | `ollama-cloud` | `subscription` | 帳號級配額／月額度。 |
| `chatgpt-personal` | `chatgpt-personal` | `unknown` | 依 `docs/model-rotation.md:259`：「不可推定不同模型共用單一桶」，標為 `unknown` 不推定共用。 |
| `opencode-zen` / `opencode-go` / `groq` | 各自獨立 | `unknown` | 無公開桶規格文件，標為 `unknown` 不推定。 |
| **Fallback（任何未列於固定表之政策訂閱）** | `[<subscription_id>]` | `unknown` | 自動對應 `bucket_id = <subscription_id>`、`scope = "unknown"`、`note = "未登記桶關係，不推定共用"`，確保任意政策集合皆閉合。 |

註：`antigravity-gemini` 與 `antigravity-claude-oss` 附 `shared_account_group: "agy-local-login"`（暫定 Q2 方案 A），提醒兩者雖分桶但綁定同一本機 `agy` 登入。

### 2.3 冷卻登錄欄位補齊（不保存任意自由文字、防舊版寫入錯置）

1. **為何不保存任意上游原文（`raw_text`）**：
   - 任意上游錯誤文字可能包含未預期格式的 token、內部網址、IP、路徑或專案名，無法靠前綴正則保證零洩漏。
   - 因此 **不保存 `raw_text`**，僅接受結構化有限白名單欄位 `signal` 與固定格式識別 `reporter`。
2. **DB Schema 補齊（`lgwd/store.py`）**：
   - `cooldowns` 新增可選欄：`recorded_by TEXT`、`recorded_at TEXT`、`signal TEXT`、`context_until TEXT`
   - `model_cooldowns` 新增可選欄：`recorded_by TEXT`、`recorded_at TEXT`、`signal TEXT`、`context_until TEXT`
   - `audit` 新增可選欄：`signal TEXT`、`claimed_reporter TEXT`（`principal`、`os_user`、`cooldown_mode`、`prev_until` 已存在）
   - **讀取投影分離**：新增專用讀取方法（如 `cooldown_detail`、`model_cooldowns_detail`）顯式選取所有新欄給 `/v1/availability`；保留既有 `model_cooldowns_of`（`SELECT subscription, model, until`）不變，確保舊端點投影不變。
3. **寫入與 `recorded_by` 信任邊界**：
   - `POST /v1/subscriptions/{id}/cooldown`：
     - 既有必填：`until`；選填：`model`。
     - 新增選填：`reporter`（須符合 `^[a-z0-9][a-z0-9._-]{0,63}$`，否則 `400 bad_request`）、`signal`（須為白名單列舉之一：`claude_limit`、`zen_free_limit`、`zen_go_limit`、`credit_limit`、`codex_limit`、`openrouter_limit`、`ollama_limit`、`manual`、`other_quota_signal`，否則 `400 bad_request`）。`null` 視為未給。
     - **驗證順序**：`404 not_found`（未知 id）→ `400 bad_request`（缺 `until`）→ `400 invalid_until / until_out_of_range` → `400 bad_request`（`model`）→ `400 bad_request`（`reporter` / `signal`）。
     - **`recorded_by` 唯一格式**：
       - 若有已驗證的 `principal`（含 `enforce` 授權通過，及 `warn` 驗章通過但授權失敗仍繼續執行時，依 `lgwd/http.py:474-483`）→ `"principal:" + principal`（同時寫入 `audit.principal`）。
       - 否則（`off` 模式、或 `warn` 下無簽／壞簽／`unavailable`）：`audit.principal` 恆為 `NULL`；若有合法 `reporter`，`recorded_by = "claimed:" + reporter`（明確標示為未驗證宣稱，不當稽核身分）且記 `audit.claimed_reporter = reporter`；否則為 `null`。
   - **狀態表 vs 稽核表寫入語意**：
     - `cooldowns` / `model_cooldowns` 狀態表：僅當 `excluded.until > existing.until`（或原無有效冷卻）時更新 `until` 並同步寫入 `recorded_by`、`recorded_at`、`signal` 與 **`context_until = excluded.until`**；較早的重複請求不覆寫狀態表上下文。
     - `audit` 只追加表：每次請求皆記一列（同交易），`audit.until` 記 `effective until`（既有行為），而 `audit.signal` 與 `audit.claimed_reporter` 記**本次請求帶入的值**，保留完整嘗試軌跡。
   - `llmgwctl cooldown-clear --until ...`（replace 模式）：
     - 寫入 `recorded_by = "cli:" + os_user`、`recorded_at = now`、`signal = "cli_replace"`、`context_until = stamp`。
   - **防舊版寫入上下文錯置（`context_until` 校驗）**：
     - 舊版 `lgwd`（`cooldown_set`）或舊版 `llmgwctl cooldown-clear` 更新 `until` 時不會更新 `context_until`。
     - `/v1/availability` 讀取時檢查 `row["context_until"] == row["until"]`；若不等（或 `context_until` 為 `null`），視為該上下文已被舊版寫入覆寫而過時，將該筆 `recorded_by`、`recorded_at`、`signal` **投影為 `null`**。
   - **`lgw.signals` 與 `lgw.client.Client.cooldown`**：
     - `lgw/signals.py` 的 `Classification` 已有 `signal` 欄位、`Signal` 已有 `source`／`exhausted`／`resets_at`；增量為 `Signal` 可選攜帶 `signal: str | None = None` 與 `to_cooldown_body(signal=...)`（只傳白名單 `signal`，不傳自由文字）。
     - `Client.cooldown(id, until, model=None, *, reporter=None, signal=None)`：未傳 `reporter`/`signal` 時不帶出多餘鍵。

### 2.4 資料新鮮度（`freshness`）

- 頂層 `as_of`：伺服器產生回應的 UTC 時間（RFC 3339）。
- 每筆訂閱的 `freshness`：
  - `fetched_at`：最近一次成功取得用量的時刻（RFC 3339 UTC 或 `null`）。
  - `age_seconds`：`max(0, int((as_of - fetched_at).total_seconds()))`，無 `fetched_at` 時為 `null`。
  - `ttl_seconds`：該訂閱生效中的 TTL 秒數（無 fetcher 時為 `null`）。
  - `stale`：`bool | null`（同 `usage.stale`）。
  - `source_kind`：
    - `"gateway_probe"`：有注入 fetcher（預設為 `claude-personal`、`claude-company`、`openrouter`、`ollama-cloud`）。
    - `"sidecar_report"`：暫定 Q4 預留語意（本次無對應寫入端點，不產出）。
    - `"manual_cooldown"`：無 fetcher，但目前存在有效整把或模型冷卻登錄。
    - `"none"`：無 fetcher，且無有效冷卻登錄。

---

## 3. 各訂閱用量來源盤點與補齊計畫（條件描述）

| 訂閱 ID | 現行來源與條件行為 | 缺口 | 探測責任方 | 本次處置 |
|---|---|---|---|---|
| `claude-personal` / `claude-company` | `claude-statusline`（pty 原版 Claude Code）；視政策啟用與 key 部署回 `ok`／`unknown` | 無（TTL 下限 30m） | Gateway 自己探（`gateway_probe`） | 直接納入 |
| `openrouter` | `openrouter-api-key`（`/api/v1/key`）；提供 `free_daily`、`credits` pipe 與 `weekly_used_usd` | 無週重置免費額度 | Gateway 自己探（`gateway_probe`） | 直接納入＋`pipe_statuses` |
| `ollama-cloud` | `ollama-api-balance`（`/api/balance`）；舊方案可回 `session`/`weekly`。新方案依回應條件：缺 `included` 回 `parse_error`，有 `included` dict 但無兩窗才回 `no_windows`；6h 內有舊快取則保留 `ok`（`stale=true`）或轉 `stale_expired` | **缺口**：尚未解析新方案月美元額度欄位 | Gateway 自己探（`gateway_probe`） | 標「缺口」；暫定 Q3 方案 A 另開後續 d 級子單 |
| `opencode-zen` / `opencode-go` | 預設無 fetcher 時回 `not_applicable`（`unavailable`）；視是否注入 fetcher 與啟停狀態決定 | **缺口**：無公開 REST 額度 API，僅存在 opencode 本機 server／Console | 短期：sidecar／手動登錄冷卻；中期：sidecar 上報（未實作） | 標「缺口」，無冷卻時回 `unknown` |
| `antigravity-gemini` / `antigravity-claude-oss` | `local-login` 無憑證進 Gateway；預設無 fetcher 回 `not_applicable`（`unavailable`） | **缺口**：額度僅在本機 `agy /usage`，且分屬兩個模型共用桶 | 短期：sidecar／手動登錄冷卻；中期：sidecar 上報（未實作） | 標「缺口」＋標示 `agy-gemini-shared`／`agy-claude-shared` |
| `chatgpt-personal` | `local-login`（`codex`）；預設無 fetcher 回 `not_applicable`（`unavailable`） | **缺口**：額度僅在 Codex app-server（U0 試用期不讀取） | 短期：sidecar 依 `lgw.signals` 登錄冷卻 | 標「缺口」，桶標 `unknown` |
| `groq` | 預設無 fetcher 回 `not_applicable` | **缺口**：無查詢端點，僅回應標頭 `x-ratelimit-*` | 呼叫方從標頭觀測登錄冷卻 | 標「缺口」 |

---

## 4. 與 `resolve` 及 `#390` 的關係（介面邊界）

1. **不改變 `resolve`**：
   - `GET /v1/availability` 與 `llmgwctl availability` 為純唯讀端點，不影響 `GET /v1/resolve`（含 `?role=` 與傳統 `?agent=&provider=`）的候選過濾、排序、錯誤碼、回應 schema 與 `audit` 紀錄。
2. **`#390` 消費介面邊界（模型鏈格不在此端點）**：
   - `GET /v1/availability`（與 `GET /v1/roles/{role}`）皆為**訂閱層級**投影，**不提供模型鏈格事實**（`RoleSlot` 的 `model`、`effort`、`tier`、`family`、`short_only`）。
   - `#390` 須自行讀取輪換表（`role-rotation.json`）取得各角色的模型鏈格順序，再結合 `GET /v1/availability` 回傳的 `availability_status`、`model_cooldowns`、`pipe_statuses`、`buckets` 與 `freshness` 逐格決定是否跳過或降級。
   - **Gateway 負責**：提供客觀狀態事實。**`#390` 負責**：鏈格對應、encounter `unknown` 時的樂觀／保守策略、同桶連帶避讓規則，以及觸發限額後回寫 `Client.cooldown(..., reporter=..., signal=...)`。

---

## 5. 安全與隱私

- **零憑證與無自由文字外洩**：`/v1/availability` 不讀、不組裝、不回傳 `env`、API key、OAuth token、`auth.json`；`POST /cooldown` 不收任意自由文字 `raw_text`，僅收固定格式 `reporter` 與白名單 `signal`。
- **不意識專案與機器位址**：回應與 `llm.db` 欄位皆不含專案名稱、主機位址、IP、本機檔案路徑。
- **`audit.principal` 信任邊界**：未經驗章的 `reporter` 只進 `recorded_by="claimed:<reporter>"` 與 `audit.claimed_reporter`，絕不進 `audit.principal`。
- **公開 repo 合規**：設計、規格與測試樣本嚴禁出現私人名稱、實際 token 或機器位址。

---

## 6. 相容、部署順序與退版遷移

- **既有端點相容**：`GET /v1/subscriptions`、`GET /v1/usage`、`GET /v1/roles/{role}`、`GET /v1/resolve`、`healthz` 零變更。
- **既有 `POST /cooldown` 相容性修正說明**：現行 `lgwd/registry.py:410` 忽略未知欄位；新增 `reporter`／`signal` 白名單驗證後，純舊 payload `{until[, model]}` 完全相容（仍回 `204`），但**若舊呼叫端剛好夾帶同名且型別／格式不合的 `reporter` 或 `signal` 欄位，會由原本忽略變為回 `400 bad_request`**。
- **可部署與退版順序（處理 `OPS` 白名單與 `P3`/`P4` 依賴）**：
  1. **升級順序**：先部署 `P1`（DB additive 遷移）→ `P2`（service）→ `P3`（新 `lgwd` 含 `OPS` `"availability"` 與 `/v1/availability`），再部署「含 `"availability"` 的新版名冊」與 `P4`/`P5`（新 `lgw.client` / `llmgwctl availability`）。（若 `P4` 先於 `P3` 單獨合入並打舊 server，會得 `404 not_found`，CLI 回結束碼 `1` 並提示 Gateway 未支援。）
  2. **退版順序**：若須退回不認得 `"availability"` 的舊版 `lgwd`，**必須先安裝「移除 `"availability"` 且世代號遞增」的名冊**（並保留前一世代名冊備份供比對），確認 `lgwd` 載入後再降級程式；否則舊版 `lgwd` 會因 `lgwd/auth_registry.py:55` 不認得 `"availability"` 而拒絕載入名冊（`enforce` 拒絕啟動、`warn` 認證不可用）。
- **SQLite 遷移與降級資料處理**：
  - `Store.__init__` 以 `PRAGMA table_info` + `ALTER TABLE ... ADD COLUMN ... TEXT`（additive、可重入、捕捉 `duplicate column name`）補齊 `cooldowns`、`model_cooldowns`、`audit` 新欄，舊列為 `NULL`。
  - 退版至舊版 `lgwd`／`llmgwctl` 時，舊 SQL 正常讀寫 `until`；若舊版寫入了新的 `until`，會使 `context_until != until`，重新升級回新版後 `/v1/availability` 會自動將過時上下文投影為 `null`，不會把舊 `recorded_by`/`signal` 錯置到新冷卻上。

---

## 7. 契約清單（`C-1`～`C-15`，含正向、負例與邊界）

| 編號 | 契約描述 | 可驗測試描述（正向、拒絕與邊界條件） |
|---|---|---|
| `C-1` | `GET /v1/availability` 預設全量回傳 | 正向：無參數回 `200`，含 `schema=1`、`as_of`、`filter`（全 `null`）、`buckets`、`subscriptions`（依 `priority, id` 排序，每筆 `rank=null`）。拒絕：`POST`/`PUT`/`DELETE` 回 `404`。 |
| `C-2` | Query 參數篩選、空字串與互斥驗證 | 正向：`?subscription=claude-personal` 只回該筆且 `buckets` 僅含其桶；`?role=impl&agent=opencode&data=public` 依 `order` 排序並附 `rank=1..n`；`?subscription=`（空字串）視為未給；未知參數忽略。拒絕：`?subscription= `（空白字元）→ `404`；`?subscription=nope` 或 `?role=unknown&agent=opencode` → `404`；`?role=impl`（缺 `agent`）、`?agent=opencode`（無 `role`）、`?data=public`（無 `role`）、`?subscription=a&role=impl&agent=opencode`、重複參數、未知 `agent`/`data` → `400`；篩選結果為空時 `subscriptions=[]`、`buckets={}`。 |
| `C-3` | `availability_status` 四態與保守互斥分類 | 正向：`deployed=true`＋無冷卻＋`stale=false`＋雙窗>0 → `available`；整把冷卻未過期 → `cooling`；`multi_pipe`（OpenRouter）`free_daily=0`＋`credits=80` → `available`（`partial_pipe_exhausted`）且 `pipe_statuses` 分別標 `exhausted`/`available`；僅有 `credits=0` → `exhausted`。拒絕／邊界：`deployed=false` → `unknown (no_key)`；`not_applicable` → `unknown (unavailable)`；`stale=true` → `unknown (stale_usage)`；雙窗來源缺一窗 → `unknown (partial_windows)`；`remaining_percent=0.2` 不算 `exhausted`。 |
| `C-4` | 同桶共用關係與 fallback 閉合 | 正向：`antigravity-gemini` 回 `bucket_id="agy-gemini-shared"`；模型冷卻時 `cooling_models` 含該模型。邊界／負例：`chatgpt-personal` 標 `scope="unknown"`（不推定單一桶）；未收錄於固定表的測試訂閱自動 fallback 為 `bucket_id=<id>`、`scope="unknown"`。 |
| `C-5` | 資料新鮮度（`freshness`） | 正向：`gateway_probe` 且快取有效時 `age_seconds >= 0`、`ttl_seconds > 0`、`stale=false`；無 fetcher 但有有效冷卻時 `source_kind="manual_cooldown"`、`fetched_at=null`。負例：無 fetcher 且無冷卻（或冷卻已過期）→ `source_kind="none"`、`age_seconds=null`、`ttl_seconds=null`、`stale=null`。 |
| `C-6` | 冷卻結構化欄位寫入與驗證順序 | 正向：`POST /cooldown` 帶 `{until, reporter, signal}` 回 `204`；純 `{until}` 仍回 `204`；較晚 `until` 覆寫 `recorded_by`/`signal`/`context_until`。拒絕／負例：未知 id 帶壞 `reporter` 先回 `404`；缺 `until` 先回 `400`；壞 `until` 先於壞 `signal` 回 `400 invalid_until`；非白名單 `signal`、控制字元或非法 `reporter` 格式（含空白、斜線、>64 字元）→ `400 bad_request`；較早 `until` 不覆寫較晚冷卻上下文，但 `audit` 仍追加一列記本次 `signal`/`claimed_reporter`。 |
| `C-7` | `recorded_by` 與 `audit.principal` 信任邊界 | 正向：`enforce` 驗章通過時 `audit.principal="<id>"`、`recorded_by="principal:<id>"`；`warn` 驗章通過但授權失敗仍繼續寫入時，依 `lgwd/http.py:474-483` 同樣寫入已驗證 `principal`。負例：`off` 模式或 `warn` 無簽／壞簽帶 `reporter="sidecar-w1"` 時，`recorded_by="claimed:sidecar-w1"`、`audit.claimed_reporter="sidecar-w1"`，但 `audit.principal` 必為 `NULL`。 |
| `C-8` | 不收自由文字與 canary 不洩密 | 負例／邊界：嘗試在 `reporter` 或 `signal` 傳入 canary 字串（`sk-secret`、`10.0.0.1`、`/var/lib/secret`、專案名、`\n` 控制字元）皆於寫入端被 `400` 拒收不落盤；`/v1/availability` 回應與 `llm.db` 不含 `env`、`key`、已知測試 canary。 |
| `C-9` | `llmgwctl cooldown-clear` 寫入與舊版寫入失效（`context_until`） | 正向：`cooldown-clear <id> --until ...` 寫入 `recorded_by="cli:<os_user>"`、`signal="cli_replace"`、`context_until=until`；clear（無 `--until`）刪列。邊界／負例：模擬舊版 `cooldown_set`／`cooldown-clear` 僅改 `until` 導致 `context_until != until` 後，`/v1/availability` 將該筆 `recorded_by`、`recorded_at`、`signal` 投影為 `null`。 |
| `C-10` | 既有端點零破壞與讀取投影分離 | 正向：`GET /v1/subscriptions`、`GET /v1/usage`（仍恰 12 鍵）、`GET /v1/roles/{role}`、`GET /v1/resolve` 回應鍵集與值在冷卻補齊後完全不變；`Store.model_cooldowns_of` 仍只回 3 欄。 |
| `C-11` | `llm.db` additive 遷移與重複開啟冪等 | 正向：開啟無新欄的舊 `llm.db`，自動補齊欄位且舊冷卻列可讀（上下文為 `null`）；重複建 `Store` 冪等。負例：模擬檔案權限唯讀或毀損 DB 時照既有行為失敗，不靜默忽略非 `duplicate column name` 錯誤。 |
| `C-12` | 背景取用量不阻塞與內部例外降級 | 正向／故障：fetcher 阻塞逾時或拋例外時，`GET /v1/availability` 仍立即回 `200`，該筆落為 `unknown`（`not_fetched_yet` 或 `internal`），不拖累其餘訂閱。 |
| `C-13` | `off` / `warn` / `enforce` 三模式行為表 | 正向：`off` 無簽回 `200`；`warn` 無簽／缺 op 記事件後仍回 `200`；`enforce` 帶有效簽章且含 `"availability"` op 回 `200`。拒絕：`enforce` 無簽／壞簽 → `401`；`enforce` 缺 `"availability"` op → `403`；`enforce` 超限 → `429`；`enforce` framing 逾時／號誌忙 → `503`；`warn` body 未讀完關閉連線；舊版名冊含 `"availability"` 時舊 `lgwd` 拒絕載入（退版順序驗證）。 |
| `C-14` | `lgw.client.Client.availability` 與 `cooldown` 擴充 | 正向：`Client.availability(role="impl", agent="opencode")` 正確編碼 query 回 `Result(ok=True)`；`Client.cooldown(id, until)` 不帶 `reporter`/`signal` 鍵。負例：連線失敗回 `unreachable=True`；打到不支援 `/v1/availability` 的舊 server 回 `Result(ok=False, status=404, error="not_found")`；`enforce` 401 不重試無簽請求。 |
| `C-15` | `llmgwctl availability` CLI 輸出與結束碼 | 正向：預設印表格、`--json` 印合法 JSON、回結束碼 `0`。負例：參數錯誤（`--role` 缺 `--agent`、`--subscription` 與 `--role` 並用、`--agent` 無 `--role`）回結束碼 `2`；服務 unreachable、401（非 root 提示 sudo）、404 回結束碼 `1`。 |

---

## 8. 開放問題與需本人決定的選項（目前皆「暫定方案 A」，附代價）

> **注意**：Q1～Q4 目前在 spec 與 tasks 中皆標記為**暫定方案 A**，須待本人裁定後才進入實作；若本人改選 B，須同步修改對應的 `spec.md`、`tasks.md` 與設計文件。

| # | 問題 | 選項與代價 | 暫定建議 |
|---|---|---|---|
| Q1 | `LGWD_AUTH_MODE=enforce` 下 `availability` 的授權 `ops` 名稱 | **(A) 新增 `"availability"` 至 `OPS`**：權限邊界最清楚，但升級須「先升 `lgwd`、再裝新名冊」，退版須「先裝移除 `"availability"` 的更高世代名冊、再降級 `lgwd`」，漏做會導致 `enforce` 拒絕啟動。<br>**(B) 共用 `"usage"` op**：無名冊新舊互通與退版風險，但無法分開授權精簡 `/v1/usage` 與完整 `/v1/availability`。 | **暫定 (A)** |
| Q2 | `antigravity-gemini` 與 `antigravity-claude-oss` 的桶關聯呈現 | **(A) 兩個獨立 `bucket_id` 並附 `shared_account_group`**：對齊官方 `/usage` 文件（Gemini 組與 Claude/GPT 組分開計額度），同時提示共用同一個本機 `agy` 帳號；缺點是消費端須同時看兩個欄位。<br>**(B) 合併為單一 `bucket_id`**：簡化但與官方分組不符，可能誤導 `#390` 在 Gemini 耗盡時誤避開 Claude。 | **暫定 (A)** |
| Q3 | `ollama-cloud` 新方案（月美金額度）API 解析是否納入 `#389` | **(A) 本次標「缺口」，另開 d 級子單實作**：不阻塞 `#389` 與 `#390` 上線，但子單完成前 `#390` 對新方案 `ollama-cloud` 會長期看到 `unknown (no_windows / parse_error)`，須靠 `#390` 自己的 unknown 策略決定是否嘗試。<br>**(B) 納入 `#389` 一併實作**：須先對實機 `/api/balance` 抓真實回應確認欄位，會拖延 `#389` 設計定案與實作時程。 | **暫定 (A)** |
| Q4 | `sidecar_report` 主動上報餘額端點是否納入 `#389` | **(A) 本次僅預留 `source_kind: "sidecar_report"` 語意**：不增加未驗證的寫入面與安全負擔（未來開端點須另定上報者身分驗證、資料可信度邊界、新鮮度 TTL 與覆寫治理）；代價是 `agy`/`codex`/`opencode` 短期無剩餘百分比，僅靠冷卻登錄。<br>**(B) 本次同步新增 `POST /v1/subscriptions/{id}/usage`**：須一併設計上述認證與覆寫治理，大幅擴大 `#389` 範圍。 | **暫定 (A)** |
