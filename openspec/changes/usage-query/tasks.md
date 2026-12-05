## 1. PR 1：第一批（Ollama＋Go＋OpenRouter＋輸出面）

- [ ] 1.1 實作本機 Unix domain socket 寫入介面（`0660`、`lgwd:llmgw-checker`、`SO_PEERCRED` 驗 uid，只接受 `start`/`commit`；含未授權 uid 與非法訊息拒絕測試）、`GET /v1/availability` 唯讀端點（含超過 60 分鐘 `stale` fail-closed 假時鐘測試）、固定錯誤碼（含 `upstream_error`、`unknown`）、Zen 手動標記 `llmgwctl availability-set` 與冷卻並行全清語意（以 `audit.seq > start_seq` 判定含 model scope；清除寫 `audit`；選項 A 定案；C-1、C-4、C-5、C-7）。
- [ ] 1.2 實作 `lgwd/policy.py` `_parse_subscription` 的 `enabled`（bool，預設 `true`）與未知鍵拒收及測試（停用時 checker 不探測亦不清冷卻，`/v1/availability` 回 `false` 與 `reason: "disabled"`；此版不影響 `resolve`／`list`）；並於 checker 設定檔 `/etc/llmgateway/checker.json` 實作每管 `probe_enabled` 開關（每輪重讀，關閉後不探測並標 `disabled` 或依 `manual` 標記）。
- [ ] 1.3 實作獨立 checker 骨架（外連目的地白名單、禁止轉址、子行程環境白名單、沿用 `lgwd/subproc.py` `killpg`）、將 systemd service／timer 單位檔放入 `deploy/units` 並納入 `deploy/install.sh` 與 `lgwctl/install.py`、單實例鎖、各管隔離及假時鐘測試（C-2、C-3）。
- [ ] 1.4 實作 Ollama 新舊 balance 與 Go（`/inference/go/v1/usage`）API adapter；沿用 OpenRouter adapter；資料不足 fail closed。
- [ ] 1.5 回歸既有 `usage-reporting`（同步套用 `specs/usage-reporting/spec.md` 主規格 delta）、`#390` 不消費 `/v1/availability` 邊界與 canary 測試（C-8）。

## 2. PR 2：第二批（agy probe、Claude 公司 probe、Claude 個人 probe；依存 PR 1）

- [ ] 2.1 實作 probe 統計紀錄（`availability_probe_stats`：次數與可取得之實際扣額，不含憑證與回應全文）及第一週回報查詢（`llmgwctl availability-report`）。
- [ ] 2.2 加入 agy 兩管 probe（已定案啟用）：以權限設定禁止工具（實機證實工具請求被拒或逾時）＋最短 prompt（`Reply OK.`）＋60 秒硬逾時（`killpg`）、禁重試執行；釐清 `-p` 守門合法可用路徑（不繞過守門）。
- [ ] 2.3 加入 Claude 公司與 Claude 個人 `claude -p` 短 request probe（`--bare --tools "" --no-session-persistence --max-budget-usd --max-turns 1`＋60 秒硬逾時與禁重試；`statusline` 路線移出本設計）。
- [ ] 2.4 模擬限流、認證、逾時、解析錯誤及各管隔離；測每日輪數（192 次／日）、扣額統計寫入／彙總與憑證 canary（C-3、C-5、C-6）。
- [ ] 2.5 本人單次授權建立專用帳號／0700 HOME、安裝並以互動式 `agy` 登入（並實機確認 systemd 下能取得登入，只看 probe 結果不讀登入檔）及放置 `keys.env` 後，驗證 agy 兩管與 Claude 各管、錯誤碼、登入過期通知與撤銷；AI 不讀登入檔。

## 3. PR 3：選配 Codex（依存 PR 1，預設關閉）

- [ ] 3.1 預設關閉；僅於本人單次授權獨立執行 `codex login --device-auth` 後才啟用，驗證 `app-server` `account/rateLimits/read` schema；不能取時 false，短 request fallback 須先滿足最短 prompt／超時與 probe 上限。
- [ ] 3.2 執行 `openspec validate usage-query --strict`，完成 fake adapter／競態／憑證 canary 測試與部署回退文件。
