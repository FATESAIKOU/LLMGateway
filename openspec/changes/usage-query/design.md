## 決定與證據（2026-12-05）

標記：**已驗**為讀本 repo；**官方文件**為當日 curl 原始 HTML；**推論**為設計判斷，並非實帳驗證。未讀憑證、未打真實帳號。以下官方來源當日 curl 開啟： [agy headless](https://antigravity.google/docs/cli/headless/)、[agy 條款](https://antigravity.google/terms/)、[Ollama balance](https://docs.ollama.com/api/balance)、[Go](https://opencode.ai/docs/go/)、[Codex app-server](https://developers.openai.com/codex/app-server/)、[Claude cli-reference](https://code.claude.com/docs/en/cli-reference)。**已驗**：repo `docs/research/quota-signals.md`、`docs/research/usage-data-sources.md`、`lgwd/usage_*.py`、`lgwd/policy.py`、`lgwd/registry.py`、`lgwd/store.py`、`lgwd/subproc.py`；當日未實打。來源頁未明說不計費時不得宣稱保證零成本。

### 輸出與寫入

`GET /v1/availability` 回 `{"schema":1,"items":[{"id":"…","available":false,"checked_at":null,"source":"probe","reason":"not_checked"}]}`。id 為政策訂閱 id；agy 另以兩個明確管 id（`antigravity-gemini`、`antigravity-claude-oss`）表示；不彙總其他模型。`checked_at` 為最後一次提交時的 UTC RFC3339（**統一由 `lgwd` 在 `commit` 時依注入時鐘蓋章**，checker 與 `llmgwctl` 不自報時間），未曾檢查為 null；`source` 為配置的 `api`、`probe`，Zen 為必要例外 `manual`。可選 `reason` 僅固定碼，**定義為該次快照的「檢查結果」**（`rate_limit` 代表本次檢查觀測到限流或檢查期間 `lgwd` 發生新的限流冷卻登記），`cooldown_until` 僅非 Zen 且已知時回 UTC 時間。初始、停用、過期、認證、網路、逾時、解析不確定、上游 5xx／未知錯誤均 false，固定 `reason` 碼分別為 `not_checked`、`disabled`、`stale`、`auth`、`network`、`timeout`、`parse`、`upstream_error`、`unknown`；限流為 `rate_limit`，成功無 `reason`。**語意註記**：`rate_limit` 同時涵蓋「上游觀測限流」與「檢查期間有較新冷卻登記（含人為 `cooldown_replace`）」，後者並非上游限流，僅表示「本輪成功證據不採信、冷卻保留」；消費端只應當作「不可用」。**優先序（探測失敗＋有新登記同時成立）**：`reason` 取 **`rate_limit`**（有新登記時一律 `rate_limit`，蓋過 `auth`／`network`／`timeout` 等失敗碼，且失敗本來就不清冷卻）。

- **讀取時 fail closed（`stale`）**：`GET /v1/availability` 讀取快照時依 `lgwd` 注入時鐘比對 `checked_at`：若為非 Zen 管且 `checked_at` **不在 `[now - 3600s, now + 60s]` 區間內**（即超過 2 個檢查週期 `now - checked_at > 3600s`，或因時鐘倒退導致 `checked_at > now + 60s` 落於未來），讀取端皆 fail closed 回傳 `available: false`、`reason: "stale"`（保留原 `checked_at` 與 `source` 供判讀）。Zen 為 `source: "manual"`，不適用 60 分鐘過期。依停用步驟停用 checker 後，最晚 60 分鐘內非 Zen 管全數轉為 `available: false`（`reason: "stale"`）。
- **`available` 同名異義說明**：`/v1/availability` 的 `available` 代表「背景檢查快照的可用布林」，與 `/v1/subscriptions`（基於 deployed 與冷卻狀態）的 `available` 同名但語意獨立。
- **checker 只快照、不登記冷卻（與 `resolve` 分叉說明）**：checker 僅寫入可用性快照（與成功時依規則清除舊冷卻），**不向 `lgwd` 登記冷卻**（不寫入 `cooldowns` / `model_cooldowns`）。因此當 checker 測得 `rate_limit`（`/v1/availability` 回 `available: false`、`reason: "rate_limit"`）而 `lgwd` 尚未收到真實請求 429 登記時，`resolve`／`list` 仍可能派發請求至該管，直到真實請求觸發冷卻或後續 #390 接入。
- **`cooldown_until` 各管來源**：若上游回應明確提供重置時間，採上游值（UTC RFC3339）：Go `usage.*.resetsAt`、Ollama legacy `resets_at`（若存在）、Codex `rateLimits.primary.resetsAt`（Unix 秒轉 UTC）；若上游未提供重置時間（如 Claude / agy probe 限流），否則為 `null`。**取值時機（定案）**：`commit` 只把 checker 送的上游值存入快照；`GET /v1/availability` **讀取時**由 `lgwd` 取「快照上游值」與 `cooldowns`（整把）／`model_cooldowns`（該管所有 model）中**未過期 `until` 的最大者**回傳（皆無則 `null`）；checker 不寫 `cooldowns`。Zen 永為 `null`（不輸出 `cooldown_until`）。
- **Zen 手動標記路徑**：Zen 不探測、不送冷卻；由管理員透過 `sudo` 執行 `llmgwctl availability-set <id> --available true|false`（`uid == 0`）經同一本機寫入介面寫入 `source: "manual"` 快照（`checked_at` 由 `lgwd` 於 commit 時蓋章，無標記前 false，手動標記 true 不清其他既有冷卻）。

**checker 獨立行程邊界（已定案）**：checker 是**獨立的 systemd service／timer 行程**（以專用低權限服務帳號 `llmgw-checker` 執行），**不跑在 `lgwd` 行程內**。所有新增的外部 HTTP（如 Go）與本機 CLI 子行程（Claude、agy、Codex）皆由 checker 行程發出，`lgwd` 行程本身的外連範圍仍嚴格維持 `openspec/specs/usage-reporting/spec.md:456-458`（僅 `ollama.com` 與 `openrouter.ai`），`:581-582` 的出廠 `unavailable` 分類亦維持不變；此範圍說明已透過 `specs/usage-reporting/spec.md` 的 `MODIFIED Requirements` 明確限定「僅限 `lgwd` 行程；獨立的 availability checker 行程不受此限」。checker 本身亦受 `usage-query` 規格約束：HTTP 僅限白名單目的地（第一批：`ollama.com` `/api/balance`、`opencode.ai` `/inference/go/v1/usage`；OpenRouter 屬後續批次，納入時才加 `openrouter.ai` `/api/v1/key`）且**禁止跟隨 HTTP 轉址**；CLI 子行程使用環境變數白名單並沿用 `lgwd/subproc.py`（`start_new_session=True` 與 `signal_child` `killpg`）於逾時中止整個行程群。

快照與統計存在 **`lgwd` 既有 SQLite DB（`Store`）的新表**（例如 `availability_snapshots`、`availability_probe_stats`），不讓 checker 直接開啟 SQLite 檔，以避免跨行程寫鎖競爭與 DB 寫權限外洩。寫入介面採 **本機 Unix domain socket（`/run/llmgateway/availability.sock`，權限 `0660`、`owner llmgw:llmgw-avail`，以 `SO_PEERCRED` 驗證對端 `uid`）**；**不開任何 HTTP 寫入端點**（`8480` 保持唯讀）。`llmgw-avail` 為不含任何祕密檔的專用 socket 群組（`llmgw` 與 `llmgw-checker` 皆加入此群組），祕密環境檔維持 `0640 root:llmgw-checker`，**`llmgw` 不在 `llmgw-checker` 群組**。因 `deploy/units/llmgateway.service` 以 `User=llmgw`、`Group=llmgw` 執行且啟用 `ProtectSystem=strict`（`ReadWritePaths=/var/lib/llmgateway`），須於 `deploy/units/llmgateway.service` 新增 `RuntimeDirectory=llmgateway`、`RuntimeDirectoryMode=0711`（其他人可搜尋目錄但不可列目錄，socket 本身仍以 `0660` 靠群組把關）與 `SupplementaryGroups=llmgw-avail`，使 `llmgw` 得於 `/run/llmgateway` 建立 socket 並 `chgrp` 至 `llmgw-avail`（採此方案而非 systemd socket activation，因 `lgwd` 目前不支援 `LISTEN_FDS`）。**PR 1 單獨部署的依存與處理（定案：核心單位檔照寫、不用 drop-in；加 preflight）**：`SupplementaryGroups=llmgw-avail` 引用的群組不存在時 systemd 無法啟動核心服務（推論，未在機器上驗證），會弄壞所有現有呼叫者；因此（a）**建立 `llmgw-avail` 群組與 `llmgw-checker` 帳號（原步驟 1）提前為 PR 1 的上線前置，不是 PR 2**；（b）`lgwctl/install.py`（`install`／`upgrade` 共用路徑）新增 **preflight**：缺 `llmgw-avail` 群組、缺 `llmgw-checker` 帳號、或 `llmgw` 不在 `llmgw-avail` 時**拒絕升級並以固定訊息提示步驟 1**（升級前就擋，不裝單位檔、不重啟服務）。不採 drop-in（核心單位不寫死）的理由：drop-in 要由主機步驟另放、不隨版本進出（`snapshot_units`／`restore_units` 回滾不認得它），漏放時 `RuntimeDirectory` 缺而 socket 靜默不存在，失敗較難察覺；單位檔隨版本＋preflight 擋在升級前更單純。（c）另加防線：`lgwd` 於 socket 建立失敗（目錄不可寫、群組不存在）時**不得退出**，記固定碼後繼續服務既有端點，`/v1/availability` 全管維持 `not_checked`／`stale`——可用性是旁路功能，不得拖垮核心。`llmgateway-tunnel.service`、`llmgateway-check-notify.service` 同為 `User=llmgw`，因此也在 `llmgw-avail` 群組、可連上 socket，所以 socket 靠 `SO_PEERCRED` 的 `uid` 檢查拒絕它們提交 `manual` 或 checker 訊息：`start`／`commit` 只接受 `llmgw-checker` 的 `uid`（不是 `llmgw`），僅能提交 `api`／`probe`（禁止 `manual`）；**`manual` 提交僅允許 `uid == 0`（`llmgwctl availability-set` 經 `sudo`）**；非授權 `uid`、未知訊息類型或非法欄位一律回錯誤碼並關閉連線，不寫 DB。

- **`start`／`commit` 訊息契約**（每連線單筆換行分隔 JSON 請求／回應）：
  - **`start` 請求**（僅 `llmgw-checker` uid）：`{"op":"start","subscription":"<id>"}`。
    - 成功回應：`{"ok":true,"start_seq":<int>}`（`start_seq` 為 `audit` 表 `COALESCE(MAX(seq), 0)`）。
    - 錯誤回應：`{"ok":false,"error":"<code: unauthorized|invalid_request|unknown_subscription|internal>"}`。
  - **`commit` 請求**：
    - checker（`llmgw-checker` uid、`source` 為 `"api"` 或 `"probe"`）：`{"op":"commit","subscription":"<id>","source":"api"|"probe","available":<bool>,"reason":<null|reason_code>,"start_seq":<int>,"cooldown_until":<null|UTC_RFC3339>,"probe_stats":<null|{"outcome":<str>,"attempt_count":<int>,"input_tokens":<int|null>,"output_tokens":<int|null>,"cost_usd":<float|null>}>}`（checker 不自報 `checked_at`；`cooldown_until` 為上游解析值，`commit` 原樣存入，與既有冷卻取較大者於讀取時進行）。
    - checker 的 **`disabled`／`not_checked` 提交**（`llmgw-checker` uid）：`{"op":"commit","subscription":"<id>","source":"api"|"probe","available":false,"reason":"disabled"|"not_checked"}`——**不需 `start_seq`（不呼叫 `start`）、不清冷卻、不寫 `audit`、不計 `probe_stats`**，`lgwd` 只更新快照並蓋章 `checked_at`（`cooldown_until` 為 `null`）。這是唯一允許無 `start_seq` 的 checker 提交；`reason` 為其他值而缺 `start_seq` 回 `invalid_request`。
    - `manual`（僅 `uid == 0`）：`{"op":"commit","subscription":"<id>","source":"manual","available":<bool>}`（無 `start_seq`、`cooldown_until` 永為 `null`、`reason` 為 `null`）。
    - 成功回應：`{"ok":true,"checked_at":"<UTC_RFC3339>","cooldown_cleared":<bool>}`（`checked_at` 統一由 `lgwd` 依注入時鐘於 `commit` 時蓋章）。
    - 錯誤回應：`{"ok":false,"error":"<code: unauthorized|invalid_request|unknown_subscription|stale_seq|internal>"}`，不寫 DB 並關閉連線。
    - `stale_seq` 定義：`commit` 的 `start_seq` 大於目前 `audit` 表最大序號（`COALESCE(MAX(seq), 0)`）或非整數時回傳 `stale_seq`。checker 對 `disabled`／`not_checked` 路徑**不呼叫 `start`，但送出上述無 `start_seq` 的 `commit`**（讓快照立即反映，不等 60 分鐘 `stale`）。`unknown_subscription`：`subscription` 不在 `lgwd` 載入之政策訂閱（含 agy 兩管 id）時回此碼（例如 checker.json 列了 `claude-company` 而主機政策沒有它：出廠 `policy/default.json` 沒有該筆，見 `lgwd/policy.py:21` 的 `SUBSCRIPTIONS` 允許但 default.json 未列）；checker 收到此碼**只記固定碼 `unknown`、跳過該管，其他管照常**，不當整輪失敗。

**冷卻歸零與並行保護規則**：`lgwd/store.py` 的 `cooldowns` 與 `model_cooldowns` 每管／每模型只保留一列 max `until`（無 `seq` 欄），唯一的單調遞增序號為 `audit.seq`（`INTEGER PRIMARY KEY AUTOINCREMENT`）。因此 checker 開始檢查某管前，先透過 `start` 訊息向 `lgwd` 取得當前 `audit` 表的 `COALESCE(MAX(seq), 0)` 作為 `start_seq`。檢查完成透過 `commit` 提交時，若檢查結果為成功，`lgwd` 在同一 `BEGIN IMMEDIATE` 交易內查詢 `audit` 表是否存在 `subscription = <id> AND action IN ('cooldown', 'cooldown_replace') AND seq > start_seq`（含 `model` 非 NULL 的 model scope 登記，即 **model scope 限流登記與人為設定冷卻 `cooldown_replace` 一律視為「同管有新登記」**，使較晚的人為決定不被較早的成功證據覆蓋；人為的 `cooldown_clear` **不計入**「有新登記」，若探測期間有人為清除冷卻，checker `commit` 仍照常處理）：
- **若有新登記（存在 `action IN ('cooldown', 'cooldown_replace')` 且 `seq > start_seq`）**：**本輪不清冷卻**（保留該管整把與所有 model 冷卻），且當次快照寫為 `available: false`、`reason: "rate_limit"`。
- **若無新登記（不存在 `action IN ('cooldown', 'cooldown_replace')` 且 `seq > start_seq`）**：在同一交易內清除該管 `cooldowns`（整把）與 `model_cooldowns`（該管所有 model）的冷卻列，並寫入 `audit` 清除紀錄（欄位對齊 `lgwctl/cooldown_clear.py:apply`：`action = 'cooldown_clear'`、`subscription = <id>`、`principal = 'llmgw-checker'`（`lgwctl` 的人工清除此欄為 `NULL`，據此區分）、`cooldown_mode = 'clear'`、`until = NULL`、`prev_until` ＝清除前該列仍有效（`until > now`）的 `until`，過期或不存在為 `NULL`、`os_user = 'llmgw-checker'`（checker 行程的有效帳號名，由 `SO_PEERCRED` uid 反查；`lgwctl` 則是 `SUDO_USER` 或 euid 帳號名）；**每個被清除的冷卻列各寫一列**：整把清除 `model = NULL`，每個被清的 `model_cooldowns` 列一列 `model = <該 model>`；沒有任何有效冷卻列可清時不寫 `audit`，`cooldown_cleared:false`；`start_seq` 規則只看 `cooldown`／`cooldown_replace`，這些 `cooldown_clear` 列不計入），同時更新快照為 `available: true`、`reason: null`、`cooldown_until: null`。

其他管和無法安全映射至管的冷卻不動。持久化快照與登記的交易需跨重啟一致，避免舊結果覆蓋；敏感資料不落地。

**冷卻歸零語意（已定案：選項 A 全清）**：
- **定案方案（選項 A）**：成功且無檢查期間較新 `audit` 冷卻登記（不存在 `action IN ('cooldown', 'cooldown_replace')` 且 `seq > start_seq`）時，原子清掉該管所有手動與限流冷卻（整把與所有 model，含尚未到期者）；原因是新成功證據比舊估計可靠，且零改動既有 `cooldowns` schema。
- **長維護停用與設定位置（`availability_enabled` 與 `checker.json`）**：
  - `lgwd/policy.py` `_parse_subscription` 補上 `availability_enabled`（布林，預設 `true`；非布林拒收；命名區別於既有頂層 `usage.<id>.enabled`，**兩者互不影響**）並比照 `_parse_usage` **拒收未知鍵**（補單元測試）。`availability_enabled: false` 時，`/v1/availability` 由 `lgwd` **讀取端**回 `available: false`、`reason: "disabled"`（路徑 2，見下）。**「凍結」＝將該管設為 `availability_enabled: false`＋checker.json 的 `probe_enabled: false`（API 管同樣用此開關停止探測），再搭配既有的長冷卻登記**。**此版 `availability_enabled: false` 不影響 `resolve`／`list`**（影響 `resolve`／`list` 行為另案處理）。**升級注意**：因 `_parse_subscription` 改為拒收未知鍵，若部署主機既有政策檔的 `subscriptions.<id>` 含未知鍵，`lgwd` 啟動時會 fail-closed 失敗，升級前須先檢查政策檔。
  - `probe_enabled` 與 checker 的每管設定（開關、啟用批次、probe 模型選擇、**各 Claude 帳號名對應之獨立環境檔路徑，只放路徑不放值**等，**不含任何祕密／憑證**）放在 **checker 自己的設定檔**（`/etc/llmgateway/checker.json`，權限 `0640 root:llmgw-checker`），不放 `policy.json`。checker **每輪啟動時重讀** `/etc/llmgateway/checker.json`，因此「一鍵關閉 probe」（`probe_enabled: false`）**下一輪即生效，不需重啟 `lgwd`**。**`disabled`／`not_checked` 的寫入者與兩條路徑（定案）**：
  - **路徑 1（checker 寫，涵蓋 `probe_enabled` 與 checker.json 缺檔／壞檔）**：checker 每輪對 `probe_enabled: false` 的管送 `commit`（`available:false`、`reason:"disabled"`，無 `start_seq`、不清冷卻）；`checker.json` 缺檔或無法解析時，對**所有非 Zen 管**送 `reason:"not_checked"`（不發任何探測請求、不動冷卻）。因此快照在 **timer 下一輪（最長 30 分鐘）內**轉 disabled／not_checked；Scenario 要求「`probe_enabled` 改 false 後，checker 下一輪跑完的快照立即（該輪結束時）轉 disabled」，並非等到 60 分鐘 `stale`。要在下一輪之前就生效，本人可 `sudo systemctl start llmgateway-availability.service` 手動跑一輪（單實例鎖保護不重疊）。
  - **路徑 2（`lgwd` 讀取端推導，涵蓋 policy 的 `availability_enabled`）**：`availability_enabled` 只存在於 `policy.json`，`lgwd` 啟動時載入（修改後須重啟 `lgwd`）；checker **不讀 policy、不需知道此值**。`GET /v1/availability` 讀取時，若該管 `availability_enabled: false`，**讀取端直接回** `available:false`、`reason:"disabled"`（保留既有 `checked_at`／`source`，優先於快照內容與 `stale` 判定）。checker 對該管仍可能照常探測並提交快照（實作可選擇不阻止；此版不要求 `start` 回應帶 `enabled`），因此「停用時 checker 不發送請求」**只對路徑 1 的 `probe_enabled` 成立**；`availability_enabled: false` 的管若 checker.json 仍 `probe_enabled: true`，checker 仍會探測與清冷卻——本人凍結某管須**同時**設兩者（步驟清單 5、風險 4 已註明）。
  - 兩條路徑同時成立時 `disabled` 不衝突；`not_checked`（路徑 1）被路徑 2 的 `disabled` 覆蓋。
- **未採納**：選項 B（只清「限流自動登記」冷卻並保留手動長冷卻；因須在 `cooldowns`／稽核表新增來源標記並改動冷卻登記契約與 `llmgwctl`／呼叫端而未採納）。

**`/v1/availability` 與現有授權（op／roster）的整合（定案：新增獨立 `availability` op）**：不沿用 `usage` op——可用性快照與用量細節的讀取者不同（#390 之後的消費端只需布林），分開可在 `enforce` 下最小授權。`warn` 缺 op 記 `outcome=forbidden` 後照舊讀取；無簽章記 `outcome=deny` 後照舊讀取；`off` 不驗。與其他 op 的 warn 行為一致，不為新端點開例外。快照內容屬低敏感（可用／不可用、固定原因碼、參考冷卻時間），warn 期間可被未授權讀取是既有 warn 的取捨。範圍（均列入 tasks 1.1b；行號為本版 HEAD 實查）：
- `lgwd/auth_registry.py:55` `OPS` 加入 `"availability"`（名冊 `ops` 的 `_string_list(entry["ops"], OPS)` 因而接受此值；不認得的舊 lgwd 會拒收含此值的名冊，**須先升 lgwd 再改名冊**）。
- `lgwd/http.py`：`_ROUTE_TEMPLATES`（:111-116）加 `"availability": "/v1/availability"`；`_match_route`（:195 起）加 `GET /v1/availability → ("availability",)`；`authorize` 第一關（`op not in permissions.ops → forbidden_op`）自然套用；路由分派（:521 附近）加讀快照分支。
- **`lgwctl/auth_cli.py` 沒有 op 白名單**（grep `OPS`／`ops` 無結果，與審查報告該處敘述不符）；實際連動的是 `ops-scripts/lgw-registry-sync`（:74 `from lgwd.auth_registry import OPS`，:487 管理 principal 取 `list(OPS)`、:496 逐條過濾）：因直接 import，新 op 會自動進新產生的管理 principal 與候選名冊；tasks 補 `lgw-registry-sync` 的對應測試期望（含 ops 清單的快照比對），並於 docs 說明。
- 測試：`tests/test_http_authz.py`（:48 `ROUTES` 逐 op 表加 `("availability","GET","/v1/availability",b"",200)`；`C901RouteOpTests` 的「少一個 op 即 403」迴圈自動涵蓋；`no_resolve()` 之類 helper 的 ops 清單視需要補）、`tests/test_caller_inventory.py`（:48 `ENDPOINT_RE` 加入 `availability`，並於 `INVENTORY` 為新增的呼叫點〔`lgw/client.py` 的 `availability()`、`lgwctl` 的 `availability` 子命令〕分類為「簽章」，否則靜態掃描轉紅）、`tests/test_auth_registry.py`（`OPS` 值域）、`tests/test_registry_sync_292.py`（`lgw-registry-sync` 的 ops 期望）。
- **既有 roster 主體如何取得 `availability`**：`off` 模式不做授權，不需要任何名冊變更；`warn`／`enforce` 模式下既有 principal 的 `ops` 為明列清單，**不會自動取得**——由本人以 `lgw-registry-sync`（`docs/auth-rollout.md` 的名冊流程）為需要讀取的主體（至少管理 principal，供 `llmgwctl availability` 驗證）加上 `availability`；#390 之後的消費端另案申請。docs 更新 `docs/deploy.md` 的名冊範例（:1030、:1042 的 `ops`）與 `docs/auth-rollout.md` 的清冊說明。
- **簽章讀取方式**：新增 `llmgwctl availability`（唯讀；沿用 `lgwctl/usage.py` 的管理 principal `local_auth.build_signer`／`_signer` 模式，只送一次、不重試、不簽失敗改送無簽）與 `lgw/client.py` 的 `availability()`；主機步驟 9 因而在 `warn`／`enforce` 下用 `sudo llmgwctl availability`，`off` 模式才可直接 `curl`。

**`/v1/usage` 與 `/v1/availability` 職責邊界**：`GET /v1/usage` 維持既有契約不變，來源是 `lgwd` 內建探測（僅 `ollama.com` 與 `openrouter.ai`）；`GET /v1/availability` 為新增唯讀快照，來源是獨立 checker 行程。兩者目前對 Ollama 與 OpenRouter 會各自查詢而並存重複；v1 先保持兩條獨立並存以免影響既有呼叫者，之後視實際需求再評估收斂（例如由 checker 複用 `lgwd` 的既有探測結果或快取以減少重複請求）。

### 分批順序與排程／adapter

**分批實作順序（已定案）**：
1. **第一批（PR 1）**：Ollama（balance API）＋ Go（`/inference/go/v1/usage`）＋ 輸出面（`GET /v1/availability`、Unix domain socket 寫入介面、checker 骨架、`/etc/llmgateway/checker.json`、`deploy/units` 單位檔經 `lgwctl/units.py`＋`lgwctl/layout.py` 整合（`deploy/install.sh` 為舊的 user-level 安裝〔`UNIT_DIR=${HOME_DIR}/.config/systemd/user`，install.sh:73〕，**不是**整合點）、`availability` op 與授權整合、SQLite 快照表與 `audit.seq` 交易、每管 `availability_enabled` 開關與未知鍵拒收、Zen 手動標記 `llmgwctl availability-set`、冷卻選項 A 全清與 `stale` fail-closed）。
2. **第二批（PR 2，依存 PR 1）**：agy probe（`antigravity-gemini`、`antigravity-claude-oss` 兩管，已定案啟用）＋ Claude 公司 probe ＋ Claude 個人（僅用 `claude -p` probe；`statusline` 路線移出本設計，不納入第二批）；包含 probe 次數／扣額統計紀錄與 `llmgwctl availability-report`。
3. **選配（PR 3，依存 PR 1）**：Codex（`chatgpt-personal`），**預設關閉**，僅於本人在 Gateway 主機完成 `codex login --device-auth` 後才啟用，未做則保持關閉。

systemd timer（`[Timer] OnBootSec=2min`＋`OnUnitActiveSec=30min`；`[Install] WantedBy=timers.target`；寫法參考 `deploy/units/llmgateway-check.timer`。**只有 `OnUnitActiveSec` 的 timer 在 service 從未啟動過時不會觸發**，故加 `OnBootSec`；`enable --now` 後第一輪由 `OnBootSec` 起算的 2 分鐘後跑，要立即驗證則手動 `systemctl start llmgateway-availability.service`）；服務單實例及跨手動觸發鎖，錯過不補跑。每管獨立例外／逾時，不阻塞其他管；請求路徑僅讀 SQLite 快照，不觸發上游或子行程。API 最多一次、10 秒超時；probe 每管最多一次、60 秒硬逾時（沿用 `lgwd/subproc.py` 行程群組 `killpg`），無 retry，禁止工具、網路工具與重試；短提示 `Reply OK.`，僅成功且有有效完成回應才 true。模型以 `/etc/llmgateway/checker.json` 指定各管目前支援、非 orchestrator 的最便宜小模型；實機確認模型 ID。
- **Claude probe 指令與官方旗標**（已於 2026-12-05 curl `https://code.claude.com/docs/en/cli-reference` 核對）：**不加 `--bare`**（官方 `headless`／`authentication` 文件明載 `--bare` 不讀 `CLAUDE_CODE_OAUTH_TOKEN`），改以**空的暫存工作目錄**執行：
  `claude -p --tools "" --no-session-persistence --max-turns 1 --setting-sources user --strict-mcp-config --disable-slash-commands "Reply OK."`
  - 官方 `cli-reference`（`https://code.claude.com/docs/en/cli-reference`）已確認存在之降載／限制旗標：`--tools`（`""` 停用全部內建工具）、`--no-session-persistence`（存在）、`--max-turns`（存在）、`--setting-sources`（存在，可略過 project／local 設定來源）、`--strict-mcp-config`（存在，略過 `.mcp.json`／`~/.claude.json`／plugin MCP）、`--disable-slash-commands`（存在，停用所有 skills 與指令）、`--settings`（存在，可選傳最小設定檔停用 hooks，實機確認格式）。
  - `--max-budget-usd`：存在（`https://code.claude.com/docs/en/cli-reference`），但官方說明為「Stop the run once estimated spend on API calls reaches this amount」，**僅對 API 計費有效；`setup-token` 訂閱是否計入未驗**，因此不作為硬上限依據。
  - 認證與帳號隔離：採用 `setup-token`（`CLAUDE_CODE_OAUTH_TOKEN`），兩個 Claude 帳號分開各自環境檔（與各自 `CLAUDE_CONFIG_DIR`），checker 依 `checker.json` 中帳號名對應的環境檔路徑於每次子行程獨立注入，不共用 `CLAUDE_CODE_OAUTH_TOKEN`。**PR 2 啟用 Claude probe 前須於實機（本人授權）確認認證路徑與實際扣額**，結果透過 `availability_probe_stats`／`llmgwctl availability-report` 回報。
- **agy probe 工具限制**：agy CLI 參考頁無停用工具或輸出 token 上限旗標，改以**權限設定禁止工具**（以官方 headless／modes 頁 2026-12-05 curl 為準：`agentMode` 可值為 `""`〔default〕、`"accept-edits"`、`"auto"`、`"plan"`；headless 未設 `agentMode` 時，可用處 `agy -p` 進 **auto**〔安全／沙箱指令自動執行〕，須以 `--mode` 或 `agentMode` 釘死）：probe **釘 `--mode=plan`**（唯讀規劃模式，為候選；頁面未明述 plan 是否完全禁止 shell，**須實機證實工具請求被拒絕或逾時**，不成立則改 default 模式〔shell 預設 Ask，headless 取不到核准即 soft-deny〕）＋最短 prompt（`Reply OK.`）＋ 60 秒硬逾時（`--print-timeout 60s` 與行程群組 `killpg`）執行。
- **一鍵關閉 probe 與每日次數**：每管在 `/etc/llmgateway/checker.json` 保留獨立的 `probe_enabled: false` 開關，關閉後下一輪 checker 即不對該管發送 probe，預設標為 `available: false`、`reason: "disabled"`（若同時切為手動標記則 `source: "manual"` 由本人標記可用性），不需重啟 `lgwd`。每輪最多 Claude 公司（1）＋ Claude 個人（1）＋ agy 兩管（2）＝ **4 次／輪**，48 輪／日 → **192 次／日**（每管各 48 次）；Codex fallback 如啟用再加最多 48 次／日。輸入、思考及供應商內部重試可能超出預期，依供應商計費觀測和本人額度隨時可一鍵關閉單管 probe。

**probe 次數與實際扣額統計紀錄（第一週回報用）**：
- **記錄位置**：透過同一 Unix domain socket 寫入介面寫入 `lgwd` 既有 SQLite DB 的獨立統計表 `availability_probe_stats`（checker 不直接開啟 SQLite 檔）。
- **記錄格式（不含憑證、prompt 與回應全文）**：每筆含 `id`（自增鍵）、`ts`（UTC RFC3339）、`subscription_id`（管 id）、`outcome`（`ok` / `auth` / `network` / `timeout` / `rate_limit` / `parse` / `upstream_error` / `unknown`）、`attempt_count`（整數，正常為 `1`）、`input_tokens`（整數或 `null`）、`output_tokens`（整數或 `null`）、`cost_usd`（浮點數或 `null`，僅當 CLI 輸出明確可取得實際扣額時填入，否則 `null`）。禁止將 stdout／stderr 原文或憑證寫入任何欄位。
- **取出回報方式**：執行 `llmgwctl availability-report --since <UTC_RFC3339>`（唯讀彙總 `availability_probe_stats`），依 `subscription_id` 與日期輸出 probe 總次數、成功／各錯誤碼次數、可取得之總 token 與總扣額摘要，供第一週回報。

| 管 | 分批 | 方法／每 30 分鐘成本與風險 |
|---|---|---|
| Ollama | 第一批 | 官方文件 balance Bearer 查 included、purchased 與 legacy；推論查詢無模型 token，未找到零費用保證。正餘額不保證模型可用；有已知窗口耗盡則 false；欄位不足 false。 |
| Go | 第一批 | **官方文件已證實**：`GET https://opencode.ai/inference/go/v1/usage`（Bearer）回 `usage.rolling`／`weekly`／`monthly`（各含 `status`、`percent` 已用 0–100、`resetsAt`；401 無效 key、403 無 Go 訂閱）；無法判斷或無訂閱 false；推論不耗模型 token，收費未證實。 |
| OpenRouter | **後續（不在第一批；PMO 定案第一批＝Ollama＋Go＋輸出面）** | `lgwd` 的 `/v1/usage` 已涵蓋 OpenRouter 用量；本設計第一批不新增 checker adapter。checker 對「政策有此管、但無 adapter」的非 Zen 管不送 `commit`，讀取端維持 `available:false`、`reason:"not_checked"`。納入後續批次時沿用既有 adapter（已驗：查 key 的免費模型額度，不耗模型 token）並擴充外連白名單。 |
| Claude 個人 | 第二批 | 僅使用 `claude -p` 短 request probe（`statusline` 為互動式 TUI 功能、與 headless checker 不相容，移出本設計）；以獨立環境檔與 `CLAUDE_CONFIG_DIR` 載入個人 `setup-token`（`CLAUDE_CODE_OAUTH_TOKEN`），於空暫存目錄搭配 `--tools "" --no-session-persistence --max-turns 1 --setting-sources user --strict-mcp-config --disable-slash-commands`（不加 `--bare`）執行，消耗模型額度；每輪一次 CLI（48 次／日），PR 2 啟用前須實機確認認證與扣額。 |
| Claude 公司 | 第二批 | 原版 `claude -p` 短 request probe（同上旗標，使用獨立公司環境檔與 `CLAUDE_CONFIG_DIR`，不與個人帳號共用），`setup-token` 授權及組織政策待本人實機驗證。每輪最多一次（48 次／日）、記錄實際次數與可取得之扣額。 |
| agy Gemini、Claude／OSS | 第二批 | **已定案啟用**（本人已知情條款風險；保留一鍵關閉開關）。各一個原版 CLI 短 request；兩管分別代表所選模型，不保證桶內所有模型。**推論** Gemini 模型共用 Gemini 桶、Claude／OSS 共用另一桶，實際分桶及扣額倍數未驗；各 48 次／日，以權限設定禁止工具＋最短 prompt＋60 秒硬逾時執行並記錄每次次數與可取得扣額。 |
| Codex 選配 | 選配（預設關） | 官方文件 `account/rateLimits/read`；僅於本人執行 `codex login --device-auth` 後才啟用，未登入保持關閉。Gateway 獨立登入 app-server，取不到則 false；短 request fallback 須滿足最短 prompt／超時上限。 |
| Zen | 第一批 | 不探測；本人透過 `llmgwctl availability-set` 手動標記布林，無冷卻；零 checker 模型 request，並非即時保證。 |

### agy 與條款／安全邊界

官方 headless 文件載 `agy -p`、`--model`、JSON 與 `--print-timeout`；預設無時間上限。**被拒動作 soft-deny 後 `agy` 仍 exit 0**（官方 headless 權限段），因此**不得以 exit code 判成功**：以 `--output-format json` 解析結構化輸出，須有有效完成回應（非空的最終模型回覆、無錯誤欄位）才 `available:true`；工具被拒但仍有回覆可算成功；解析不出有效回應為 `parse`。解析在 checker 行程記憶體內進行，**不記輸出原文**（只記固定碼與 token／扣額數字）。**已驗**任務指出現有守門擋 `-p`，本 repo 未找到可驗證其實作；不得繞過守門，實作 PR 2 時須先釐清適用範圍並取得合法可用路徑。文件未證明停用工具旗標與 token 硬上限，改以權限設定禁止工具（需實機證實）＋最短 prompt（`Reply OK.`）＋ 60 秒硬逾時與行程群組 `killpg`，無重試，並於第一週回報實際次數與可取得之扣額。

**Antigravity 附加條款**（禁止將授權 OAuth token 用於官方 runtime 之外、禁止跨使用者共用／匯集授權；明列允許 headless）：本人已知情條款風險並定案啟用 agy probe，由本人登入原版 CLI 並由它使用自身 session（不抽取、不轉發、不共享登入、不擴大配額用途）。禁止記錄 stdout／stderr 原文與憑證。登入過期以固定 `auth` 碼 false，通知管理者僅 id、原因碼及時間，不含輸出；本人重新登入，撤銷則停 timer、原版登出並在帳號安全頁撤銷授權，依本機政策清除 session。

### 風險與給本人的知情說明

1. **餘額 API 成功清掉限流冷卻（定案 A 風險）**：依本人定案的選項 A，Ollama／Go（及日後納入的 OpenRouter）的餘額或用量 API 檢查成功時，若檢查期間無較新 `audit` 冷卻變動，仍會清除 `lgwd` 因真實 429 登記的限流冷卻；因正餘額不保證模型層不限流，`resolve` 可能再次把請求派進仍在限流的管。
2. **agy `#390` 路由禁止條款邊界**：`/v1/availability` **不得作為 `#390` 路由真實請求到 `agy` 的依據，除非另案評估條款**（Antigravity 附加條款禁止跨使用者共用／匯集授權）。
3. **nologin 帳號下的 keyring 風險**：`llmgw-checker` 為 `nologin` 系統帳號、無 D-Bus session，secret-service／D-Bus 可能不可用；PR 2 啟用 `agy` probe 前須實機確認 systemd 下能取得登入。
4. **重新啟用（`availability_enabled` 改回 `true`）會清除人為長冷卻**：因採選項 A 全清，若某管先前以 `availability_enabled: false`＋手動長冷卻凍結，日後將 `availability_enabled` 改回 `true` 後，**第一次成功檢查會清掉該人為長冷卻**；若需在重新啟用後仍保留手動長冷卻，須另案實作獨立機制（例如 `frozen_until`）。
5. **probe 成功清掉他模型冷卻（知情說明，定案不變）**：Claude／agy 的 probe 只代表「所選那一個小模型」可用（不保證桶內其他模型）；依選項 A，probe 成功仍會清除**整把與所有 model** 的冷卻。例如 Haiku probe 成功，會清掉真實請求 429 登記的 Opus model-scope 冷卻，`resolve` 可能再把請求派進實際仍限流的 Opus。這是已定案全清語意套用到 probe 的後果，不是質疑決定。
6. **API key 雙存落後**：Ollama／Go 的 key 同時在 `lgwd` vault 與 `checker-keys.env`；`lgwd/keysync.py` 自動輪替 vault 時 checker 副本會無聲落後，checker 回 `auth`（fail closed、不危險，但可用性會長期誤報不可用）。處理：步驟 4 的輪替同步提示；第一批 `llmgwctl availability` 輸出與第二批 `availability-report` 對持續 `auth` 的管顯示「auth 失敗，疑似 key 與 vault 不同步」。
7. **`availability_enabled` 與 `probe_enabled` 是兩個開關**：只設前者，checker 仍會探測與清冷卻（見路徑 2）；凍結某管須兩者並用。

### 主機步驟（本人）

以下為本人在 Gateway 主機操作的短清單，一步一個指令（指令不含任何憑證值，只含路徑與檔名；AI 不讀、不複製登入檔與憑證檔）。**依存順序**：PR 1 上線前置＝步驟 1、4（只放 Ollama／Go key 檔）、5、6，做完才執行 `llmgwctl upgrade`（preflight 缺 1 會拒絕升級）；步驟 8 起為升級後；步驟 2、3、4（Claude 環境檔）為 PR 2 前置；步驟 7 為 PR 3 選配。

1. **本人單次授權（PR 1 上線前置）** — 建立專用低權限服務帳號 `llmgw-checker`（`0700` HOME）與專用 socket 群組 `llmgw-avail`（不含任何祕密檔），將 `llmgw` 與 `llmgw-checker` 加入 `llmgw-avail`（供 `lgwd` 建立 `0660 llmgw:llmgw-avail` socket；單位檔設 `SupplementaryGroups=llmgw-avail`，且 **`llmgw` 不在 `llmgw-checker` 群組**，不可讀取 `checker-*.env`）。**未做此步驟，`llmgwctl upgrade` 的 preflight 會拒絕升級**：
   ```bash
   sudo groupadd --system llmgw-avail && sudo useradd --system --home-dir /var/lib/llmgateway-checker --create-home --shell /usr/sbin/nologin llmgw-checker && sudo chmod 0700 /var/lib/llmgateway-checker && sudo usermod -aG llmgw-avail llmgw && sudo usermod -aG llmgw-avail llmgw-checker && id llmgw && id llmgw-checker
   ```
2. **本人單次授權（PR 2 前置）** — 依官方安裝說明安裝原版 `agy` CLI 後，以絕對路徑（依官方安裝位置，例如 `/usr/local/bin/agy`，實際路徑依主機安裝為準〔待確認〕）執行官方子命令 `agy models` 核對安裝可用（不用未證實的 `--version`，避免 `nologin` 使用者 `PATH` 找不到）：
   ```bash
   sudo -u llmgw-checker env HOME=/var/lib/llmgateway-checker /usr/local/bin/agy models
   ```
3. **本人單次授權（PR 2 前置）** — 由本人在 TTY 以專用帳號與專用 HOME 啟動互動式 `agy`（同上絕對路徑，待確認）完成登入（官方 headless 文件：先以互動式 `agy` 登入一次；AI 不碰登入檔，登入後確認登入目錄 `0700`、登入檔 `0600`）。**注意：secret-service／D-Bus 在 `nologin` 系統帳號下可能不可用——PR 2 啟用 `agy` probe 前必須實機確認 systemd 下能取得登入，確認方式只看 probe 結果（`available`／`reason`）、不讀登入檔**：
   ```bash
   sudo -u llmgw-checker env HOME=/var/lib/llmgateway-checker /usr/local/bin/agy
   ```
4. **本人單次授權** — 建立 API key（PR 1：Ollama、Go）與兩個 Claude 帳號（PR 2）的受限環境檔（皆 `0640` `root:llmgw-checker`；Zen 不需 key）。兩個 Claude 帳號**分開檔案、各自設定 `CLAUDE_CODE_OAUTH_TOKEN` 與獨立 `CLAUDE_CONFIG_DIR`**（不共用）。**憑證輪替注意**：Ollama、Go 的 API key 同時存於 `lgwd` vault 與 `/etc/llmgateway/checker-keys.env`；`lgwd` 的 keysync 輪替 vault 時 checker 副本**不會自動跟著更新**，須同步更新兩處並以 `llmgwctl availability` 驗證該管不是持續 `reason:"auth"`：
   ```bash
   sudo install -o root -g llmgw-checker -m 0640 /dev/null /etc/llmgateway/checker-keys.env && sudoedit /etc/llmgateway/checker-keys.env
   sudo install -o root -g llmgw-checker -m 0640 /dev/null /etc/llmgateway/checker-claude-personal.env && sudoedit /etc/llmgateway/checker-claude-personal.env
   sudo install -o root -g llmgw-checker -m 0640 /dev/null /etc/llmgateway/checker-claude-company.env && sudoedit /etc/llmgateway/checker-claude-company.env
   ```
   （後兩行為 PR 2 才做。）
5. **本人單次授權（PR 1 上線前置）** — 建立 `/etc/llmgateway/checker.json`（權限 `0640 root:llmgw-checker`；內容只含開關、模型選擇與「帳號名→環境檔路徑」對應，**不含任何憑證值**；缺檔或壞檔時 checker fail closed 不探測、非 Zen 管寫 `not_checked`）：
   ```bash
   sudo install -o root -g llmgw-checker -m 0640 /dev/null /etc/llmgateway/checker.json && sudoedit /etc/llmgateway/checker.json
   ```
   內容範例（**`<model-id>` 為佔位符**，實際模型 id 由 `agy models`（agy 兩管）與 Claude 官方模型清單確認；訂閱 id 以主機政策為準——出廠 `policy/default.json` **沒有** `claude-company`，政策沒有的管不要列，列了 `start` 會回 `unknown_subscription`，checker 對該管降級為 `unknown` 並跳過）。PR 1 只需 Ollama／Go 的條目（不需 `model`）：
   ```json
   {
     "subscriptions": {
       "ollama-cloud": {"probe_enabled": true},
       "opencode-go": {"probe_enabled": true},
       "claude-personal": {"probe_enabled": false, "model": "<model-id>", "env_file": "/etc/llmgateway/checker-claude-personal.env"},
       "claude-company": {"probe_enabled": false, "model": "<model-id>", "env_file": "/etc/llmgateway/checker-claude-company.env"},
       "antigravity-gemini": {"probe_enabled": false, "model": "<model-id>"},
       "antigravity-claude-oss": {"probe_enabled": false, "model": "<model-id>"}
     }
   }
   ```
   （`ollama-cloud`、`opencode-go` 為出廠政策的訂閱 id；`probe_enabled` 同時是 API 管的探測開關。）
6. **本人單次授權（PR 1 上線前置，升級前）** — 檢查主機既有政策檔的 `subscriptions.<id>` 是否含不在 `{agents, models, priority, privacy, availability_enabled}` 的鍵（因新版本 `_parse_subscription` 拒收未知鍵，有未知鍵會導致 `lgwd` 啟動 fail-closed 失敗）；輸出 `{}` 代表通過。先查看 lgwd 的 systemd 單位檔與環境設定，確認實際啟動時載入的政策路徑，將下方佔位路徑換成該路徑，不要猜測：
   ```bash
   python3 -c 'import json,sys; A={"agents","models","priority","privacy","availability_enabled"}; d=json.load(open(sys.argv[1])); print({k: sorted(set(v)-A) for k,v in d.get("subscriptions",{}).items() if set(v)-A})' '<實際政策路徑>'
   ```
7. **本人單次授權** — （選配：僅要啟用 `chatgpt-personal` 時執行，不做則維持預設關閉）以獨立 `0700` `CODEX_HOME` 執行 `codex login --device-auth`（選配：可在 `$CODEX_HOME/config.toml` 設定 `cli_auth_credentials_store = "file"`，避免預設 `auto` 落入無 D-Bus 環境下不可用的 OS keyring）：
   ```bash
   sudo -u llmgw-checker env HOME=/var/lib/llmgateway-checker CODEX_HOME=/var/lib/llmgateway-checker/.codex-gateway codex login --device-auth
   ```
8. **本人單次授權** — 升級到含此變更的版本後（preflight 通過），啟用並啟動 `availability` checker systemd timer（建議先以假 adapter 測試通過再啟用）；第一輪約 2 分鐘後（`OnBootSec=2min`），要立即跑一輪可手動啟動 service：
   ```bash
   sudo systemctl enable --now llmgateway-availability.timer
   ```
9. **本人單次授權** — 驗證（**兩行各自獨立，不用 `&&` 串接**：service 是 oneshot，跑完即 inactive，`systemctl status` 對 inactive 單位回非 0，會讓後面的指令不執行）。第一行確認 timer 在跑；第二行讀快照：`off` 模式可直接 `curl`，`warn` 模式無簽章仍可讀並記 would-deny，`enforce` 模式無簽章會被拒；`warn`／`enforce` 使用簽章的 `llmgwctl availability`（需管理 principal 的名冊 `ops` 含 `availability`，見授權整合；指令為本設計新增，待 PR 1 實作確認）。第一週統計報表 `llmgwctl availability-report` 屬 PR 2，此步不含：
   ```bash
   systemctl is-active llmgateway-availability.timer
   ```
   ```bash
   # off 模式
   curl -sS http://127.0.0.1:8480/v1/availability
   # warn／enforce 模式
   sudo llmgwctl availability
   ```
10. **本人單次授權** — 回退（停用 timer／service，保留既有 `/v1/usage` 與 `#390`，再視需要撤銷登入授權與清除 `/etc/llmgateway/checker-keys.env` 等環境檔；既有快照最晚於 60 分鐘後自動轉為 `available: false`、`reason: "stale"`）：
    ```bash
    sudo systemctl disable --now llmgateway-availability.timer llmgateway-availability.service
    ```

### 實作契約與驗證

C-1 二值快照、未檢查／停用／過期（不在 `[now-3600s, now+60s]` 內即 `stale`）false、Zen manual；C-2 每 30 分鐘且不重疊；C-3 API／probe 時間、外連白名單與子行程環境／`killpg` 隔離；C-4 成功時若檢查期間無較新 `audit` 冷卻登記（`action IN ('cooldown', 'cooldown_replace')`；不含 `cooldown_clear`）則同交易清除該管整把與所有 model 冷卻並寫 `audit`，有較新登記（含探測期間人為設定 `cooldown_replace`）則保留冷卻且快照寫 `rate_limit`；C-5 固定原因、Unix socket `SO_PEERCRED` 驗 uid 拒絕未授權寫入（含 `llmgw` uid 的 `tunnel`／`check-notify` 行程）、憑證與上游原文不進輸出、log 或 probe 統計；C-6 probe 次數、最短 prompt＋超時（或權限禁工具）、每管獨立一鍵關閉與統計紀錄；C-7 讀取僅讀 SQLite 快照，不觸發上游 HTTP 或子行程；C-8 `#390` v1 不消費此端點（由回歸邊界測試驗證）。對應可執行情境見 spec。舊 v2 四態、桶彙總、七個 freshness 欄位及目錄憑證抽象均刪除；保留必要來源、時間、錯誤碼與管 id。既有 `usage-reporting` 獨立維持原契約，僅透過 delta 明確限定外連限制適用於 `lgwd` 行程。
