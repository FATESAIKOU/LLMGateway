## 決定與證據（2026-12-05）

標記：**已驗**為讀本 repo；**官方文件**為當日 curl 原始 HTML；**推論**為設計判斷，並非實帳驗證。未讀憑證、未打真實帳號。以下官方來源當日 curl 開啟： [agy headless](https://antigravity.google/docs/cli/headless/)、[agy 條款](https://antigravity.google/terms/)、[Ollama balance](https://docs.ollama.com/api/balance)、[Go](https://opencode.ai/docs/go/)、[Codex app-server](https://developers.openai.com/codex/app-server/)、[Claude statusline](https://code.claude.com/docs/en/statusline)。**已驗**：repo `docs/research/quota-signals.md`、`docs/research/usage-data-sources.md`、`lgwd/usage_*.py`；當日未實打。來源頁未明說不計費時不得宣稱保證零成本。

### 輸出與寫入

`GET /v1/availability` 回 `{"schema":1,"items":[{"id":"…","available":false,"checked_at":null,"source":"probe","reason":"not_checked"}]}`。id 為政策訂閱 id；agy 另以兩個明確管 id 表示；不彙總其他模型。`checked_at` 為最後一次嘗試的 UTC RFC3339，未曾檢查為 null；`source` 為配置的 `api`、`probe`，Zen 為必要例外 `manual`。可選 `reason` 僅固定碼，`cooldown_until` 僅非 Zen 且已知時回 UTC 時間。初始、停用、認證、網路、逾時、解析不確定均 false，分別給 `not_checked`、`disabled`、`auth`、`network`、`timeout`、`parse`；限流為 `rate_limit`，成功無 reason。**推論**：fail closed 防止舊的 true 偽裝為新鮮；布林是最近觀察的保守判斷，不保證下一次模型呼叫成功。Zen 本人手動標記後 checked_at 是手動寫入時間，不推斷是否過期；無標記 false。reason 與 manual 是處理失敗和 Zen 不探測的必要例外。

checker 透過僅本機、具系統帳號權限的內部寫入介面，原子提交單管結果及清除冷卻。成功變 true 時清掉該管所有在該次檢查開始時或更早登記的手動／限流冷卻，包括尚未到期者；原因是新成功證據比舊估計可靠。以單調版本或交易序號比較，檢查開始後新登記的冷卻保留，且當次結果不得覆蓋新限流導致的 false。其他管和模型的冷卻不動；無法安全映射至管的冷卻不清。Zen 不送 cooldown，手動標記 true 不清其他既有冷卻。現有登記權限與 API 契約不擴大。持久化快照與登記的交易需跨重啟一致，避免舊結果覆蓋；敏感資料不落地。

### 排程與 adapter

systemd timer `OnUnitActiveSec=30min`，啟動時立即一次；服務單實例及跨手動觸發鎖，錯過不補跑。每管獨立例外／逾時，不阻塞其他管；請求路徑僅讀快照。API 最多一次、10 秒超時；probe 每管最多一次、60 秒硬逾時，無 retry，禁止工具、網路工具與重試；短提示 `Reply OK.`，僅成功且有有效完成回應才 true。模型以部署設定指定各管目前支援、非 orchestrator 的最便宜小模型；實機確認模型 ID 及能否設輸出上限，預設最多 16 output tokens；若 CLI 無可證實的硬上限則該 probe 禁用且 false，不用提示文字冒充強制上限。每輪最多 Claude 公司一次及 agy 兩次，48 輪／日，即各 48 次、合計 144 次；Codex fallback 如啟用再加 48 次。輸入、思考及供應商內部重試可能超出 16，無法保證總 token／費用上限；須確認 CLI 支援關閉重試與硬上限，否則不得啟用。依供應商計費觀測和本人額度設定停用，限額不可自行恢復。

| 管 | 方法／每 30 分鐘成本與風險 |
|---|---|
| Ollama | 官方文件 balance Bearer 查 included、purchased 與 legacy；推論查詢無模型 token，未找到零費用保證。正餘額不保證模型可用；有已知窗口耗盡則 false；欄位不足 false。 |
| Go | 官方文件列 usage API；**已驗** v2 設計路徑 `/inference/go/v1/usage`，實際欄位與權限待測，無法判斷 false；推論不耗模型 token，收費未證實。 |
| OpenRouter | **已驗**既有 adapter 查 key 的免費模型額度；推論不耗模型 token，免費額度不代表所有模型可用。沿用既有模型範圍，空或不明 false。 |
| Claude 個人 | 官方文件 statusline 在 session 首次 API 回應後才有 rate_limits；**推論**以 setup-token 啟動 CLI 取得可能消耗模型額度，不能當免耗 API；setup-token 是否帶此欄位待實測，缺欄位 false。每輪一次 CLI，適用相同 probe 上限與啟用條件。 |
| Claude 公司 | 官方 statusline 未承諾 Team／Enterprise 同欄位；原版 CLI 短 request，setup-token 授權及組織政策待本人確認。每輪最多一次、實際用量／費用未知。 |
| agy Gemini、Claude／OSS | 各一個原版 CLI 短 request；兩管分別代表所選模型，不保證桶內所有模型。**推論** Gemini 模型共用 Gemini 桶、Claude／OSS 共用另一桶，實際分桶及扣額倍數未驗；各 48 次／日，token／費用未知。 |
| Codex 選配 | 官方文件 `account/rateLimits/read`；Gateway 獨立登入 app-server，取不到則 false；本人另啟用並驗證上限後才可 fallback 短 request。查詢本身推論不耗模型 token，無零費用保證。 |
| Zen | 不探測；本人手動標記布林，無冷卻；零 checker 模型 request，並非即時保證。 |

### agy 與本人主機步驟

官方 headless 文件載 `agy -p`、`--model`、JSON 與 `--print-timeout`；預設無時間上限。**已驗**任務指出現有守門擋 `-p`，本 repo 未找到可驗證其實作；不得繞過守門，須先釐清適用範圍並取得合法可用路徑。文件未證明 token 硬上限，需以版本文件及受控測試驗證；不成立則禁用。官方 headless 提供非互動功能，但是否允許此 Gateway 定期用途及共用供給，文件未明確確認。

官方條款 §6 涉及抽取認證 token 與共用／彙整配額的限制；**推論**本人登入原版 CLI 並由它使用自身 session，與抽出 token 交第三方軟體不同，但不自動證明 Gateway 情境或其他人使用符合條款；不抽取、不轉發、不共享登入、不擴大配額用途，疑義由本人確認。禁止記錄 stdout/stderr 原文與憑證。登入過期以固定 `auth` 碼 false，通知管理者僅 id、原因碼及時間，不含輸出；本人重新登入，撤銷則停 timer、原版登出並在帳號安全頁撤銷授權，依本機政策清除 session。

1. **本人單次授權**：在 Gateway 建專用低權限服務帳號與專用 HOME（例如 `/var/lib/llmgateway-checker`，0700），依官方目前安裝說明安裝原版 agy，核對版本與來源；以同帳號同 HOME 互動登入。登入檔實際位置隨版本而定，由本人確認目錄 0700、檔案 0600；AI 不讀、不複製登入檔。安裝命令／登入命令依當前官方文件實機確認，不能假定 `agy auth login` 存在。
2. **本人單次授權**：選配以同一專用帳號獨立 `CODEX_HOME`（0700）執行 `codex login`，不複製其他主機 session。
3. **本人單次授權**：沿用既有受限 `keys.env` 放 Ollama、Go、OpenRouter API key 及 Claude 個人／公司 setup-token；Zen 只標記不需 checker key。檔案 root／服務帳號可讀、其他人不可讀；不放命令列或 log。實際命名沿現有設定，不新增共享 token。
4. **本人單次授權**：確認版本、模型與硬限制、條款及守門後啟用 timer；先用假 adapter 測試，再由本人執行各管一次並核對只顯示固定碼、預算和冷卻清除；觀察下一輪不重疊。
5. **本人單次授權**：回退時停 timer／service、撤銷授權與鑰匙；停用各 adapter，保留既有 usage 與 #390，確認 endpoint 顯示 false。登入與密鑰由本人處理。

### 實作契約與驗證

C-1 二值快照、未檢查 false、Zen manual；C-2 每 30 分鐘且不重疊；C-3 API／probe 時間及隔離；C-4 true 清除舊冷卻但保護新登記；C-5 固定原因、憑證與上游原文不進輸出或 log；C-6 probe 次數、硬輸出上限與無法限制時禁用；C-7 讀取不觸發 I/O；C-8 #390 v1 不消費此端點。對應可執行情境見 spec。舊 v2 四態、桶彙總、七個 freshness 欄位及目錄憑證抽象均刪除；保留必要來源、時間、錯誤碼與管 id。既有 usage-reporting 獨立維持原契約，避免改動需求未授權的既有呼叫者。
