## Purpose

為 LLMGateway 提供確定性的自動模型輪換切換機制：修復 Gateway `resolve_role` 在金鑰遺失或授權失敗時中途早退的缺陷，將可用性判斷抽離為可插拔的 `AvailabilitySource` 介面（第一版只用現有冷卻登錄與 `exhausted_until`），並在 `lgw` 客戶端函式庫提供 `open_with_fallback` 迴圈與擴充訊號分類（含防風暴去重與敏感資訊不外洩）。

## ADDED Requirements

### Requirement: resolve_role 逐格容錯不早退
`resolve_role` 在輪換鏈中遇到單格 `not_deployed`（含取 key 回傳 `None`）或該 slot 的 `agent` 未通過授權（`authz` 拒絕）時，MUST 將該格與對應 `reason` 記錄進 `skipped` 並繼續評估後續 slot，MUST NOT 中途直接回 409 `not_deployed` 或 403 `forbidden`；只有所有候選格皆失敗時才回傳 409（含 `until` 與 `skipped`）或 403。

#### Scenario: 前段 slot 取 key 失敗但後段 slot 可用
- **WHEN** 輪換鏈第 1 格通過 `evaluate()` 但 `_keys.get()` 回 `None`（reload 競態；測試以 stub 注入），且第 2 格為已部署或 `local-login` 且可用
- **THEN** 第 1 格以 `not_deployed` 記進 `skipped`，`resolve_role` 改選第 2 格並回 200

#### Scenario: 前段 slot 的 agent 授權不足但後段 slot 有權限
- **WHEN** 輪換鏈第 1 格的 `slot.agent` 未在請求者的 `resolve_agents` 權限內，但第 2 格有權限且可用
- **THEN** 第 1 格記進 `skipped`（不洩漏權限細節），`resolve_role` 改選第 2 格並回 200

#### Scenario: exclude_model 只排除單一模型
- **WHEN** 請求帶 `exclude_model=<subscription>/<model>`，同訂閱另有其他模型可用
- **THEN** 該格以 `excluded_model` 記入 `skipped`，同訂閱其他模型仍可被選

#### Scenario: 所有格皆不可用
- **WHEN** 輪換鏈中所有格皆因冷卻、用盡、未部署或排除而無法選用
- **THEN** 回傳 409（`cooling`／`not_deployed`／`no_candidate`），`body.until` 為最早解除時刻（若有）且 `body.skipped` 包含各格紀錄

### Requirement: 逐格迴圈形狀與 reason 不變
`resolve_role` 的逐格迴圈 MUST 為：對每格依序 `evaluate`（原因記 `skipped`）→ 取 key（`None` 且非 `local-login` 記 `not_deployed`）→ `authz`（失敗記 `forbidden`，不洩漏權限細節）；任一步失敗記入 `skipped` 並進下一格，直到選到一格或走完全部。`skipped[].reason` 的既有字串（`subscription_cooling`、`model_cooling`、`usage_exhausted` 等）MUST 逐字不變。`authz` 早退僅在 enforce 且有 principal 時可達；取 key 早退僅 keys reload 競態可達。

#### Scenario: 迴圈走完才回錯
- **WHEN** 所有格皆在 evaluate、取 key 或 authz 任一步失敗
- **THEN** 才回 409（或全因 `forbidden` 時 403），`skipped` 含每格原因

### Requirement: 可插拔可用性來源（AvailabilitySource）
Gateway 的 `resolve_role` MUST 透過 `AvailabilitySource.status(subscription, model, now)` 取得每格的可用性狀態（`available`、`cooling`、`exhausted`、`unknown`）與解除時刻 `until`，且 MUST 回傳 `reason`（`subscription_cooling`／`model_cooling`／`usage_exhausted`／無），使 `skipped[].reason` 與 409 分桶與既有行為逐字相同。第一版實作 MUST 僅使用現有冷卻表（整把與單模型）與既有 `exhausted_until(usage, now)`，MUST NOT 引入新的上游網路呼叫或依賴外部抓取器。

#### Scenario: 第一版使用現有冷卻與 usage
- **WHEN** 某訂閱在冷卻表有未過期的 `until` 或 `exhausted_until` 非空
- **THEN** `LocalStateAvailabilitySource.status` 回傳 `cooling` 或 `exhausted` 及最晚的 `until`，`resolve_role` 據此跳過該格

#### Scenario: reason 與既有值逐字相同
- **WHEN** 訂閱整把冷卻、單模型冷卻、用量用盡各一格
- **THEN** `skipped[].reason` 分別為 `subscription_cooling`、`model_cooling`、`usage_exhausted`，409 分桶與升級前相同

#### Scenario: 替換為外部可用性來源
- **WHEN** 注入實作 `AvailabilitySource` 協定的測試或未來抓取器物件
- **THEN** `resolve_role` 依其回傳的 `state` 與 `until` 決定是否跳過該格，無需修改選格核心邏輯

### Requirement: 客戶端確定性切換迴圈（open_with_fallback）
`lgw` 函式庫 SHALL 提供 `open_with_fallback`，依序執行 `resolve_role → opener(handle) → 失敗分類 → 登記冷卻 → 帶 exclude 重試`。迴圈 MUST 在以下任一條件成立時立即停止：`opener` 成功、`resolve_role` 回 409（回 `exhausted_chain` 與 `until`）、`resolve_role` 回 400／401／403／404／503（回 `policy_rejected`）、達到 `max_attempts` 上限，或下一格 `(subscription, model)` 已在本輪嘗試過。opener 失敗 MUST 以拋出 `OpenFailed(agent, text)` 表示，`text` 只供分類、不進 `AttemptRecord`；其他例外視為 `unknown`。`policy_rejected` 在 PR-1 合併前不代表全鏈不可用（authz 403 早退仍在）。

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
`lgw` 失敗分類 MUST 支援 `agy`、`codex`、`claude-code`、`opencode`、`openrouter`、`ollama`；`exhausted` 解析不到重置時間時預設冷卻 1 小時並截斷至不超過 Gateway 提供的上限減 1 小時（`cooldown_max_ahead_seconds`，MUST NOT 寫死 7d23h）；`transient` 錯誤（如 `429`、`at capacity`）MUST NOT 套用 1 小時長冷卻，MUST 登記單模型 120 秒短冷卻；分類為 `unknown`／`normal` 的錯誤 MUST NOT 登記冷卻。

#### Scenario: 分類不明不登記冷卻
- **WHEN** `opener` 失敗但錯誤文字分類為 `unknown`／`normal`
- **THEN** MUST NOT 呼叫 `POST /v1/subscriptions/{id}/cooldown`

#### Scenario: 超過上限的重置時刻截斷
- **WHEN** 錯誤原文解析出的 `resets_at` 超過 Gateway 提供的上限
- **THEN** 登記冷卻時截斷至上限減 1 小時，避免被 Gateway 拒回 400 `until_out_of_range`；政策上限改小（如 1 天）時截斷值隨之改小

#### Scenario: 相同窗口防風暴節流
- **WHEN** 60 秒內對同一 `(subscription, model)` 連續觸發相同冷卻窗口（`new_until <= cached_until + 30s`）
- **THEN** 客戶端略過重複的 `POST /cooldown` 請求；快取逾 60 秒則重送

### Requirement: 排除粒度、節流與訊號白名單
`unknown` 與 `transient`／`scope=model` 的本輪排除粒度為 `(subscription, model)`（經 `exclude_model`）。同一個 process 內對同一 `(subscription, model)` 在既有 `until + 30s` 內（相同窗口）且快取未逾 60 秒 TTL 的重複冷卻登記 MUST 被節流略過。送出的 `signal` MUST 屬 #389 白名單（`agy_quota` 映射 `other_quota_signal`）。

#### Scenario: agy 單模型限額只排除該模型
- **WHEN** agy 某模型被分類為 `scope=model` 的 exhausted
- **THEN** 本輪以 `exclude_model` 排除該模型，同訂閱其他模型仍可被選

### Requirement: 敏感資訊不落盤
`AttemptRecord`、`FallbackResult`、`lgwd` log 與 audit MUST 只記錄分類碼（如 `codex_limit`、`transient`、`unknown`）與 `until` 時間戳，MUST NOT 記錄或回傳原始錯誤訊息中的敏感文字或憑證內容。

#### Scenario: FallbackResult 不含 env
- **WHEN** 對成功的 `FallbackResult` 取 `repr`、`str` 或 JSON 序列化
- **THEN** 輸出不含任何 env 值或金鑰；結果只有 `subscription`／`model`／`slot`／`agent`

#### Scenario: 開員失敗紀錄不含錯誤原文與憑證
- **WHEN** `opener` 拋出含 API key 或私人對話片段的錯誤訊息
- **THEN** `AttemptRecord.classification` 僅含分類碼，回傳結構與 log 皆不含該錯誤原文
