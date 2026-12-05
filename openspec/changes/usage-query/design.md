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
  - `role`：依角色篩選候選訂閱（須同時給 `agent`；若給了 `role` 但未給 `agent` → `400 bad_request` (`missing: ["agent"]`)；若 `role` 不在 `lgwd.policy.ROLES` 或不在 `policy.roles` → `404 not_found`）。**篩選出的成員集合與 `GET /v1/roles/{role}` 的 `role_candidates` 完全相同（`agent in sub.agents` 且 `sub.privacy` 不低於生效等級），`rank` 為篩選後 `1..n`。**
  - `agent`：只在使用 `role` 時有意義（若未給 `role` 卻給了 `agent` → `400 bad_request`）；必須在 `lgwd.policy.AGENTS` 中（否則 `400 bad_request`）。
  - `data`：只在使用 `role` 時有意義（若未給 `role` 卻給了 `data` → `400 bad_request`）；必須在 `lgwd.policy.PRIVACY_LEVELS` 中（否則 `400 bad_request`）；省略時預設 `"real"`，並與 `policy.roles[role].floor` 取較嚴者。
  - `subscription` 與 `role` 互斥：同時提供兩者 → `400 bad_request`。
- **業務錯誤碼彙整**：
  - `400 bad_request`：已知參數重複、`agent`/`data` 未搭配 `role`、`role` 缺 `agent`、`subscription` 與 `role` 並用、未知 `agent`、未知 `data`。
  - `404 not_found`：未知 `subscription`、未知 `role`、非 GET 方法。
  - 驗證 precedence（對齊 `lgwd/http.py:442-464` 現行行為）：framing → 驗章 →（`PASS` 時）解析 query 形狀並執行 `authorize` → `deny`／`forbidden`／`rate_limited`／`unavailable` 先回應 → 只有授權通過（或 `warn` continue）才回 query 形狀錯的 `400` → service 層參數檢查（`400` 先於 `404`）。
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
| Query 形狀錯（如重複已知參數 `400`） | 回 `400` | 驗章照跑；`PASS` 時再授權，缺 op 才記 `forbidden`，最後 **continue** 回 `400` | 驗章未過先回 `401`/`429`/`503`；驗章 `PASS` 但授權失敗（缺 op）**先回 `403 forbidden`**；驗章與授權皆通過才回 `400` |

- **背景取用量觸發語意**：
  - 與 `GET /v1/subscriptions` 及 `GET /v1/usage` 相同：查詢路徑只讀記憶體快取與 SQLite `cooldowns`/`model_cooldowns`，**不做同步網路或子行程 I/O**；若該訂閱有啟用且已部署的 fetcher 且快取已過 TTL、不在退避期、無 in-flight，才在背景執行緒非同步觸發一次（single-flight）。

### 1.3 回應 JSON 結構規範（`schema: 1`）

本節提供完整欄位型別定義與合法 JSON 範例作為實作與測試比對基準（不額外維護獨立 `.schema.json` 檔；所有欄位皆為固定鍵名，不得省略）：

- 頂層物件：
  - `schema`: `integer`（固定 `1`）
  - `as_of`: `string`（RFC 3339 UTC）
  - `filter`: `{"subscription": string|null, "role": string|null, "agent": string|null, "data": string|null}`（無 `role` 時 `data` 為 `null`；有 `role` 時為生效等級 `public|general|real`）
  - `buckets`: `object`（鍵為 `bucket_id`，值為桶物件；**恆滿足反向一致性：`set(buckets.keys()) == {s["bucket_id"] for s in subscriptions}`**；若篩選後 `subscriptions` 為 `[]`，則 `buckets` 為 `{}`）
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
  - `pipe_statuses`: `object`（鍵為 `PIPE_TABLE` 中該來源應有之 `pipe.id`，值為 `"available" | "exhausted" | "unobserved"`；來源不在 `PIPE_TABLE` 時為 `{}`）
  - `bucket_id`: `string`
  - `cooldown`: `CooldownInfo | null`（`{"until": string, "recorded_by": string|null, "recorded_at": string|null, "signal": string|null}`）
  - `model_cooldowns`: `object`（鍵為模型 id，值為 `CooldownInfo`；只列 `until > as_of` 者，無則 `{}`）
  - `available_again_at`: `string | null`（沿用 `lgwd/usage.py:available_again_at`）
  - `usage`: `object`（與 `GET /v1/subscriptions` 的九鍵 `usage` 逐值相等）
  - `weekly_used_usd`: `number | null`
  - `weekly_used_usd_fetched_at`: `string | null`
  - `freshness`: `{"fetched_at": string|null, "age_seconds": integer|null, "ttl_seconds": integer|null, "stale": boolean|null, "source_kind": "gateway_probe"|"sidecar_report"|"manual_cooldown"|"none"}`

完整合法 JSON 範例（單筆篩選 `?subscription=claude-personal`，`buckets` 僅含 `"claude-personal"`）：

```json
{
  "schema": 1,
  "as_of": "2026-12-04T23:10:00Z",
  "filter": {
    "subscription": "claude-personal",
    "role": null,
    "agent": null,
    "data": null
  },
  "buckets": {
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

### 2.1 `pipe_statuses` 獨立計算規則（先於整體分類計算）

`pipe_statuses` 針對該訂閱之 `usage.source` 在 `lgwd/usage.py:PIPE_TABLE` 中**應有的全部管線**進行計算，獨立於 `availability_status` 的第一命中停止：

- 若 `usage.source` 不在 `PIPE_TABLE` 中 → `pipe_statuses = {}`。
- 若 `usage.source` 在 `PIPE_TABLE` 中，但 `usage.status != "ok"` 或 `usage.stale == True` → 該來源**所有應有管線**皆標為 `"unobserved"`（不將過期快取當成即時管線事實；歷史數值仍保留於 `usage.pipes` 與 `freshness.stale=true` 供呼叫方參考）。
- 若 `usage.source` 在 `PIPE_TABLE` 中，且 `usage.status == "ok"`、`usage.stale == False`：
  - 逐一比對 `PIPE_TABLE[source]` 定義的每個 `pipe_id`：
    - 若 `usage.pipes` 中有該 `pipe_id`（即本次已觀測且未過期）：`remaining_percent <= 0` → `"exhausted"`；`remaining_percent > 0` → `"available"`（`0.2` 不算用盡）。
    - 若 `usage.pipes` 中無該 `pipe_id`（未取得、被 parser 丟棄、或已過重置時刻）：標為 `"unobserved"`。

### 2.2 `availability_status` 四態完整互斥判定（訂閱層級保守提示）

`availability_status` 為**訂閱層級的保守提示**（呼叫方依特定模型或管線選格時，須再結合 `model_cooldowns` 與 `pipe_statuses`）。
先定義單一機械謂詞：**`is_multi_pipe(sub) := (bucket_for(sub).scope == "multi_pipe")`**（fallback 桶 `sub:<id>` 之 `scope` 為 `"unknown"`，故 `is_multi_pipe` 為 `False`）。

依序判定，第一個命中者生效（完全互斥、覆蓋 0 pipe、混合 pipe、未觀測管線、stale 與缺窗）：

1. **`deployed == False`**：
   - `availability_status = "unknown"`，`availability_reason = "no_key"`
2. **存在有效整把冷卻（`cooldown is not None`，即 `cooldown.until > as_of`）**：
   - `availability_status = "cooling"`，`availability_reason = "subscription_cooling"`
3. **`usage.status != "ok"`（即 `"not_applicable"` 或 `"unknown"`）**：
   - `availability_status = "unknown"`，`availability_reason = usage.reason`
4. **`usage.status == "ok"` 且 `usage.stale == True`**：
   - `availability_status = "unknown"`，`availability_reason = "stale_usage"`
5. **`usage.status == "ok"` 且 `usage.stale == False`**：
   - **5a. 來源不在 `PIPE_TABLE`（或 `pipe_statuses` 為空）**：無法以管線確認覆蓋度 → `"unknown"`（`availability_reason = "no_pipes"`）。
   - **5b. 存在任一 `"unobserved"` 管線**：
     - 若 `not is_multi_pipe(sub)`（共享時間窗，任一核心窗歸零會阻擋全部模型）且**至少一個**已觀測管線為 `"exhausted"` → `"exhausted"`（`availability_reason = "usage_exhausted"`）。
     - 其他所有含 `"unobserved"` 情況（包含 `is_multi_pipe(sub)` 如 OpenRouter 僅觀測到 `credits=0` 而 `free_daily="unobserved"`、或僅 `free_daily="available"` 而 `credits="unobserved"`、或 `not is_multi_pipe(sub)` 僅單窗 `available` 另一窗 `"unobserved"`）→ 一律保守回 `"unknown"`（`is_multi_pipe(sub)` 時原因 `"partial_pipes"`，否則 `"partial_windows"`）。
   - **5c. 所有應有管線皆已觀測（無 `"unobserved"`）**：
     - 若 `is_multi_pipe(sub)`：
       - 全部為 `"exhausted"` → `"exhausted"`（`availability_reason = "usage_exhausted"`）
       - 部分 `"exhausted"` 且部分 `"available"` → `"available"`（`availability_reason = "partial_pipe_exhausted"`；呼叫方依 `pipe_statuses` 判讀）
       - 全部為 `"available"` → `"available"`（`availability_reason = null`）
     - 若 `not is_multi_pipe(sub)`（共享時間窗模型，如 `claude-personal`、`ollama-cloud`）：
       - **任一**管線為 `"exhausted"`（包含例如 `five_hour=0` 且 `seven_day=50`）→ `"exhausted"`（`availability_reason = "usage_exhausted"`）
       - 全部為 `"available"` → `"available"`（`availability_reason = null`）

> **不猜測原則**：`not_applicable`、`unknown`、未部署、`stale=true`、或未觀測完整且**沒有已觀測的 `exhausted` 管線**（含 `multi_pipe` 缺任一管）且無整把冷卻時，一律回 `"unknown"` 並附原因，絕不猜測可用或補 `100%`。

### 2.3 同桶共用關係（`buckets`，命名空間防碰撞與證據邊界）

依 `docs/model-rotation.md` 與官方文件實證建立靜態桶表（僅標註有證據者，未證實與新增訂閱走具命名空間前綴的 fallback）：

| `bucket_id` | 成員訂閱 | `scope` | 證據與說明 |
|---|---|---|---|
| `agy-gemini-shared` | `antigravity-gemini` | `shared_models` | 官方 `/docs/plans` 與 `/usage` 載明單一 Gemini 模型（Neon、Carbon、Hydrogen）共用 5h／週配額組；`gemini-pro-orchestrator*` 屬組合管線，依 `docs/model-rotation.md:209` 其扣除倍數與全部配額關係未明示（標為未知，不推定與單一模型等價）。 |
| `agy-claude-shared` | `antigravity-claude-oss` | `shared_models` | 官方 `/usage` 載明 Claude／GPT 模型組共用 5h／週配額組。 |
| `claude-personal` | `claude-personal` | `subscription` | 實測 `claude-statusline` 回報帳號級 `five_hour`、`seven_day`。 |
| `claude-company` | `claude-company` | `subscription` | 同上。 |
| `openrouter` | `openrouter` | `multi_pipe` | 官方 `/api/v1/key`：`*:free`／`openrouter/free` 走 `free_daily`，付費模型走 `credits` 桶。 |
| `ollama-cloud` | `ollama-cloud` | `subscription` | 帳號級配額／月額度。 |
| `chatgpt-personal` | `chatgpt-personal` | `unknown` | 依 `docs/model-rotation.md:259`：「不可推定不同模型共用單一桶」，標為 `unknown` 不推定共用。 |
| `opencode-zen` / `opencode-go` / `groq` | 各自獨立 | `unknown` | 無公開桶規格文件，標為 `unknown` 不推定。 |
| **Fallback（未列於固定表之任意訂閱）** | `[<subscription_id>]` | `unknown` | 強制使用命名空間前綴 **`"sub:" + subscription_id`**（固定表鍵皆無 `sub:` 前綴，確保永不與固定桶碰撞）、`scope = "unknown"`、`note = "未登記桶關係，不推定共用"`。 |

註：`antigravity-gemini` 與 `antigravity-claude-oss` 附 `shared_account_group: "agy-local-login"`（暫定 Q2 方案 A），提醒兩者雖分桶但綁定同一本機 `agy` 登入。

### 2.4 冷卻登錄受控欄位補齊（不收自由文字、以 `writer_gen` + `context_seq` 根治 ABA）

1. **受控欄位與資料約束（不收自由文字）**：
   - `POST /v1/subscriptions/{id}/cooldown`：
     - 既有必填：`until`；選填：`model`。
     - 新增選填（皆不可為自由文字）：
       - `reporter`：僅接受受控有限列舉 `("sidecar", "pm", "pmo", "operator", "other")`（`null` 視為未給；不在列舉內或型別不對一律回 `400 bad_request` 不落盤）。
       - `signal`：僅接受白名單列舉 `("claude_limit", "zen_free_limit", "zen_go_limit", "credit_limit", "codex_limit", "openrouter_limit", "ollama_limit", "manual", "other_quota_signal")`（`null` 視為未給；不在列舉內一律 `400 bad_request`）。
     - **驗證順序**：`404 not_found`（未知 id）→ `400 bad_request`（缺 `until`）→ `400 invalid_until / until_out_of_range` → `400 bad_request`（`model`）→ `400 bad_request`（`reporter` / `signal`）。
   - **伺服器／CLI 來源識別約束**：
     - `principal`：僅來自已驗證之 `auth-registry` 名冊節點代號（≤ 64 字元，不含空白與控制字元）。
     - `os_user`（`llmgwctl cooldown-clear`）：取自 `SUDO_USER` 或 `pwd.getpwuid`，寫入前驗符合 `^[a-zA-Z0-9._-]{1,64}$`，否則降級為 `str(os.geteuid())`。
   - **`recorded_by` 唯一格式**：
     - 有已驗證 `principal`（含 `enforce` 授權通過，及 `warn` 驗章通過但授權失敗仍繼續執行時，依 `lgwd/http.py:474-483`）→ `"principal:" + principal`（同時寫入 `audit.principal`）。
     - 無已驗證 `principal`（`off` 模式、或 `warn` 下無簽／壞簽／`unavailable`）：`audit.principal` 恆為 `NULL`；若有合法 `reporter` → `"claimed:" + reporter`；否則為 `null`。
     - CLI `cooldown-clear --until` → `"cli:" + os_user`（`signal = "cli_replace"`）。
   - **`audit.claimed_reporter` 一致語意**：只要請求有帶合法 `reporter`（不論驗章是否通過），`audit.claimed_reporter` 一律記該 `reporter`；未帶則為 `NULL`。
2. **DB Schema 與防 ABA 機制（`writer_gen` + `context_seq`）**：
   - `cooldowns`／`model_cooldowns` 新增可選欄：`recorded_by TEXT`、`recorded_at TEXT`、`signal TEXT`、`context_seq INTEGER`。
   - `audit` 新增可選欄：`signal TEXT`、`claimed_reporter TEXT`、`writer_gen TEXT`；並新增索引 `CREATE INDEX IF NOT EXISTS idx_audit_sub_action_seq ON audit (subscription, action, seq)`（additive），避免 `EXISTS` 查詢隨 `audit` 成長退化為全表掃描。
   - **寫入規則（同一個 `BEGIN IMMEDIATE` 交易）**：
     - 每次新版 `lgwd`（`register_cooldown`）與新版 `llmgwctl cooldown-clear` 寫入 `audit` 時，**恆設 `writer_gen = 'v2'`**（即使未帶 `signal`/`reporter` 亦然），取得該列 `audit_seq = last_insert_rowid()`。
     - 狀態表（`cooldowns`／`model_cooldowns`）僅當 `excluded.until > existing.until`（或原無列／`cooldown-clear --until` replace）時更新 `until`、`recorded_by`、`recorded_at`、`signal` 並設 **`context_seq = audit_seq`**。
   - **舊版寫入偵測（根治 A→B→A、同值 replace 與併發競態）**：
     - 舊版 `lgwd` 與舊版 `llmgwctl cooldown-clear` 寫入 `audit` 時不填 `writer_gen`（恆為 `NULL`），且不更新 `context_seq`。
     - `/v1/availability` 讀取專用投影（`cooldown_detail`／`model_cooldowns_detail`）**必須在同一個 `Store.txn()`（`BEGIN IMMEDIATE`）或同一句 JOIN／EXISTS SQL 快照內完成**狀態列讀取與 `EXISTS` 檢查（禁止拆成兩筆獨立交易或無鎖兩次查詢，以免在兩次讀取之間被外部舊版 CLI 寫入而漏偵測）：若 `context_seq IS NULL`，或 `audit` 中存在 `seq > context_seq` 且 `subscription = S`（整把：`model IS NULL`；單模型：`model = M`）且 `action IN ('cooldown', 'cooldown_replace', 'cooldown_clear')` 且 `writer_gen IS NULL` 的列，則表示自該次上下文建立後已有舊版寫入（無論改成 B 再改回 A 或同值 replace），**一律將該筆 `recorded_by`、`recorded_at`、`signal` 投影為 `null`**。
   - **讀取投影分離**：保留 `Store.model_cooldowns_of`（`SELECT subscription, model, until`）給舊端點，確保舊端點投影零變更。
3. **`lgw.signals` 與 `lgw.client.Client.cooldown`**：
   - `lgw/signals.py` 的 `Classification` 已有 `signal` 欄位、`Signal` 已有 `source`／`exhausted`／`resets_at`；本次增量為：
     - `Signal` 新增選填欄位 `signal: str | None = None`，`to_cooldown_body()` 於 `signal` 非 `None` 時在回傳字典帶出 `"signal": self.signal`（不輸出自由文字）。
     - 結構化事件工廠函式預設填入對應白名單 `signal`：`from_opencode_status`（`free_tier_limit`）填 `signal="zen_free_limit"`；`from_claude_rate_limit_event` 填 `signal="claude_limit"`。
   - `Client.cooldown(id, until, model=None, *, reporter=None, signal=None)`：未傳 `reporter`/`signal` 時不帶出多餘鍵。

### 2.5 資料新鮮度（`freshness`）

- 頂層 `as_of`：伺服器產生回應的 UTC 時間（RFC 3339）。
- 每筆訂閱的 `freshness`：`fetched_at`、`age_seconds`、`ttl_seconds`、`stale`、`source_kind`（`"gateway_probe"` | `"sidecar_report"` | `"manual_cooldown"` | `"none"`）。無 fetcher 且無有效冷卻（或冷卻已過期）時為 `"none"`，其餘四欄皆為 `null`。

---

## 3. 各訂閱用量來源盤點與補齊計畫（條件描述）

| 訂閱 ID | 現行來源與條件行為 | 缺口 | 探測責任方 | 本次處置 |
|---|---|---|---|---|
| `claude-personal` / `claude-company` | `claude-statusline`（pty 原版 Claude Code）；視政策啟用與 key 部署回 `ok`／`unknown` | 無（TTL 下限 30m） | Gateway 自己探（`gateway_probe`） | 直接納入 |
| `openrouter` | `openrouter-api-key`（`/api/v1/key`）；`free_daily` 與 `credits` 各自獨立解析 | 無週重置免費額度 | Gateway 自己探（`gateway_probe`） | 直接納入＋三態 `pipe_statuses` |
| `ollama-cloud` | `ollama-api-balance`（`/api/balance`）；舊方案可回 `session`/`weekly`。新方案依回應條件：缺 `included` 回 `parse_error`，有 `included` dict 但無兩窗才回 `no_windows`；6h 內有舊快取則保留 `ok`（`stale=true`）或轉 `stale_expired` | **缺口**：尚未解析新方案月美元額度欄位 | Gateway 自己探（`gateway_probe`） | 標「缺口」；暫定 Q3 方案 A 另開後續 d 級子單 |
| `opencode-zen` / `opencode-go` | 預設無 fetcher 時回 `not_applicable`（`unavailable`）；視是否注入 fetcher 與啟停狀態決定 | **缺口**：無公開 REST 額度 API，僅存在 opencode 本機 server／Console | 短期：sidecar／手動登錄冷卻；中期：sidecar 上報（未實作） | 標「缺口」，無冷卻時回 `unknown` |
| `antigravity-gemini` / `antigravity-claude-oss` | `local-login` 無憑證進 Gateway；預設無 fetcher 回 `not_applicable`（`unavailable`） | **缺口**：額度僅在本機 `agy /usage`，且分屬兩個模型共用桶（`orchestrator*` 扣除倍數未知） | 短期：sidecar／手動登錄冷卻；中期：sidecar 上報（未實作） | 標「缺口」＋標示 `agy-gemini-shared`／`agy-claude-shared` |
| `chatgpt-personal` | `local-login`（`codex`）；預設無 fetcher 回 `not_applicable`（`unavailable`） | **缺口**：額度僅在 Codex app-server（U0 試用期不讀取） | 短期：sidecar 依 `lgw.signals` 登錄冷卻 | 標「缺口」，桶標 `unknown` |
| `groq` | 預設無 fetcher 回 `not_applicable` | **缺口**：無查詢端點，僅回應標頭 `x-ratelimit-*` | 呼叫方從標頭觀測登錄冷卻 | 標「缺口」 |

---

## 4. 與 `resolve` 及 `#390` 的關係（介面邊界）

1. **不改變 `resolve`**：`GET /v1/availability` 與 `llmgwctl availability` 為純唯讀端點，不影響 `GET /v1/resolve`（含 `?role=` 與傳統 `?agent=&provider=`）。
2. **`#390` 消費介面邊界（模型鏈格不在此端點）**：
   - `GET /v1/availability`（與 `GET /v1/roles/{role}`）皆為**訂閱層級**投影，**不提供模型鏈格事實**（`RoleSlot` 的 `model`、`effort`、`tier`、`family`、`short_only`）。
   - `#390` 須自行讀取輪換表（`role-rotation.json`）取得各角色的模型鏈格順序，再結合 `GET /v1/availability` 的 `availability_status`、`model_cooldowns`、`pipe_statuses`、`buckets` 與 `freshness` 逐格決定是否跳過或降級。

---

## 5. 安全與隱私（可驗承諾邊界）

- **可驗承諾範圍**：
  1. `/v1/availability` 不讀、不組裝、不回傳 `env`、API key、OAuth token、`auth.json`。
  2. HTTP 寫入端（`POST /cooldown`）不收自由文字，僅接受固定白名單列舉 `reporter` 與 `signal`；所有非白名單字串（含敏感字樣、IP、路徑、控制字元）皆回 `400` 且不落盤。
  3. 未經驗章的 `reporter` 只進 `recorded_by="claimed:<reporter>"` 與 `audit.claimed_reporter`，絕不寫入 `audit.principal`。
  4. 公開 repo 的設計、規格與測試樣本不含私人名稱、實際 token 或機器位址。
- **不保證範圍（明確邊界）**：`principal` 來自管理員預先寫入之 `auth-registry` 名冊、`os_user` 來自本機 POSIX 帳號；若管理員刻意將機敏字串設為名冊 `principal` 名稱或 OS 帳號名，不在 Gateway 過濾範圍內。

---

## 6. 相容、部署順序與退版遷移

- **既有端點相容**：`GET /v1/subscriptions`、`GET /v1/usage`、`GET /v1/roles/{role}`、`GET /v1/resolve`、`healthz` 零變更。
- **既有 `POST /cooldown` 相容性**：純舊 payload `{until[, model]}` 完全相容（回 `204`）；若舊呼叫端夾帶同名且不在白名單內的 `reporter` 或 `signal` 欄位，會由原本忽略改為回 `400 bad_request`。
- **可部署與退版順序**：
  1. **升級**：先部署 `P1`（DB additive 遷移）→ `P2`（service）→ `P3`（新 `lgwd` 含 `"availability"` op），再安裝「含 `"availability"` 的新版名冊」與部署 `P4`/`P5`（新 `client`/`llmgwctl`）。
  2. **退版**：若須退回不認得 `"availability"` 的舊版 `lgwd`，**必須先安裝「移除 `"availability"` 且世代號遞增」的名冊**並確認載入，再降級 `lgwd`。降級期間舊版寫入冷卻會留 `audit.writer_gen IS NULL`，重新升級回新版後由 `seq > context_seq` 自動偵測並將過時上下文投影為 `null`（無 ABA 漏洞）。

---

## 7. 契約清單（`C-1`～`C-15`，含正向、負例與邊界）

| 編號 | 契約描述 | 可驗測試描述（正向、拒絕與邊界條件） |
|---|---|---|
| `C-1` | `GET /v1/availability` 預設全量回傳 | 正向：無參數回 `200`，含 `schema=1`、`as_of`、`filter`（全 `null`）、`buckets`、`subscriptions`（依 `priority, id` 排序，每筆 `rank=null`）。拒絕：`POST`/`PUT`/`DELETE` 回 `404`。 |
| `C-2` | Query 參數篩選、空字串、互斥與反向一致性 | 正向：`?subscription=claude-personal` 只回該筆；`?role=impl&agent=opencode&data=public` 依 `order` 排序並附 `rank=1..n`；`?subscription=`（空字串）視為未給；未知參數忽略；`set(buckets.keys()) == {s["bucket_id"] for s in subscriptions}`。拒絕：`?subscription=%20`（空白字元）→ `404`；`?subscription=nope` 或 `?role=unknown&agent=opencode` → `404`；`?role=impl`（缺 `agent`）、`?agent=opencode`（無 `role`）、`?data=public`（無 `role`）、`?subscription=a&role=impl&agent=opencode`、重複參數、未知 `agent`/`data` → `400`；篩選結果為空時 `subscriptions=[]`、`buckets={}`。 |
| `C-3` | `pipe_statuses` 三態與保守 `availability_status` | 正向：`deployed=true`＋無冷卻＋`stale=false`＋全管 `available` → `available`；整把冷卻 → `cooling`；`multi_pipe` `free_daily=0`＋`credits=80` → `available (partial_pipe_exhausted)` 且 `pipe_statuses` 標 `exhausted`/`available`；`free_daily=0`＋`credits=0` → `exhausted`；非 `multi_pipe` 雙窗任一歸零（含 `claude-personal` `five_hour=0`＋`seven_day=50`，以及 `five_hour=0`＋`seven_day=unobserved`）→ `exhausted (usage_exhausted)`。拒絕／邊界：`deployed=false` → `unknown (no_key)`；`not_applicable` → `unknown (unavailable)`；`stale=true` → `unknown (stale_usage)` 且應有管線 `pipe_statuses` 全為 `unobserved`；來源不在 `PIPE_TABLE`（`pipe_statuses={}`）→ `unknown (no_pipes)`；`multi_pipe` 僅有 `credits=0` 而 `free_daily` 缺失 → `unknown (partial_pipes)`（`credits: exhausted`, `free_daily: unobserved`）；非 `multi_pipe` 單窗 `> 0` 另一窗缺失 → `unknown (partial_windows)`；`0.2` 不算用盡。 |
| `C-4` | 同桶共用關係、命名空間 fallback 與反向一致性 | 正向：`antigravity-gemini` 回 `bucket_id="agy-gemini-shared"`（含 `orchestrator*` 未知註記），模型冷卻時 `cooling_models` 含該模型；`set(buckets.keys()) == {s["bucket_id"] for s in subscriptions}`。邊界／負例：`chatgpt-personal` 回 `bucket_id="chatgpt-personal"` 且 `scope="unknown"`；未收錄固定表的新訂閱 fallback 為 `bucket_id="sub:<id>"`、`scope="unknown"`，即使 `<id>` 恰好與固定桶名相似亦不碰撞。 |
| `C-5` | 資料新鮮度（`freshness`） | 正向：`gateway_probe` 且快取有效時 `age_seconds >= 0`、`ttl_seconds > 0`、`stale=false`；無 fetcher 但有有效冷卻時 `source_kind="manual_cooldown"`、`fetched_at=null`。負例：無 fetcher 且無冷卻（或冷卻已過期）→ `source_kind="none"`、`age_seconds=null`、`ttl_seconds=null`、`stale=null`。 |
| `C-6` | 受控冷卻欄位寫入與驗證順序 | 正向：`POST /cooldown` 帶合法 `{until, reporter: "sidecar", signal: "claude_limit"}` 回 `204`；純 `{until}` 仍回 `204`；較晚 `until` 覆寫上下文與 `context_seq`。拒絕／負例：未知 id 帶壞 `reporter` 先回 `404`；缺 `until` 先回 `400`；壞 `until` 先於壞 `signal` 回 `400 invalid_until`；非白名單 `reporter`／`signal` 回 `400 bad_request`；較早 `until` 不覆寫較晚狀態表上下文，但 `audit` 仍追加一列記本次 `signal`/`claimed_reporter`/`writer_gen='v2'`。 |
| `C-7` | `recorded_by`、`audit.principal` 與 `claimed_reporter` | 正向：`enforce` 驗章通過且帶 `reporter="sidecar"` 時，`audit.principal="<id>"`、`recorded_by="principal:<id>"`、`audit.claimed_reporter="sidecar"`；未帶 `reporter` 時 `audit.claimed_reporter=NULL`；`warn` 驗章通過但授權失敗仍繼續寫入時，依 `lgwd/http.py:474-483` 同樣寫入 `audit.principal`。負例：`off` 模式或 `warn` 無簽／壞簽帶 `reporter="sidecar"` 時，`recorded_by="claimed:sidecar"`、`audit.claimed_reporter="sidecar"`，但 `audit.principal` 必為 `NULL`。 |
| `C-8` | 受控輸入白名單與不洩密邊界 | 正向：傳入白名單 `reporter="sidecar"`、`signal="claude_limit"` 成功落盤並可由 `/v1/availability` 讀回，且回應／DB／audit／CLI 輸出不含任何憑證、`env` 或測試 canary。負例：於 `reporter` 或 `signal` 傳入 `sk-secret`、`10.0.0.1`、`my-project`、`/var/lib/secret`、`\n` 皆回 `400 bad_request` 且不寫入 DB。 |
| `C-9` | `llmgwctl cooldown-clear` 與防 ABA（`writer_gen` + `context_seq`） | 正向：`cooldown-clear <id> --until ...` 寫入 `recorded_by="cli:<os_user>"`（不符合字元約束之帳號名降級為 uid）、`signal="cli_replace"`、`writer_gen="v2"`、`context_seq`；clear 刪列。負例／ABA 邊界：模擬舊版 `lgwd`/`cooldown-clear`（`writer_gen=NULL`）進行 (a) `A→B→A` 寫回原值、(b) 同值 `A→A` replace、(c) 整把與單模型交錯、(d) 於兩次讀取之間注入舊版寫入（驗證同一個 `Store.txn()`／單句 SQL 快照下不會漏偵測），`/v1/availability` 皆將該筆上下文投影為 `null`；新版再覆寫更晚 `until` 後恢復有效上下文；**同訂閱的舊版 `resolve` 列，或別的訂閱（或同訂閱別的模型）的舊版冷卻列，皆不得使本筆上下文失效**。 |
| `C-10` | 既有端點零破壞與讀取投影分離 | 正向：既有端點回傳結構不變。負向對照：寫入帶 `reporter="sidecar"`、`signal="claude_limit"` 的冷卻後，比對 `GET /v1/subscriptions`、`GET /v1/usage`（仍恰 12 鍵）、`GET /v1/roles/{role}`、`GET /v1/resolve` 的輸出鍵集與值，確認新欄位完全不出現於舊端點，且 `Store.model_cooldowns_of` 仍只回 3 欄。 |
| `C-11` | `llm.db` additive 遷移與重複開啟冪等 | 正向：開啟無新欄的舊 `llm.db`，自動補齊欄位且舊冷卻列可讀（上下文為 `null`）；重複建 `Store` 冪等。負例：模擬唯讀權限或毀損 DB 照既有行為失敗，不吞掉非 `duplicate column name` 錯誤。 |
| `C-12` | 正常快取命中與故障隔離 | 正向：正常 fetcher 快取未過期時直接回 `200` 且不重觸發背景執行緒。負例／故障：fetcher 阻塞逾時或拋例外時，`GET /v1/availability` 仍立即回 `200`，該筆落為 `unknown`（`not_fetched_yet` 或 `internal`），其餘訂閱正常回傳。 |
| `C-13` | `off` / `warn` / `enforce` 三模式與名冊退版 | 正向：`off` 無簽回 `200`；`warn` 無簽／缺 op 記事件後仍回 `200`；`enforce` 帶有效簽章且含 `"availability"` op 回 `200`。拒絕：`enforce` 無簽／壞簽 → `401`；`enforce` 缺 `"availability"` op → `403`；`enforce`＋有效簽章＋缺 `"availability"` op＋query 形狀錯（如 `?subscription=a&subscription=b`）→ `403 forbidden` 先於 `400` 且 service 未被呼叫；`enforce` 超限 → `429`；`enforce` framing 逾時／號誌忙 → `503`；`warn` body 未讀完關閉連線；含 `"availability"` 之名冊交給舊版 `lgwd` 載入時被拒。 |
| `C-14` | `lgw.client.Client.availability`、`cooldown` 與 `signals` 擴充 | 正向：`Client.availability(role="impl", agent="opencode")` 正確編碼 query 回 `Result(ok=True)`；`Client.cooldown(id, until)` 不帶 `reporter`/`signal` 鍵；`from_opencode_status`（`free_tier_limit`）帶 `signal="zen_free_limit"`、`from_claude_rate_limit_event` 帶 `signal="claude_limit"` 且 `to_cooldown_body()` 輸出 `"signal"`。負例：連線失敗回 `unreachable=True`；打到不支援 `/v1/availability` 的舊 server 回 `Result(ok=False, status=404, error="not_found")`；`enforce` 401 不重試無簽請求。 |
| `C-15` | `llmgwctl availability` CLI 輸出與結束碼 | 正向：預設印表格、`--json` 印合法 JSON、回結束碼 `0`。負例：參數錯誤（`--role` 缺 `--agent`、`--subscription` 與 `--role` 並用、`--agent` 無 `--role`）回結束碼 `2`；服務 unreachable、401（非 root 提示 sudo）、404 回結束碼 `1`。 |

---

## 8. 開放問題與需本人決定的選項（目前皆「暫定方案 A」，附代價）

> **注意**：Q1～Q4 目前在 spec 與 tasks 中皆標記為**暫定方案 A**，須待本人裁定後才進入實作；若本人改選 B，須同步修改對應的 `spec.md`、`tasks.md` 與設計文件。

| # | 問題 | 選項與代價 | 暫定建議 |
|---|---|---|---|
| Q1 | `LGWD_AUTH_MODE=enforce` 下 `availability` 的授權 `ops` 名稱 | **(A) 新增 `"availability"` 至 `OPS`**：權限邊界最清楚，但升級須「先升 `lgwd`、再裝新名冊」，退版須「先裝移除 `"availability"` 的更高世代名冊、再降級 `lgwd`」；漏做時舊版 `lgwd` 會拒絕含 `"availability"` 的名冊（若信任庫已有舊快照則沿用舊快照，否則認證不可用）。<br>**(B) 共用 `"usage"` op**：無名冊新舊互通與退版風險，但無法分開授權精簡 `/v1/usage` 與完整 `/v1/availability`。 | **暫定 (A)** |
| Q2 | `antigravity-gemini` 與 `antigravity-claude-oss` 的桶關聯呈現 | **(A) 兩個獨立 `bucket_id` 並附 `shared_account_group`**：對齊官方 `/usage` 文件（Gemini 組與 Claude/GPT 組分開計額度），同時提示共用同一個本機 `agy` 帳號；缺點是消費端須同時看兩個欄位。<br>**(B) 合併為單一 `bucket_id`**：簡化但與官方分組不符，可能誤導 `#390` 在 Gemini 耗盡時誤避開 Claude。 | **暫定 (A)** |
| Q3 | `ollama-cloud` 新方案（月美金額度）API 解析是否納入 `#389` | **(A) 本次標「缺口」，另開 d 級子單實作**：不阻塞 `#389` 與 `#390` 上線，但子單完成前 `#390` 對新方案 `ollama-cloud` 會長期看到 `unknown (no_windows / parse_error)`，須靠 `#390` 自己的 unknown 策略決定是否嘗試。<br>**(B) 納入 `#389` 一併實作**：須先對實機 `/api/balance` 抓真實回應確認欄位，會拖延 `#389` 設計定案與實作時程。 | **暫定 (A)** |
| Q4 | `sidecar_report` 主動上報餘額端點是否納入 `#389` | **(A) 本次僅預留 `source_kind: "sidecar_report"` 語意**：不增加未驗證的寫入面與安全負擔（未來開端點須另定上報者身分驗證、資料可信度邊界、新鮮度 TTL 與覆寫治理）；代價是 `agy`/`codex`/`opencode` 短期無剩餘百分比，僅靠冷卻登錄。<br>**(B) 本次同步新增 `POST /v1/subscriptions/{id}/usage`**：須一併設計上述認證與覆寫治理，大幅擴大 `#389` 範圍。 | **暫定 (A)** |
