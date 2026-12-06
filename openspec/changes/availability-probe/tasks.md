## PR-A1：socket 協定修訂（可單獨合併；以批 1 為基底）
- [ ] 1. 先寫 C-6、C-7、C-8、C-13 的紅測試：重播、探測期間登記冷卻（整管／model／同秒）、舊 checker 不帶 probed_at 逐值相等、Zen 手動 vs 探測競態、probed_at 越界、manual／special 帶 probed_at。
- [ ] 2. `lgwd/availability_socket.py`：commit 選用 `probed_at`（驗證、checked_at 取值、冷卻清除判斷、單調性檢查回 `stale_seq`）；刪除 Zen 非 manual commit 拒絕特例；批 1 讀取端 Zen 豁免改依 `source == 'manual'`；更新 `docs`／既有 socket 測試。無 schema migration、無新權限、無新持久狀態。
- [ ] 3. 本設計文件隨 PR-A1 入庫；`openspec validate availability-probe --strict`；核對混版與回滾（C-13）。

## PR-A2：lgw-probe、API、抽取、checker 提交（依賴 PR-A1）
- [ ] 4. 實作 `llmgwctl probe-keys sync`（C-11）與測試（暫存檔、假 keys.env；canary 驗證非白名單鍵不外流、值不進輸出）；`llmgateway-availability.service` 加 `ExecStartPre=-+`（C-12）。
- [ ] 5. 建立 lgw-probe、ollama／Zen API 方法與假上游／假時鐘測試，包含固定碼、隔離、env: 缺值→no_cred 及無登入掃描。
- [ ] 6. checker 讀交接檔（六欄、probed_at 在 1 小時內，C-5）與 API 管提交：每筆 start→commit 帶 probed_at；`stale_seq`／對舊 daemon 的 `invalid_request` 只跳過不重送；no_cred／bad_ref／環境故障依 C-4 不提交。無有效檔不影響 API 管。更新 CLI 和 checker 文件，執行相關測試。

## PR-B：CLI unit、claude 容器與操作文件（依賴 PR-A2；待 w3 驗證清單）
- [ ] 7. 待 w3 確認容器形狀後實作 CLI wrapper（codex、agy、claude 三容器、主機端 flock、claude 用 `--env-file`、輸出 probed_at 欄）、service／timer（含 `ExecStartPre=-+`）、原子交接，補齊 host-specific drop-in 占位（含 `LLMGW_PROBE_CLI_GROUP`）及 key 名檢查。
- [ ] 8. 實機驗證清單：claude 最短命令與旗標、token 被接受且不寫持久檔、auth／rate_limit 辨識、`-+` 與沙箱共存、agy token 原地刷新、鎖與 worker 刷新競態。
- [ ] 9. 測試登入不被探測碼改寫、假 CLI 刷新範圍、權限、損壞檔、超時、安裝／升降版與停用。
- [ ] 10. `openspec validate availability-probe --strict`，依 availability-binary 規格封存順序重新驗證；每個 PR 獨立安全合併。
