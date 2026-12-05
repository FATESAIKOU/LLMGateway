## Why

本人改以每 30 分鐘的背景檢查提供簡單可用／不可用，讓呼叫方不必自行解讀配額；Antigravity 在 Gateway 主機由本人登入，以原版 CLI 試打兩管。

## What Changes

- 新增唯讀 `/v1/availability`，每訂閱或必要的管只回布林、檢查時間、來源及必要時固定原因碼與參考冷卻；讀取端對 `checked_at` 不在 `[now-3600s, now+60s]` 內的非 Zen 快照 fail closed 為 `stale`。
- 獨立 systemd service／timer 啟動 checker，API 優先，無 API 的指定管短請求；Zen 僅由 `llmgwctl availability-set` 手動標記；新增每管 `policy` `availability_enabled` 開關（長維護停用該管，此版不影響 `resolve`／`list`，與既有 `usage.<id>.enabled` 互不影響）與 checker 設定檔（`/etc/llmgateway/checker.json`）中的每管獨立 `probe_enabled` 一鍵關閉開關。
- 成功檢查且檢查期間無較新 `audit` 冷卻變動時，原子清除同一管整把與所有 model 的手動或限流冷卻（選項 A 全清定案）並寫 `audit`；後來登記者不被消除且快照寫為 `rate_limit`。
- checker 經由本機 Unix domain socket（`SO_PEERCRED` 驗 uid）寫入快照與 probe 次數／可取得之實際扣額（不含憑證與回應全文），供第一週回報。
- 分批實作（第一批 Ollama＋Go＋輸出面（OpenRouter 由 `/v1/usage` 涵蓋，列後續）；第二批 agy probe＋Claude 公司 probe＋Claude 個人 `claude -p` probe；Codex 選配預設關），保留既有 usage 契約；#390 v1 不讀此端點（且不得作為路由真實請求到 agy 的依據），未來 AvailabilitySource 可接入。

## Capabilities

### New Capabilities
- `usage-query`: 背景可用性檢查及唯讀快照。

### Modified Capabilities
- `usage-reporting`: 僅在「用量不外洩秘密 → 外連範圍」Scenario 補註「此限制僅限 `lgwd` 行程；獨立的 availability checker 行程不受此限」，其餘契約與出廠分類不變。

## Impact

新增獨立 checker 服務與 timer、受限本機寫入介面、每管 `availability_enabled` 與 `probe_enabled` 開關、probe 統計紀錄表與主機憑證／維運程序；不變更 auto-switch。agy probe 已定案啟用（已知情條款風險，保留一鍵關閉），Codex 選配預設關閉（僅於本人執行 `codex login` 後啟用）；真實帳號登入與 API key 放置由本人於主機單次授權操作。
