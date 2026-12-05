# usage-query Specification

## Purpose

定義 LLMGateway 的訂閱餘額與可用性唯讀查詢介面（`GET /v1/availability`、`lgw.client.Client.availability`、`llmgwctl availability`），包含逐管三態、保守四態可用性分類、同桶共用關係、資料新鮮度與受控結構化冷卻登錄補齊。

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
`GET /v1/availability` SHALL 支援選填 `subscription`、`role`、`agent`、`data` 參數（僅空字串 `""` 視為未給、空白字元仍為非空字串；已知參數重複回 `400 bad_request`；未知參數忽略）。`subscription` 與 `role` 互斥；`role` 須搭配 `agent`；`agent` 與 `data` 僅在有 `role` 時合法。`role` 篩選之成員集合與 `GET /v1/roles/{role}` 的 `role_candidates` 完全相同（`agent in sub.agents`、`privacy` 不低於生效等級），`rank` 為篩選後 `1..n`。篩選後 `buckets` MUST 恆滿足 `set(buckets.keys()) == {s["bucket_id"] for s in subscriptions}`。

#### Scenario: 依訂閱或角色篩選與反向一致性
- **WHEN** 以 `GET /v1/availability?subscription=claude-personal` 或 `?role=impl&agent=opencode&data=public` 查詢
- **THEN** 回傳 `200`，前者只含 `claude-personal` 且 `buckets` 僅含 `"claude-personal"`；後者依 `roles.impl.order` 排序並附上 `rank`（`1..n`）

#### Scenario: 篩選結果為空
- **WHEN** 以 `?role=impl&agent=codex&data=real` 查詢且政策無符合候選
- **THEN** 回傳 `200`，`subscriptions` 為 `[]` 且 `buckets` 為 `{}`

#### Scenario: 非法參數組合與空白字元
- **WHEN** 同時帶 `subscription` 與 `role`、帶 `role` 缺 `agent`、未帶 `role` 帶 `agent`／`data`、或參數重複
- **THEN** 回傳 `400 bad_request`；若帶 `?subscription=%20`（空白字元）則回 `404 not_found`

### Requirement: 逐管三態計算
`pipe_statuses` MUST 獨立計算：針對 `PIPE_TABLE` 中該來源應有的全部管線，分別標為 `available`、`exhausted` 或 `unobserved`；當 `usage.status != "ok"` 或 `usage.stale == True` 時，所有應有管線皆 MUST 標為 `unobserved`。

#### Scenario: 過期快取的逐管狀態
- **WHEN** `usage.status == "ok"` 且 `usage.stale` 為 `true`
- **THEN** `pipe_statuses` 中所有應有管線皆標為 `"unobserved"`

### Requirement: 保守四態可用性分類
定義機械謂詞 `is_multi_pipe(sub) := (bucket_for(sub).scope == "multi_pipe")`（fallback 桶為 `False`）。`availability_status`（`available`、`cooling`、`exhausted`、`unknown`）為訂閱層級保守提示：未部署、無整把冷卻且 `usage.status != "ok"`、`stale=true`、或來源不在 `PIPE_TABLE`（`no_pipes`）時 MUST 回 `"unknown"`；若存在 `unobserved` 管線，非 `multi_pipe` 且有管線歸零者回 `"exhausted"`，其餘含 `unobserved` 者 MUST 回 `"unknown"`。僅全管已觀測時：`multi_pipe` 混合回 `"available"`（`partial_pipe_exhausted`），非 `multi_pipe` 任一歸零回 `"exhausted"`，全零回 `"exhausted"`，全正回 `"available"`。

#### Scenario: 整把冷卻、過期快取與 no_pipes
- **WHEN** 已部署訂閱存在未過期整把冷卻、無整把冷卻但 `usage.stale` 為 `true`、或來源不在 `PIPE_TABLE`
- **THEN** 分別回 `"cooling"`（`subscription_cooling`）、`"unknown"`（`stale_usage`）與 `"unknown"`（`no_pipes`）

#### Scenario: 非 multi_pipe 部分耗盡與 multi_pipe 混合
- **WHEN** `claude-personal` 為 `five_hour=0` 且 `seven_day=50`
- **THEN** `claude-personal` 回 `"exhausted"`（`usage_exhausted`），不回 `"available"`

#### Scenario: 多管線混合、全零與未觀測管線
- **WHEN** `openrouter` 為 (a) `free_daily=0` 且 `credits=80`、(b) 兩管皆 `0`、或 (c) `credits=0` 但 `free_daily` 未觀測
- **THEN** (a) 回 `"available"`（`partial_pipe_exhausted`）；(b) 回 `"exhausted"`（`usage_exhausted`）；(c) 回 `"unknown"`（`partial_pipes`，`pipe_statuses` 標 `credits: "exhausted"`, `free_daily: "unobserved"`）

#### Scenario: 雙窗來源缺窗與零點幾餘額
- **WHEN** 非 `multi_pipe` 雙窗來源僅觀測到單一窗口 `> 0`（另一窗 `unobserved`），或有效窗口 `remaining_percent` 為 `0.2`
- **THEN** 缺窗者回 `"unknown"`（`partial_windows`）；`0.2` 者不視為用盡

### Requirement: 同桶共用關係揭露與防碰撞閉合
每個訂閱 MUST 帶有 `bucket_id`，且頂層 `buckets` MUST 列出每個出現的 `bucket_id` 成員、`scope`（`shared_models`、`subscription`、`multi_pipe`、`unknown`）、`note`、`any_cooling`、`cooling_subscriptions` 與 `cooling_models`。僅具官方實證者標示共用（`gemini-pro-orchestrator*` 扣除倍數未明示，明註未知）；未收錄固定表之訂閱（`chatgpt-personal` 已列固定表 `bucket_id="chatgpt-personal"`、`scope="unknown"`，不在此列）MUST fallback 為 `bucket_id="sub:<id>"` 與 `scope="unknown"`，避免鍵名碰撞。

#### Scenario: agy 共用桶與命名空間 fallback
- **WHEN** `antigravity-gemini` 有單模型冷卻 `gemini-4-neon-low`，且政策含未收錄固定表的新訂閱
- **THEN** `buckets["agy-gemini-shared"].cooling_models` 包含 `"gemini-4-neon-low"`；`chatgpt-personal` 回 `bucket_id="chatgpt-personal"` 且 `scope="unknown"`；未收錄訂閱回 `bucket_id="sub:<id>"` 且不與固定桶碰撞

### Requirement: 資料新鮮度欄位
每個訂閱 MUST 包含 `freshness` 物件（`fetched_at`、`age_seconds`、`ttl_seconds`、`stale`、`source_kind`），其中 `source_kind` 為 `gateway_probe`、`sidecar_report`、`manual_cooldown` 或 `none`。

#### Scenario: 來源種類與過期冷卻邊界
- **WHEN** 無 fetcher 訂閱僅有有效冷卻，或冷卻已過期且無 fetcher
- **THEN** 有效冷卻時 `source_kind` 為 `"manual_cooldown"`；已過期時 `source_kind` 為 `"none"` 且 `age_seconds`、`ttl_seconds`、`stale` 為 `null`

### Requirement: 受控冷卻登錄白名單
`POST /v1/subscriptions/{id}/cooldown` SHALL 僅接受 `reporter`（`sidecar`、`pm`、`pmo`、`operator`、`other`）與 HTTP `signal`（`claude_limit`、`zen_free_limit`、`zen_go_limit`、`credit_limit`、`codex_limit`、`openrouter_limit`、`ollama_limit`、`manual`、`other_quota_signal`；`cli_replace` 僅供 CLI 內部使用），不收自由文字，同時相容純 `{until[, model]}` payload。

#### Scenario: 白名單驗證與拒收敏感字串
- **WHEN** 帶合法 `reporter="sidecar"`、`signal="claude_limit"` 登錄冷卻，或傳入 `sk-secret`／`10.0.0.1`／控制字元
- **THEN** 合法者回 `204` 且 `/v1/availability` 讀回上下文；非白名單字串一律回 `400 bad_request` 不落盤（未知 id 仍先回 `404`）

### Requirement: 冷卻信任邊界與防 ABA 快照檢查
`audit` 每次請求皆記 `signal`、`claimed_reporter`（有帶才記，否則 `NULL`）與 `writer_gen="v2"`；未經驗章 `reporter` MUST NOT 入 `audit.principal`。狀態表僅在新 `until` 較晚（或原無列／CLI replace）時更新上下文並綁定 `context_seq = audit.seq`。讀取 MUST 於同一個 `Store.txn()`（或同一句 SQL 快照）檢查 `context_seq IS NULL` 或 `EXISTS (seq > context_seq AND subscription = S AND (整把 model IS NULL／單模型 model = M) AND action IN ('cooldown','cooldown_replace','cooldown_clear') AND writer_gen IS NULL)`，命中時將上下文投影為 `null`。

#### Scenario: 防 ABA、範圍隔離與既有端點不變
- **WHEN** 舊版程式（`writer_gen=NULL`）將同目標冷卻從 A 改為 B 再改回 A 或同值覆寫；或同訂閱出現舊版 `resolve` 列／別的訂閱出現舊版冷卻列；或呼叫既有端點
- **THEN** 同目標過時上下文投影為 `null`；同訂閱舊版 `resolve` 列與別的訂閱（或別的模型）舊版冷卻列不得使本上下文失效；既有端點回應完全不變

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
