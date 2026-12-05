## ADDED Requirements

### Requirement: 可用性快照
系統 SHALL 提供唯讀 `GET /v1/availability`，回 schema 1 及 items；每項含 id、布林 available（與 `/v1/subscriptions` 同名但語意獨立）、UTC checked_at 或 null（統一由 `lgwd` 於 `commit` 時依注入時鐘蓋章）、source（api、probe 或 Zen 的 manual）、固定 reason（代表該次快照之「檢查結果」：`not_checked`、`disabled`、`stale`、`auth`、`network`、`timeout`、`parse`、`rate_limit`、`upstream_error`、`unknown`）與非 Zen 的 cooldown_until（採上游明確重置時間或既有已知冷卻時間）。checker 只更新快照、MUST NOT 登記冷卻。讀取僅讀 SQLite 快照，MUST NOT 觸發上游 HTTP 或子行程。

#### Scenario: 未檢查與 Zen
- **WHEN** 初啟動並讀取未曾檢查的各管及未標記的 Zen
- **THEN** available 都為 false、checked_at 為 null，Zen source 為 manual 且沒有 cooldown_until，也沒有上游請求或子行程

#### Scenario: 失敗不沿用 true
- **WHEN** 曾成功的管後來認證失敗、網路失敗、逾時、解析失敗或上游 5xx
- **THEN** 該管為 false，checked_at 更新，reason 分別為 auth、network、timeout、parse 或 upstream_error，其他管不變

### Requirement: 停用開關與過期保護
未檢查、停用、過期、不確定與失敗 SHALL 為 false。非 Zen 管若 `checked_at` 不在讀取當下時鐘 `[now - 3600s, now + 60s]` 內，讀取端 SHALL fail closed 回傳 `available: false`、`reason: "stale"`。每管 MUST 支援政策 `availability_enabled`（由讀取端推導 `disabled`）與 `/etc/llmgateway/checker.json` 的 `probe_enabled`（每輪重讀；由 checker 提交 `disabled`／缺檔壞檔 `not_checked`，不需 `start_seq`、不清冷卻）。Zen 僅由 `llmgwctl availability-set` 標記，不受 `stale` 影響。

#### Scenario: 過期快照 fail closed
- **WHEN** 非 Zen 管快照最後寫入為 `available: true`，且目前時鐘距離 `checked_at` 超過 60 分鐘
- **THEN** `GET /v1/availability` 回傳該管 `available: false`、`reason: "stale"`，且不觸發上游或子行程；Zen（`source: "manual"`）不受此 60 分鐘過期規則影響

#### Scenario: 時鐘倒退導致未來時間戳 fail closed
- **WHEN** 系統時鐘倒退使非 Zen 管既有快照之 `checked_at > now + 60s`
- **THEN** `GET /v1/availability` 判定該快照不在 `[now - 3600s, now + 60s]` 區間內並 fail closed 回傳 `available: false`、`reason: "stale"`

#### Scenario: 停用管與一鍵關閉 probe
- **WHEN** 某管設為停用（`availability_enabled: false`），或某 probe 管在 checker 設定檔關閉 probe（`probe_enabled: false` 且未切為 manual）
- **THEN** `probe_enabled: false` 的管：checker 下一輪不發送請求亦不清冷卻，並提交 `available:false`、`reason:"disabled"`（無 `start_seq`），其他管不受影響；`availability_enabled: false` 的管：`GET /v1/availability` 由讀取端回 `available:false`、`reason:"disabled"`，不依賴 checker

#### Scenario: probe_enabled 改 false 後快照立即轉 disabled
- **WHEN** 某管快照為 `available: true`，本人將其 `probe_enabled` 改為 `false`，checker 下一輪執行完成
- **THEN** 該輪結束後 `GET /v1/availability` 回該管 `available: false`、`reason: "disabled"`（不等 60 分鐘 `stale`），該管冷卻列未被清除，`audit` 無新列

#### Scenario: availability_enabled 由讀取端推導 disabled
- **WHEN** 政策中某管 `availability_enabled: false`，其快照為 `available: true` 且未過期
- **THEN** `GET /v1/availability` 回 `available: false`、`reason: "disabled"`，checker 不需知道該設定

#### Scenario: checker 設定檔缺檔或損壞 fail closed
- **WHEN** `/etc/llmgateway/checker.json` 不存在或 JSON 格式無法解析，checker 執行一輪檢查
- **THEN** checker 不發送任何上游或 probe 請求、不清冷卻，並對非 Zen 管提交（無 `start_seq`）`available: false`、`reason: "not_checked"`，快照即刻轉為該值

### Requirement: 背景檢查與預算
checker SHALL 由獨立 systemd service／timer 每 30 分鐘執行，開機後短暫延遲（`OnBootSec`）跑第一輪、之後每 30 分鐘一次且不可重疊，每輪重讀 `/etc/llmgateway/checker.json`；每管獨立隔離，API 最多一次 10 秒、probe 最多一次 60 秒，不重試、禁工具與網路工具。Claude probe 使用各自獨立環境檔與 `CLAUDE_CONFIG_DIR`（不使用 `--bare`）於空暫存目錄執行；無停用工具旗標之 CLI（如 `agy`）SHALL 以權限設定禁止工具搭配最短 prompt（`Reply OK.`）與 60 秒硬逾時執行。checker SHALL 記錄每次 probe 次數與可取得之扣額。Zen 與停用管不呼叫上游。

#### Scenario: Claude probe 隔離與降載旗標
- **WHEN** checker 對 Claude 個人或公司帳號執行 `claude -p` probe
- **THEN** 各自注入獨立環境檔的 `CLAUDE_CODE_OAUTH_TOKEN` 與獨立 `CLAUDE_CONFIG_DIR`（不加 `--bare`），於空暫存目錄以 `--tools "" --no-session-persistence --max-turns 1 --setting-sources user --strict-mcp-config --disable-slash-commands` 執行（`--max-budget-usd` 不作為訂閱硬上限依據）

#### Scenario: 執行重疊與隔離
- **WHEN** 前次尚未完成又觸發 timer，且一管超時
- **THEN** 不開第二輪，其餘管仍完成，逾時管 false 且 reason 為 timeout

#### Scenario: agy probe 工具請求被拒或逾時
- **WHEN** 無停用工具旗標的 `agy` probe（`--mode` 釘死、不用預設 auto）執行時模型嘗試呼叫工具
- **THEN** 工具請求被權限設定拒絕或於 60 秒硬逾時以行程群組 `killpg` 中止，不自動放行且不留下殘留子行程

#### Scenario: agy soft-deny 時 exit 0 的成功判定
- **WHEN** agy probe 的工具動作被 soft-deny、行程 exit 0
- **THEN** 以解析 JSON 輸出有無有效完成回應判定：有則 `available:true`，解析不出有效回應則 `available:false`、`reason:"parse"`；不以 exit code 判定，且輸出原文不進任何持久或輸出面

#### Scenario: 無硬 token 上限時以最短 prompt 與超時執行
- **WHEN** 已啟用的 probe CLI 不支援硬輸出 token 上限旗標
- **THEN** 以最短 prompt（`Reply OK.`）、禁工具（旗標或權限設定）、無重試及 60 秒硬逾時執行單次探測，並記錄本次探測次數與可取得之扣額統計

### Requirement: checker 外連與子行程隔離
checker 的 HTTP 請求 MUST 僅限白名單目的地（第一批：`ollama.com` `/api/balance`、`opencode.ai` `/inference/go/v1/usage`；OpenRouter 屬後續批次，納入時才擴充），且 MUST NOT 跟隨 HTTP 轉址。CLI 子行程 MUST 使用環境變數白名單（僅傳入該管所需變數，不繼承其他管憑證），並沿用 `lgwd/subproc.py` 獨立行程群與 `killpg` 於 60 秒硬逾時中止整個行程群。

#### Scenario: checker 外連白名單與子行程隔離
- **WHEN** checker 執行 HTTP 檢查（遇 3xx 轉址）或啟動單一 probe 子行程
- **THEN** HTTP 不跟隨轉址且不連出白名單以外主機；子行程環境僅含白名單變數與該管單一憑證，不包含其他管憑證

### Requirement: 成功清除冷卻
checker 開始檢查某管前 SHALL 向 `lgwd` 取得 `audit` 最大序號 `start_seq`。成功提交時，若存在同管 `action IN ('cooldown','cooldown_replace')` 且 `seq > start_seq` 的登記（含 model scope 與人為設定；人為 `cooldown_clear` 不計），`lgwd` MUST 不清冷卻並寫 `available:false`、`reason:"rate_limit"`；否則 SHALL 同交易清除該管整把與所有 model 冷卻、逐列寫 `audit`（`cooldown_clear`，欄位見 design）並更新為 `available:true`。其他管不受影響。

#### Scenario: 冷卻與並行登記
- **WHEN** 某管已有冷卻、checker 取得 `start_seq` 後、檢查完成前又有新的限流冷卻登記（`action = 'cooldown'`，整把或 model scope），檢查隨後成功完成
- **THEN** 本輪不清該管冷卻（既有與新冷卻均保留），快照寫為 `available: false` 與 `reason: "rate_limit"`，其他管不變

#### Scenario: 探測期間人為清除冷卻
- **WHEN** 某管已有冷卻、checker 取得 `start_seq` 後、檢查完成前操作者透過 `lgwctl` 寫入 `cooldown_clear`，期間無新的 `action IN ('cooldown', 'cooldown_replace')`，檢查隨後成功完成
- **THEN** `lgwd` 不將 `cooldown_clear` 視為新冷卻登記，仍照常清除剩餘冷卻並將快照更新為 `available: true`、`reason: null`

#### Scenario: 探測期間人為設定冷卻
- **WHEN** 某管已有或無冷卻、checker 取得 `start_seq` 後、檢查完成前操作者透過 `lgwctl` 寫入 `cooldown_replace`（人為設定冷卻），檢查隨後成功完成
- **THEN** `lgwd` 將 `cooldown_replace` 計入「有新登記」，本輪不清該管冷卻（保留人為設定之冷卻），快照寫為 `available: false` 與 `reason: "rate_limit"`，其他管不變

#### Scenario: 無並行登記時成功清除冷卻
- **WHEN** 某管已有整把或 model 冷卻、checker 取得 `start_seq` 後無較新 `audit` `action IN ('cooldown', 'cooldown_replace')` 登記，檢查成功完成
- **THEN** 在同一交易內清除該管整把與所有 model 冷卻並寫入 `audit` 清除紀錄，快照更新為 `available: true`

#### Scenario: 探測失敗且有新登記時 reason 取 rate_limit
- **WHEN** 某管 checker 取得 `start_seq` 後檢查失敗（例如 `network`），期間 `lgwd` 有新的 `cooldown` 登記
- **THEN** 不清冷卻，快照寫為 `available: false`、`reason: "rate_limit"`（不是 `network`）

#### Scenario: 冷卻時間於讀取時取較大者
- **WHEN** 某管快照上游 `cooldown_until` 為 T1，`cooldowns`／`model_cooldowns` 另有未過期 `until` T2
- **THEN** `GET /v1/availability` 回 T1 與 T2 之較大者；`commit` 僅存 T1，checker 不寫 `cooldowns`

### Requirement: 憑證與錯誤保護
checker MUST NOT 將憑證、上游原文或 CLI 輸出寫入公開輸出、log、快照或 probe 統計；錯誤僅記固定碼、管 id 與時間。寫入介面 MUST 僅為本機 Unix domain socket（`/run/llmgateway/availability.sock`，`0660`、`llmgw:llmgw-avail`；`llmgw` 與 `llmgw-checker` 加入 `llmgw-avail`，`llmgw` MUST NOT 加入 `llmgw-checker`），不開 HTTP 寫入，並以 `SO_PEERCRED` 驗 `uid` 且由 `lgwd` 蓋章 `checked_at`：`start`／`commit` 僅接受 `llmgw-checker`（`api`／`probe`），`manual` 僅允許 `uid == 0`，同為 `llmgw` uid 之 `tunnel`／`check-notify` 均拒。

#### Scenario: 上游注入秘密與未授權寫入拒絕
- **WHEN** 測試憑證及上游錯誤輸出均包含不同 canary 字串，且有未授權 `uid`（含同為 `User=llmgw` 且在 `llmgw-avail` 群組之 `llmgateway-tunnel.service`／`llmgateway-check-notify.service` 嘗試提交 `manual` 或 `start`／`commit`、`llmgw-checker` 嘗試提交 `manual`）或非法訊息類型／欄位嘗試寫入 Unix domain socket
- **THEN** availability、log、持久快照與 probe 統計均不含兩字串，未授權寫入回 `unauthorized`、非法訊息回 `invalid_request` 並拒絕且不更動 DB

#### Scenario: stale_seq 與 unknown_subscription
- **WHEN** `llmgw-checker` 提交 `start_seq` 大於目前 `audit` 最大序號（或非整數）的 `commit`，或對不在政策的訂閱提交 `start`／`commit`
- **THEN** 分別回 `stale_seq`、`unknown_subscription`，不寫 DB 並關閉連線；checker 對 `unknown_subscription` 只跳過該管，不使整輪失敗

#### Scenario: lgwd 服務帳號不可讀 checker 環境檔
- **WHEN** 以 `llmgw` 帳號嘗試讀取 `/etc/llmgateway/checker-*.env`
- **THEN** 因 `0640 root:llmgw-checker` 且 `llmgw` 不在 `llmgw-checker` 群組而被拒

### Requirement: 與 auto-switch 邊界
`#390` v1 MUST NOT 消費 `/v1/availability`（亦不得作為路由真實請求到 `agy` 的依據，除非另案評估條款）。

#### Scenario: #390 v1 不依賴可用性快照
- **WHEN** `/v1/availability` 快照為 `available: false` 但 `lgwd` 尚未對該管登記冷卻
- **THEN** `lgwd` 的 `resolve`／`list` 行為維持既有契約，不因可用性快照而改變派發結果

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
- **THEN** `lgwd` 記固定碼後繼續服務既有端點，`/v1/availability` 各非 Zen 管維持 `available:false`（`not_checked` 或 `stale`）

#### Scenario: timer 單位檔
- **WHEN** 檢查 `deploy/units/llmgateway-availability.timer`
- **THEN** 含 `OnBootSec` 與 `OnUnitActiveSec=30min` 及 `[Install] WantedBy=timers.target`，且單位名稱已列入 `lgwctl/layout.py` 的單位常數
