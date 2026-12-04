# tasks：查詢各訂閱的餘額／可用性（#389）

契約編號 `C-1`～`C-15` 見 `design.md` §7；實作 PR 須待本設計經非作者審查並由本人確認開放問題（Q1～Q4）後才開工。

## 0. P0：本設計（文件）

- [x] 0.1 產出 `openspec/changes/usage-query/`（`proposal.md`、`design.md`、`specs/usage-query/spec.md`、`tasks.md`）。
- [ ] 0.2 非作者審查與本人定案開放問題 Q1～Q4。

## 1. P1：DB Additive 遷移與冷卻寫入欄位補齊（依存 P0）

- [ ] 1.1 `lgwd/store.py`：`cooldowns`、`model_cooldowns` 新增 `recorded_by`、`recorded_at`、`raw_text`、`signal`（additive `ALTER TABLE ADD COLUMN`）；`audit` 新增 `raw_text`、`signal`。更新 `cooldown_set`／`cooldown_set_model` 僅在 `excluded.until > existing.until` 時覆寫上下文欄位。
- [ ] 1.2 `lgwd/registry.py`：`register_cooldown` 驗證選填 `reporter`（≤64）、`raw_text`（≤512）、`signal`（≤64），實作 `raw_text` 憑證遮罩與控制字元過濾；依是否通過 SSHSIG 驗章決定 `recorded_by`（`principal:<id>` 或 `reporter:<name>`），絕不將未驗章 `reporter` 寫入 `audit.principal`。
- [ ] 1.3 `lgwctl/cooldown_clear.py`：`--until`（replace）寫入 `recorded_by="cli:<os_user>"` 與 `recorded_at`。
- 契約：`C-6`、`C-7`、`C-8`、`C-9`、`C-11`（含既有 `subscription-cooldown` 測試全數回歸通過）。

## 2. P2：桶對應表與 `RegistryService.availability`（依存 P1）

- [ ] 2.1 `lgwd/providers.py`（或 `lgwd/policy.py`）：定義靜態 `QUOTA_BUCKETS` 對應表（含 `agy-gemini-shared`、`agy-claude-shared` 與各訂閱桶）。
- [ ] 2.2 `lgwd/registry.py`：實作 `availability(subscription=None, role=None, agent=None, data=None)`，計算四態 `availability_status`／`availability_reason`、`freshness`、`buckets` 彙總與擴充 `cooldown` 物件，不改變 `resolve` 與既有端點。
- 契約：`C-3`、`C-4`、`C-5`、`C-10`、`C-12`。

## 3. P3：HTTP 路由 `GET /v1/availability` 與認證授權（依存 P2）

- [ ] 3.1 `lgwd/auth_registry.py`、`lgwd/auth_authz.py`：`OPS` 新增 `"availability"`，授權檢查 `op == "availability"`。
- [ ] 3.2 `lgwd/http.py`：新增 `_ROUTE_TEMPLATES["availability"] = "/v1/availability"`、`_match_route`、`_availability_query`（參數互斥與形狀驗證）與 `_respond` 分派，納入 `warn`/`enforce` framing 與授權。
- 契約：`C-1`、`C-2`、`C-13`。

## 4. P4：`lgw.client` 與 `lgw.signals` 擴充（可與 P3 並行，依存 P1/P2）

- [ ] 4.1 `lgw/client.py`：新增 `Client.availability(...)`；擴充 `Client.cooldown(..., reporter=None, raw_text=None, signal=None)`。
- [ ] 4.2 `lgw/signals.py`：`Signal` 與 `Classification` 支援產生截斷與消毒後的 `raw_text` 摘要與 `signal` 名稱供 sidecar 傳遞。
- 契約：`C-14`。

## 5. P5：`llmgwctl availability` CLI（依存 P3、P4）

- [ ] 5.1 新增 `lgwctl/availability.py` 並於 `lgwctl/cli.py` 註冊 `availability` 子命令（支援 `--subscription`、`--role`、`--agent`、`--data`、`--json`，沿用 `local_auth` 簽章處理與既有結束碼規範）；`llmgwctl usage` 保持不變。
- 契約：`C-15`。

## 依存圖

```
P0 (設計審查＋本人定案)
 └─▶ P1 (DB 遷移＋冷卻上下文寫入)
      └─▶ P2 (桶定義＋RegistryService.availability)
           ├─▶ P3 (HTTP GET /v1/availability＋認證)
           └─▶ P4 (lgw.client＋lgw.signals) [可與 P3 並行]
                └─▶ P5 (llmgwctl availability) [依存 P3 + P4]
```
