## ADDED Requirements

### Requirement: 無狀態 availability 探測指令
系統 SHALL 提供 `lgw-probe <id>:<ref> ...`，ref 僅為 `env:NAME`、既有登入目錄的絕對路徑或 `none`，不含憑證值；`env:NAME` 於探測行程環境缺值或為空時該管為 no_cred。每個有效引數同序產生一行 tab 分隔的 id、yes/no、usage 或 `-`、固定 reason、UTC cooldown_until 或 `-`；成功 reason 為 ok，失敗限 auth、network、timeout、parse、rate_limit、upstream_error、no_cred、bad_ref、unknown。無引數、未知或重複 id 的用法錯誤 exit 2 且不探測；有效輸入均輸出完成為 exit 0。輸出與 log MUST NOT 含憑證、上游或 CLI 原文。探測程式 MUST NOT 寫檔、持久狀態、呼叫 login／logout、搬移／複製／改寫／rename 登入憑證；CLI 自身的刷新僅允許在掛載的既有登入目錄內，agy token 不得 rename。每管無重試、各自隔離與硬逾時。

#### Scenario: 多管格式與隔離
- **WHEN** 一個合法引數成功、另一管逾時，ref 有 env: 前綴
- **THEN** 各管按引數順序輸出一行五欄，分別 ok 與 timeout，exit 0，不洩漏 ref 的值或上游原文

#### Scenario: 禁止登入與檔案寫入
- **WHEN** 以假 CLI、假憑證和檔案監看執行探測
- **THEN** 程式不寫登入檔、不複製或 rename token、不執行 login／logout，CLI 的允許刷新僅限原登入目錄；探測程式路徑的靜態掃描及執行紀錄均驗證此約束

### Requirement: CLI 探測交接
CLI 探測 SHALL 由 provider 使用者在拋棄式容器執行（codex、agy、claude 各一），同登入以 flock 至多一個；wrapper SHALL 於每行加 `probed_at`（第六欄），原子發布 `/run/llmgateway-probe/cli.tsv`。checker MUST 驗證交接檔與來源，只處理 `probed_at` 在 `[now-3600s, now+60s]` 內的行並帶 `probed_at` 提交；探測本身失敗（no_cred、bad_ref、環境故障）不提交。socket UID 授權 MUST NOT 擴大。

#### Scenario: 容器與目錄
- **WHEN** wrapper 執行三個容器並發布交接
- **THEN** 目錄 0750 provider:llmgw-checker、檔 0640 同 owner/group、oneshot 後保留；claude 僅以原版 Claude Code 帶 `CLAUDE_CODE_OAUTH_TOKEN`，經 `--env-file`（值不在 argv）；不複製登入

#### Scenario: 不可信及過期交接
- **WHEN** 交接是 symlink、錯誤 owner／mode、重複 id、超過 16 KiB、不是六欄或非四個 CLI id、probed_at 不在 `[now-3600s, now+60s]`
- **THEN** checker 拒絕受影響資料並只記固定碼，不提交或清除冷卻

#### Scenario: unit 與 socket 邊界
- **WHEN** provider 執行容器探測、checker 讀交接、服務重啟或 unit 結束
- **THEN** provider 不取得 socket 寫入權，檔案在 oneshot 後可讀且重開機可消失；不完整交接不公開

### Requirement: socket commit 的 probed_at
availability socket 的 api／probe 完整 commit SHALL 接受選用 `probed_at`（`Z` 結尾 RFC 3339，探測開始時刻，於請求送出之前取得）：帶時快照 `checked_at` 取 `probed_at`，未帶維持提交時刻。越界 MUST 回 `invalid_request`；不晚於現有快照 `checked_at` 的 MUST 回 `stale_seq` 且不寫入；冷卻清除以 audit `ts` 對 `probed_at` 判斷。不增權限、表或持久狀態。

#### Scenario: 越界與適用範圍
- **WHEN** `probed_at` 晚於提交時刻 60 秒或早於 3600 秒，或 manual／特殊提交帶 `probed_at`
- **THEN** 回 `invalid_request`，不改 DB

#### Scenario: 冷卻清除判斷
- **WHEN** available=true，且該管（整管或 model）有 `ts` 不早於 `probed_at` 的 cooldown／cooldown_replace audit 列（同秒視為較新）
- **THEN** 不清冷卻、結果轉 false／rate_limit；未帶 `probed_at` 沿用 start_seq 規則

#### Scenario: 重播被擋
- **WHEN** 同一 `probed_at` 的 commit 第二次提交，或 `probed_at` 早於現有快照 checked_at
- **THEN** 回 `stale_seq`，快照、stats、冷卻皆不變

#### Scenario: 探測開始後登記冷卻
- **WHEN** 冷卻於 `probed_at` 之後（含探測進行中，或同秒）登記，隨後帶該 `probed_at` 的成功 commit 到達
- **THEN** 不清冷卻，快照為 false、reason `rate_limit`，checked_at 為 `probed_at`

#### Scenario: 舊 checker
- **WHEN** 不帶 `probed_at` 的 commit
- **THEN** 與現行行為相同（提交時刻蓋章、start_seq 判斷）

### Requirement: Zen 探測提交與優先序
socket MUST 允許既有 llmgw-checker uid 提交 opencode-zen 的 api／probe commit（刪除原拒絕特例）；manual 仍僅 root。較新 `checked_at` 勝；讀取端「不過期」只適用 source=manual 的列。

#### Scenario: 手動與探測競態
- **WHEN** Zen 手動 true 後，有更新 `probed_at` 的探測 false；或探測後再手動；或 `probed_at` 早於手動 checked_at 的探測
- **THEN** 分別為探測勝（之後依窗口過期）、手動勝且不過期、探測被拒（`stale_seq`）

### Requirement: 探測憑證抽取
系統 SHALL 提供僅 root 可執行、無參數的 `llmgwctl probe-keys sync`，以 `lgwd/keys.py` 同一解析讀 keys.env，只抽白名單鍵到 `checker-keys.env` 與 `probe-cli-keys.env` 兩個衍生檔；輸出 MUST NOT 含值，非白名單鍵 MUST NOT 外流。`llmgateway-availability.service` 與 CLI probe service MUST 於啟動前以 `ExecStartPre=-+` 執行，失敗不阻擋啟動。


#### Scenario: 白名單、改名與缺鍵
- **WHEN** keys.env 含白名單鍵、非白名單鍵（含 claude-company）與缺少的 Zen 鍵，root 執行 sync
- **THEN** 只有白名單鍵依目標檔寫出（claude token 改名），非白名單 canary 不出現在任何輸出或檔案，缺鍵省略該行並顯示「缺」，檔案 mode／owner 如規定且輸出不含值

#### Scenario: 白名單與目標檔
- **WHEN** root 執行 sync
- **THEN** OLLAMA_API_KEY、OPENCODE_ZEN_API_KEY → `/etc/llmgateway/checker-keys.env`（0640 root:llmgw-checker）；CLAUDE_PERSONAL_OAUTH_TOKEN 改名 CLAUDE_CODE_OAUTH_TOKEN → `/etc/llmgateway/probe-cli-keys.env`（0640 root:`LLMGW_PROBE_CLI_GROUP`）。

#### Scenario: 寫入方式
- **WHEN** 寫衍生檔
- **THEN** 以暫存檔、fsync、rename 原子寫；缺鍵、空值或含不安全字元的值省略該行（輸出「缺」或「拒絕」）；值不進 argv、log 或例外訊息；衍生檔可丟棄重生

#### Scenario: 冪等、輪替與失敗
- **WHEN** 再次執行內容未變；或 keys.env 輪替；或 keys.env 解析失敗；或寫入中斷
- **THEN** 未變不改檔（inode、mtime 不變）；輪替後更新為「已更新」；解析失敗與中斷不留半檔、保留既有衍生檔

#### Scenario: 探測憑證缺失不提交
- **WHEN** probe-cli-keys.env 缺 CLAUDE_CODE_OAUTH_TOKEN，claude 探測回 no_cred
- **THEN** 不提交該管結果，原快照過期後依批 1 冷卻推算

### Requirement: 探測限流的整管冷卻
非 manual、非特殊提交的失敗結果為 `rate_limit` 時，daemon SHALL 在同一交易登記整管冷卻；有重置時刻沿用該時刻的既有驗證，無重置時刻則使用提交時刻加政策 `probe_rate_limit_default_cooldown_seconds`（缺省 1800 秒，正整數且不超過 `until_max_ahead_seconds`）。快照保留原始空值；冷卻只取較晚時刻、寫入時 audit 使用提交時刻，重放不得延長或重複寫 audit。下一輪成功探測依既有規則清除整管冷卻。
