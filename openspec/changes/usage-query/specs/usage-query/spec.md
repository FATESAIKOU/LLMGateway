## ADDED Requirements

### Requirement: 可用性快照
系統 SHALL 提供 `GET /v1/availability`，回 schema 1 及 items；每項有 id、布林 available、UTC checked_at 或 null、source（api、probe 或 Zen 的 manual），僅可選固定 reason 與非 Zen 的 cooldown_until。未檢查、不確定與失敗 SHALL 為 false；Zen 僅由授權手動標記，不探測、不回冷卻。讀取 MUST NOT 觸發上游或子行程。

#### Scenario: 未檢查與 Zen
- **WHEN** 初啟動並讀取未曾檢查的各管及未標記的 Zen
- **THEN** available 都為 false、checked_at 為 null，Zen source 為 manual 且沒有 cooldown_until，也沒有上游請求

#### Scenario: 失敗不沿用 true
- **WHEN** 曾成功的管後來認證失敗、網路失敗、逾時或回應無法解析
- **THEN** 該管為 false，checked_at 更新，reason 分別為 auth、network、timeout 或 parse，其他管不變

### Requirement: 背景檢查與預算
checker SHALL 由 systemd timer 每 30 分鐘執行，啟動時一次，執行不可重疊；每管獨立隔離，API 最多一次 10 秒、probe 最多一次 60 秒，不重試。probe 僅在可強制輸出最多 16 tokens、禁止工具及重試時啟用，否則 false。Zen 不呼叫上游。

#### Scenario: 執行重疊與隔離
- **WHEN** 前次尚未完成又觸發 timer，且一管超時
- **THEN** 不開第二輪，其餘管仍完成，逾時管 false 且 reason 為 timeout

#### Scenario: 預算不支援
- **WHEN** CLI 無法強制輸出 token 上限或關閉重試
- **THEN** 禁用該 probe、不發模型請求並回 false

### Requirement: 成功清除冷卻
checker 成功 SHALL 原子清除同管於該次檢查開始前或當時登記的手動與限流冷卻（預設選項 A：全清）；檢查開始後新增的冷卻 MUST 保留且新限流不得被舊成功覆寫，其他管及無法安全映射者不受影響。註：僅清「限流自動登記」冷卻而保留人工手動長冷卻（選項 B）為需本人確認之可選變更，若採用須於冷卻登記增加來源標記欄位。

#### Scenario: 冷卻與並行登記
- **WHEN** 某管已有手動冷卻、檢查開始後又新增限流冷卻，檢查成功完成
- **THEN** 舊冷卻清除，新冷卻保留且 available 為 false，其他管不變

### Requirement: 憑證與錯誤保護
checker MUST NOT 將憑證、上游回應內容或 CLI 輸出寫入公開輸出、log 或快照；錯誤僅記固定碼、管 id 與時間。寫入僅供授權本機服務帳號使用。

#### Scenario: 上游注入秘密
- **WHEN** 測試憑證及上游錯誤輸出均包含不同 canary 字串
- **THEN** availability、log 及持久快照均不含兩字串，未授權寫入被拒絕
