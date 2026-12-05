# tasks：客戶端自動切換（LLMGateway#390）

A-n 是驗收契約；PR-0 為本設計。各步合併到 main 均須保持既有行為可用，不依賴後續 PR 才修復。

## PR-0：設計

- [ ] 0.1 四份文件完成並通過 `openspec validate auto-switch --strict`。

## PR-1：lgw 分類與冷卻登記

單獨合併只增加可選能力，不改既有 Gateway 或呼叫端行為。

- [ ] 1.1 擴充既有分類：agy、scope、保守預設時間與可注入 max_ahead；保留既有相容性。
- [ ] 1.2 實作供 PR-2 使用的盡力登記與 process 節流；使用現有 `Client.cooldown`，不新增 signal 參數。失敗不快取、不送錯誤原文。
- [ ] 1.3 A-1：agy 模型限額與 subscription exhausted 分類及既有 agent 回歸；unknown/normal 不登記。
- [ ] 1.4 A-2：解析時刻受注入上限截斷；預設 24 小時、無解析值一小時，過去時間不送。政策上限低於 120 秒、時鐘偏差、400 until_out_of_range、舊版不支援及傳輸錯誤均回報登記失敗。
- [ ] 1.5 A-3：transient 請求 model now+120 秒；已有更長 model 或整把冷卻仍生效。
- [ ] 1.6 A-4：相同 key 窗口內節流、TTL 後重送；交錯 model/subscription 均發送，失敗不快取，併發檢查。
- [ ] 1.7 #390 scope 欄位先於 #389 5.1 signal 欄位；請 #389 作者同步依存並 rebase，後者才擴充 cooldown signal，agy_quota 擬映射 other_quota_signal。

## PR-2：open_with_fallback（依 PR-1）

單獨合併提供選用 API，不改現有呼叫路徑；不改 lgwd 或 resolve HTTP。

- [ ] 2.1 實作 design 的 OpenFailed、OpenResult、handle、結果和停止條件。
- [ ] 2.2 A-5：第一把失敗、登記並帶整把 exclude、第二把成功；原始 exclude 與明確 exclude_family 保留。
- [ ] 2.3 A-6：409 透傳 until/skipped 並停止；400、401、403、404、503 各自停止不登記、不重試；傳輸或其他服務失敗為 unreachable。
- [ ] 2.4 A-7：max_attempts、重選已試 subscription 均停止；unknown 和其他例外不登記，仍以整把 exclude 續試。
- [ ] 2.5 A-8：model scope 失敗本輪排除整把；成功登記後下一次獨立 resolve 依既有 Gateway 模型冷卻行為選格。
- [ ] 2.6 A-9：cooldown POST 400、其他拒絕、舊版及傳輸錯誤仍本地排除續試；不降級成整把登記。
- [ ] 2.7 A-10：canary 覆蓋 OpenFailed str/repr、格式化 traceback、log、結果與 handle；非 OpenFailed 例外不可洩漏；opener 輸出遵守不含秘密的契約。

## PR-3：MLP 轉單內容（依 PR-2；經 PMO 轉交）

單獨合併僅提供轉單內容，不改運行行為；追蹤交接與落地，不把轉單當作已實作。

- [ ] 3.1 提議 sidecar 使用 opener 與 fallback，避免預設 exclude_family；回報安全摘要、until。
- [ ] 3.2 #634：sidecar／Atelier 依 repo 能見度帶 data；harness 查證換模型後任務脈絡並保留簡報。
- [ ] 3.3 查證 agy model 後綴來源，使用 Gateway model 原樣，協調 review_eligible_models 與 rev 鏈一致。
- [ ] 3.4 提議另立 Gateway 後續 issue，包含 design 後續需求與 #389 資料流協調；遵守工單層級與核准規則。
