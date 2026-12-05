# LLMGateway#390 客戶端自動切換設計

## 現況與範圍

`Client.resolve_role` 已透傳 409 的 `until` 與 `skipped`，`Client.cooldown(id, until, model=None)` 已支援整把與單模型。Gateway 選格後授權失敗會早退 403；取 key 與 deployed 檢查一致，取 key 失敗主要是 reload 競態。v1 不改此行為，因此 403 不代表後續格不可用。若事故發生在第一次 resolve 之前且 Gateway 已知 subscription 冷卻，現行 resolve 本來就會跳過冷卻格；需有符合模型、隱私、部署及授權條件的下一格。`open_with_fallback` 處理的是冷卻在 opener 之後才被發現的情況，並提供呼叫端自行重試的迴圈。事故原因仍待原始證據，不能宣稱本方案已解決事故。

## 客戶端契約

`open_with_fallback(client, role, task_length, opener, *, model=None, data=None, exclude=None, exclude_family=None, ref=None, max_attempts=8, max_ahead=24h, now_fn=None, throttler=None)` 使用現有介面；`throttler` 預設為程序共用的 `CooldownThrottler`（供測試隔離注入）。`task_length` 缺（`None`）、`max_attempts` 非正整數、`max_ahead` 非正的 `timedelta`、`exclude` 傳入 `str`／`bytes`，以及 `now_fn` 在入口呼叫時拋例外或未回傳 aware `datetime`（`TypeError`），均在任何 resolve／網路呼叫前拒絕。初始 `exclude` 保留並在每次失敗後加入選中 subscription，明確傳入的 `exclude_family` 原樣轉送，預設不傳。

每次 resolve 成功後呼叫 `opener(handle)`；`Handle` 提供啟動所需資料，以「拒絕序列化（`pickle`／`copy`／`deepcopy`／`json` 皆拋 `TypeError`）＋`repr`／`str` 遮蔽」實現憑證保護。opener 成功只回 `OpenResult(info: dict)`，`info` 須為可 JSON 序列化的 `dict` 且僅可含呼叫者確認不含秘密的 JSON 值，禁止憑證、env、handle 或私人錯誤原文；這是呼叫者的信任邊界，函式庫無法自動判斷任意內容是否為秘密。結果的 `selected` 僅含 `slot`、`subscription`、`model`、`agent`，另含安全的 `OpenResult.info`、`attempts`、最後 `skipped`、`until`、`error` 和 `gateway_error`；`gateway_error` 只保留符合 `^[a-z_]{1,40}$`（`fullmatch`）的 Gateway 原始安全錯誤碼，不符或無 Gateway 409 時為 `None`，不含回應原文或秘密；不含 `handle`。`lgw/fallback.py` 本身無 log 呼叫；`trail` 每筆含 `at`（請求時間，UTC ISO-8601；clock 失敗時為 `None`）、識別資訊、分類碼、例外類別名與登記狀態。

失敗以 `OpenFailed(agent, text)` 表達，text 僅供分類；例外 `args`、`str`、`repr` 不得包含 text，模組無 log 呼叫；函式內不 re-raise opener 例外，也不鏈接含秘密的例外（分類與登記在 `except` 之外執行，不讓隱式 `__context__` 串上 opener 失敗）或記錄 traceback locals。只捕捉 `Exception`，`BaseException`（如 `KeyboardInterrupt`、`SystemExit`）直接往外拋；非 `OpenFailed` 的 `Exception` 視為 `unknown`，不能讀取或記錄其訊息（`str`／`args`）或 traceback，結果僅保留例外類別名稱（不含 `str`）。`classify` 或 `register` 若拋出 `Exception`，同樣視為 `unknown`、只留例外類別名稱、不登記冷卻、不外洩訊息。canary 檢查結果、例外 `str`/`repr`、格式化 traceback 與 log。opener 自身亦負責不記秘密。

迴圈：resolve → opener → 分類 → 有需要時盡力登記 → 將 subscription 加入本輪 exclude → resolve。開員成功即停止；若 opener 成功回傳但非 `OpenResult` 或 `info` 不是可 JSON 序列化的 `dict`，立即停止並回傳頂層 error `opener_invalid`（不續試，因為開員可能已成功）。409 原樣帶回其 until/skipped，頂層 error 為 `exhausted_chain`，並以結構化 `gateway_error` 保留符合 `^[a-z_]{1,40}$` 的原始 Gateway 錯誤碼（如 `no_candidate`、`not_deployed`，以及舊版 Gateway 判讀保留的 `cooling`，見 `openspec/specs/registry-errors/spec.md:91-99`；新版冷卻情境改由 `skipped` 中的 `subscription_cooling` 驗證；註記 `lgwd/registry.py:377` 仍回 409 `cooling` 與主規格不符屬既有問題、不在本 change 修改，A-6 不得依賴它）；resolve 回應的 400（政策拒絕）、401、403、404 為 `policy_rejected`，停止且不登記；503、傳輸失敗或其他非 409 的服務失敗為 `unreachable`，停止；resolve 回 200 但 `meta` 非 dict、`subscription`／`agent` 非字串或 `env` 非 dict 時，亦立即停止並回傳頂層 `unreachable`，不開員、不登記（對照 `lgw/fallback.py` `_selected_from`；與「`meta` 無 `model` 不停止、僅將 `selected["model"]` 設為 `None` 並照常開員」不同）。達 `max_attempts` 返回 `max_attempts`；若服務仍回已試過的 subscription，返回 `exhausted_chain` 防止重複開員。attempt 數只計實際 opener 呼叫。until 僅轉送 Gateway 值，不自行保證有下一格。

本輪所有失敗（含 `unknown`、model scope）都排除整把 subscription：agy 一支模型限額會使同訂閱其他模型本輪也被排除。model scope 登記冷卻的 model 一律取 resolve 回傳的選中格 model（Gateway 原樣 id），不用 opener 或 caller 的值；`meta` 無 `model`（或非非空字串）時視為「拿不到 model」（`selected["model"]` 為 `None`），若 `scope=model` 但拿不到 model，則不登記冷卻（`cooldown="skipped_no_model"`）、本輪仍排除整把並記錄。下一次獨立 resolve 若 Gateway 已有該模型冷卻即可正確跳過該模型。登記失敗時沒有跨請求的這項緩解。

## 分類、時間與節流

`signals.py` 擴充 agy 額度規則與 `scope=subscription|model`，保留既有 agent 分類；明確單模型限額使用 model，其餘 exhausted 預設 subscription。transient 請求 model scope 的 now+120 秒；exhausted 使用解析重置時刻，無解析值、解析時刻落在過去或為無效字串時採同一路徑請求 now+1 小時；unknown/normal 不登記。所有請求期限截斷到 client 注入的 `now + max_ahead`（預設 24 小時）。此值不是伺服器政策的保證：時鐘偏差、政策較小或舊版不支援都可能拒絕。cooldown 登記（`POST /v1/subscriptions/{id}/cooldown`）回應的 400（例如 `until_out_of_range`）、其他 HTTP 拒絕、舊版不認 model 登記及傳輸失敗→不登記、均不阻止本輪本地排除並繼續；不得降級成意外的整把登記。記錄失敗狀態但不含 response 原文。Gateway 同層只延長冷卻：120 秒是請求值，該層有效期限為既有與新值較晚者；整把冷卻另行生效，不能保證實際只冷卻 120 秒。

process 內節流 key 為 `(subscription, scope, model if scope == model else None)`，成功登記後才快取 `(until, cached_at)`；60 秒內 `new_until <= last_until + 30s` 才略過，否則重送；失敗不快取。不同 scope 不能互相節流，過期後重送以容許外部清除。併發實作須同步檢查與更新以避免風暴；節流是盡力而為，跨 process 不保證去重。

在 `lgw/signals.py` 的 `Classification` 新增具預設值的 `scope`，由 `classify` 填入；保留既有建構方式與呼叫相容。`Signal` 是另一個型別，本 change 不修改 `Signal`，也不給 `Client.cooldown` 加 signal 參數（cooldown 登記 v1 不傳 signal）。#390 v1 與 #389（usage-query v3）無依存；#389 v3 輸出面日後可作為後續 change 的 `AvailabilitySource` 資料來源。

## MyPMO#634

- 私有 repo 的 data：Gateway 缺省為 real 並與 role floor 取較嚴者；呼叫者仍須正確宣告。sidecar／Atelier 應依 repo 能見度帶 data，私有 repo 用 real。Gateway 額外檢查列後續，不在本 change 實作。
- agy 隊員 harness 回「沒有未完成的工作」：轉 sidecar／harness 查證；換模型重開掉任務脈絡是待驗假設，應確認並保留任務簡報。
- agy 輪換表的 model 已含後綴、effort 必為 null，載入時驗訂閱 allow；`-high` 來自 sidecar `<model>-<effort>` 轉換只是待驗假設。轉 sidecar 檢查使用 Gateway model 原樣，以及 MLP 的 `review_eligible_models` 與 rev 鏈對齊；Gateway 驗審查清單須先取得權威清單，列後續。

## 後續

提議 PM 依工單規則另開後續 change／issue，涵蓋 Gateway 逐格容錯、`exclude_model`、`cooldown_max_ahead_seconds`、可插拔 `AvailabilitySource` 與上述 #634 Gateway 檢查。下列為第二輪審查原文需求清單，並非 v1 規格；需重新設計、跨 repo 協調及驗證：

**H1．授權偽碼不能直接運作，且混合原因會把授權拒絕降為 409。** design:114 原文 `if not authz(slot.agent):`；現行 `http.py:533-537` 的 `authorize_slot` 成功時回 `None`，enforce 拒絕時先 `settle(verdict)` 回應再拋 `_Responded`，不是布林 predicate；warn 下還會 settle 一次，後續不再能對實際選中格正確 settle。逐字實作會把成功視為 false 或仍早退。又 design:117-118「若所有格僅因 forbidden 排除則 403」：先前 cooling／excluded 加上一個未授權但可用格，現行先選該格並 403，新設計則回 409；key 與 authz 順序亦倒置，兩者同時失敗時現行先 403。需明定純判斷、只在最終決策 settle 一次的 off/warn/enforce 回呼契約、混合原因與權限資訊揭露策略，納入 HTTP 整合正負例及稽核。

**H2．理由字串不變不足以保證 409／skipped 原樣。** design:100「依優先序回傳狀態與最晚 `until`」、:117「規則不變」，spec:34「409 分桶與既有行為逐字相同」。現行 `registry.py:345-363` 對 *每格* 先合併 subscription/model/usage 的最晚 until，然後才按 model mismatch、privacy、short_only、exclude、family、not_deployed、三種冷卻的先後取第一 reason；即使 reason 是 excluded 或 privacy 也帶 until。`:374-380` 更用 excluded/short_only 的 until 算 no_candidate。若 AvailabilitySource 只在 availability reason 命中時提供 until，既有 excluded 格會丟 until，409 body 改變；若先檢查 availability 也會改 reason。A-4 僅測各自冷卻，未測同格重疊及非冷卻 reason 的 until。另 reload 競態時舊版直接 409 not_deployed、新版可選後格是刻意改變，不能宣稱所有輸出原樣。請列明原先九項順序、所有格 lift 計算及原 409 優先級，區分刻意變更並加混合表格測試。

**H3．重複 exclude_model 與正式規格及升級順序衝突。** design:105 原文「`exclude_model=<subscription>/<model>`，可重複」；`openspec/specs/resolve/spec.md:87-88` 要求同一 query 重複 400，`http.py:226-248` 的已知參數均如此，C-902（:256-262）依形狀錯誤跳過授權。必須明確修改既有 resolve 規格及 rolequery/parser、重複／空值／百分比編碼／斜線及畸形值、非 role 請求語意，並定義 C-902 是保留還是例外，覆蓋 off/warn/enforce。舊 Gateway 將未知 query 忽略（resolve spec:80-81），新 client 對舊 server 的 model 排除會被忽略而重選同格，按 D2:74 提前停止，故需要明確伺服器先升級／能力協商與退版測試。此仍是既有 resolve op，`auth_registry.py:55`、`auth_authz.py:64-65,77-84` 看不出需要新增名冊 op；須保留原 principal/role/agent 授權，不應因此加權限。回應欄位也須明定 200 的 meta 或頂層、409 位置與舊端忽略規則。

**H4．上限算法對合法政策會產生過去時間，120 秒也可能被拒。** design:85 原文「截斷至 `now + (值 − 3600s)`；取不到值時… `3600s`」，:82「登記單模型 `120s`」。`policy.py:309-311` 只要求正整數：上限 3600 時截到現在、低於 3600 時截到過去；`registry.py:468-480` 拒絕過去或超出上限，且 client/server 時鐘差與傳輸延遲令邊界更脆弱。上限 60 秒時 transient 120 秒也被拒；舊 server 不回欄位而 fallback 3600 不能保證政策允許。需定義有界正安全餘量、小上限／時鐘偏差／未知上限的降級（必要時不登記仍繼續排除）、登記失敗處置及測試。A-10 的 86400 與 A-11 不足。

**M1．允許非授權 slot 的資料進 skipped 的安全界線未定。** spec:14-16「第 1 格記進 `skipped`（不洩漏權限細節）」但現行記錄含 subscription、model、slot（`registry.py:363`），`forbidden` 本身也暴露權限結果；需定義授權前可否向 caller 回傳這些值，及 403 audit／警告模式行為，測 mixed forbidden 與 success。

**M4．#389 資料流與跨分支依存已脫鉤，後續接入仍須另行設計。** #389 v3（`usage-query`）已改為獨立 checker 行程寫入 `availability_snapshots` 並提供唯讀 `GET /v1/availability`（#389 v3 design 已明寫「#390 v1 不消費此端點」），#390 v1 與 #389 無依存。若後續 change 要將 #389 v3 輸出面作為 `AvailabilitySource` 資料來源並接入 `resolve`，仍須明確指定內部讀取來源、誰寫 usage cache／誰能 POST cooldown、bucket 到 model 的映射與責任邊界。

與 #389 v3 對接須於後續 change 明確指定上述邊界與內部來源設計。上面的 H1／H2 需加入授權回呼、混合原因與 skipped/until 逐字測試表；H3 需處理正式 resolve 規格、parser、升級順序；H4 需處理政策上限與降級。
