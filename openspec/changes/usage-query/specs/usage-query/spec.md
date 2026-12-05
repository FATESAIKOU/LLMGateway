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
未檢查、停用、過期、不確定與失敗 SHALL 為 false。非 Zen 管若 `checked_at` 不在讀取當下時鐘 `[now - 3600s, now + 60s]` 區間內（即超過 60 分鐘或落於未來超過 60 秒容差），讀取端 SHALL fail closed 回傳 `available: false`、`reason: "stale"`。每管 MUST 支援 `policy` `subscriptions.<id>.availability_enabled`（與既有 `usage.<id>.enabled` 互不影響；停用時不探測亦不清冷卻，此版不影響 `resolve`／`list`）與 `/etc/llmgateway/checker.json` 的 `probe_enabled` 一鍵關閉開關（每輪重讀，關閉後下一輪生效；缺檔或格式損壞時 fail closed 不探測，快照標為 `reason: "not_checked"`）。Zen 僅由 `llmgwctl availability-set` 手動標記，不受 `stale` 規則影響。

#### Scenario: 過期快照 fail closed
- **WHEN** 非 Zen 管快照最後寫入為 `available: true`，且目前時鐘距離 `checked_at` 超過 60 分鐘
- **THEN** `GET /v1/availability` 回傳該管 `available: false`、`reason: "stale"`，且不觸發上游或子行程；Zen（`source: "manual"`）不受此 60 分鐘過期規則影響

#### Scenario: 時鐘倒退導致未來時間戳 fail closed
- **WHEN** 系統時鐘倒退使非 Zen 管既有快照之 `checked_at > now + 60s`
- **THEN** `GET /v1/availability` 判定該快照不在 `[now - 3600s, now + 60s]` 區間內並 fail closed 回傳 `available: false`、`reason: "stale"`

#### Scenario: 停用管與一鍵關閉 probe
- **WHEN** 某管設為停用（`availability_enabled: false`），或某 probe 管在 checker 設定檔關閉 probe（`probe_enabled: false` 且未切為 manual）
- **THEN** checker 不對該管發送請求亦不清冷卻，快照回 `available: false`、`reason: "disabled"`，其他管不受影響

#### Scenario: checker 設定檔缺檔或損壞 fail closed
- **WHEN** `/etc/llmgateway/checker.json` 不存在或 JSON 格式無法解析，checker 執行一輪檢查
- **THEN** checker 不發送任何上游或 probe 請求、不清冷卻，並將非 Zen 管快照寫為 `available: false`、`reason: "not_checked"`

### Requirement: 背景檢查與預算
checker SHALL 由獨立 systemd service／timer 每 30 分鐘執行，啟動時一次且不可重疊，每輪重讀 `/etc/llmgateway/checker.json`；每管獨立隔離，API 最多一次 10 秒、probe 最多一次 60 秒，不重試、禁工具與網路工具。Claude probe 使用各自獨立環境檔與 `CLAUDE_CONFIG_DIR`（不使用 `--bare`）於空暫存目錄執行；無停用工具旗標之 CLI（如 `agy`）SHALL 以權限設定禁止工具搭配最短 prompt（`Reply OK.`）與 60 秒硬逾時執行。checker SHALL 記錄每次 probe 次數與可取得之扣額。Zen 與停用管不呼叫上游。

#### Scenario: Claude probe 隔離與降載旗標
- **WHEN** checker 對 Claude 個人或公司帳號執行 `claude -p` probe
- **THEN** 各自注入獨立環境檔的 `CLAUDE_CODE_OAUTH_TOKEN` 與獨立 `CLAUDE_CONFIG_DIR`（不加 `--bare`），於空暫存目錄以 `--tools "" --no-session-persistence --max-turns 1 --setting-sources user --strict-mcp-config --disable-slash-commands` 執行（`--max-budget-usd` 不作為訂閱硬上限依據）

#### Scenario: 執行重疊與隔離
- **WHEN** 前次尚未完成又觸發 timer，且一管超時
- **THEN** 不開第二輪，其餘管仍完成，逾時管 false 且 reason 為 timeout

#### Scenario: agy probe 工具請求被拒或逾時
- **WHEN** 無停用工具旗標的 `agy` probe 執行時模型嘗試呼叫工具
- **THEN** 工具請求被權限設定拒絕或於 60 秒硬逾時以行程群組 `killpg` 中止，不自動放行且不留下殘留子行程

#### Scenario: 無硬 token 上限時以最短 prompt 與超時執行
- **WHEN** 已啟用的 probe CLI 不支援硬輸出 token 上限旗標
- **THEN** 以最短 prompt（`Reply OK.`）、禁工具（旗標或權限設定）、無重試及 60 秒硬逾時執行單次探測，並記錄本次探測次數與可取得之扣額統計

### Requirement: checker 外連與子行程隔離
checker 的 HTTP 請求 MUST 僅限白名單目的地（`ollama.com` `/api/balance`、`opencode.ai` `/inference/go/v1/usage`、`openrouter.ai` `/api/v1/key`），且 MUST NOT 跟隨 HTTP 轉址。CLI 子行程 MUST 使用環境變數白名單（僅傳入該管所需變數，不繼承其他管憑證），並沿用 `lgwd/subproc.py` 獨立行程群與 `killpg` 於 60 秒硬逾時中止整個行程群。

#### Scenario: checker 外連白名單與子行程隔離
- **WHEN** checker 執行 HTTP 檢查（遇 3xx 轉址）或啟動單一 probe 子行程
- **THEN** HTTP 不跟隨轉址且不連出白名單以外主機；子行程環境僅含白名單變數與該管單一憑證，不包含其他管憑證

### Requirement: 成功清除冷卻
checker 開始檢查某管前 SHALL 向 `lgwd` 取得當下 `audit` 表最大序號 `start_seq`。檢查成功提交時，若 `audit` 表存在同 `subscription`、`action IN ('cooldown', 'cooldown_replace')` 且 `seq > start_seq` 的較新冷卻登記（含 model scope 登記與人為設定冷卻），`lgwd` MUST 本輪不清冷卻並將快照寫為 `available: false`、`reason: "rate_limit"`；人為的 `cooldown_clear` 不計入「有新登記」，探測期間有人為清除時 `commit` 仍照常處理。若無較新 `action IN ('cooldown', 'cooldown_replace')` 登記，SHALL 同交易清除該管整把與所有 model 冷卻、寫入 `audit`（`cooldown_clear`）並更新快照為 `available: true`、`reason: null`。其他管不受影響。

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

### Requirement: 憑證與錯誤保護
checker MUST NOT 將憑證、上游原文或 CLI 輸出寫入公開輸出、log、快照或 probe 統計；錯誤僅記固定碼、管 id 與時間。寫入介面 MUST 僅為本機 Unix domain socket（`/run/llmgateway/availability.sock`，`0660`、`llmgw:llmgw-avail`；`llmgw` 與 `llmgw-checker` 加入 `llmgw-avail`，`llmgw` MUST NOT 加入 `llmgw-checker`），不開 HTTP 寫入，並以 `SO_PEERCRED` 驗 `uid` 且由 `lgwd` 蓋章 `checked_at`：`start`／`commit` 僅接受 `llmgw-checker`（`api`／`probe`），`manual` 僅允許 `uid == 0`，同為 `llmgw` uid 之 `tunnel`／`check-notify` 均拒。

#### Scenario: 上游注入秘密與未授權寫入拒絕
- **WHEN** 測試憑證及上游錯誤輸出均包含不同 canary 字串，且有未授權 `uid`（含同為 `User=llmgw` 且在 `llmgw-avail` 群組之 `llmgateway-tunnel.service`／`llmgateway-check-notify.service` 嘗試提交 `manual` 或 `start`／`commit`、`llmgw-checker` 嘗試提交 `manual`）或非法訊息類型／欄位嘗試寫入 Unix domain socket
- **THEN** availability、log、持久快照與 probe 統計均不含兩字串，未授權寫入回 `unauthorized`、非法訊息回 `invalid_request` 並拒絕且不更動 DB

### Requirement: 與 auto-switch 邊界
`#390` v1 MUST NOT 消費 `/v1/availability`（亦不得作為路由真實請求到 `agy` 的依據，除非另案評估條款）。

#### Scenario: #390 v1 不依賴可用性快照
- **WHEN** `/v1/availability` 快照為 `available: false` 但 `lgwd` 尚未對該管登記冷卻
- **THEN** `lgwd` 的 `resolve`／`list` 行為維持既有契約，不因可用性快照而改變派發結果
