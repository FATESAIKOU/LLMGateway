## 背景與決定

#417 與 MLP#2118 已協定資料另檔；採獨立檔避免舊版拒絕輪換表 schema 2，也避免其中一檔壞掉污染另一檔。以下 C-1～C-16 保留原編號；除已併入 C-8 的 C-11 及跨庫說明 C-12 外，均有可轉紅的實作驗收測試；C-3 的 keys 實檔由 PMO／私庫驗證，C-6 的舊版組合由整合驗證，兩者不在本 repo CI。

## endpoint 方案比較

| 面向 | A：併進既有 `/v1/roles` 家族 | B：獨立 `/v1/roster` 與 `/v1/rotation`（推薦） |
| --- | --- | --- |
| 舊 reader／語意 | 為既有單筆加欄可能使嚴格 schema reader 失敗；取消必填 agent 或讓 `/v1/roles` 回整表也改變原 400／404 與候選投影語意；另加路徑雖可避開，等於另設介面 | 原 `/v1/roles/{role}?agent=` 的 response、驗參、候選和 404 `not_found` 完全不變；舊 reader 不受新路由影響 |
| MLP 固定碼 | 原角色查無 `not_found`；改碼破壞舊客戶，沿用則不能區分舊 Gateway 的 404，需要新語意分支 | 單筆 `/v1/roster/{role}` 查無以 `unknown_role` 區別舊 Gateway 的 `not_found`，維持既定契約 |
| 改動及測試 | 看似共用路由，實際需處理 agent、資料等級、角色與查無 precedence，測新舊 reader 的混合契約 | 新增三個路由與序列化，重用現有載入／同步和授權；獨立測整表、單筆、舊端點回歸 |
| 權限／狀態／特例 | 可重用 `roles` op 和既有快照，但若同一路徑依參數切換語意，產生特例分支與既有授權互動 | 三路由均映射既有 `roles` op，輪換表重用正在選模的快照，名冊只需資料快照；沒有新增權限、持久狀態、特定角色／客戶分支；仍需正常路由與單筆固定錯誤碼 |

推薦 B：兩種資料與原先篩選過的候選有不同用途和生命週期，獨立端點能保留舊介面及 MLP 固定錯誤契約。這是草稿推薦，待本人決定；不是對外上線授權。

## 公開範圍

現況 `GET /v1/roles/{role}?agent=` 使用 policy 的 `roles.<role>.order`，依 agent 與 `max(data, floor)` 篩選；只回 `{id, provider, rank, privacy, available, cooldown, model_cooldowns}` 等候選資訊，不回選模輪換表。輪換表是 `role-rotation.json` 的另一套有序 slots；新介面擬回全部 selectable roles、每格 `agent`、`subscription`、`model`、`effort`、`tier`、`family`、`short_only`、`unscored`，保留每角色順序，不按 agent、資料等級、呼叫方角色或即時可用性篩選。它額外揭示全部跨角色組合、順位與備援、各模型及 effort、tier／family 分類和實驗標記；訂閱名稱（含公司／個人管）雖非金鑰，結合角色及順位是營運資訊；模型／tier／family、harness id 與角色屬性也可能揭示策略，建議視為可分享但須本人明確同意的營運資訊，不自動視為可對全網公開。

不得輸出 key、token、環境變數、用量、冷卻、機器位置、個人資訊、私有工作內容或上游原文；只序列化欄位白名單，絕不回原始檔、policy 或憑證。解析器對 model 等字串的格式驗證不是秘密／私人資訊偵測，發布前 PMO 須審核實際資料，不能因欄位合法就保證無秘密；例子與測試只用合成資料。

「公開」有兩種意思：① 沿用 `roles` op（推薦），enforce 才強制驗章與 op、warn 記錄後放行、off 不驗；重用現有權限但既有 roles 持有者可看全部，且 warn/off 並非存取控制。② 三模式均不驗章，使用方便但任何可連到服務者都能讀完整營運資料，須設新增 bypass，與既有模式及不加特例要求衝突，並擴大暴露。服務目前綁本機／經轉發不代表資料自動可公開。推薦①；若本人要②，先裁定如何處理現有認證框架與曝光，不預設改成 healthz 那樣的例外。兩者都需核准公開內容與讀者範圍。

### 資料與驗證

- **C-1**：`role-roster.json` 為無 BOM 的嚴格 UTF-8 JSON（原始 bytes 先以 strict `decode("utf-8")` 解碼並拒絕 BOM，不能直接讓 JSON bytes 解碼自動偵測 UTF-16／32），頂層恰為 `{"schema":1,"roles":[...]}`，schema 必須是整數 1（布林不算）；roles 為非空陣列，每筆恰含 `name`、`single`、`default_harness`、`harness_required` 四鍵，兩個旗標必須為布林。上限 1 MiB 原始 bytes，有限讀取 1 MiB + 1；拒絕重複 JSON 物件鍵、重複角色名、非有限數、錯誤 UTF-8、缺鍵及未知鍵。測試分別注入各類錯誤、邊界、UTF-8 BOM、UTF-16／32 及超限檔，均拒絕而合法檔接受。
- **C-2**：角色名為 1–64 個 ASCII 字元，文法 `[A-Za-z][A-Za-z0-9_-]*`，用 `re.fullmatch` 驗證，精確、區分大小寫，不 trim、轉大小寫或推導。`default_harness` 為 null 或 1–256 ASCII 字元之 id，限制為 `namespace:name`，後面可選接 `@version`（缺則解析為最新版），三段各以英數字開頭，其餘只允許英數、`.`、`_`、`-`，例如 `atelier:worker-team-arch`、`atelier:worker-team-pm@v11`；非法如缺 namespace 或 name、空 `@`（`a:b@`）、多個 `@`、空白；不驗其是否存在、不推導版本，也不把 harness_required 與 null 做互斥。測試大小寫、名稱尾端換行、非法字元、缺段、空白、超長與合法示例。此格式是 Gateway 最小邊界，非宣稱 Atelier 完整文法；交 PMO/MLP 確認。
- **C-3**：執行期驗證不要求名冊等於 `ROLES` 或 `SELECTABLE_ROLES`：前者仍管政策／授權，後者仍只管輪換表；執行期接受任何符合文法的角色名（不以 `ROLES` 為白名單），名冊可描述 PMO、PM；新增角色不會自動改政策或授權，過渡期 CI 要求與 `ROLES` 相等，新增角色須先改 `ROLES` 並經本人裁定。版本控制的公開測試 fixture 與 keys 首版使用同一份經 PMO 確認的角色集合；CI 測試 fixture 集合恰等於 `ROLES`、`SELECTABLE_ROLES` 是其子集。keys 庫也須以同一解析器及集合測試檢查實際檔，否則公開 fixture 無法偵測私有資料漂移。測試刪、加角色使集合檢查失敗；這是過渡期的協調閘門，不是執行期拒收與自動同步。

### 分發、載入和相容性

- **C-4**：`role-sync` 依原順序獨立抓、驗、原子替換 `/var/lib/llmgateway/role-rotation.json`，再抓私有 keys 庫 `role-roster.json`，驗證成功才以同目錄暫存檔、flush/fsync、chmod 0644、rename 安裝 `/var/lib/llmgateway/role-roster.json`。每次抓取及驗證成功均安裝名冊，即使內容與舊檔相同也不跳過；每檔各自 try/finally 隔離；其中一檔失敗或不存在不阻止另一檔更新，無效、網路錯誤和中斷均保留該檔舊版；不跨檔承諾原子性。測試兩方向失敗、初次缺檔、壞 JSON 與中斷，檢查兩檔與讀者無半檔。
- **C-5**：`.rolesync.status` 的 `ts/ok/reason/ever_ok` 和 `.rolesync.sha` 仍只代表輪換表結果。腳本先在獨立 try/except 完成輪換表（含 sha），結束立刻嘗試原子寫 status；寫失敗記錄輪換結果失敗與最終 exit 1，但仍嘗試 roster。接著 roster 有獨立 try/except/finally，包含 SIGTERM handler 所拋 `RuntimeError`；其成功、失敗、例外與中斷均不可進入或重寫輪換 status，roster 失敗不改成功退出碼。非 status 寫入例外只輸出固定 warning，不含資料或憑證。
  timer 在啟動前保存 status identity；timeout 先終止／回收程序後，僅當本輪 identity 未變才 `_failure("timeout")`，如非零退出的現有守衛；spawn 失敗及輪換階段在寫 status 前崩潰仍補寫，已更新則不得覆寫，即使 roster 階段遭 SIGTERM。單次 gh 限時共用常數 `FETCH_TIMEOUT=60`，timer 預設上限由 `2 * FETCH_TIMEOUT + 30` 秒導出（含啟動、解析、fsync 和終止餘裕），配置或停止流程仍允許較短逾時；避免循環 import，常數放共用輕量模組，腳本與 timer 同引用。測試輪換成功後 roster 掛住由 timer timeout 和直接 SIGTERM 兩種情況，status 的 ts／ok／reason／ever_ok 均不變；另測輪換階段 timeout 仍寫失敗、status 寫失敗仍嘗試 roster 且 exit 1、兩個方向抓取失敗與一般例外，及預設 timeout 隨常數導出。
  觀測：腳本只對 stderr 輸出固定白名單 warning，timer 讓 stderr 繼承 lgwd 的 stderr，由 systemd journal 收集，`journalctl -u llmgateway.service` 可查；不得轉送 gh stderr、例外原文或檔案內容，stdout 仍丟棄，無 pipe 堵塞問題。`llmgwctl check` 新增獨立唯讀 roster 檢查：檔不存在或超過 1800 秒未更新列 todo；檔存在但無法解析列 fail；有效且未過期列 ok；由於每次驗證成功都重新安裝，mtime 超過門檻是該段時間沒有成功安裝的訊號；仍須考慮 timer 停用、時鐘或檔案被外部更改等因素，不能單憑此判定失敗原因。回滾到不支援 roster 的版本檢查項標不適用。測試固定 warning 確實進 service stderr、gh 輸出 canary 不洩漏、check 缺檔／壞檔／舊檔／有效檔與回滾；不新增 status 檔。
- **C-6**：測試新 lgwd 尚無名冊檔時舊端點不變且名冊端點 503；測試新 role-sync 從 keys 收到名冊 404 時仍照原契約更新輪換表。另以版本組合整合驗證舊 lgwd 忽略獨立檔、舊 role-sync 不抓新檔（不能以單一新版單元測試宣稱已證明）。建議先建立並驗證 keys 首版、部署新 lgwd/role-sync，再驗端點及升 sidecar；順序非硬依賴，回滾時另檔可留存。
- **C-7**：lgwd 的 `Gateway` 持有 roster 快照、stamp、lock 與 warned stamp，啟動載入有效名冊；透過 `roster_provider` 注入 `RegistryService`，並讓 `_Current.__getattr__` 呼叫 `reload_roster_if_changed()`。類似輪換表的少量重複不強制抽象。名冊不提供 tag fallback。每次查詢以鎖保護 stat stamp 與不可變記憶體快照，參照現有 `_stat_stamp`（inode、mtime、size）及輪換表 reload：有變更時重讀並驗證，成功整份交換；失敗不推進成功 stamp，保留最後有效快照、每個壞 stamp 最多警告一次，後續請求重試；啟動無有效快照時 503，檔案刪除或壞掉後已有快照仍提供舊快照。查詢不打 keys 庫、不開子行程、不存 DB、不因時間過期。測試原子換檔、壞檔、刪除、修復、初次缺檔及併發讀取只見完整新舊快照。三條新路由的業務 200、單筆 404 `unknown_role`、三路由 503 `roles_unavailable` 均帶 `Cache-Control: no-store` 與 `Pragma: no-cache`；在 `_respond` 的成功路徑及 `ApiError` 路徑均設定，不改既有 resolve 的 200 no-cache 行為。認證／授權、未知路由與其他錯誤沿用現有標頭規則。測試三路由各自的 200 與 503，以及單筆 404 的兩個標頭，避免中間快取阻礙變更；不承諾即時同步，只在本地安裝後下一次查詢更新。

### 介面、授權及錯誤

- **C-8**：`GET /v1/roster/{role}` 匹配非空單一路徑 segment，與既有 roles 路由一樣先切 segment 再 URL decode 一次，精確比對解碼結果；不匹配空 segment、多 segment 或其他 method。查到回 200，body 恰為 `{"role":"PM","single":true,"default_harness":"atelier:worker-team-pm@v11","harness_required":true}`，role 來自名冊，不回 name 或其他欄位。測試六角色、大小寫、百分號編碼與多段路徑；三個新端點不定義 query，忽略全部 query（含重複、空值及 agent），仍按既有簽章涵蓋實際 target。測試無 query、重複未知參數、agent 與簽章竄改。
- **C-9**：授權通過後先判快照：無有效快照一律 503 `{"error":"roles_unavailable"}`；有快照但查無角色才回 404 `{"error":"unknown_role"}`。使用既有 `ApiError(404, "unknown_role")` 於此業務查詢，未知路由、舊 roles/resolve 與其他 404 繼續 `not_found`，不改全域 helper。測試缺名冊＋未知角色、名冊有值＋未知角色、未知路徑及舊端點，核對 status 和完整 body。
- **C-10**：路由採 `roster_list`、`roster_item`、`rotation` 三個獨立內部名稱；以單一固定常數 `_ROUTE_OP = {"roster_list":"roles", "roster_item":"roles", "rotation":"roles"}`，授權時用 `_ROUTE_OP.get(route[0], route[0])`，所有既有路由映射維持原 op。`_ROUTE_TEMPLATES` 對三名稱分別補 `/v1/roster`、`/v1/roster/{role}`、`/v1/rotation`；三路由傳給 authorize 的 role 與 agent 恆為 None，但呼叫既有 `authorize(..., "roles", agent=None, role=None)`；沒有 agent 可判 role-agent 矩陣，故只檢查 `ops` 含 `roles`，無新 op、無特殊放行或授權判斷分支。簽章仍綁實際原始請求 target，各自 route template 使用 `/v1/roster`、`/v1/roster/{role}`、`/v1/rotation`；先走既有 framing、驗章與模式 apply，再查名冊。enforce 無簽章照既有 401、缺 op 403、有 op 才查詢；warn 對無簽章或缺 op 記既有 would-deny 並繼續；off 不驗章。測試三模式、有效簽章有/無 op、缺簽章與不可用認證相依，檢查事件及固定 body；roles op 存在但 `permissions.roles` 限一角色的 principal 查其他角色及兩個整表均 200，沒有 roles op 的 principal 三端點均 403。不得把此路由的內部名稱直接當 op 傳給 authorize。
- **C-11**：已併入 C-8；編號保留，不另立契約。
- **C-12（跨庫契約說明）**：MLP sidecar 只在 HTTP 404 且 JSON `error` 精確等於 `unknown_role` 時回 unknown_role；其餘非 200（包括其他 404、401、403、429、5xx、非 JSON／缺碼）及連線失敗均 fail closed，其他 404 映射 503。Gateway 不做 sidecar 決定。MLP 須用 stub 測試，Gateway repo 僅驗自身回應，不宣稱跨庫已測。此條不是本 repo 可獨立轉紅的驗收測試。

### 本人限制與風險

不加新權限：route 映射到既有 `roles` op，沒有新增 ops 或授權例外；現有角色／agent 細限原本只在兩者均有效時適用，此端點沒有 agent，按共用函式只檢 op。這意謂已有 roles op 的呼叫方可讀全部名冊屬性，需在核准時明確認知。不加新狀態：只有獨立資料檔與記憶體快照，沒有 DB、角色生命週期或新 status 檔；新增錯誤碼是回應契約而非狀態機。無特例程式碼：新增端點與專屬業務查無結果必然要有路由和錯誤碼，但不修改共用授權規則、不替特定角色或 sidecar 加分支；如本人對任何端點專屬錯誤分支均視為特例，需裁定後才能實作。

漂移測試分散在公開 fixture 與私有 keys 的實檔檢查，跨庫無原子提交；未配置私庫 CI 時必須由 PMO 執行並回報，不能聲稱已自動防漂移。舊 sidecar 不消費此資料；新 sidecar 遇舊 Gateway 必須 503。首版內容（特別是 single、harness id 和 required）由 PMO 建立並確認，本設計不臆填。修改模型順位、角色 id、單席強制、harness 存在性、簽章角色及由名冊導出 `ROLES` 均不在範圍。

### 整表查詢契約

- **C-13**：`GET /v1/roster` 回 `{"schema":1,"roles":[{"role":"PM","single":true,"default_harness":null,"harness_required":false},...]}`；順序沿名冊檔陣列，與 C-8 單筆欄位一致，無有效名冊回 503 `roles_unavailable`。每次讀同一個不可變名冊快照，不受輪換表是否存在影響。測試單筆與整表一致、順序、缺檔及查詢期間換檔不混合版本。
- **C-14**：`GET /v1/rotation` 回 `{"schema":1,"roles":{"impl":[{"agent":"opencode","subscription":"opencode-zen","model":"example-model","effort":null,"tier":"free","family":"example","short_only":false,"unscored":false}],...}}`；以 `lgwd` 供 `resolve?role=` 使用的同一個有效 `RoleTable` 快照為唯一來源，所有 `SELECTABLE_ROLES` 的 JSON 鍵按 `SELECTABLE_ROLES` 順序序列化（JSON object 鍵序不具語意），每個 slot 保持選模快照順序，明列以上八欄，省略的兩個選填旗標序列化為 false。不得重讀原始 keys 或私庫、不重新選格、不按候選／呼叫者篩選、不另維護快取。無有效表回 503 `roles_unavailable`；沿用目前啟動 tag fallback、換檔與無效更新保留最後有效表，不把無名冊誤判為輪換表不可用。兩個整表各由最多 1 MiB 的輸入檔構造，補入預設旗標會增加輸出但仍與輸入同一量級，無需另設硬回應大小上限；測試大檔及 schema、字段、順序、預設值、讀者可還原有效快照、fallback、壞更新、無表、併發與 resolve 使用同一快照（同一次觀測，允許兩次請求間版本改變）。
- **C-15**：三個新路由共同按 C-10 和 C-8 認證、授權、query，no-store 範圍按 C-7（業務 200、單筆 404 `unknown_role`、503；認證／授權與其他錯誤不要求）；舊 roles 端點保持原狀。測試每個端點在 enforce 有／無 roles op、無簽章、warn 與 off，以及 query 和簽章竄改；以舊 reader 測有效輸入、缺 agent、未知角色回覆和原有授權未改變。
- **C-16**：回覆必須只由名冊和輪換表的白名單欄位建構；不輸出 raw JSON 的額外欄、key、token、環境變數、使用量、冷卻或私有資料。測試輸入／keys 中放不同 canary，檢查兩種整表與單筆的回覆及錯誤、log；靜態假資料測試不能取代 PMO 對實際名冊／輪換表的發布前審核。
