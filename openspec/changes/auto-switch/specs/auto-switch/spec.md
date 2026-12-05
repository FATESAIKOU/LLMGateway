## Purpose

為 LLMGateway 提供確定性的自動模型輪換切換機制：修復 Gateway `resolve_role` 在金鑰遺失或授權失敗時中途早退的缺陷，將可用性判斷抽離為可插拔的 `AvailabilitySource` 介面（第一版只用現有冷卻登錄與 `exhausted_until`），並在 `lgw` 客戶端函式庫提供 `open_with_fallback` 迴圈與擴充訊號分類（含防風暴去重與敏感資訊不外洩）。

## ADDED Requirements

### Requirement: resolve_role 逐格容錯不早退
`resolve_role` 在輪換鏈中遇到單格 `not_deployed`（含取 key 回傳 `None`）或該 slot 的 `agent` 未通過授權（`authz` 拒絕）時，MUST 將該格與對應 `reason` 記錄進 `skipped` 並繼續評估後續 slot，MUST NOT 中途直接回 409 `not_deployed` 或 403 `forbidden`；只有所有候選格皆失敗時才回傳 409（含 `until` 與 `skipped`）或 403。

#### Scenario: 前段 slot 取 key 失敗但後段 slot 可用
- **WHEN** 輪換鏈第 1 格通過 `evaluate()` 但 `_keys.get()` 回 `None`，且第 2 格為已部署或 `local-login` 且可用
- **THEN** 第 1 格以 `not_deployed` 記進 `skipped`，`resolve_role` 改選第 2 格並回 200

#### Scenario: 前段 slot 的 agent 授權不足但後段 slot 有權限
- **WHEN** 輪換鏈第 1 格的 `slot.agent` 未在請求者的 `resolve_agents` 權限內，但第 2 格有權限且可用
- **THEN** 第 1 格記進 `skipped`（不洩漏權限細節），`resolve_role` 改選第 2 格並回 200

#### Scenario: 所有格皆不可用
- **WHEN** 輪換鏈中所有格皆因冷卻、用盡、未部署或排除而無法選用
- **THEN** 回傳 409（`cooling`／`not_deployed`／`no_candidate`），`body.until` 為最早解除時刻（若有）且 `body.skipped` 包含各格紀錄

### Requirement: 可插拔可用性來源（AvailabilitySource）
Gateway 的 `resolve_role` MUST 透過 `AvailabilitySource.status(subscription, model, now)` 取得每格的可用性狀態（`available`、`cooling`、`exhausted`、`unknown`）與解除時刻 `until`。第一版實作 MUST 僅使用現有冷卻表（整把與單模型）與既有 `exhausted_until(usage, now)`，MUST NOT 引入新的上游網路呼叫或依賴外部抓取器。

#### Scenario: 第一版使用現有冷卻與 usage
- **WHEN** 某訂閱在冷卻表有未過期的 `until` 或 `exhausted_until` 非空
- **THEN** `LocalStateAvailabilitySource.status` 回傳 `cooling` 或 `exhausted` 及最晚的 `until`，`resolve_role` 據此跳過該格

#### Scenario: 替換為外部可用性來源
- **WHEN** 注入實作 `AvailabilitySource` 協定的測試或未來抓取器物件
- **THEN** `resolve_role` 依其回傳的 `state` 與 `until` 決定是否跳過該格，無需修改選格核心邏輯

### Requirement: 客戶端確定性切換迴圈（open_with_fallback）
`lgw` 函式庫 SHALL 提供 `open_with_fallback`，依序執行 `resolve_role → opener(resolved) → 失敗分類 → 登記冷卻 → 帶 exclude 重試`。迴圈 MUST 在以下任一條件成立時立即停止：`opener` 成功、`resolve_role` 回 409（回 `exhausted_chain` 與 `until`）、`resolve_role` 回 400／401／403／404／503（回 `policy_rejected`）、達到 `max_attempts` 上限，或下一格 `(subscription, model)` 已在本輪嘗試過。

#### Scenario: 第一格開員額度用盡並自動切換至下一格成功
- **WHEN** `resolve_role` 先選出 `codex`，`opener` 失敗並回傳 codex 用量用盡錯誤，且下一格 `agy` 可用
- **THEN** `open_with_fallback` 呼叫 `cooldown()` 登記 `chatgpt-personal` 冷卻，將其加入 `exclude` 再呼叫 `resolve_role` 取得 `agy` 並開員成功，回傳 `ok=True` 與兩筆 `AttemptRecord`

#### Scenario: 鏈走完後停止且不無限重試
- **WHEN** 所有輪換格皆開員失敗或 `resolve_role` 回 409 `cooling`
- **THEN** `open_with_fallback` 立即停止，回傳 `ok=False`、`error="exhausted_chain"`、`until` 與完整 `attempts`／`skipped`，MUST NOT 重複嘗試已試過的格

#### Scenario: 政策或認證拒絕不重試
- **WHEN** `resolve_role` 回傳 403 `privacy_not_allowed` 或 `model_not_allowed`
- **THEN** 立即停止並回傳 `ok=False`、`error="policy_rejected"`，MUST NOT 登記冷卻或重試

### Requirement: 失敗分類、上限截斷與防風暴
`lgw` 失敗分類 MUST 支援 `agy`、`codex`、`claude-code`、`opencode`、`openrouter`、`ollama`；`exhausted` 解析不到重置時間時預設冷卻 1 小時並截斷至不超過 8 天（`7d23h`）；`transient` 錯誤（如 `429`、`at capacity`）MUST NOT 套用 1 小時長冷卻；分類為 `unknown`／`normal` 的錯誤 MUST NOT 登記冷卻。同一個 process 內對同一 `(subscription, model)` 在既有 `until + 30s` 內的重複冷卻登記 MUST 被節流略過。

#### Scenario: 分類不明不登記冷卻
- **WHEN** `opener` 失敗但錯誤文字分類為 `unknown`／`normal`
- **THEN** MUST NOT 呼叫 `POST /v1/subscriptions/{id}/cooldown`

#### Scenario: 超過 8 天的重置時刻截斷
- **WHEN** 錯誤原文解析出的 `resets_at` 超過 `now + 8 days`
- **THEN** 登記冷卻時截斷至 `now + 7d23h`，避免被 Gateway 拒回 400 `until_out_of_range`

#### Scenario: 同錯誤防風暴節流
- **WHEN** 短時間內對同一 `(subscription, model)` 連續觸發相同冷卻窗口（`new_until <= cached_until + 30s`）
- **THEN** 客戶端略過重複的 `POST /cooldown` 請求

### Requirement: 敏感資訊不落盤
`AttemptRecord`、`FallbackResult`、`lgwd` log 與 audit MUST 只記錄分類碼（如 `codex_limit`、`transient`、`unknown`）與 `until` 時間戳，MUST NOT 記錄或回傳原始錯誤訊息中的敏感文字或憑證內容。

#### Scenario: 開員失敗紀錄不含錯誤原文與憑證
- **WHEN** `opener` 拋出含 API key 或私人對話片段的錯誤訊息
- **THEN** `AttemptRecord.classification` 僅含分類碼，回傳結構與 log 皆不含該錯誤原文
