# registry-errors Specification

## Purpose
定義 LLMGateway 的共通錯誤回覆格式、HTTP 狀態碼表、錯誤優先順序規則，以及登錄冷卻與退場錯誤處理。

## Requirements
### Requirement: 錯誤回覆

所有錯誤 SHALL 以 `{"error": "<碼>"}` 的 JSON 回覆，訊息不得回顯請求裡的值；resolve 的錯誤回覆 MUST NOT 含 `env`。

#### Scenario: 錯誤 body 只有 error
- **WHEN** 舊路徑（`resolve?agent=…&provider=…`）回任何錯誤
- **THEN** body 只有 `error` 鍵，沒有 `env`、沒有 `usage`、沒有 `until`（角色路徑的 409 另見「角色路徑的 409」）

### Requirement: 400 bad_request 的輸入形狀
`400 bad_request` SHALL 用於 JSON 解析失敗、body 不是物件、缺必填（帶 `missing: [...]`）；resolve 的輸入形狀錯（缺 `agent`／`provider`、`agent` 不是 `claude-code`／`opencode`／`agy`、`data` 有給但不在 `public`／`general`／`real` 之內、`subscription` 與 `provider` 不一致、`subscription` 與 `exclude` 同時給、同一 query 參數重複、角色路徑的 `exclude_family` 含未知名，見下一條）。

#### Scenario: 缺必填
- **WHEN** 登錄冷卻的 body 沒有 `until`
- **THEN** 回 400 `bad_request`，`missing` 含 `until`

#### Scenario: 未知 agent 是輸入錯誤
- **WHEN** resolve 的 `agent` 不是 `claude-code`、`opencode` 或 `agy`
- **THEN** 回 400 `bad_request`

### Requirement: 400 bad_request 的未知 exclude_family 名
角色路徑（`GET /v1/resolve?role=…`）的 `exclude_family` 含任何名字**不在**「輪換表任何格的 `family`」與「固定清單 {`claude-haiku`、`claude-sonnet`、`claude-opus`、`claude-fable`}」的聯集中時 MUST 回 400 `bad_request`，body MUST 附 `known_families`：該聯集，去重並排序。`known_families` 的來源是伺服器的固定集合（輪換表的 family 加上固定清單），**不是回顯呼叫方送的值**；body MUST NOT 含呼叫方送的任何 `exclude_family` 名字，這與「不回顯 `exclude`／`exclude_family`」並存。固定清單讓表內沒有格的 `claude-opus`、`claude-fable` 不被當成未知名（表內沒有格也視為已知，排除它是 no-op）。

#### Scenario: 含未知名回 400 並附 known_families
- **WHEN** 角色路徑的 `exclude_family` 含 `anthropic`（provider 名，不是 family）
- **THEN** 回 400 `bad_request`，body 為 `{"error": "bad_request", "known_families": [...]}`，`known_families` 為輪換表 family 與固定清單的去重排序聯集，body 不含 `anthropic`

#### Scenario: 固定清單的名字不是未知名
- **WHEN** 角色路徑的 `exclude_family` 只含 `claude-opus`（表內沒有格）
- **THEN** 回 200，`claude-opus` 不排除任何格（no-op），不回 400

### Requirement: 400 bad_request 的登錄冷卻 model 形狀
登錄冷卻的 `model` 不是非空字串（`null` 除外——那是「沒給」）、超過 200 字元、以 `<agent>/` 開頭（`opencode/`、`claude-code/`、`agy/`）、含萬用字元，或不被該把 `models.allow` 涵蓋時，MUST 回 400 `bad_request`。

#### Scenario: 登錄冷卻的 model 被政策擋下
- **WHEN** 以不被該把 `models.allow` 涵蓋的 `model` 登錄冷卻
- **THEN** 回 400 `bad_request`（不是 403 `model_not_allowed`），冷卻不變

### Requirement: 400 invalid_until 與 until_out_of_range
`until` 不是 RFC 3339 字串（或型別不對）MUST 回 400 `invalid_until`；`until` 在過去或超過 8 天以後 MUST 回 400 `until_out_of_range`。

#### Scenario: 400 invalid_until：時刻格式不對
- **WHEN** `until` 不是 RFC 3339 字串
- **THEN** 回 400 `invalid_until`，冷卻不變

#### Scenario: 過去的 until
- **WHEN** `until` 是過去的時刻
- **THEN** 回 400 `until_out_of_range`，冷卻不變

### Requirement: 400 no_model
resolve 的 `model` 省略且沒有候選能推導模型時 MUST 回 400 `no_model`（不代選）。

#### Scenario: 推不出模型回 400
- **WHEN** resolve 省略 `model`，且所有候選都推不出模型
- **THEN** 回 400 `no_model`，不代選任何模型

### Requirement: 403 政策拒絕碼
resolve 的政策拒絕 SHALL 回下列 403 之一：`agent_not_allowed`（`agent` 不在該筆的 `agents` 裡，選把步驟 3）、`model_not_allowed`（`model` 不被任何候選的 `models.allow` 涵蓋）、`privacy_not_allowed`（宣告的 `data` 高於所有候選的 `privacy`，步驟 3.5；`data` 不在三個等級是 400，不是這個碼）。

#### Scenario: 模型被政策擋下
- **WHEN** resolve 的 model 不在候選的 `models.allow`
- **THEN** 回 403 `model_not_allowed`，不含 `env`，不代選其他模型

#### Scenario: 隱私被政策擋下
- **WHEN** resolve 宣告的 `data` 高於所有候選的 `privacy`
- **THEN** 回 403 `privacy_not_allowed`，body 只有 `error`（沒有 `env`、沒有 `usage`、沒有 `until`），不代選其他訂閱

### Requirement: 404 與 409 not_deployed
未知路徑，或不存在的 subscription id（resolve 的未知 provider／未知 `subscription` 同用）MUST 回 404 `not_found`。key 尚未部署 MUST 回 409 `not_deployed`（`kind` 為 `local-login` 的訂閱沒有憑證，但 resolve 不會因它回 409）。

#### Scenario: 404 與 409 not_deployed：未知 provider
- **WHEN** 以 `provider=NoSuchProvider` resolve
- **THEN** 回 404 `not_found`

#### Scenario: 沒有憑證的訂閱不是 not_deployed 的錯誤
- **WHEN** 以 `agent=agy&provider=google` resolve `antigravity`
- **THEN** 回 200（不是 409 `not_deployed`）

### Requirement: 409 no_candidate
resolve 的 `exclude` 排除後沒有候選（沒有恢復時刻）MUST 回 409 `no_candidate`；`exclude` 後沒有候選 MUST NOT 選回被排除的那把。

#### Scenario: 排除後沒有候選
- **WHEN** resolve 的 `exclude` 排除了最後一個可用候選
- **THEN** 回 409 `no_candidate`，不含 `env`，不選回被排除的那把

### Requirement: 413 與 500 碼
body 超過 1 MB MUST 回 413 `body_too_large`；伺服器內部非預期錯誤 MUST 回 500 `internal`（不帶細節）。

#### Scenario: 413 與 500 碼：body 超過 1 MB
- **WHEN** 任一端點的 body 超過 1 MB
- **THEN** 回 413 `body_too_large`

#### Scenario: 內部非預期錯誤
- **WHEN** 伺服器發生非預期的內部錯誤
- **THEN** 回 500 `internal`，回覆不帶細節

### Requirement: 409 恢復時刻欄位（加性，#408）
resolve 的 409（`cooling`、`no_candidate`）MAY 帶加性欄位，舊客戶端忽略：
- `available_again_at`：與頂層 `until` 同值；頂層 `until` 為 null（或省略）時 MUST 省略。
- `until_if_unexcluded`：放寬 `exclude`／`exclude_family` 後最早有格的時刻（RFC 3339 UTC）。算法：冷卻類 skipped 格（`subscription_cooling`／`model_cooling`／`usage_exhausted`），加上被 `exclude`／`exclude_family` 排除、本身在冷卻且已部署的格的 `until`，取最小；沒有任何此類格時 MUST 省略。
- 409 且 body 有 `until` 時 MUST 加 `Retry-After` 標頭：秒＝ceil(until − 伺服器時鐘)，下限 1、上限 30 天；沒有 `until` 時 MUST NOT 加；`until` 無法解析時 MUST NOT 加標頭，也 MUST NOT 丟例外。
- `until_if_unexcluded ≤ until` 只在 `cooling` 分支保證（那時 `until` 是冷卻類格的最小值，而 `until_if_unexcluded` 只會更早或相等）。`no_candidate` 分支兩者各自獨立：`until` 取 excluded（含 `short_only`）的最小值，`until_if_unexcluded` 只看放寬 `exclude`／`exclude_family` 後的格（不放寬 `short_only`），因此 `until_if_unexcluded > until` 是合法結果。
- 不回顯 `exclude`／`exclude_family` 清單；不改既有欄位與 reason。

#### Scenario: 排除的格在冷卻、其他格冷卻更晚
- **WHEN** `exclude_family` 排除的格在冷卻至 T1，其餘格冷卻至 T2 且 T2 > T1
- **THEN** 回 409 `cooling`，`until` 與 `available_again_at` 為 T2，`until_if_unexcluded` 為 T1，`Retry-After` 依 T2 計算

#### Scenario: 排除的格沒有冷卻
- **WHEN** 被排除的格沒有冷卻（`until` 為 null）
- **THEN** `until_if_unexcluded` 不受它影響（只看冷卻類格）

#### Scenario: 沒有任何冷卻
- **WHEN** 排除後沒有候選，且所有格都沒有冷卻
- **THEN** 回 409 `no_candidate`，`available_again_at` 與 `until_if_unexcluded` 省略，不加 `Retry-After`

### Requirement: 不回 409 cooling
舊路徑（`GET /v1/resolve?agent=…&provider=…`）MUST NOT 回 409 `cooling`：冷卻不是錯誤（見 `resolve`「resolve 的選把規則」），舊路徑的錯誤回覆也不帶 `until`。角色路徑（`GET /v1/resolve?role=…`）的 409 `cooling` 不在此限，見「角色路徑的 409」。

#### Scenario: 候選全部冷卻中（舊路徑）
- **WHEN** 舊路徑的所有候選都在冷卻中
- **THEN** 回 200（冷卻不是錯誤），`meta` 附 `cooldown`／`model_cooldowns`，不會出現 `error` 或 `until`

### Requirement: 角色路徑的 409
角色路徑沒有可選格時 MUST 回 409，依序取第一個成立的碼：`cooling`（`skipped` 有冷卻類 reason `subscription_cooling`、`model_cooling`、`usage_exhausted`；帶 `until`＝冷卻類格的最小值）、`not_deployed`（沒有冷卻類格，且有 `not_deployed`；不帶 `until`，也不帶 #408 的加性欄位）、`no_candidate`（其餘情形；`until` 欄位一定存在，取 `short_only`／`excluded`／`excluded_family` 且有 `until` 的格的最小值，沒有時為 null）。冷卻在角色路徑是跳過條件：有未冷卻的格就選它，不回 409。

角色路徑的政策拒絕先於本條所有 409 判定：`model` 有給、但不是角色鏈上任何格的 model → 403 `model_not_allowed`；`data` 有給、而（`model` 有給時限於該 model 的）格的 subscription `privacy` 都低於等級 → 403 `privacy_not_allowed`（碼的定義見「403 政策拒絕碼」，兩者之間的先後見「政策拒絕的三個 403 的先後」）。

**晚發現未部署的例外**：格通過前面所有判讀、被選中之後，才發現 key 未部署（`kind` 不是 `local-login`，且 `_deployed` 為真但金鑰查不到）時，該格以 `reason: not_deployed`、`until: null` 列入 `skipped`，409 碼固定為 `not_deployed`——不走上面的 `cooling` 先序，也不因後續格的冷卻改成 `cooling`。其後的格照同一輪判讀列入 `skipped`（可被選中者 `reason` 為 null）。授權失敗的 403（`authz(agent)`）在選中之後、此 409 之前判定，授權失敗回 403。

#### Scenario: 角色路徑全部冷卻 → cooling 帶 until
- **WHEN** 角色的所有格都在冷卻中（各自的 until 不同）
- **THEN** 回 409 `cooling`，`until` 為冷卻類格的最小值，`skipped` 每一項的 `reason` 都非 null

#### Scenario: 角色路徑沒有冷卻但有未部署 → not_deployed
- **WHEN** 角色的格沒有冷卻類的 reason，且至少一格 key 未部署
- **THEN** 回 409 `not_deployed`，body 有 `skipped` 且沒有 `until`、`available_again_at`、`until_if_unexcluded`、`Retry-After`

#### Scenario: 冷卻與未部署並存 → cooling 先於 not_deployed
- **WHEN** 一格未部署，其餘格都在冷卻中
- **THEN** 回 409 `cooling`（不是 `not_deployed`），`skipped` 仍含那一格的 `not_deployed`

#### Scenario: 角色路徑排除後沒有候選 → no_candidate
- **WHEN** `exclude` 排除了角色的所有格
- **THEN** 回 409 `no_candidate`，`until` 欄位存在（被排除且有 `until` 的格取最小值，沒有時為 null），不回顯 `exclude` 清單

#### Scenario: 角色路徑有未冷卻的格
- **WHEN** 角色的第 1 格在冷卻中、第 2 格未冷卻且可用
- **THEN** 回 200 選第 2 格，第 1 格以 `subscription_cooling` 等 reason 留在 `meta.skipped`，不回 409

#### Scenario: long 任務下 short_only 格的冷卻計入 no_candidate 的 until
- **WHEN** `task_length=long`，一格 `short_only` 冷卻至 T1，同 provider 另一格冷卻至 T2 且 T2 > T1，而 `exclude` 排除了鏈上其餘所有格
- **THEN** 回 409 `no_candidate`，`until` 與 `available_again_at` 為 T1（`short_only` 格的 until 計入 excluded 的最小值），`until_if_unexcluded` 為 T2（放寬 `exclude` 後只看冷卻類格，不放寬 `short_only`）

### Requirement: 角色路徑的 409 的 body
角色路徑的 409（`cooling`、`not_deployed`、`no_candidate`）的 body MUST 只含 `error`、`skipped` 與各碼規定的欄位。`cooling` 與 `no_candidate` 可再加 #408 的加性欄位（`available_again_at`、`until_if_unexcluded`、`Retry-After`，規則同「409 恢復時刻欄位」）；`not_deployed` MUST NOT 帶這些欄位，也不帶 `until`。`skipped` 每一項是 `slot`、`subscription`、`model`、`reason`、`until`。`skipped` 中 `reason` 為 null 的格是通過判讀、可被選中的格；晚發現未部署的那一格本身的 `reason` 是 `not_deployed`（見上條「晚發現未部署的例外」）。**不回顯** `exclude`／`exclude_family` 清單，排除只以 `reason` 表示。

#### Scenario: 不回顯 exclude
- **WHEN** 角色路徑的 409 由 `exclude` 造成（`no_candidate`）
- **THEN** body 不含 `exclude` 或 `exclude_family` 的值，被排除的格只以 `reason`（`excluded`／`excluded_family`）出現在 `skipped`

### Requirement: 舊版 cooling 的判讀保留
409 `cooling` 有兩個來源：舊版 Gateway 的舊路徑（歷史行為，body 帶 `until`），以及現行 Gateway 的角色路徑（見「角色路徑的 409」）。`lgw.client` 與側車 MUST 保留對這個碼的判讀；只要仍有 Gateway 會回它（角色路徑現行就會），判讀就不得移除。

#### Scenario: 舊版 Gateway 回 cooling
- **WHEN** 客戶端收到舊版 Gateway 的 409 `cooling`（body 帶 `until`）
- **THEN** `lgw.client` 與側車仍照判讀，不把它當成未知錯誤

#### Scenario: 角色路徑回 cooling
- **WHEN** 客戶端收到現行 Gateway 角色路徑的 409 `cooling`（body 帶 `until`）
- **THEN** `lgw.client` 與側車照同一判讀，不把它當成未知錯誤

### Requirement: 客戶端的兩種判讀結果
客戶端（`lgw.client`）MUST 另外判讀兩種結果，不是服務回的碼：`unreachable`（連不上或逾時，呼叫方不會拿到例外）、`bad_response`（回覆不是 JSON 物件）。

#### Scenario: 連不上
- **WHEN** 客戶端連不上服務
- **THEN** 結果的 `error` 為 `unreachable`，呼叫方沒有拿到例外

### Requirement: 錯誤的優先序
多個錯誤同時成立時 SHALL 回優先序最前者：輸入形狀（400 `bad_request`，含未知的 `exclude_family` 名）先於查無（404 `not_found`）先於政策拒絕（403，與 400 `no_model`）先於候選狀態（409 `no_candidate`／`not_deployed`）——與 `resolve`「resolve 的選把規則」的步驟同一軸。角色路徑的 409 另有次序 `cooling` 先於 `not_deployed` 先於 `no_candidate`，見「角色路徑的 409」；角色路徑選中格後才發現金鑰缺（晚發現未部署）是此序的已知例外：直接回 409 `not_deployed`，不走 `cooling` 先序，見「角色路徑的 409」的「晚發現未部署的例外」。

#### Scenario: 輸入形狀錯誤先於查無
- **WHEN** 以 `provider=NoSuchProvider&subscription=claude-personal` resolve（`claude-personal` 存在、其 provider 是 `anthropic`，與請求的 `provider` 不一致；`NoSuchProvider` 也不是政策裡的 provider）
- **THEN** 回 400 `bad_request`（`subscription` 與 `provider` 不一致先於 provider 不存在的 404）

### Requirement: 政策拒絕的三個 403 的先後
政策拒絕的三個 403 之間 SHALL 是 `agent_not_allowed` 先於 `privacy_not_allowed` 先於 `model_not_allowed`；`privacy_not_allowed` 也 MUST 先於兩種 409。

#### Scenario: agent 與隱私同時不符
- **WHEN** 以 `agent=claude-code&provider=opencode-zen&subscription=opencode-zen&data=real` resolve（zen 不給 `claude-code`，且 `privacy` 是 `public`）
- **THEN** 回 403 `agent_not_allowed`（不是 `privacy_not_allowed`）

### Requirement: 登錄冷卻不在通則內
登錄冷卻不在這條通則內：它的順序 SHALL 沿用現行程式（查無 404 先於 `until`／`model` 的 400，見 `subscription-cooldown`「登錄冷卻」），因為那是既有行為、不是本 change 要改的語意。

#### Scenario: 登錄冷卻不在通則內：未知的 subscription 與缺 until
- **WHEN** 登錄一個不存在的 subscription id，body 沒有 `until`
- **THEN** 回 404 `not_found`（與「錯誤回覆」通則的「輸入形狀 400 先於查無 404」相反，是登錄冷卻的既有順序）

