## 前置與 PR-A：抽取、指令、API、checker 交接讀取
- [ ] 1. 以批 1 合併結果為基底；就 C-6～C-8 的現有契約衝突取得裁定，未解決的提交路徑保持禁用。
- [ ] 2. 實作 `llmgwctl probe-keys sync`（C-11）與測試（暫存檔、假 keys.env；canary 驗證非白名單鍵不外流、值不進輸出）；`llmgateway-availability.service` 加 `ExecStartPre=-+`（C-12）。
- [ ] 3. 建立 lgw-probe、ollama／Zen API 方法與假上游／假時鐘測試，包含固定碼、隔離、env: 缺值→no_cred 及無登入掃描。
- [ ] 4. 實作交接檔嚴格驗證（四個 CLI id）與安全跳過；安全提交協定獲核准後才實作並測試並行冷卻、原始時間、重播。no_cred／bad_ref／環境故障依 C-4 不提交。無有效檔不影響 API 管。
- [ ] 5. Zen 僅在 socket 和 manual 優先語意獲核准後提交；其餘 PR-A 可獨立部署，既有功能不變。更新 CLI 和 checker 文件，執行相關測試。

## PR-B：CLI unit、claude 容器與操作文件
- [ ] 6. 待 w3 確認容器形狀後實作 CLI wrapper（codex、agy、claude 三容器、主機端 flock、claude 用 `--env-file`）、service／timer（含 `ExecStartPre=-+`）、原子交接，補齊 host-specific drop-in 占位（含 `LLMGW_PROBE_CLI_GROUP`）及 key 名檢查。
- [ ] 7. 實機驗證清單：claude 最短命令與旗標、token 被接受且不寫持久檔、auth／rate_limit 辨識、`-+` 與沙箱共存、agy token 原地刷新、鎖與 worker 刷新競態。
- [ ] 8. 測試登入不被探測碼改寫、假 CLI 刷新範圍、權限、損壞檔、超時、安裝／升降版與停用。除非 C-6～C-8 已解決，unit 不啟用且不提交交接結果。
- [ ] 9. `openspec validate availability-probe --strict`，依 availability-binary 規格封存順序重新驗證；每個 PR 獨立安全合併。
