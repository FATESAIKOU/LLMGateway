# tasks：客戶端自動切換（LLMGateway#390）

A-n 是驗收契約；PR-0 為本設計。各步合併到 main 均須保持既有行為可用，不依賴後續 PR 才修復。

## PR-0：設計

- [x] 0.1 四份文件完成並通過 `openspec validate auto-switch --strict`。

## PR-1：lgw 分類與冷卻登記

agy 的 `classify` 結果會改變（`lgw/signals.py` `RULES` 中通用 transient 規則→`exhausted`），PR-1 的 repo 內完成條件只含 lgw 內可執行的測試；外部前置閘門已通過：MLP 側（w3 PM，12-05 唯讀讀 sidecar 原始碼）確認 sidecar 不呼叫也不依賴 `lgw.signals.classify`，且 PR-1 只動 `lgw`、不改 `lgwd` 輸出形狀；PR-1 於 #395 合併；不改既有 Gateway 行為。

- [x] 1.1 擴充既有分類：agy、`Classification.scope`（具預設值，由 `classify` 填入）、保守預設時間與可注入 max_ahead；保留既有建構相容，`Signal` 暫不動。
- [x] 1.2 實作供 PR-2 使用的盡力登記與 process 節流；使用現有 `Client.cooldown`，cooldown 登記 v1 不傳 signal。失敗不快取、不送錯誤原文。
- [x] 1.3 A-1：agy 模型限額與 subscription exhausted 分類及既有 agent 回歸；unknown/normal 不登記（PR-1 repo 內完成條件只含 lgw 內可執行的測試；sidecar 對 agy 429／額度文字 `classify` 輸出變更之同步驗證列為 PR-1 合併前的外部前置閘門，不屬 PR-1 repo 內完成條件）。
- [x] 1.4 A-2：解析時刻受注入上限截斷；預設 24 小時、無解析值一小時；過去時刻或無效字串與無解析值同一路徑（請求 now+1 小時），A-2 加測過去時刻與無效字串各一例。政策上限低於 120 秒、時鐘偏差、400 until_out_of_range、舊版不支援及傳輸錯誤均回報登記失敗。
- [x] 1.5 A-3：transient 請求 model now+120 秒；已有更長 model 或整把冷卻仍生效。
- [x] 1.6 A-4：相同 key 窗口內節流、TTL 後重送；交錯 model/subscription 均發送，失敗不快取，併發檢查。
- [x] 1.7 #390 v1 與 #389（usage-query v3）無依存：不修改 `Signal`、cooldown 登記 v1 不傳 signal；#389 v3 輸出面日後可作為後續 change 的 `AvailabilitySource` 資料來源。

## PR-2：open_with_fallback（依 PR-1）

單獨合併提供選用 API，不改現有呼叫路徑；不改 lgwd 或 resolve HTTP。

- [x] 2.1 實作 design 的 OpenFailed、OpenResult、`Handle`（拒絕序列化＋repr／str 遮蔽）、結果（`trail` 每筆含 `at`，無 log 呼叫）、`throttler=`／`now_fn`／`exclude` 入口驗證，以及包含 `opener_invalid` 的停止條件。
- [x] 2.2 A-5：第一把失敗、登記並帶整把 exclude、第二把成功；原始 exclude 與明確 exclude_family 保留。
- [x] 2.3 A-6：409 透傳 until/skipped、以 `gateway_error` 保留符合 `^[a-z_]{1,40}$` 的原始安全碼並停止；分別驗證 cooling（舊版 Gateway 的判讀保留，引用 `openspec/specs/registry-errors/spec.md:91-99`；新版情境改由 `skipped` 中的 `subscription_cooling` 驗證；註記 `lgwd/registry.py:377` 仍回 409 cooling 與主規格不符屬既有問題、不在本 change 修，A-6 不得依賴它）、no_candidate、not_deployed 均保留而頂層為 exhausted_chain；resolve（`GET /v1/resolve`）回應的 400（政策拒絕）、401、403、404 各自停止（`policy_rejected`）不登記、不重試；503、傳輸或其他服務失敗為 `unreachable` 並停止。
- [x] 2.4 A-7：max_attempts、重選已試 subscription 均停止；只捕捉 `Exception`（`BaseException` 直接往外拋），函式內不 re-raise、不鏈接例外，unknown（含 `classify`／`register` 拋出例外）只留例外類別名稱（不含 str）且不登記，仍以整把 exclude 續試。
- [x] 2.5 A-8：登記冷卻的 model 一律取 resolve 回傳的選中格 model（Gateway 原樣 id），不用 opener 或 caller 的值；`meta` 無 `model`（或非非空字串）視為拿不到 model，scope=model 時不登記、本輪排除整把並記錄；model scope 失敗本輪排除整把；成功登記後下一次獨立 resolve 依既有 Gateway 模型冷卻行為選格；加測 opener 使用後綴 id 時登記仍用選中格 model。
- [x] 2.6 A-9：cooldown 登記（`POST /v1/subscriptions/{id}/cooldown`）回應的 400（例如 `until_out_of_range`）、其他拒絕、舊版及傳輸錯誤→不登記、本輪仍本地排除並繼續；不降級成整把登記。
- [x] 2.7 A-10：canary 覆蓋 OpenFailed str/repr、格式化 traceback、log、結果與 handle；非 OpenFailed 例外不可洩漏；opener 輸出遵守不含秘密的契約；加測 `KeyboardInterrupt` 直接往外拋與 `TypeError` 轉為 unknown（僅留類別名稱、無 str／canary 外洩）各一例。
- [x] 2.8 A-11：以 in-process lgwd＋出廠 policy（`policy/default.json`）＋兩格（codex→ollama）role 表（因出廠 `impl` 第一格為免費 zen，codex 格走不到；與 `codex-subscription` C-11a／b 同一套出廠政策）整合，預先登記 codex（chatgpt-personal）整把冷卻，同角色下一管符合權限與隱私等選格條件：第一次 resolve 的 skipped 含 subscription_cooling，opener 恰呼叫一次且只開下一管；無下一管時 409 停止且 opener 不呼叫；下一管授權拒絕 403 時停止並回 policy_rejected，opener 不呼叫。（對真實 lgwd 的人工驗收另列歸 PMO 授權流程，不進 PR-2 完成條件。）

## PR-3：MLP 轉單內容（依 PR-2；經 PMO 轉交）

僅文件，不改程式；追蹤交接與落地，不把轉單當作已實作。

- [ ] 3.1 提議 sidecar 使用 opener 與 fallback，避免預設 exclude_family；回報安全摘要、until（PR-1 合併前外部前置閘門已完成：MLP 側 w3 PM 於 12-05 確認 sidecar 不呼叫也不依賴 `lgw.signals.classify`，PR-1 已於 #395 合併；PR-3 轉單內容仍待）。
- [ ] 3.2 #634：sidecar／Atelier 依 repo 能見度帶 data；harness 查證換模型後任務脈絡並保留簡報。
- [ ] 3.3 查證 agy model 後綴來源，使用 Gateway model 原樣，協調 review_eligible_models 與 rev 鏈一致；並記錄真實 lgwd 人工驗收（歸 PMO 授權流程，非 PR-2 完成條件）。
- [ ] 3.4 提議另立 Gateway 後續 issue，包含 design 後續需求與 #389 v3 輸出面作為後續 `AvailabilitySource` 資料來源的協調；遵守工單層級與核准規則。
