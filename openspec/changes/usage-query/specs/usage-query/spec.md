## ADDED Requirements

### Requirement: 可用性快照
系統 SHALL 提供 `GET /v1/availability`，回 schema 1 及 items；每項有 id、布林 available、UTC checked_at 或 null、source（api、probe 或 Zen 的 manual），僅可選固定 reason 與非 Zen 的 cooldown_until。未檢查、停用、不確定與失敗 SHALL 為 false（停用管 reason 為 disabled）；每管 MUST 支援獨立停用開關（`enabled`）與獨立 probe 一鍵關閉開關（關閉該管 probe 後不發模型請求，標為 `available: false`、`reason: "disabled"`，或切為 `source: "manual"` 由本人手動標記）。Zen 僅由授權手動標記，不探測、不回冷卻。讀取 MUST NOT 觸發上游或子行程。

#### Scenario: 未檢查與 Zen
- **WHEN** 初啟動並讀取未曾檢查的各管及未標記的 Zen
- **THEN** available 都為 false、checked_at 為 null，Zen source 為 manual 且沒有 cooldown_until，也沒有上游請求

#### Scenario: 失敗不沿用 true
- **WHEN** 曾成功的管後來認證失敗、網路失敗、逾時或回應無法解析
- **THEN** 該管為 false，checked_at 更新，reason 分別為 auth、network、timeout 或 parse，其他管不變

#### Scenario: 停用管與一鍵關閉 probe
- **WHEN** 某管設為停用（`enabled: false`），或某 probe 管關閉 probe（`probe_enabled: false` 且未切為 manual）
- **THEN** checker 不對該管發送請求，快照回 `available: false`、`reason: "disabled"`，其他管不受影響

### Requirement: 背景檢查與預算
checker SHALL 由獨立 systemd service／timer 每 30 分鐘執行，啟動時一次，執行不可重疊；每管獨立隔離，API 最多一次 10 秒、probe 最多一次 60 秒，不重試、禁止工具與網路工具。probe 優先使用 CLI 支援的硬輸出上限（預設最多 16 tokens）與關閉重試；若 CLI 無法設定 token 硬上限，SHALL 以最短 prompt（`Reply OK.`）搭配 60 秒硬逾時與禁重試執行。checker SHALL 記錄每次 probe 的次數與可取得之實際扣額（token／費用數值，若 CLI 未提供則為 null），供第一週統計回報。Zen 與停用管不呼叫上游。

#### Scenario: 執行重疊與隔離
- **WHEN** 前次尚未完成又觸發 timer，且一管超時
- **THEN** 不開第二輪，其餘管仍完成，逾時管 false 且 reason 為 timeout

#### Scenario: 無硬 token 上限時以最短 prompt 與超時執行
- **WHEN** 已啟用的 probe CLI 不支援硬輸出 token 上限旗標
- **THEN** 以最短 prompt（`Reply OK.`）、禁工具、無重試及 60 秒硬逾時執行單次探測，並記錄本次探測次數與可取得之扣額統計

### Requirement: 成功清除冷卻
checker 成功 SHALL 原子清除同管於該次檢查開始前或當時登記的所有手動與限流冷卻（選項 A 全清已定案；長維護須停用該管 `enabled: false`）；檢查開始後新增的冷卻 MUST 保留且新限流不得被舊成功覆寫，其他管及無法安全映射者不受影響。

#### Scenario: 冷卻與並行登記
- **WHEN** 某管已有手動冷卻、檢查開始後又新增限流冷卻，檢查成功完成
- **THEN** 舊冷卻清除，新冷卻保留且 available 為 false，其他管不變

### Requirement: 憑證與錯誤保護
checker MUST NOT 將憑證、上游回應內容或 CLI stdout／stderr 原文寫入公開輸出、log、快照或 probe 統計紀錄；錯誤僅記固定碼、管 id 與時間，probe 統計僅記時間、管 id、結果碼、次數與數值扣額。寫入僅供授權本機服務帳號使用。

#### Scenario: 上游注入秘密
- **WHEN** 測試憑證及上游錯誤輸出均包含不同 canary 字串
- **THEN** availability、log、持久快照與 probe 統計均不含兩字串，未授權寫入被拒絕
