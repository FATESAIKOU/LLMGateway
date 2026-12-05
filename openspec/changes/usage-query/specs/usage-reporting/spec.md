## MODIFIED Requirements

### Requirement: 用量不外洩秘密
key／token MUST NOT 出現在 list 與 resolve 的新增欄位、log、稽核紀錄或例外訊息。錯誤只記固定碼（`reason`）與 provider id，MUST NOT 記上游回應內容。用量快取 MUST 只放在記憶體（鍵為 subscription id），不進 SQLite、不進稽核。稽核紀錄 MUST NOT 因取用量而新增事件。

#### Scenario: 掃描新增欄位與 log
- **WHEN** 在 key 檔放可辨識的 canary 值，跑各種 `status`／`reason`（成功、各種失敗、429）後，以憑證樣式掃描 list 與 resolve 回覆（resolve 的 `env` 除外）、lgwd log、稽核紀錄、SQLite 檔
- **THEN** 沒有命中

#### Scenario: 失敗訊息不含上游內容
- **WHEN** 假上游回應 body 含 `canary-secret` 字樣的錯誤文字
- **THEN** list／resolve 回覆與 log 都找不到那段字樣

#### Scenario: 快取不落地
- **WHEN** 取用量成功後檢查 SQLite 資料庫與稽核表
- **THEN** 沒有用量資料，稽核筆數不因取用量而增加

#### Scenario: 外連範圍
- **WHEN** 以假 HTTP 層捕捉 lgwd 發出的所有請求
- **THEN** 只有對 `ollama.com` 的 `/api/balance`、`openrouter.ai` 的 `/api/v1/key`、`opencode.ai` 的 `/inference/go/v1/usage`；Go 僅背景抓取器可發 GET，請求路徑不得外連。Claude 的外連由原版 Claude Code 自己發出，lgwd 沒有為 Claude 另開連線；選配 Codex 僅在本人授權啟用、獨立登入後由背景抓取器啟動 `codex app-server` 取用量，其外連由原版 Codex 自行處理，請求路徑不得啟動子行程


#### Scenario: Go 與選配 Codex 的外連邊界
- **WHEN** 已部署 Go，或本人授權並啟用 Codex，執行背景抓取及查詢端點
- **THEN** Go 僅背景 GET 固定用量端點且不跟隨轉址；Codex 僅背景啟動原版 app-server；查詢路徑不執行網路或子行程 I/O，未啟用 Codex 不啟動該子行程

### Requirement: not_applicable 的 reason 與固定表
`status` 為 `not_applicable` 時，`usage.reason` MUST 是下列之一：`no_quota_api`（研究文件或官方文件**明載**上游沒有額度資訊來源）、`unavailable`（其餘情形：上游有額度資訊，但 Gateway 取不到，例如只在帳戶 session 或呼叫方本機登入的介面上）。出廠分類：`opencode-zen`、`antigravity`、未啟用選配 adapter 的 `chatgpt-personal` 為 `unavailable`；`opencode-go` 有 adapter，不再固定為 `unavailable`；`no_quota_api` 目前無出廠訂閱符合，保留給日後有實證者。`reason` 與 `note` 依 subscription id 查固定表：先查表內（用專屬 note），查不到才用通用說明。表外者 MUST NOT 讓程式啟動失敗，MUST 降級為 `reason: unavailable` 與通用說明，每個 subscription id 只記一條 warning。MUST NOT 給 `reason: null`。

#### Scenario: 不存在 no_quota_api 的出廠訂閱
- **WHEN** 出廠政策檔載入後呼叫 list
- **THEN** 沒有任何一筆的 `usage.reason` 是 `no_quota_api`（該碼保留給日後有實證的 subscription）

#### Scenario: 固定表未收錄的 not_applicable 不啟動失敗
- **WHEN** 政策檔含一個 `not_applicable` 的 subscription（例如 `groq`），它的 id 不在固定表裡，lgwd 啟動並呼叫 list
- **THEN** lgwd 照常啟動；該筆 `usage` 是 `status: not_applicable`、`source: null`、`reason: unavailable`、`note` 為固定的通用說明一句（非 null），並記一條 warning；之後同一 id 的 list 不再重記；沒有任何一筆的 `not_applicable` 是 `reason: null`

#### Scenario: 空的 UsageService 下，表內 id 用專屬 note、表外 id 用通用 note
- **WHEN** `RegistryService` 沒有注入取用量實作（測試或未注入），呼叫 list
- **THEN** 每一筆的 `usage` 都是 `status: not_applicable`、`reason: unavailable`、`note` 非 null，不觸發任何取用量；表內 id（例如 `opencode-zen`）的 `note` 是固定表中的專屬一句，表外 id（例如 `groq`）的 `note` 是通用說明一句


#### Scenario: Go adapter 部署、缺 key 與拒訪
- **WHEN** Go adapter 有效部署且成功取得用量、未部署或缺 key、或上游拒訪 401／403
- **THEN** 分別為 `status: ok`；`status: unknown`、`reason: no_key`；`status: unknown`、`reason: upstream_error` 並退避；不回顯 key 或上游內容

