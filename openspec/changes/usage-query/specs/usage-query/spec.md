# usage-query Specification

## Purpose

定義 LLMGateway 的訂閱餘額與可用性唯讀查詢介面（`GET /v1/availability`、`lgw.client.Client.availability`、`llmgwctl availability`），包含保守四態可用性分類、逐管狀態、同桶共用關係、資料新鮮度與結構化冷卻登錄補齊。

## ADDED Requirements

### Requirement: 唯讀可用性查詢端點
Gateway SHALL 提供 `GET /v1/availability` 唯讀端點，回傳 `schema: 1`、`as_of`（RFC 3339 UTC）、`filter`、`buckets` 與 `subscriptions`（未帶 `role` 時 `rank` 為 `null`）；非 GET 方法 MUST 回傳 `404 not_found`。

#### Scenario: 預設全量查詢
- **WHEN** 以 `GET /v1/availability` 不帶參數查詢
- **THEN** 回傳 `200`，包含所有政策內訂閱（依 `priority` 與 `id` 排序，`rank` 為 `null`）、`as_of` 與 `buckets`

#### Scenario: 非 GET 方法被拒
- **WHEN** 以 `POST /v1/availability` 呼叫
- **THEN** 回傳 `404 not_found`

### Requirement: 查詢篩選與參數驗證
`GET /v1/availability` SHALL 支援選填 `subscription`、`role`、`agent`、`data` 參數（僅空字串 `""` 視為未給、空白字元仍為非空字串；已知參數重複回 `400 bad_request`；未知參數忽略）。`subscription` 與 `role` 互斥；`role` 須搭配 `agent`；`agent` 與 `data` 僅在有 `role` 時合法。篩選後 `buckets` MUST 僅包含出現在回傳 `subscriptions` 中的 `bucket_id`。

#### Scenario: 依訂閱或角色篩選
- **WHEN** 以 `GET /v1/availability?subscription=claude-personal` 或 `?role=impl&agent=opencode&data=public` 查詢
- **THEN** 回傳 `200`，前者只含 `claude-personal` 且 `buckets` 僅含其桶；後者依 `roles.impl.order` 排序並附上 `rank`（`1..n`）

#### Scenario: 篩選結果為空
- **WHEN** 以 `?role=impl&agent=codex&data=real` 查詢且政策無符合候選
- **THEN** 回傳 `200`，`subscriptions` 為 `[]` 且 `buckets` 為 `{}`

#### Scenario: 非法參數組合與空白字元
- **WHEN** 同時帶 `subscription` 與 `role`、帶 `role` 缺 `agent`、未帶 `role` 帶 `agent`／`data`、或參數重複
- **THEN** 回傳 `400 bad_request`；若帶 `?subscription=%20`（空白字元）則回 `404 not_found`

### Requirement: 保守四態可用性分類與逐管狀態
每個訂閱 MUST 回傳 `availability_status`（`available`、`cooling`、`exhausted`、`unknown`）、`availability_reason` 與 `pipe_statuses`。未部署、`not_applicable`、`unknown`、`stale=true`、或期望雙窗來源缺單一窗口且無整把冷卻時，MUST 回傳 `"unknown"` 並附對應原因，絕不猜測可用。`multi_pipe` 訂閱（如 `openrouter`）在部分管線用盡但仍有其他管線可用時，訂閱層級 MUST 回傳 `"available"`（`availability_reason: "partial_pipe_exhausted"`）並於 `pipe_statuses` 逐管標示 `"exhausted"`／`"available"`；全管皆為 `0` 時 MUST 回傳 `"exhausted"`。

#### Scenario: 整把冷卻與過期快取
- **WHEN** 已部署訂閱存在未過期整把冷卻，或無整把冷卻但 `usage.stale` 為 `true`
- **THEN** 前者回 `"cooling"`（`subscription_cooling`）；後者回 `"unknown"`（`stale_usage`）

#### Scenario: 多管線混合與全零額度
- **WHEN** `openrouter` 的 `free_daily` 為 `0%` 且 `credits` 為 `80%`，或僅有 `credits` 且為 `0%`
- **THEN** 前者訂閱回 `"available"`（`partial_pipe_exhausted`）且 `pipe_statuses` 為 `{"free_daily": "exhausted", "credits": "available"}`；後者回 `"exhausted"`（`usage_exhausted`）

#### Scenario: 雙窗來源缺窗與零點幾餘額
- **WHEN** 期望雙窗來源僅回傳單一窗口（`stale=false` 且該窗 `> 0`），或有效窗口 `remaining_percent` 為 `0.2`
- **THEN** 缺窗者回 `"unknown"`（`partial_windows`）；`0.2` 者不視為用盡

### Requirement: 同桶共用關係揭露與閉合
每個訂閱 MUST 帶有 `bucket_id`，且頂層 `buckets` MUST 列出每個出現的 `bucket_id` 成員、`scope`（`shared_models`、`subscription`、`multi_pipe`、`unknown`）、`note`、`any_cooling`、`cooling_subscriptions` 與 `cooling_models`。僅具官方實證者標示共用；`chatgpt-personal` 與未收錄於固定表之政策訂閱 MUST fallback 為 `scope="unknown"`，不推定共用。

#### Scenario: agy 共用桶與未知訂閱 fallback
- **WHEN** `antigravity-gemini` 有單模型冷卻 `gemini-4-neon-low`，且政策含未收錄固定表的新訂閱
- **THEN** `buckets["agy-gemini-shared"].cooling_models` 包含 `"gemini-4-neon-low"`；`chatgpt-personal` 與未收錄訂閱之 `scope` 為 `"unknown"`

### Requirement: 資料新鮮度欄位
每個訂閱 MUST 包含 `freshness` 物件（`fetched_at`、`age_seconds`、`ttl_seconds`、`stale`、`source_kind`），其中 `source_kind` 為 `gateway_probe`、`sidecar_report`、`manual_cooldown` 或 `none`。

#### Scenario: 來源種類與過期冷卻邊界
- **WHEN** 無 fetcher 訂閱僅有有效冷卻，或冷卻已過期且無 fetcher
- **THEN** 有效冷卻時 `source_kind` 為 `"manual_cooldown"`；已過期時 `source_kind` 為 `"none"` 且 `age_seconds`、`ttl_seconds`、`stale` 為 `null`

### Requirement: 結構化冷卻登錄補齊與信任邊界
`POST /v1/subscriptions/{id}/cooldown` SHALL 支援選填固定格式 `reporter`（`^[a-z0-9][a-z0-9._-]{0,63}$`）與白名單列舉 `signal`，不接收任意自由文字，同時相容純 `{until[, model]}` payload。重複登錄僅在新 `until` 較晚時覆寫狀態表上下文與 `context_until`；`audit` 每次請求皆記本次 `signal` 與 `claimed_reporter`。未經驗章的 `reporter` MUST NOT 寫入 `audit.principal`（記為 `recorded_by="claimed:<reporter>"`）。

#### Scenario: 結構化欄位寫入與驗證順序
- **WHEN** 帶合法 `reporter`、`signal` 登錄冷卻，或傳入非白名單 `signal`／控制字元／非法 `reporter`
- **THEN** 合法者回 `204` 且 `/v1/availability` 讀回 `recorded_by`、`recorded_at`、`signal`；非法者回 `400 bad_request` 且不落盤（未知 id 仍先回 `404`）

#### Scenario: 舊版寫入上下文失效與既有端點不變
- **WHEN** 舊版程式更新 `until` 使 `context_until != until`，或呼叫既有 `GET /v1/subscriptions`、`GET /v1/usage`、`GET /v1/resolve`
- **THEN** `/v1/availability` 將該筆過時上下文投影為 `null`；既有端點回應鍵集與行為完全不變

### Requirement: 認證三模式與降級相容
`GET /v1/availability`（暫定 Q1 方案 A：使用 `"availability"` op）在 `off`、`warn`、`enforce` 下 MUST 遵循 `AuthGate` 與 `authorize` 行為（`warn` 記事件後放行，body 未讀完除外；`enforce` 依序回 `401`／`403`／`429`／`503`）。

#### Scenario: warn 放行與 enforce 拒絕
- **WHEN** 無簽章或缺少 `"availability"` op 分別於 `warn` 與 `enforce` 模式呼叫 `GET /v1/availability`
- **THEN** `warn` 記安全事件後回 `200`；`enforce` 分別回 `401 unauthorized` 與 `403 forbidden`

### Requirement: Client 與 CLI 查詢介面
`lgw.client.Client` SHALL 提供唯讀 `availability(...)` 方法；`llmgwctl` SHALL 提供 `availability` 子命令（支援 `--subscription`、`--role`、`--agent`、`--data`、`--json`），參數錯誤回結束碼 `2`，服務錯誤或 401/404 回結束碼 `1`。

#### Scenario: CLI JSON 輸出與錯誤分類
- **WHEN** 執行 `llmgwctl availability --json` 成功、`--role impl` 缺 `--agent`、或打到不支援端點回 404
- **THEN** 分別回結束碼 `0`、`2`、`1`
