## ADDED Requirements

### Requirement: 獨立角色名冊驗證與分發
系統 SHALL 接受獨立 schema 1 的 `role-roster.json`，以 design C-1～C-3 的欄位、大小、名稱與 harness 格式驗證；重複鍵與重複角色 MUST 拒絕。role-sync SHALL 獨立拉取並原子安裝名冊與輪換表，任一檔失敗 MUST 保留該檔舊版且不妨礙另一檔；既有 status 與 sha 只描述輪換表。

#### Scenario: 不合法名冊不破壞輪換表
- **WHEN** 輪換表更新成功而名冊含重複角色或重複 JSON 鍵
- **THEN** 輪換表與其 status 更新成功，名冊保留先前有效檔，輪換表成功退出語意不變

#### Scenario: 輪換表失敗但名冊有效
- **WHEN** 輪換表取得失敗但名冊有效
- **THEN** 保留舊輪換表、記錄輪換表失敗，並安裝新名冊

#### Scenario: 與政策角色漂移
- **WHEN** 名冊 fixture 或 keys 庫實檔角色集合與 `ROLES` 不同
- **THEN** 對應的過渡漂移檢查失敗，執行期解析不以 `ROLES` 充當白名單

### Requirement: 唯讀查詢與熱重載
系統 SHALL 提供 `GET /v1/roster/{role}`，精確比對大小寫並回 `role`、`single`、`default_harness`、`harness_required`。有有效快照但角色不存在 SHALL 回 404 `unknown_role`；沒有有效快照 SHALL 回 503 `roles_unavailable`。其他路由原有 404 `not_found` 不變。查詢 SHALL 使用不可變快照並在本地檔變更時驗證後交換，無效更新保留最後有效快照；三條新路由的業務 200、單筆 404 `unknown_role` 與三路由 503 `roles_unavailable` MUST 均帶 `Cache-Control: no-store` 與 `Pragma: no-cache`。

#### Scenario: 角色查詢與未知角色
- **WHEN** 有效名冊含 `PM`，分別查詢 `PM` 與 `pm`
- **THEN** 前者回 200 及四個約定欄位，後者回 404 `{"error":"unknown_role"}`

#### Scenario: 同步前及壞更新
- **WHEN** 啟動時沒有有效名冊，或載入有效名冊後檔案被換成無效內容
- **THEN** 前者查詢回 503 `roles_unavailable`，後者仍回最後有效快照，修復後下一次查詢載入新快照

#### Scenario: 舊 Gateway 404
- **WHEN** sidecar 遇到舊 Gateway 對新路徑回 404 `not_found`
- **THEN** sidecar 映射為 503；只有 404 且 `error` 為 `unknown_role` 才映射 unknown_role

### Requirement: 沿用 roles 操作授權
三個新查詢 SHALL 沿用既有 `roles` op 與認證模式，不新增 op；此查詢沒有 agent，因此既有 roles 的角色與 agent 矩陣判斷不觸發。query 不定義參數並忽略所有 query，但簽章仍涵蓋原始 target。

#### Scenario: enforce 與 warn
- **WHEN** 未持有 `roles` op 的已驗章呼叫者在 enforce 或 warn 查詢名冊
- **THEN** enforce 回既有固定 403；warn 記錄既有 would-deny 並繼續業務查詢，off 不驗章

#### Scenario: 重複或未知 query
- **WHEN** 有權呼叫者加入重複未知參數或 `agent` query 查詢同一角色
- **THEN** 業務結果與無 query 相同，簽章仍須符合實際 target


### Requirement: 公開角色定義整表及有效輪換表
系統 SHALL 提供 `GET /v1/roster` 回 schema 1 與名冊完整角色定義，及 `GET /v1/rotation` 回 schema 1 與選模實際使用的完整輪換表快照。輪換表 MUST 保留所有 selectable roles 和 slots 順序，明列 agent、subscription、model、effort、tier、family、short_only、unscored；缺省旗標為 false。不依呼叫者或 data 篩選；不得包含憑證、私有資訊或未列欄位。無相應有效快照時 SHALL 回 503 `roles_unavailable`，並沿用輪換表的既有 fallback 與熱重載。兩個整表端點的業務 200 與 503 `roles_unavailable` MUST 均帶 `Cache-Control: no-store` 與 `Pragma: no-cache`；rotation 的角色鍵序按 `SELECTABLE_ROLES`。

#### Scenario: 完整輪換表不是候選投影
- **WHEN** 已載入的有效輪換表含不同 agent、模型及 tier 的有序 slots，呼叫 `GET /v1/rotation`
- **THEN** 回應含各角色全部 slots 與八個欄位，順序與選模使用的快照一致，省略的選填旗標回 false，不按 agent 或 data 過濾

#### Scenario: 獨立可用與 fallback
- **WHEN** 名冊未載入但輪換表使用有效 tag fallback
- **THEN** `GET /v1/roster` 回 503 `roles_unavailable`，`GET /v1/rotation` 回該有效 fallback

#### Scenario: 不改既有角色候選
- **WHEN** 新端點已啟用，舊 reader 照常呼叫 `GET /v1/roles/{role}?agent=...`，或查未知角色
- **THEN** 舊候選回應及驗證不變，未知角色仍依既有規則回 404 `not_found`

#### Scenario: 資料白名單
- **WHEN** 假憑證及未公開的資料含 canary，查詢整表與單筆並檢查回應及 log
- **THEN** 回應與 log 均不含 canary；實際資料另須經 PMO 發布前審核


#### Scenario: 名冊與輪換表業務回應禁止快取
- **WHEN** 分別請求三個新路由並得到 200、名冊單筆查無得到 404 `unknown_role`，或任一新路由因對應快照不可用得到 503 `roles_unavailable`
- **THEN** 各回應均有 `Cache-Control: no-store` 與 `Pragma: no-cache`

#### Scenario: 名冊內容不變仍刷新安裝時間
- **WHEN** role-sync 成功再次取得並驗證與現有名冊內容相同的檔案
- **THEN** 仍原子安裝該檔，刷新檔案時間，不以內容相同略過
