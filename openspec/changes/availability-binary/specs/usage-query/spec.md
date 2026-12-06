## MODIFIED Requirements

### Requirement: 可用性快照
系統 SHALL 提供唯讀 `GET /v1/availability`，回 schema 1 與依政策 priority 排序的 items。每項包含 id、布林 available、UTC checked_at 或 null 與 source；reason 僅在有效失敗快照且有原因時輸出，限 auth、network、timeout、parse、rate_limit、upstream_error、unknown，未知原因映射 unknown；成功或無原因時省略。不得輸出 not_checked、stale、disabled 為 reason。讀取 MUST NOT 觸發上游 HTTP 或子行程。非 Zen checked_at 在 `[now-3600s, now+60s]` 閉區間的真實結果有效；Zen manual 不因時間過期。有效結果決定 available，但有效非 Zen true 快照遇未到期整管冷卻 SHALL 為 false、無 reason；不讀 audit（commit 成功必同交易清整管冷卻，故存活的整管冷卻必晚於快照；lgwctl cooldown_replace 同理），Zen 不適用。有效列的 available 不看其 cooldown_until 是否已過。非 Zen 各列的 cooldown_until 一律輸出未到期的快照、整管、模型冷卻時間之最大值（與 available 無關，無則省略）；有效 Zen manual 不輸出 cooldown_until。checker 只更新快照，MUST NOT 登記冷卻。無有效快照的投影依「停用開關與過期保護」。

#### Scenario: 有效快照與失敗碼
- **WHEN** 有有效探測成功快照或有效認證失敗快照，且沒有較新整管冷卻
- **THEN** 分別回 true 無 reason 或 false 與 auth，保留實際 checked_at 和 source；其他白名單原因按原碼輸出，不明原因為 unknown

#### Scenario: 整管冷卻與有效快照
- **WHEN** 有效非 Zen true 快照並存在未到期整管冷卻
- **THEN** 回 false、保留快照 checked_at 和 source、無 reason；cooldown_until 為所有未到期快照、整管及模型時間的最大值。冷卻已到期或已清除則保留 true；單獨模型冷卻不改 available，但 cooldown_until 仍輸出

#### Scenario: Zen 手動取捨
- **WHEN** Zen 已有 manual true，之後登記整管冷卻
- **THEN** 沿用 manual true 且不輸出 cooldown_until；這是既有手動優先的已知取捨

### Requirement: 停用開關與過期保護
非 Zen 的過期（checked_at 早於 now-3600s）真實失敗 false 列 SHALL 保持 false 直到 max(未到期 snapshot cooldown_until, 未到期整管冷卻) 到期，並輸出原 checked_at、source、reason；列上無 until 的 false（auth、network 等）以 checked_at＋24 小時（常數 STALE_FALSE_MAX_AGE）為上限，之後才轉為推算。無列、非 Zen 時間無效或晚於 now+60s 的列、reason 為 not_checked、disabled 或 stale 的舊列、過期 true、已超過上限的無 until false SHALL 視為無有效快照，此時 SHALL 從未到期的整管 cooldown 與可解析的 snapshot cooldown_until 中取最大值：有任一個為 false，否則 true；checked_at 為 null、source 為 cooldown、無 reason。cooldown_until 依「可用性快照」一律輸出未到期冷卻（含模型）最大值。until 嚴格大於 now 才未到期。source=cooldown 的 true 不等於已驗證。模型冷卻不使整管 false。Zen 無手動列時亦依此推算；Zen 手動列不受時間窗口影響。此取代舊的 stale fail-closed。

每管既有政策 `availability_enabled` 控制是否屬於此 API 的顯示範圍，出廠政策只對現有 openrouter、opencode-go 設 false，groq、claude-company 原本不在出廠政策；自訂政策若加入後兩管亦應設 false。false 管 MUST NOT 輸出，MUST NOT 新增旗標或針對特定管的程式分支。此設定不影響其他 API 或 checker。checker 每輪重讀 `probe_enabled`，停用、非法 entry 或設定檔缺失／損壞時 MUST NOT 提交 not_checked／disabled、發送該管探測或清冷卻；不改寫既有快照。Zen 的 `llmgwctl availability-set` 維持不變。socket 保留舊 checker 的特殊提交及認證規則至少一個 release；這類舊列仍按上述方式讀取。

#### Scenario: 無快照與冷卻到期
- **WHEN** 無有效快照，整管或 snapshot 冷卻 until 分別大於、等於或小於 now，或只有模型冷卻
- **THEN** 有未到期整管或 snapshot 冷卻為 false，其他為 true；皆 checked_at=null、source=cooldown，無 reason；cooldown_until 為未到期整管／模型／snapshot 最大值，只有模型冷卻時仍為 true 並輸出模型 until

#### Scenario: 過期及舊特殊列
- **WHEN** 非 Zen 快照時間為 now-3601s、now+61s 或無效，或列的 reason 為 not_checked、disabled、stale
- **THEN** 依整管及快照冷卻推算；now-3600s 與 now+60s 的真實結果仍有效，不觸發上游

#### Scenario: 過期 false 保持
- **WHEN** 非 Zen 真實失敗 false 列已過期：（a）無 until 且 checked_at 在 24 小時內，（b）無 until 且超過 24 小時，（c）有未到期 until，（d）有已過去 until 且無整管冷卻，（e）無 until 但有未到期整管冷卻
- **THEN** (a) false 保留原 checked_at／source／reason；(b) 推算（無冷卻為 true）；(c) false 至 until；(d) true（推算）；(e) false 至冷卻到期

#### Scenario: 停用管不輸出
- **WHEN** openrouter、opencode-go 在政策且 availability_enabled 為 false；或自訂政策加入 groq／claude-company 並設 false
- **THEN** 這些管皆不列，其他啟用管不受影響；groq、claude-company 在出廠政策不存在，本來即不列

#### Scenario: checker 停用與損壞設定
- **WHEN** probe_enabled=false、entry 非法或設定檔缺失／損壞，checker 執行一輪
- **THEN** 不對受影響管探測、start、commit 或清冷卻；既有有效快照保留到過期後依冷卻推算，其他有效管不受影響

#### Scenario: 舊 checker 和 Zen
- **WHEN** 舊 checker 依原 socket 協定提交 not_checked 或 disabled，或 root 手動設定 Zen
- **THEN** 舊提交仍接受且讀取時按冷卻推算；Zen 手動結果依原協定保存及讀取，不受時間過期影響

### Requirement: availability 授權與部署前置
`GET /v1/availability` SHALL 為獨立的 `availability` op（加入 `lgwd/auth_registry.py` `OPS`、路由模板與 `_match_route`，並經 `auth_authz` 第一關檢查）；`enforce` 模式下驗證通過但未持有該 op 的主體 MUST 被拒，無簽章則循認證拒絕路徑；`warn` 記錄會被拒的事件後照舊處理，`off` 不驗證、不需名冊變更。這與其他 op 的 warn 行為一致，不為新端點開例外。`llmgwctl install`／`upgrade` MUST 在缺 `llmgw-avail` 群組、缺 `llmgw-checker` 帳號或 `llmgw` 不在 `llmgw-avail` 時拒絕升級並提示，且 `lgwd` 於 socket 建立失敗時 MUST NOT 退出。

#### Scenario: 無 availability op 的主體被拒
- **WHEN** `enforce` 模式下，名冊 `ops` 不含 `availability` 的主體簽章請求 `GET /v1/availability`
- **THEN** 回固定 403 body（與其他授權拒絕逐 byte 相同）；`forbidden_op` 僅為內部記錄的 reason，不出現在對外 body；持有該 op 的主體回 200；`off` 模式不需名冊

#### Scenario: enforce 無簽章
- **WHEN** `enforce` 模式下無簽章請求 `GET /v1/availability`
- **THEN** 記錄 `outcome=deny`、`reason=missing`，回固定 401 `unauthorized` body，不讀取快照

#### Scenario: warn 缺 op 或無簽章
- **WHEN** `warn` 模式下，驗證通過但缺 `availability` op 的主體，或無簽章的呼叫者請求 `GET /v1/availability`
- **THEN** 分別記錄 would-deny 事件（`mode=warn`、`outcome=forbidden`、`reason=forbidden_op`，或 `mode=warn`、`outcome=deny`、`reason=missing`），照舊讀取快照並回 200

#### Scenario: 缺群組時 preflight 拒絕升級
- **WHEN** 主機沒有 `llmgw-avail` 群組（或 `llmgw-checker` 帳號）時執行 `llmgwctl upgrade`
- **THEN** 升級在安裝單位檔與重啟服務之前被拒絕並提示建立步驟，既有服務維持運行

#### Scenario: socket 建立失敗不拖垮 lgwd
- **WHEN** `/run/llmgateway` 不可寫而 `lgwd` 無法建立 `availability.sock`
- **THEN** `lgwd` 記固定碼後繼續服務既有端點，`/v1/availability` 無有效快照的管依整管及快照冷卻推算

#### Scenario: timer 單位檔
- **WHEN** 檢查 `deploy/units/llmgateway-availability.timer`
- **THEN** 含 `OnBootSec` 與 `OnUnitActiveSec=30min` 及 `[Install] WantedBy=timers.target`，且單位名稱已列入 `lgwctl/layout.py` 的單位常數
