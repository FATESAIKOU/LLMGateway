# usage-query Specification

## Purpose

定義 LLMGateway 的訂閱餘額與可用性唯讀查詢介面（`GET /v1/availability`、`lgw.client.Client.availability`、`llmgwctl availability`），包含四態可用性分類、同桶共用關係、資料新鮮度與冷卻登錄上下文補齊。

## ADDED Requirements

### Requirement: 唯讀可用性查詢端點
Gateway SHALL 提供 `GET /v1/availability` 唯讀端點，回傳 `schema: 1`、`as_of`（RFC 3339 UTC）、`filter`、`buckets` 與 `subscriptions`；非 GET 方法 MUST 回傳 `404 not_found`。

#### Scenario: 預設全量查詢
- **WHEN** 以 `GET /v1/availability` 不帶參數查詢
- **THEN** 回傳 `200`，包含所有政策內訂閱（依 `priority` 與 `id` 排序）、`as_of` 與 `buckets`

#### Scenario: 非 GET 方法被拒
- **WHEN** 以 `POST /v1/availability` 呼叫
- **THEN** 回傳 `404 not_found`

### Requirement: 查詢篩選與參數驗證
`GET /v1/availability` SHALL 支援選填 `subscription`、`role`、`agent`、`data` 參數（空白值視為未給、已知參數重複回 `400 bad_request`、未知參數忽略）。`subscription` 與 `role` 互斥；`role` 須搭配 `agent`；`agent` 與 `data` 僅在有 `role` 時合法。

#### Scenario: 依訂閱篩選
- **WHEN** 以 `GET /v1/availability?subscription=claude-personal` 查詢
- **THEN** 回傳 `200`，`subscriptions` 僅含 `claude-personal`

#### Scenario: 未知訂閱或角色
- **WHEN** 以 `subscription=nonexistent` 或 `role=unknown&agent=opencode` 查詢
- **THEN** 回傳 `404 not_found`

#### Scenario: 非法參數組合
- **WHEN** 同時帶 `subscription` 與 `role`、帶 `role` 卻缺 `agent`、或未帶 `role` 卻帶 `agent`／`data`
- **THEN** 回傳 `400 bad_request`

### Requirement: 四態可用性分類與不猜測原則
每個訂閱 MUST 回傳 `availability_status`（`available`、`cooling`、`exhausted`、`unknown`）與 `availability_reason`。未部署、無用量來源（`not_applicable`）或尚未取得有效窗口（`unknown`）且無整把冷卻時，MUST 回傳 `"unknown"` 並附原因，絕不猜測可用或補 `100%`。

#### Scenario: 整把冷卻中
- **WHEN** 某已部署訂閱存在未過期的整把冷卻
- **THEN** `availability_status` 為 `"cooling"`、`availability_reason` 為 `"subscription_cooling"`

#### Scenario: 額度窗口用盡
- **WHEN** 某已部署且未整把冷卻的訂閱有有效窗口 `remaining_percent <= 0`
- **THEN** `availability_status` 為 `"exhausted"`、`availability_reason` 為 `"usage_exhausted"`

#### Scenario: 無用量來源或未取得用量
- **WHEN** 某訂閱為 `not_applicable`（如 `chatgpt-personal`、`antigravity-gemini`）或 `unknown`（如 `not_fetched_yet`）且無整把冷卻
- **THEN** `availability_status` 為 `"unknown"` 且 `availability_reason` 為對應 `usage.reason`

### Requirement: 同桶共用關係揭露
每個訂閱 MUST 帶有 `bucket_id`，且頂層 `buckets` MUST 列出每個 `bucket_id` 的成員訂閱、`scope`、`note`、`any_cooling`、`cooling_subscriptions` 與 `cooling_models`。

#### Scenario: agy 共用 Gemini 桶
- **WHEN** `antigravity-gemini` 有單一模型冷卻 `gemini-4-neon-low`
- **THEN** `buckets["agy-gemini-shared"].cooling_models` 包含 `"gemini-4-neon-low"`，供呼叫方識別同桶共用影響

### Requirement: 資料新鮮度欄位
每個訂閱 MUST 包含 `freshness` 物件（`fetched_at`、`age_seconds`、`ttl_seconds`、`stale`、`source_kind`），其中 `source_kind` 為 `gateway_probe`、`sidecar_report`、`manual_cooldown` 或 `none`。

#### Scenario: Gateway 主動探測與僅手動冷卻之區分
- **WHEN** `claude-personal` 有快取資料且 `chatgpt-personal` 僅有有效冷卻
- **THEN** 前者 `source_kind` 為 `"gateway_probe"` 且帶 `age_seconds`；後者 `source_kind` 為 `"manual_cooldown"` 且 `fetched_at` 為 `null`

### Requirement: 冷卻登錄欄位補齊與寫入邊界
`POST /v1/subscriptions/{id}/cooldown` SHALL 支援選填 `reporter`（≤ 64 字元）、`raw_text`（≤ 512 字元）與 `signal`（≤ 64 字元），同時完全向後相容既有 `{until[, model]}` payload。重複登錄僅在新 `until` 較晚時覆寫既有冷卻與上下文；`raw_text` 寫入前 MUST 遮罩疑似憑證片段；未經驗章的 `reporter` MUST NOT 寫入 `audit.principal`。

#### Scenario: 帶上下文登錄冷卻與查詢回顯
- **WHEN** 呼叫 `POST /v1/subscriptions/claude-personal/cooldown` 帶入 `until`、`reporter`、`raw_text`、`signal`
- **THEN** 回傳 `204`，且後續 `GET /v1/availability` 的該筆 `cooldown` 物件回傳對應 `recorded_by`、`recorded_at`、`raw_text`、`signal`

#### Scenario: 較早 until 不覆寫較晚冷卻上下文
- **WHEN** 先以較晚 `until` 登錄冷卻，再以較早 `until` 登錄同一訂閱
- **THEN** 回傳 `204`，但保留較晚的 `until` 及其 `recorded_by`、`raw_text`、`signal`

#### Scenario: 認證模式授權與不破壞既有端點
- **WHEN** 在 `enforce` 模式下以未授權 `"availability"` op 的金鑰呼叫 `GET /v1/availability`
- **THEN** 回傳 `403 forbidden`；且既有 `GET /v1/subscriptions`、`GET /v1/usage`、`GET /v1/resolve` 行為完全不變

### Requirement: Client 與 CLI 查詢介面
`lgw.client.Client` SHALL 提供唯讀 `availability(...)` 方法；`llmgwctl` SHALL 提供 `availability` 子命令（支援 `--subscription`、`--role`、`--agent`、`--data`、`--json`），參數錯誤回結束碼 `2`，服務錯誤回結束碼 `1`。

#### Scenario: CLI JSON 輸出與參數檢查
- **WHEN** 執行 `llmgwctl availability --json` 成功或執行 `llmgwctl availability --role impl`（缺 `--agent`）
- **THEN** 前者印出合法 JSON 並回結束碼 `0`；後者於 stderr 印出錯誤並回結束碼 `2`
