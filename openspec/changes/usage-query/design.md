## 決定與證據（2026-12-05）

標記：**已驗**為讀本 repo；**官方文件**為當日 curl 原始 HTML；**推論**為設計判斷，並非實帳驗證。未讀憑證、未打真實帳號。以下官方來源當日 curl 開啟： [agy headless](https://antigravity.google/docs/cli/headless/)、[agy 條款](https://antigravity.google/terms/)、[Ollama balance](https://docs.ollama.com/api/balance)、[Go](https://opencode.ai/docs/go/)、[Codex app-server](https://developers.openai.com/codex/app-server/)、[Claude statusline](https://code.claude.com/docs/en/statusline)。**已驗**：repo `docs/research/quota-signals.md`、`docs/research/usage-data-sources.md`、`lgwd/usage_*.py`、`lgwd/policy.py`、`lgwd/registry.py`；當日未實打。來源頁未明說不計費時不得宣稱保證零成本。

### 輸出與寫入

`GET /v1/availability` 回 `{"schema":1,"items":[{"id":"…","available":false,"checked_at":null,"source":"probe","reason":"not_checked"}]}`。id 為政策訂閱 id；agy 另以兩個明確管 id（`antigravity-gemini`、`antigravity-claude-oss`）表示；不彙總其他模型。`checked_at` 為最後一次嘗試的 UTC RFC3339，未曾檢查為 null；`source` 為配置的 `api`、`probe`，Zen 為必要例外 `manual`。可選 `reason` 僅固定碼，`cooldown_until` 僅非 Zen 且已知時回 UTC 時間。初始、停用、認證、網路、逾時、解析不確定均 false，分別給 `not_checked`、`disabled`、`auth`、`network`、`timeout`、`parse`；限流為 `rate_limit`，成功無 reason。**推論**：fail closed 防止舊的 true 偽裝為新鮮；布林是最近觀察的保守判斷，不保證下一次模型呼叫成功。Zen 本人手動標記後 checked_at 是手動寫入時間，不推斷是否過期；無標記 false。reason 與 manual 是處理失敗和 Zen 不探測的必要例外。

**checker 獨立行程邊界（已定案）**：checker 是**獨立的 systemd service／timer 行程**（以專用低權限服務帳號 `llmgw-checker` 執行），**不跑在 `lgwd` 行程內**。所有新增的外部 HTTP（如 Go）與本機 CLI 子行程（Claude、agy、Codex）皆由 checker 行程發出，`lgwd` 行程本身的外連範圍仍嚴格維持 `openspec/specs/usage-reporting/spec.md:456-458`（僅 `ollama.com` 與 `openrouter.ai`），`:581-582` 的出廠 `unavailable` 分類亦維持不變；此範圍說明已透過 `specs/usage-reporting/spec.md` 的 `MODIFIED Requirements` 明確限定「僅限 `lgwd` 行程；獨立的 availability checker 行程不受此限」。

快照與單調序號存在 **`lgwd` 既有 SQLite DB（`Store`）的新表**（例如 `availability_snapshots`），並採用 **checker 經由僅本機、具系統帳號權限的內部寫入介面（由 `lgwd` 執行交易）**，而非由 checker 直接開啟同一個 SQLite 檔，以避免跨行程寫鎖競爭並避免將主 DB 寫權限開放給 checker 帳號。`lgwd/registry.py` 的 `register_cooldown` 已在 `Store.txn()`（`BEGIN IMMEDIATE`）內更新 `cooldowns` 並寫入單調遞增 `seq`。checker 開始檢查某管前先向 `lgwd` 取得當下單調序號 `start_seq`（與 `register_cooldown` 共用同一 SQLite 序號／交易來源）；檢查完成提交時，`lgwd` 在同一 `BEGIN IMMEDIATE` 交易內比對該管最近一次冷卻登記序號：僅當 `cooldown_seq <= start_seq` 時原子更新快照並清除該管冷卻；若檢查開始後已有較新登記（`cooldown_seq > start_seq`），則保留新冷卻，且當次結果不得覆寫新限流導致的 false。其他管和模型的冷卻不動；無法安全映射至管的冷卻不清。Zen 不送 cooldown，手動標記 true 不清其他既有冷卻。現有登記權限與 API 契約不擴大。持久化快照與登記的交易需跨重啟一致，避免舊結果覆蓋；敏感資料不落地。

**冷卻歸零語意（已定案：選項 A 全清）**：
- **定案方案（選項 A）**：成功變 true 時，原子清掉該管所有在該次檢查開始時或更早登記的手動與限流冷卻（`cooldown_seq <= start_seq`），包括尚未到期者；原因是新成功證據比舊估計可靠，且零改動既有冷卻契約與 `cooldowns` schema。
- **長維護停用機制（每管 `enabled` 開關）**：已查 repo 現有 `lgwd/policy.py`（`SubscriptionPolicy` 僅含 `priority`、`agents`、`models`、`privacy`，而既有 `policy.usage.<id>.enabled` 僅控制 `/v1/usage`）與 `llmgwctl` 均尚無「停用整個訂閱管」的旋鈕；因此在 PR 1 實作「每管 `enabled` 開關」（`policy` `subscriptions.<id>.enabled`，預設 `true`，並納入 `llmgwctl` policy 預檢）。若需長期維護或凍結某管（例如 7 天維護），必須將該管設為 `enabled: false` 停用該管；停用後 checker 不探測、`/v1/availability` 回 `available: false` 與 `reason: "disabled"`，不會因自動化探測成功而誤清人工維護狀態。
- **未採納**：選項 B（只清「限流自動登記」冷卻並保留手動長冷卻；因須在 `cooldowns`／稽核表新增來源標記並改動冷卻登記契約與 `llmgwctl`／呼叫端而未採納）。

**`/v1/usage` 與 `/v1/availability` 職責邊界**：`GET /v1/usage` 維持既有契約不變，來源是 `lgwd` 內建探測（僅 `ollama.com` 與 `openrouter.ai`）；`GET /v1/availability` 為新增唯讀快照，來源是獨立 checker 行程。兩者目前對 Ollama 與 OpenRouter 會各自查詢而並存重複；v1 先保持兩條獨立並存以免影響既有呼叫者，之後視實際需求再評估收斂（例如由 checker 複用 `lgwd` 的既有探測結果或快取以減少重複請求）。

### 分批順序與排程／adapter

**分批實作順序（已定案）**：
1. **第一批（PR 1）**：Ollama（balance API）＋ Go（`/inference/go/v1/usage`）＋ OpenRouter（沿用既有 adapter）＋ 輸出面（`GET /v1/availability`、checker 骨架、獨立 systemd service／timer、SQLite 快照表與單調序號交易、每管 `enabled` 開關、Zen 手動標記、冷卻選項 A 全清）。
2. **第二批（PR 2，依存 PR 1）**：agy probe（`antigravity-gemini`、`antigravity-claude-oss` 兩管，已定案啟用）＋ Claude 公司 probe ＋ Claude 個人（statusline／probe）；包含每管獨立一鍵關閉 probe 開關與 probe 次數／扣額統計紀錄。
3. **選配（PR 3，依存 PR 1）**：Codex（`chatgpt-personal`），**預設關閉**，僅於本人在 Gateway 主機完成 `codex login` 後才啟用，未做則保持關閉。

systemd timer `OnUnitActiveSec=30min`，啟動時立即一次；服務單實例及跨手動觸發鎖，錯過不補跑。每管獨立例外／逾時，不阻塞其他管；請求路徑僅讀快照。API 最多一次、10 秒超時；probe 每管最多一次、60 秒硬逾時，無 retry，禁止工具、網路工具與重試；短提示 `Reply OK.`，僅成功且有有效完成回應才 true。模型以部署設定指定各管目前支援、非 orchestrator 的最便宜小模型；實機確認模型 ID 及能否設輸出上限，預設最多 16 output tokens；若 CLI 無可證實的硬輸出 token 上限旗標，則以**最短 prompt（`Reply OK.`）＋ 60 秒硬逾時、無 retry、禁工具**執行（不用提示文字冒充強制上限）。每管保留**獨立的一鍵關閉 probe 開關**（`probe_enabled: false`）：關閉後 checker 不再對該管發送 probe，預設標為 `available: false`、`reason: "disabled"`（若同時切為手動標記則 `source: "manual"` 由本人標記可用性）。每輪最多 Claude 公司一次及 agy 兩次，48 輪／日，即各 48 次、合計 144 次；Codex fallback 如啟用再加 48 次。輸入、思考及供應商內部重試可能超出預期，依供應商計費觀測和本人額度隨時可一鍵關閉單管 probe。

**probe 次數與實際扣額統計紀錄（第一週回報用）**：
- **記錄位置**：透過同一受限本機寫入介面寫入 `lgwd` 既有 SQLite DB 的獨立統計表 `availability_probe_stats`（checker 不直接開啟 SQLite 檔）。
- **記錄格式（不含憑證、prompt 與回應全文）**：每筆含 `id`（自增鍵）、`ts`（UTC RFC3339）、`subscription_id`（管 id）、`outcome`（`ok` / `auth` / `network` / `timeout` / `rate_limit` / `parse`）、`attempt_count`（整數，正常為 `1`）、`input_tokens`（整數或 `null`）、`output_tokens`（整數或 `null`）、`cost_usd`（浮點數或 `null`，僅當 CLI 輸出明確可取得實際扣額時填入，否則 `null`）。禁止將 stdout／stderr 原文或憑證寫入任何欄位。
- **取出回報方式**：執行 `llmgwctl availability-report --since <UTC_RFC3339>`（唯讀彙總 `availability_probe_stats`），依 `subscription_id` 與日期輸出 probe 總次數、成功／各錯誤碼次數、可取得之總 token 與總扣額摘要，供第一週回報。

| 管 | 分批 | 方法／每 30 分鐘成本與風險 |
|---|---|---|
| Ollama | 第一批 | 官方文件 balance Bearer 查 included、purchased 與 legacy；推論查詢無模型 token，未找到零費用保證。正餘額不保證模型可用；有已知窗口耗盡則 false；欄位不足 false。 |
| Go | 第一批 | 官方文件列 usage API；**已驗** v2 設計路徑 `/inference/go/v1/usage`，實際欄位與權限待測，無法判斷 false；推論不耗模型 token，收費未證實。 |
| OpenRouter | 第一批 | **已驗**既有 adapter 查 key 的免費模型額度；推論不耗模型 token，免費額度不代表所有模型可用。沿用既有模型範圍，空或不明 false。 |
| Claude 個人 | 第二批 | 官方文件 statusline 在 session 首次 API 回應後才有 rate_limits；**推論**以 setup-token 啟動 CLI 取得可能消耗模型額度，不能當免耗 API；setup-token 是否帶此欄位待實測，缺欄位 false。每輪一次 CLI，適用相同 probe 上限與一鍵關閉開關。 |
| Claude 公司 | 第二批 | 官方 statusline 未承諾 Team／Enterprise 同欄位；原版 CLI 短 request，setup-token 授權及組織政策待本人實機驗證。每輪最多一次、記錄實際次數與可取得之扣額。 |
| agy Gemini、Claude／OSS | 第二批 | **已定案啟用**（本人已知情條款風險；保留一鍵關閉開關）。各一個原版 CLI 短 request；兩管分別代表所選模型，不保證桶內所有模型。**推論** Gemini 模型共用 Gemini 桶、Claude／OSS 共用另一桶，實際分桶及扣額倍數未驗；各 48 次／日，以最短 prompt＋超時執行並記錄每次次數與可取得扣額。 |
| Codex 選配 | 選配（預設關） | 官方文件 `account/rateLimits/read`；僅於本人執行 `codex login` 後才啟用，未登入保持關閉。Gateway 獨立登入 app-server，取不到則 false；短 request fallback 須滿足最短 prompt／超時上限。 |
| Zen | 第一批 | 不探測；本人手動標記布林，無冷卻；零 checker 模型 request，並非即時保證。 |

### agy 與條款／安全邊界

官方 headless 文件載 `agy -p`、`--model`、JSON 與 `--print-timeout`；預設無時間上限。**已驗**任務指出現有守門擋 `-p`，本 repo 未找到可驗證其實作；不得繞過守門，實作 PR 2 時須先釐清適用範圍並取得合法可用路徑。文件未證明 token 硬上限，改採最短 prompt（`Reply OK.`）＋ 60 秒硬逾時、禁工具與無重試，並於第一週回報實際次數與可取得之扣額。

官方條款 §6 涉及抽取認證 token 與共用／彙整配額的限制；本人已知情條款風險並定案啟用 agy probe，由本人登入原版 CLI 並由它使用自身 session（不抽取、不轉發、不共享登入、不擴大配額用途）。禁止記錄 stdout／stderr 原文與憑證。登入過期以固定 `auth` 碼 false，通知管理者僅 id、原因碼及時間，不含輸出；本人重新登入，撤銷則停 timer、原版登出並在帳號安全頁撤銷授權，依本機政策清除 session。

### 主機步驟（本人）

以下為本人在 Gateway 主機操作的短清單，一步一個指令（指令不含任何憑證值，只含路徑與檔名；AI 不讀、不複製登入檔與憑證檔）：

1. **本人單次授權** — 建立專用低權限服務帳號與 `0700` HOME：
   ```bash
   sudo useradd --system --home-dir /var/lib/llmgateway-checker --create-home --shell /usr/sbin/nologin llmgw-checker && sudo chmod 0700 /var/lib/llmgateway-checker
   ```
2. **本人單次授權** — 依官方目前安裝說明安裝原版 `agy` CLI 後核對版本：
   ```bash
   sudo -u llmgw-checker env HOME=/var/lib/llmgateway-checker agy --version
   ```
3. **本人單次授權** — 由本人以專用帳號與專用 HOME 互動登入 `agy`（AI 不碰登入檔，登入後確認登入目錄 `0700`、登入檔 `0600`）：
   ```bash
   sudo -u llmgw-checker env HOME=/var/lib/llmgateway-checker agy login
   ```
4. **本人單次授權** — 放置 Ollama、Go、OpenRouter API key 及 Claude 個人／公司 `setup-token` 至受限環境檔（權限 `0640` `root:llmgw-checker`；Zen 不需 key）：
   ```bash
   sudo install -o root -g llmgw-checker -m 0640 /dev/null /etc/llmgateway/checker-keys.env && sudoedit /etc/llmgateway/checker-keys.env
   ```
5. **本人單次授權** — （選配：僅要啟用 `chatgpt-personal` 時執行，不做則維持預設關閉）以獨立 `0700` `CODEX_HOME` 執行 `codex login`：
   ```bash
   sudo -u llmgw-checker env HOME=/var/lib/llmgateway-checker CODEX_HOME=/var/lib/llmgateway-checker/.codex-gateway codex login
   ```
6. **本人單次授權** — 啟用並啟動 `availability` checker systemd timer（建議先以假 adapter 測試通過再啟用）：
   ```bash
   sudo systemctl enable --now llmgateway-availability.timer
   ```
7. **本人單次授權** — 驗證服務、唯讀端點固定碼、不重疊及第一週統計報表指令：
   ```bash
   sudo systemctl status llmgateway-availability.timer llmgateway-availability.service && curl -sS http://127.0.0.1:8480/v1/availability
   ```
8. **本人單次授權** — 回退（停用 timer／service，保留既有 `/v1/usage` 與 `#390`，再視需要撤銷登入授權與清除 `/etc/llmgateway/checker-keys.env`）：
   ```bash
   sudo systemctl disable --now llmgateway-availability.timer llmgateway-availability.service
   ```

### 實作契約與驗證

C-1 二值快照、未檢查／停用 false、Zen manual；C-2 每 30 分鐘且不重疊；C-3 API／probe 時間及隔離；C-4 true 清除舊冷卻（選項 A 全清）但保護新登記；C-5 固定原因、憑證與上游原文不進輸出、log 或 probe 統計；C-6 probe 次數、最短 prompt＋超時（或硬上限）、每管獨立一鍵關閉與統計紀錄；C-7 讀取不觸發 I/O；C-8 #390 v1 不消費此端點。對應可執行情境見 spec。舊 v2 四態、桶彙總、七個 freshness 欄位及目錄憑證抽象均刪除；保留必要來源、時間、錯誤碼與管 id。既有 `usage-reporting` 獨立維持原契約，僅透過 delta 明確限定外連限制適用於 `lgwd` 行程。
