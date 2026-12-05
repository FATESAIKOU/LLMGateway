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
- **THEN** 只有對 `ollama.com` 的 `/api/balance`、`openrouter.ai` 的 `/api/v1/key`；Claude 的外連由原版 Claude Code 自己發出，lgwd 沒有為 Claude 另開連線。此限制僅限 `lgwd` 行程；獨立的 availability checker 行程不受此限
