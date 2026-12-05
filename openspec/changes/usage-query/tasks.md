# tasks：Gateway 內建訂閱用量抓取器與可用性查詢介面（#389 v2）

契約編號 `C-1`～`C-19` 見 `design.md` §6；實作 PR 須待本設計經非作者審查並由本人裁定開放問題（先做哪些管、本人放置哪些憑證、以及 Q1～Q4）後才開工。若本人變更選擇，須同步修改對應的 `design.md`、`spec.md` 與本檔。

## 0. P0：本設計（文件）

- [x] 0.1 產出並更新 `openspec/changes/usage-query/`（`proposal.md`、`design.md`、`specs/usage-query/spec.md`、`tasks.md`）。
- [ ] 0.2 非作者審查與本人定案開放問題（先做哪些管、放置哪些憑證、Q1～Q4）。

## 1. P1：訂閱 Map、`CredentialMaterial` 與 Fetcher/Adapter 介面重構（依存 P0）

- [ ] 1.1 `lgwd/keys.py`：新增 `CredentialRef`（`env_key` | `systemd_cred` | `file` | `dir` | `none`）與 `CredentialMaterial`（`__repr__` 恆回 `"<CredentialMaterial>"`）；實作 `SubscriptionMap` 載入與路徑安全驗證（拒收 `..` 與非受控路徑，相容既有 `KEY_NAMES`）。`lgwd/keys.py:41` 目前拒絕不在 `KEY_NAMES` 的鍵（`unknown key`），若要用獨立 `OPENCODE_GO_API_KEY` 須先擴充 `KEY_NAMES`；`systemd_cred` 與 `deploy/units/llmgateway.service` 的 `LoadCredential` 目前尚未實作，由本項新增。
- [ ] 1.2 `lgwd/usage.py`、`lgwd/usage_claude.py`、`lgwd/usage_openrouter.py`、`lgwd/usage_ollama.py`：將既有 `UsageFetcher` 統一為接收 `CredentialMaterial` 之 Adapter 介面；新增統一 log 遮罩 helper，確保任何例外、子行程錯誤與回應皆不含憑證值。
- 驗收契約：`C-8`（Adapter 例外／canary 不洩密）、`C-12`（失敗隔離與快取過期）、`C-16`（訂閱 Map 驗證與路徑安全）。

## 2. P2：多管 Adapter 擴充（第一梯隊＋第二梯隊，依存 P1）

- [ ] 2.1 **第一梯隊** `lgwd/usage_ollama.py`（＋`PIPE_TABLE`）：擴充解析 `ollama-cloud` 新方案 `included.balance_usd`、`included.allowance_usd`、`included.period.until` 與 `purchased.balance_usd`，同時保留 legacy `session`/`weekly` 相容。
- [ ] 2.2 **`opencode-go`（官方文件有端點，優先）**：新增 `lgwd/usage_opencode.py`（`OpenCodeGoUsageAdapter`），打 `GET https://opencode.ai/inference/go/v1/usage`（來源 `opencode.ai/docs/go`），擴充 `PIPE_TABLE` 與內部窗口以解析 `rolling`／`weekly`／`monthly` 的已用 `percent`／`resetsAt`，依 §4.4 計算各窗剩餘與可用性；`[本人單次授權]` 放 key 後實測確認。
- [ ] 2.3 **第二梯隊（依本人裁定與實機驗證結果啟用）**：
  - `[本人單次授權]` 實測 `chatgpt-personal`（獨立 `CODEX_HOME/auth.json` + `codex app-server` `account/rateLimits/read`，回應欄位為推論）與 `claude-company`（`setup-token` `rate_limits`，依官方文件預期不吐，實測為確認）。
  - 視實測結果新增 `lgwd/usage_codex.py`（`CodexUsageAdapter`）；未能取得者維持 `UnsupportedAdapter`（`not_applicable`）；`agy` 的 headless `/usage` 可用性亦列待實測。
- [ ] 2.4 **文件更新（本 change 不改 docs 以外檔案，於實作 PR 處理）**：`docs/research/quota-signals.md:151` 與 `docs/research/review-notes-v0.md:96` 把 `/zen/go/v1/usage` 當未確認，須更新為官方 `inference/go/v1/usage`（`docs/go` 已列）；`docs/research/quota-signals.md:123` 同步。
- 驗收契約：第一梯隊 `C-17`、`C-18`、`C-8`、`C-12`；選配 Codex 僅啟用時驗 `C-19`，不阻擋 Go。

## 3. P3：DB Additive 遷移、受控冷卻寫入與 `RegistryService.availability`（可與 P2 並行，依存 P1）

- [ ] 3.1 `lgwd/store.py`：`cooldowns`、`model_cooldowns` 新增 `recorded_by`、`recorded_at`、`signal`、`context_seq`（additive `ALTER TABLE ADD COLUMN`）；`audit` 新增 `signal`、`claimed_reporter`、`writer_gen` 並建索引 `idx_audit_sub_action_seq`。實作同 `Store.txn()` 快照內防 ABA 檢查（`cooldown_detail`、`model_cooldowns_detail`），保留 `model_cooldowns_of` 3 欄不變。
- [ ] 3.2 `lgwd/registry.py`：`register_cooldown` 驗證白名單 `reporter`／`signal` 與寫入 `writer_gen="v2"`、`context_seq`。
- [ ] 3.3 `lgwd/providers.py`（或 `lgwd/policy.py`）與 `lgwd/registry.py`：定義靜態 `QUOTA_BUCKETS`、`bucket_for(sub)`、`is_multi_pipe(sub)`，並實作 `RegistryService.availability(...)`（只讀快取＋SQLite，零上游 I/O），不改變 `resolve` 與既有端點。
- 驗收契約：`C-3`、`C-4`、`C-5`、`C-6`、`C-7`、`C-9`（DB/Service 層）、`C-10`、`C-11`。

## 4. P4：HTTP 路由 `GET /v1/availability` 與認證授權（依存 P3）

- [ ] 4.1 `lgwd/auth_registry.py`、`lgwd/auth_authz.py`：暫定 Q1 方案 A——`OPS` 新增 `"availability"`，授權檢查 `op == "availability"`。
- [ ] 4.2 `lgwd/http.py`：新增 `_ROUTE_TEMPLATES["availability"] = "/v1/availability"`、`_match_route`、`_availability_query` 與 `_respond` 分派，納入 `off`/`warn`/`enforce` 三模式（`403` 先於 `400`）並修正 `lgwd/http.py:460` 過時註解。
- 驗收契約：`C-1`、`C-2`、`C-6`、`C-8`、`C-9`、`C-10`、`C-13`。

## 5. P5：`lgw.client`、`lgw.signals` 與 `llmgwctl availability`（依存 P3、P4）

- [ ] 5.1 `lgw/client.py`、`lgw/signals.py`：新增 `Client.availability(...)`、擴充 `Client.cooldown(..., reporter=None, signal=None)`；`Signal` 新增選填白名單 `signal` 並於工廠預設填入；依存 #390 PR-1（分類 scope 先合；Signal 型別不動 scope）。
- [ ] 5.2 `lgwctl/availability.py`、`lgwctl/cli.py`、`lgwctl/cooldown_clear.py`：新增 `llmgwctl availability` 子命令（`--subscription`、`--role`、`--agent`、`--data`、`--json`；結束碼 0/1/2）；`cooldown-clear --until` 補齊 `writer_gen="v2"`、`cli:<os_user>` 與 `context_seq`。
- 驗收契約：`C-9`（CLI）、`C-14`、`C-15`。

## 依存與可部署順序

```
P0 (設計審查＋本人定案)
 └─▶ P1 (訂閱 Map＋CredentialMaterial＋Fetcher/Adapter 重構)
      ├─▶ P2 (多管 Adapter 擴充：第一梯隊 Ollama USD＋OpenCode-Go；第二梯隊 [本人實測] Codex／Claude company 等選配)
      └─▶ P3 (DB 遷移＋受控冷卻＋RegistryService.availability) [可與 P2 並行]
           └─▶ P4 (HTTP GET /v1/availability＋認證)
                └─▶ P5 (lgw.client＋lgw.signals＋llmgwctl availability)
```

- **正式機部署順序**：`P1` → `P2` → `P3` → `P4`（新 `lgwd` 先上線）→ 更新認證名冊加入 `"availability"` op → 部署 `P5`（新 `client`/`llmgwctl`）；`[本人單次授權]` 依 §3 放置憑證並執行 `llmgwctl check`。
- **退版順序**：若須降級 `lgwd` 至不認得 `"availability"` 的舊版，**必須先安裝移除 `"availability"` 且世代號更高的名冊**，確認載入後再降級 `lgwd`。

- 全 repo 的私有鍵庫名稱不在本 change 範圍。
