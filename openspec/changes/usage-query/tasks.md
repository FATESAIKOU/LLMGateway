## 1. PR 1：第一批（Ollama＋Go＋OpenRouter＋輸出面）

- [ ] 1.1 實作受限原子快照寫入、`GET /v1/availability` 唯讀端點、固定錯誤碼、Zen 手動標記與冷卻並行全清語意（選項 A 定案；C-1、C-4、C-5、C-7）。
- [ ] 1.2 實作「每管 `enabled` 開關」（`policy` `subscriptions.<id>.enabled`，預設 `true`；停用時 checker 不探測、`/v1/availability` 回 `false` 與 `reason: "disabled"`，供長維護使用）。
- [ ] 1.3 實作獨立 checker 骨架、systemd service／timer、單實例鎖、各管隔離及假時鐘測試（C-2、C-3）。
- [ ] 1.4 實作 Ollama 新舊 balance 與 Go API adapter；沿用 OpenRouter adapter；確認實際 schema，資料不足 fail closed。
- [ ] 1.5 回歸既有 `usage-reporting`（同步套用 `specs/usage-reporting/spec.md` 主規格 delta）、#390 邊界與 canary 測試（C-8）。

## 2. PR 2：第二批（agy probe、Claude 公司 probe、Claude 個人；依存 PR 1）

- [ ] 2.1 實作每管獨立一鍵關閉 probe 開關（`probe_enabled`，關閉後不發模型請求並標 `disabled` 或依 `manual` 標記）、probe 統計紀錄（次數與可取得之實際扣額，不含憑證與回應全文）及第一週回報查詢（`llmgwctl availability-report`）。
- [ ] 2.2 加入 agy 兩管 probe（已定案啟用）：若無硬 token 上限則以最短 prompt（`Reply OK.`）＋60 秒硬逾時、禁工具、禁重試執行；釐清 `-p` 守門合法可用路徑（不繞過守門）。
- [ ] 2.3 加入 Claude 公司短 request probe（確認模型、禁工具、禁重試、最短 prompt＋超時或硬上限）與 Claude 個人 statusline（驗證 setup-token 欄位與預算，缺欄位 false）。
- [ ] 2.4 模擬限流、認證、逾時、解析錯誤及各管隔離；測每日輪數、扣額統計寫入／彙總與憑證 canary（C-3、C-5、C-6）。
- [ ] 2.5 本人單次授權建立專用帳號／0700 HOME、安裝並登入 agy 及放置 `keys.env` 後，驗證 agy 兩管與 Claude 各管、錯誤碼、登入過期通知與撤銷；AI 不讀登入檔。

## 3. PR 3：選配 Codex（依存 PR 1，預設關閉）

- [ ] 3.1 預設關閉；僅於本人單次授權獨立執行 `codex login` 後才啟用，驗證 `app-server` `account/rateLimits/read` schema；不能取時 false，短 request fallback 須先滿足最短 prompt／超時與 probe 上限。
- [ ] 3.2 執行 `openspec validate usage-query --strict`，完成 fake adapter／競態／憑證 canary 測試與部署回退文件。
