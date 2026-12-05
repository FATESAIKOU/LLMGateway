# tasks：查詢各訂閱的餘額／可用性（#389）

契約編號 `C-1`～`C-15` 見 `design.md` §7；實作 PR 須待本設計經非作者審查並由本人裁定開放問題（Q1～Q4，目前暫定 A）後才開工。若本人改選 B，須同步修改對應的 `design.md`、`spec.md` 與本檔。

## 0. P0：本設計（文件）

- [x] 0.1 產出 `openspec/changes/usage-query/`（`proposal.md`、`design.md`、`specs/usage-query/spec.md`、`tasks.md`）。
- [ ] 0.2 非作者審查與本人定案開放問題 Q1～Q4（暫定 A）。

## 1. P1：DB Additive 遷移與受控冷卻寫入補齊（依存 P0）

- [ ] 1.1 `lgwd/store.py`：`cooldowns`、`model_cooldowns` 新增 `recorded_by`、`recorded_at`、`signal`、`context_seq`（additive `ALTER TABLE ADD COLUMN`）；`audit` 新增 `signal`、`claimed_reporter`、`writer_gen` 並建索引 `CREATE INDEX IF NOT EXISTS idx_audit_sub_action_seq ON audit (subscription, action, seq)`。新增專用讀取方法（`cooldown_detail`、`model_cooldowns_detail`），在同一個 `Store.txn()`（或同一句 SQL 快照）內讀取狀態列並檢查 `context_seq IS NULL` 或 `EXISTS (seq > context_seq AND subscription = S AND (整把 model IS NULL／單模型 model = M) AND action IN ('cooldown','cooldown_replace','cooldown_clear') AND writer_gen IS NULL)`，命中時將過時上下文投影為 `null`；保留 `model_cooldowns_of` 3 欄投影不變。
- [ ] 1.2 `lgwd/registry.py`：`register_cooldown` 驗證選填白名單 `reporter`（`("sidecar", "pm", "pmo", "operator", "other")`）與 `signal`（有限訊號列舉），不收自由文字；依是否通過 SSHSIG 驗章決定 `recorded_by`（`"principal:<id>"` 或 `"claimed:<reporter>"`），絕不將未驗章 `reporter` 寫入 `audit.principal`；`audit` 每次請求皆記本次 `signal`、`claimed_reporter`（有帶才記，否則 `NULL`）與 `writer_gen="v2"`，狀態表僅在新 `until` 較晚時更新上下文與 `context_seq = audit.seq`。
- [ ] 1.3 `lgwctl/cooldown_clear.py`：`--until`（replace）先驗 `os_user`（`^[a-zA-Z0-9._-]{1,64}$`，不合降級為 uid），寫入 `audit`（含 `writer_gen="v2"`）與狀態表（`recorded_by="cli:<os_user>"`、`recorded_at`、`signal="cli_replace"`、`context_seq=audit.seq`）。
- 驗收範圍（DB 層與寫入端）：`C-6`（寫入驗證與 DB 狀態）、`C-7`（DB `audit.principal`、`claimed_reporter` 與 `recorded_by`）、`C-8`（寫入端拒收非白名單與 canary）、`C-9`（DB 層寫入、`writer_gen`＋`context_seq` 防 ABA）、`C-10`（`Store.model_cooldowns_of` 3 欄不變）、`C-11`（DB 遷移與冪等），**不依賴 P3 HTTP 路由**。

## 2. P2：桶定義表與 `RegistryService.availability`（依存 P1）

- [ ] 2.1 `lgwd/providers.py`（或 `lgwd/policy.py`）：定義靜態 `QUOTA_BUCKETS` 對應表與 `bucket_for(sub)`（含 `agy-gemini-shared`、`agy-claude-shared`、`chatgpt-personal` 標 `unknown`，以及任意未收錄訂閱回傳 `"sub:<id>"` fallback 桶物件），並提供機械謂詞 `is_multi_pipe(sub) := (bucket_for(sub).scope == "multi_pipe")`（fallback 桶物件不在靜態表亦成立、其 `.scope == "unknown"` 故為 `False`，不得以 `PIPE_TABLE` 管線數推導）。
- [ ] 2.2 `lgwd/registry.py`：實作 `availability(subscription=None, role=None, agent=None, data=None)`，先獨立計算逐管三態 `pipe_statuses`（`available`/`exhausted`/`unobserved`），再依 `is_multi_pipe(sub)` 計算保守四態 `availability_status`／`availability_reason`、`freshness`、`buckets`（僅含回傳訂閱之桶、支援 `context_seq` 過時上下文抑制），不改變 `resolve` 與既有端點。
- 驗收契約（Service 層）：`C-3`、`C-4`、`C-5`、`C-9`（Service 層防 ABA 投影）、`C-10`、`C-12`。

## 3. P3：HTTP 路由 `GET /v1/availability` 與認證授權（依存 P2）

- [ ] 3.1 `lgwd/auth_registry.py`、`lgwd/auth_authz.py`：暫定 Q1 方案 A——`OPS` 新增 `"availability"`，授權檢查 `op == "availability"`。
- [ ] 3.2 `lgwd/http.py`：新增 `_ROUTE_TEMPLATES["availability"] = "/v1/availability"`、`_match_route`、`_availability_query`（參數互斥、空字串與空白字元區分）與 `_respond` 分派，納入 `off`/`warn`/`enforce` 三模式處理；本輪設計固定現行 `403` 先於 `400` 行為，實作時一併修正 `lgwd/http.py:460` 與 `_route_params` docstring 的「形狀錯不判授權」過時註解。
- 驗收契約（HTTP 端到端）：`C-1`、`C-2`、`C-6`（HTTP 寫入後由 `/v1/availability` 讀回）、`C-8`（HTTP 端到端不洩密）、`C-9`（新舊版本交錯寫入／`A→B→A`／同值 replace 後端到端讀回）、`C-10`（舊端點與新寫入負向對照）、`C-13`（含三模式、`enforce`＋有效簽章＋缺 op＋query 形狀錯 → `403` 先於 `400` 且 service 未被呼叫、與名冊退版驗證）。

## 4. P4：`lgw.client` 與 `lgw.signals` 擴充（可與 P3 並行，依存 P1/P2）

- [ ] 4.1 `lgw/client.py`：新增 `Client.availability(...)`；擴充 `Client.cooldown(..., reporter=None, signal=None)`（不帶出多餘鍵）。
- [ ] 4.2 `lgw/signals.py`：`Signal` 新增選填白名單 `signal: str | None = None` 並於 `to_cooldown_body` 輸出（不輸出自由文字）；`from_opencode_status`（`free_tier_limit`）預設填 `signal="zen_free_limit"`、`from_claude_rate_limit_event` 預設填 `signal="claude_limit"`。
- 驗收契約：`C-14`（含打到舊版 server 回 404 之預期行為）。

## 5. P5：`llmgwctl availability` CLI（依存 P3、P4）

- [ ] 5.1 新增 `lgwctl/availability.py` 並於 `lgwctl/cli.py` 註冊 `availability` 子命令（支援 `--subscription`、`--role`、`--agent`、`--data`、`--json`，沿用 `local_auth` 簽章處理與結束碼 0/1/2 規範）；`llmgwctl usage` 保持不變。
- 驗收契約：`C-15`。

## 依存與可部署順序

```
P0 (設計審查＋本人定案)
 └─▶ P1 (DB 遷移＋受控冷卻寫入)
      └─▶ P2 (桶定義＋RegistryService.availability)
           ├─▶ P3 (HTTP GET /v1/availability＋認證)
           └─▶ P4 (lgw.client＋lgw.signals) [可與 P3 並行]
                └─▶ P5 (llmgwctl availability) [依存 P3 + P4]
```

- **正式機部署順序**：`P1` → `P2` → `P3`（新 `lgwd` 先上線）→ 更新認證名冊加入 `"availability"` op → 部署 `P4`／`P5`（新 `client`/`llmgwctl`）。
- **退版順序**：若須降級 `lgwd` 至不認得 `"availability"` 的舊版，**必須先安裝移除 `"availability"` 且世代號更高的名冊**，確認載入後再降級 `lgwd`；降級後舊版寫入冷卻會因 `audit.writer_gen IS NULL` 與 `seq > context_seq` 在未來重新升級時自動使過時上下文失效（無 ABA 漏洞）。
