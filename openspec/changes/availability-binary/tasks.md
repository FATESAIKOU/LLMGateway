## 一個可獨立合併的批 1 PR
- [x] 1. 先依 C-1～C-8 寫假時鐘及 socket／CLI 契約測試，覆蓋窗口邊界、舊列、Zen、不輸出的管及失敗路徑。
- [x] 2. 明確改寫 `tests/test_availability.py:37,49,54,63`、`tests/test_availability_socket.py:89-96`、`tests/test_availability_checker.py:349,407`；checker 停用／壞檔斷言 socket 無呼叫；沿用既有 resolve 測試確認路由不變。覆蓋 C-2 的過期 false（無 until 24h 內／超過、until 未到／已過、整管冷卻）、stale true＋snapshot until，以及 C-3 有效 true＋整管冷卻（有／過期／僅模型冷卻）。
- [x] 3. 同一 PR 實作讀取投影（含 `STALE_FALSE_MAX_AGE` 常數）、出廠政策兩管（openrouter、opencode-go）標記與 checker 停止特殊提交；保留 socket 舊協定與 availability-set。
- [x] 4. 移除 checker 端 `_handle_special`、`SocketClient.commit_special` 與壞檔提交迴圈；socket special 接受路徑至少保留一個 release，之後另案規劃移除。
- [x] 5. 上線文件要求將隱藏管 checker.json 的 `probe_enabled` 設 false（尤其 opencode-go，否則仍探測並可能清冷卻；隱藏管需同時改政策與 checker.json）；更新文件明說 `source=cooldown` 的 true 不等於已驗證、過期 false 的 24 小時上限、Zen 手動例外和回滾後 not_checked／stale／disabled 可能重新出現。
- [x] 6. 更新 `lgwctl availability` 文件和受影響測試，說明自訂政策合併、stale 樂觀推算、欄位／成員變更及回滾；不實作新探測。
- [ ] 7. 盤點 PMO、lgw-registry-sync、Mac 腳本與其他外部呼叫方對完整 id 集合及 metadata 的依賴。確認服務使用的 `LGWD_POLICY`：有覆寫時先備份並把存在的 openrouter／opencode-go（及自訂加入的 groq／claude-company）availability_enabled 設 false，再執行政策 dry-run；預設政策僅修改 openrouter／opencode-go。升級後以 `llmgwctl availability` 核對輸出成員與 checker 設定；dry-run 只驗政策合法，不能證明預期成員。執行與權限依既有部署流程。
- [x] 8. 執行相關測試及 `openspec validate availability-binary --strict`；核對同時升級／混版及回滾案例。PR 整體合併才具備二元輸出，部署前交本人核准其餘對外變更。
- [ ] 9. 封存順序：本 change 的 MODIFIED 以 usage-query 基底為前提，須先封存 `usage-query`（建立 `openspec/specs/usage-query` 基底），再封存 availability-binary，並重新驗證。
