## REMOVED Requirements

### Requirement: OpenRouter 取用量
**Reason**: #443 本人裁定整個移除 `openrouter` 管；Gateway 不再有 OpenRouter 的取用量實作。
**Migration**: 沒有替代來源；該管已不在 `SUBSCRIPTIONS`。

### Requirement: OpenRouter 取用量的 key 處理
**Reason**: 同上，沒有 OpenRouter 取用量就沒有它的 key 處理。
**Migration**: 無。

### Requirement: OpenRouter 的 session 窗口換算
**Reason**: 同上。
**Migration**: 無。

### Requirement: OpenRouter 取用量不納入其他欄位
**Reason**: 同上。
**Migration**: 無。

### Requirement: OpenRouter 的 key 沒部署與 TTL
**Reason**: 同上。
**Migration**: 無。

### Requirement: OpenRouter 的 session 只代表 :free 模型
**Reason**: 同上。
**Migration**: 無。

### Requirement: OpenRouter 本週已用 USD
**Reason**: #443 移除 OpenRouter 後已沒有金額來源；兩鍵改為恆 null（見「用量一覽的兩鍵保留」）。
**Migration**: 消費端照舊讀兩鍵，值一律 null，不得當 0 用。

## MODIFIED Requirements

### Requirement: usage 的 status 與 source
`usage.status` MUST 是下列之一：`ok`（`session`、`weekly`、`pipes` 至少一項讀到）、`unknown`（有取用量實作，但這次讀不到，含窗口與管子全部已過期）、`not_applicable`（這個 subscription 沒有取用量實作）。`usage.source` MUST 是取得來源的固定字串（Ollama Cloud 為 `ollama-api-balance`，Claude 為 `claude-statusline`）；`not_applicable` 時為 null。

`status` 為 `not_applicable` 時，`usage.reason` 與 `usage.note` 依「not_applicable 的 reason 與固定表」決定（`reason` MUST NOT 為 null）。

#### Scenario: 沒有用量來源的 provider
- **WHEN** list 含 `opencode-zen` 與 `antigravity-gemini`
- **THEN** 兩筆的 `usage` 都是 `status: not_applicable`、`source: null`、`fetched_at: null`、`stale: null`、`reason: unavailable`、`note` 為非空的一句話、`session: null`、`weekly: null`、`pipes: []`；不觸發任何取用量

#### Scenario: 還沒取過
- **WHEN** lgwd 剛啟動，第一次 list 含已啟用的 `ollama-cloud`
- **THEN** 它的 `usage` 是 `status: unknown`、`reason: not_fetched_yet`、`fetched_at: null`、`stale: null`、`note: null`、`session: null`、`weekly: null`、`pipes: []`

### Requirement: TTL 與下限
Ollama Cloud 的預設 TTL SHALL 是 120 秒；Claude 的預設 TTL SHALL 是 30 分鐘。政策檔可以調整 TTL，但有下限：Claude（`claude-subscription`）MUST NOT 低於 30 分鐘，Ollama Cloud MUST NOT 低於 60 秒（官方限額 10 次／分鐘、跨 key 與裝置共用，建議每分鐘最多查一次）。設定值低於下限時 MUST 夾到下限並記一筆 log（不含任何 key 值）；可以調高。

#### Scenario: Claude 設定值低於下限
- **WHEN** 政策檔把 Claude 的 `ttl_seconds` 設為 300
- **THEN** 實際 TTL 為 1800 秒（`stale` 與重取以 1800 秒為準），並記一筆 log

#### Scenario: Ollama 設定值低於下限
- **WHEN** 政策檔把 `ollama-cloud` 的 `ttl_seconds` 設為 1
- **THEN** 實際 TTL 為 60 秒，並記一筆 log；設為 300 則實際為 300 秒

#### Scenario: Claude 設定值高於下限
- **WHEN** 政策檔把 Claude 的 `ttl_seconds` 設為 7200
- **THEN** 實際 TTL 為 7200 秒

#### Scenario: 預設值
- **WHEN** 政策檔沒有 `usage` 段
- **THEN** Ollama 的 TTL 為 120 秒、Claude 的 TTL 為 1800 秒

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
- **THEN** 只有對 `ollama.com` 的 `/api/balance`；Claude 的外連由原版 Claude Code 自己發出，lgwd 沒有為 Claude 另開連線

### Requirement: not_applicable 的 reason 與固定表
`status` 為 `not_applicable` 時，`usage.reason` MUST 是下列之一：`no_quota_api`（研究文件或官方文件**明載**上游沒有額度資訊來源）、`unavailable`（其餘情形：上游有額度資訊，但 Gateway 取不到，例如只在帳戶 session 或呼叫方本機登入的介面上）。出廠分類：`opencode-zen`、`antigravity-gemini`、`antigravity-claude-oss`、`chatgpt-personal` 皆為 `unavailable`；`no_quota_api` 目前無出廠訂閱符合，保留給日後有實證者。`reason` 與 `note` 依 subscription id 查固定表：先查表內（用專屬 note），查不到才用通用說明。表外者 MUST NOT 讓程式啟動失敗，MUST 降級為 `reason: unavailable` 與通用說明，每個 subscription id 只記一條 warning。MUST NOT 給 `reason: null`。

#### Scenario: 不存在 no_quota_api 的出廠訂閱
- **WHEN** 出廠政策檔載入後呼叫 list
- **THEN** 沒有任何一筆的 `usage.reason` 是 `no_quota_api`（該碼保留給日後有實證的 subscription）

#### Scenario: 固定表未收錄的 not_applicable 不啟動失敗
- **WHEN** 政策檔含一個 `not_applicable` 的 subscription（例如 `groq`），它的 id 不在固定表裡，lgwd 啟動並呼叫 list
- **THEN** lgwd 照常啟動；該筆 `usage` 是 `status: not_applicable`、`source: null`、`reason: unavailable`、`note` 為固定的通用說明一句（非 null），並記一條 warning；之後同一 id 的 list 不再重記；沒有任何一筆的 `not_applicable` 是 `reason: null`

#### Scenario: 空的 UsageService 下，表內 id 用專屬 note、表外 id 用通用 note
- **WHEN** `RegistryService` 沒有注入取用量實作（測試或未注入），呼叫 list
- **THEN** 每一筆的 `usage` 都是 `status: not_applicable`、`reason: unavailable`、`note` 非 null，不觸發任何取用量；表內 id（例如 `opencode-zen`）的 `note` 是固定表中的專屬一句，表外 id（例如 `groq`）的 `note` 是通用說明一句

### Requirement: 用量一覽（GET /v1/usage）
`GET /v1/usage` SHALL 回 `{"schema": 1, "subscriptions": [...]}`，`subscriptions` 的順序與 list 相同（依 `priority`）。每一筆 MUST 恰好有下列鍵：`id`、`kind`、`status`、`source`、`fetched_at`、`stale`、`reason`、`note`、`session`、`weekly`、`weekly_used_usd`、`weekly_used_usd_fetched_at`；`session`、`weekly` 的規則同「usage 的 session 與 weekly 窗口」。每一筆的 `status`、`source`、`fetched_at`、`stale`、`reason`、`note`、`session`、`weekly` MUST 與 list 同一筆的 `usage` 逐值相等。`weekly_used_usd` 與 `weekly_used_usd_fetched_at` 依「用量一覽的兩鍵保留」。

#### Scenario: 每筆的鍵集恰為十二個
- **WHEN** 同快取狀態查 list 與一覽
- **THEN** 一覽每筆的鍵恰為 `id`、`kind`、`status`、`source`、`fetched_at`、`stale`、`reason`、`note`、`session`、`weekly`、`weekly_used_usd`、`weekly_used_usd_fetched_at` 十二鍵，沒有 `pipes`、沒有其他鍵；回覆 `schema` 為 1，原八個 usage 欄位與 list 逐值相等

#### Scenario: 不含 key、token 與帳號
- **WHEN** 在 key 檔放可辨識的 canary 值，跑成功、各種失敗與 `not_applicable` 後，以憑證樣式掃描 `GET /v1/usage` 回覆
- **THEN** 沒有命中；回覆中的 `id` 是政策檔的 subscription id，不是帳號或 key 名

#### Scenario: 卡住的取用量不拖慢一覽
- **WHEN** 假取用量實作永遠不返回，呼叫 `GET /v1/usage`
- **THEN** 回 200，延遲與沒有用量功能時同一量級，該筆是 `unknown`／`not_fetched_yet`

#### Scenario: 只接受 GET
- **WHEN** 對 `/v1/usage` 送出 `POST`、`PUT`、`DELETE` 或 `PATCH`
- **THEN** 回 404，不觸發任何取用量，不改快取

#### Scenario: 與 list 逐值相等
- **WHEN** 在同一個快取狀態下先呼叫 list、再呼叫 `GET /v1/usage`
- **THEN** 每一筆 `id` 對應的 `usage` 欄位（不含 `pipes`）與 `GET /v1/usage` 的同一筆逐值相等

#### Scenario: 不含 pipes 與 credits 管子
- **WHEN** Ollama 快取有 session／weekly 窗口，呼叫 `GET /v1/usage`
- **THEN** 回覆沒有 `pipes` 鍵，回覆字串中找不到 `credits`，`session` 與 list 的同名窗口相同，且不含任何絕對數量

#### Scenario: 單筆組裝失敗只影響該筆
- **WHEN** 某一筆在組裝 `usage` 時拋例外
- **THEN** 該筆的 `status` 為 `unknown`、`reason` 為 `internal`、`note` 為 null，該筆的 `weekly_used_usd` 與 `weekly_used_usd_fetched_at` 為 null，其他筆照常，回 200

### Requirement: 用量一覽的內容邊界
`GET /v1/usage` MUST NOT 含 `pipes`、`key`、`token`、`endpoint`、`agents`、`models`、`cooldown`、`model_cooldowns`、`available`、`available_again_at`，也 MUST NOT 含帳號或憑證名稱。保留的 `weekly_used_usd`、`weekly_used_usd_fetched_at` MUST 恆為 null；已移除金額來源，任何欄位 MUST NOT 含金額值，其他絕對數量仍不回。`id` 是政策檔的 subscription 名稱，不是帳號或 key 名。

#### Scenario: 一覽不含的欄位
- **WHEN** 呼叫 `GET /v1/usage`，快取含 Ollama 窗口且有冷卻
- **THEN** 回覆沒有上述任何鍵，回覆字串中找不到 `credits`，且不含任何絕對數量

#### Scenario: 金額 canary 只在指定欄位出現
- **WHEN** Ollama 的假 fetcher 成功、失敗或拋出含憑證 canary 的例外，呼叫一覽
- **THEN** 回覆不含憑證 canary，兩個金額鍵均為 null

## ADDED Requirements

### Requirement: 用量一覽的兩鍵保留
`GET /v1/usage` 每筆 MUST 有 `weekly_used_usd` 與 `weekly_used_usd_fetched_at`；兩者 MUST 恆為 null。對外介面 MUST NOT 因移除 OpenRouter 而移除或改名這兩鍵。

#### Scenario: 恆為 null
- **WHEN** 任何訂閱、任何用量狀態下呼叫 `GET /v1/usage`
- **THEN** `weekly_used_usd` 與 `weekly_used_usd_fetched_at` 都是 null
