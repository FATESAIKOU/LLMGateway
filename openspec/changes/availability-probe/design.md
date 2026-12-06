## 認證位置（每管一行，只放位置、不放值）
```
ollama-cloud:env:OLLAMA_API_KEY
opencode-zen:env:OPENCODE_ZEN_API_KEY
claude-personal:env:CLAUDE_CODE_OAUTH_TOKEN
chatgpt-personal:<容器內 CODEX_HOME 目錄>
antigravity-gemini:<容器內 agy 登入位置>
antigravity-claude-oss:<容器內 agy 登入位置>   # 與上一行同一登入，各自帶對應模型
```
本人決定（03:06Z）：以上五類一律每管真探測；冷卻推算只在探測本身失敗（含缺憑證、環境故障）時當退路（批 1 已有）。openrouter、opencode-go、groq、claude-company 仍不探測、不輸出。

## 範圍與依存
依賴 availability-binary 批 1；先合併／封存基底後整合 spec。API 管（ollama-cloud、opencode-zen）由 llmgw-checker 執行；CLI 管（chatgpt-personal、antigravity-gemini、antigravity-claude-oss、claude-personal）由 provider 使用者在與 worker 同映像（mlp-worker-default，已含 claude-code）的拋棄式容器跑，**codex、agy、claude 三個容器各一**（失敗隔離）。claude 探測只用原版 Claude Code 帶 `CLAUDE_CODE_OAUTH_TOKEN` 打最短 request（守訂閱條款）；主機沒有 claude CLI、也不裝。既有 Go adapter 不再被排程。憑證值不經 AI、不進 repo、不上命令列，只經 root 的確定性抽取步驟（C-11）落到限權衍生檔。下列 C-n 可用 fake clock、fake HTTP、fake CLI、fake socket 與無秘密 fixture 轉紅。

- **C-1 介面**：`lgw-probe <id>:<ref> ...` 按第一個冒號切分，ref 僅 `env:NAME`（NAME 符合 `[A-Z_][A-Z0-9_]*`）、絕對登入目錄或 `none`；各管方法只接受其正確種類。各引數同序輸出五欄 TSV：id、yes/no、usage 或 `-`、reason、UTC cooldown_until 或 `-`。reason 成功為 ok，失敗限 auth、network、timeout、parse、rate_limit、upstream_error、no_cred、bad_ref、unknown（env: ref 的 NAME 於探測行程環境缺值或為空 → no_cred）；不輸出原文及敏感值，欄位不能含 tab／換行。usage 僅經驗證的數值及單位，無則 `-`。缺引數、未知 id 或重複 id 視用法錯誤 exit 2 且不探測；有效引數逐項無論成功失敗均一行、完成 exit 0。測試 env: 中第二個冒號、壞 ref、缺值、多管隔離及注入字元。
- **C-2 無狀態與安全**：程式不寫檔、不記狀態、不呼叫 login／logout、不搬、複製、rename 或改寫 token；CLI 本身為刷新可寫原掛載登入目錄，尤其 agy token inode 原地寫不可 rename（需以 fake CLI 與容器配置驗證，真 CLI 行為未驗證，若不符合則停用）。stdout 只許結果，stderr／journal 固定碼，不洩漏 argv 中 ref 以外的值、上游或 CLI 原文。探測路徑靜態掃描並以 fake executable 斷言絕不呼叫 login／logout；檔案監看探測程式不寫登入目錄、無其他寫入；CLI 可受限於已授權登入目錄的刷新寫入。
- **C-3 方法及限制**：ollama 用既有官方 balance API、Zen 以 `OPENCODE_ZEN_API_KEY` 向固定 HTTPS 官方端點及固定免費模型送一次最短 request（具體端點、模型須在實作以官方資料驗證並固定；不採任意 URL）；codex 原版 exec 和 agy 原版 CLI 各按固定模型最短 request；claude 以原版 Claude Code 在空暫存目錄、獨立 `CLAUDE_CONFIG_DIR` 與 `CLAUDE_CODE_OAUTH_TOKEN` 送最短 request（沿用 usage-query 的降載旗標、不用 `--bare`、`Reply OK.` 最短 prompt；**最短命令、旗標組合與成敗判定未實測，列入實機驗證清單**，不依賴 sidecar 的 `-p` 守門限制）。無重試；API 最多 10 秒、每個 CLI 最多 60 秒及進程群硬逾時；HTTP 白名單、限 body、禁轉址，子行程環境白名單、禁工具、隔離與安全成功判定沿用 usage-query。測試 401／429／5xx、timeout、壞 JSON、重導、惡意回應與單管錯誤不影響其他管。缺 key 回 no_cred；未知位置回 bad_ref；不把 ref 或任何值傳到其他管。
- **C-4 邊界映射**：實際 HTTP／CLI 對上游的明確失敗才提交 false，reason 同名（auth、network、timeout、parse、rate_limit、upstream_error、unknown）；ok→null。**探測本身失敗不提交**：no_cred（抽取檔缺該鍵）、bad_ref、執行環境故障、交接缺失／不可信／逾時，一律跳過並記固定碼，不清除已有快照，原快照過期後批 1 冷卻推算作退路；因此不保證故障當下立即推算。（此條取代先前 no_cred→auth、bad_ref→unknown 的映射，依本人「冷卻推只在探測本身失敗時當退路」；socket REASONS 與批 1 公開契約不變。）測試每個映射、跳過和舊快照窗口。
- **C-5 交接**：provider unit 的 wrapper 加每行 UTC 完成時間，輸出六欄 `timestamp<TAB>` + C-1 五欄，寫 `/run/llmgateway-probe/cli.tsv`，不把診斷、登入值或 stdout 原文寫入。RuntimeDirectory=llmgateway-probe、0750、owner provider:llmgw-checker；檔 0640、同 owner/group。以同目錄暫存檔完整寫入並原子 rename（僅交接檔，絕不操作 token），失敗不發布半檔；oneshot 須 `RuntimeDirectoryPreserve=yes` 使 checker 在 unit 結束後可讀，重開機可丟失。checker 以 no-follow 開啟固定路徑，驗證一般檔、owner/group/mode、檔案大小上限 16 KiB、嚴格六欄、只允許四個 CLI id（chatgpt-personal、antigravity-gemini、antigravity-claude-oss、claude-personal）、重複 id 整檔拒絕、嚴格 UTC；每列只接受完成時間在 `[now-300s, now+60s]`，未來過大／陳舊／損壞／無權限跳過並記固定碼。測試原子替換、symlink、超限、owner／mode 錯誤、邊界與中斷。5 分鐘窗口需要 timer 對齊和開機順序；若錯過安全地跳過，不能承諾每輪皆有結果。
- **C-6 並行冷卻保護**：現有 socket 的 start_seq 必須在實際探測前由 llmgw-checker 取得，並與結果可信地綁定；checker 不能等讀到交接檔才呼叫 start，否則探測期間登記的冷卻會被成功 commit 清掉。現指定交接只包含結果與時間，provider 不能用 socket，無既定的安全綁定機制；**在釐清前禁止 CLI 結果提交**。推薦另行設計 checker 發起／簽發單輪挑戰並在探測前取得 seq、交接驗證綁定與一次性消費；需評估其暫存協調狀態是否違反「不加新狀態」，不能假稱已獲授權。紅測試：探測啟動後登記整管或模型冷卻、再產生成功結果，提交不可清該冷卻且結果依 socket 為 rate_limit；偽造／重播挑戰必拒絕。
- **C-7 時間與重播**：現有 socket 使用 commit 時刻蓋 checked_at，不接受探測時間；重讀同一交接檔可將舊結果重蓋為新快照並延長有效性。**在可證明單次消費及不超出真實探測有效期前禁止 CLI 結果提交**；不可只靠 mtime 或五分鐘檢查宣稱恰一次。推薦一併設計可信單輪識別／消費記錄及 source timestamp 的精確投影；釐清其狀態與 socket 契約後補 spec。測試重複執行 checker、commit 失敗重試、崩潰、時間倒退、檔案重播與過期邊界，不可刷新過期結果。
- **C-8 Zen 衝突**：現有 `availability_socket.Writer` 明確拒絕 Zen 的非 manual commit，且批 1 的手動 Zen 永不過期；故不能聲稱現有 socket 不變即可提交 Zen 探測。PR-A 可實作獨立 Zen 探測，但預設不得向 socket 提交。建議另行核准最小 socket 協定修訂：仍只接受既有 checker uid，允許 Zen API 結果；明定手動結果優先或覆寫、probe TTL、舊版與回滾及冷卻並行語意。此會改 socket 行為、可能觸及特例，須由 PM／本人裁定；未裁定不實作該提交。測試現行拒絕及最終採用的手動／探測競態。
- **C-9 unit 與鎖**：`llmgateway-probe-cli.service` oneshot 與 timer 30 分鐘，provider User、群組與容器命令僅 host-specific drop-in，占位不啟用；wrapper 依序跑 codex、agy、claude 三個容器（每個 `--rm`、各自逾時，一個整體失敗只使該容器的 id 缺列）；claude 容器以 `docker run --env-file /etc/llmgateway/probe-cli-keys.env`（值不在 argv，只有該容器使用此檔，codex／agy 容器不帶）；每個登入各一 flock（兩個 agy 管共一把，codex 一把，claude 一把），由主機端 wrapper 在 `docker run` 前取得，鎖檔放在 `/run/llmgateway-probe/` 下，同登入同時最多一個探測行程；跨同一登入的探測行程共用鎖，失敗不重試登入；此鎖不保證與普通 worker 同步，普通 worker 刷新競態仍待驗。驗證鎖爭用時同登入最多一個、不同登入隔離、unit 探索 regex 接受兩新檔、安裝／升級／移除／回滾 timer 與 drop-in。API checker 仍 llmgw-checker，不把 provider 加入 socket 群組；SO_PEERCRED 不變。
- **C-10 端到端驗收**：不啟用待決提交路徑前可測探測及安全跳過；決議後假 CLI／假時鐘覆蓋成功、每種失敗、舊檔、不可信檔、並發登記、Zen manual 與回滾。僅 CLI timer 停止時 API 管仍工作；未有有效快照依批 1 冷卻推。30 分鐘每管每日約 48 次請求、可能消耗訂閱額度（含 claude-personal）。

- **C-11 `llmgwctl probe-keys sync`（確定性抽取）**：無參數、root 才可執行（否則固定碼、exit 2、不讀檔）。以 `lgwd/keys.py` 同一個 `_parse`（匯入，不複製）讀 keys.env；解析失敗（`KeyFileError`）整次中止、不寫任何檔、保留既有衍生檔。只抽白名單，其餘鍵（含 claude-company、openrouter、groq）一律不抽：`OLLAMA_API_KEY`、`OPENCODE_ZEN_API_KEY` → `/etc/llmgateway/checker-keys.env`（0640 root:llmgw-checker，同名）；`CLAUDE_PERSONAL_OAUTH_TOKEN` 改名 `CLAUDE_CODE_OAUTH_TOKEN` → `/etc/llmgateway/probe-cli-keys.env`（0640 root:`<PROVIDER_GROUP>`；群組名由 host-specific drop-in 設環境變數 `LLMGW_PROBE_CLI_GROUP` 提供，不寫死；未設時略過該檔並記固定碼，不使指令失敗）。缺鍵或值為空 → 省略該行（探測回 no_cred，依 C-4 不提交）；值含 systemd／docker env-file 會解讀的字元（引號、反斜線、空白、`#`、`$`、控制字元；允許字元集 `[A-Za-z0-9._~+/=:-]`）→ 拒絕抽取該鍵（視同缺，輸出「拒絕」）。原子寫：同目錄暫存檔（先設 0640 與 owner／group，再寫）→ fsync → rename → fsync 目錄；內容與 owner／mode 都不變則不改檔；兩個單位同時跑的結果相同，rename 原子，故不需另加鎖。輸出每鍵一行：鍵名＋「已更新／未變／缺／拒絕」，不印值；值不進 argv、環境（除非行程內變數）、log、例外訊息。衍生檔屬可丟棄重生，不納入備份；錯誤輸出僅固定碼。測試（暫存目錄、假 keys.env、假 root／群組）：白名單、改名、其他鍵 canary 不出現在任何輸出或衍生檔、缺鍵省略、壞字元拒絕、解析失敗不寫檔、未變不改檔（mtime／inode 不變）、mode／owner 漂移會修正、中斷不留半檔、輪替後更新、輸出不含值。
- **C-12 觸發與單位數（最少 unit）**：不新增預備 unit。`llmgateway-availability.service` 加 `ExecStartPre=-+/opt/llmgateway/current/<llmgwctl 路徑> probe-keys sync`；`llmgateway-probe-cli.service`（provider 使用者）也加同一行。`+` 讓該步以 root 執行並繞過 `ProtectSystem=strict`、`NoNewPrivileges`（需實機確認 `+` 與這些沙箱設定共存）；`-` 使抽取失敗不阻擋 checker／探測（沿用既有衍生檔，風險見下）。理由：sync 冪等且原子，兩個單位各跑一次成本極低，勝過新增一個 root 預備 unit 與兩個 `Requires=/After=` 順序依賴。每輪（30 分鐘）重抽，keys.env 輪替自動跟上，最多落後一輪。測試：unit 文字含該行與 `-+` 前綴；sync 失敗時 checker 仍啟動；兩單位同時跑結果一致。


## 附錄：給本人的貼上塊草稿（占位，不可直接執行）
由 release 安裝 service／timer；drop-in 由本人按 w3 回覆填寫，以下僅示意，不在未驗證前啟用。RuntimeDirectory 由 systemd 建立並維持到重開機；實際 Group 對應已存在 llmgw-checker，不授予 provider socket 群組。

```ini
# llmgateway-probe-cli.service（草稿）
[Unit]
Description=LLMGateway CLI probe
[Service]
Type=oneshot
User=<PROVIDER_USER>
Group=llmgw-checker
RuntimeDirectory=llmgateway-probe
RuntimeDirectoryMode=0750
RuntimeDirectoryPreserve=yes
UMask=0027
ExecStart=<HOST_SPECIFIC_WRAPPER_AND_CONTAINER_COMMAND>
```
```ini
# llmgateway-probe-cli.timer（草稿）
[Timer]
OnBootSec=<AFTER_CHECKER_PREPARATION>
OnUnitActiveSec=30min
AccuracySec=1min
Unit=llmgateway-probe-cli.service
[Install]
WantedBy=timers.target
```
```ini
# /etc/systemd/system/llmgateway-probe-cli.service.d/host.conf（草稿）
[Service]
User=<PROVIDER_USER>
ExecStart=
ExecStart=<HOST_SPECIFIC_WRAPPER_AND_CONTAINER_COMMAND>
```
claude 容器不掛登入目錄，只以 `--env-file /etc/llmgateway/probe-cli-keys.env` 帶 token；其餘 wrapper／容器須掛 provider 的 `$HOME/.local/state/mlp/codex` 至 `<CODEX_HOME>`、`$HOME/.local/state/mlp/agy` 至 `<AGY_STATE_DIR>`（共用來源、允許 CLI 刷新、不複製），以唯讀掛載 lgw-probe 程式；探測命令只接受路徑與 `env:NAME`，不放 key 值。不得啟用直到 unit 權限、容器形狀、C-6～C-8 已解決並測試。socket 路徑及 SO_PEERCRED 身分無新增權限；Zen 現有 socket 行為衝突如 C-8，不能用占位繞過。

只列 key 名、不印值（不由本工作 session 執行；`checker-keys.env` 現由 `probe-keys sync` 產生，抽取後可用同一指令檢查，`probe-cli-keys.env` 同理）：
```sh
sudo awk -F= '/^[A-Z_][A-Z0-9_]*=/{print $1}' /etc/llmgateway/checker-keys.env
```
只印等號前符合變數名的第一欄，不輸出值；不符合此格式的行不會顯示，不代表 key 必然缺失。

## 等 w3 的容器資料及風險
需確認映像／digest、容器 runtime 與 rootless 調用、provider UID/GID 映射、工作目錄、網路／DNS、最小環境白名單、兩個掛載的宿主及容器路徑與讀寫方式、CLI 及 lgw-probe 的可執行路徑／相依、工具禁用方式、timeout／進程群清理、flock 跨容器可見位置、agy token 原地更新驗證，以及 wrapper stdout／權限、systemd sandbox 相容性。未驗證前不猜容器命令。provider 同時持有共享登入，容器對該登入的權限大於 llmgw-checker；CLI 可能和 worker 同時刷新 token，探測鎖不約束 worker。claude 的最短命令與旗標、映像內 claude-code 版本、`CLAUDE_CODE_OAUTH_TOKEN` 被接受且不寫入持久檔、auth／rate_limit 的辨識，以及 `-+` 與 `ProtectSystem=strict`／`NoNewPrivileges` 共存，均**未實測**，列入實機驗證清單。

## 風險
- **provider 使用者持有 Claude 訂閱 token**（在 probe-cli-keys.env，0640 root:provider 群組，且 docker 參數／inspect 可見）；與其已持有 codex／agy 共用登入的風險同類，但多一把訂閱 token；token 外洩時由本人撤銷並輪替 keys.env。
- **額度消耗**：claude 探測每日約 48 次最短 request，消耗個人訂閱額度；與 codex、agy 同。
- **抽取時差**：keys.env 輪替後，衍生檔最多落後一輪（30 分鐘）才更新，期間舊 token 探測可得 auth 失敗而提交 false；`-+` 使抽取失敗時沿用舊衍生檔，亦可能長期過期，需監控 sync 固定碼。
- **衍生檔**：checker-keys.env、probe-cli-keys.env 為可丟棄重生的衍生檔（以 keys.env 為唯一來源），不手改、不備份；值內容限制字元集，拒絕的鍵視同缺。
- 缺鍵導致 no_cred 時依 C-4 不提交、退回冷卻推算，可能在無人察覺下長期使用推算；建議監控 sync 的「缺」輸出。
