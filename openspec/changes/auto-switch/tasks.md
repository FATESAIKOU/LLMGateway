# tasks：確定性自動模型切換（LLMGateway#390）

契約編號 `C-n` 為各 PR 測試與驗收的最小可驗單位；測試名稱或註解應標註 `C-n`。PR-0 為本設計（只寫文件）。

## 0. PR-0：本設計（文件）

- [ ] 0.1 完成 `openspec/changes/auto-switch/`（`proposal.md`、`design.md`、`specs/auto-switch/spec.md`、`tasks.md`）。判準：`openspec validate auto-switch --strict` 通過。

## 1. PR-1：Gateway 修復早退與可插拔 `AvailabilitySource`（依存 PR-0）

- [ ] 1.1 `lgwd/availability.py`：定義 `AvailabilityStatus(state, until)` 與 `AvailabilitySource` 協定，並實作第一版 `LocalStateAvailabilitySource`（使用現有 `cooldown`、`model_cooldowns` 與 `exhausted_until`）。
- [ ] 1.2 `lgwd/registry.py`（`resolve_role`）：改透過 `AvailabilitySource.status()` 判斷可用性；修復 `self._keys.get()` 回 `None` 時直接 409 早退（改記 `not_deployed` 進 `skipped` 並繼續下一格）。
- [ ] 1.3 `lgwd/http.py` & `lgwd/registry.py`：修復 `authz(slot.agent)` 失敗直接 403 早退，改記進 `skipped` 並繼續下一格；全排光無任何有權限且可用格時才回 403／409。
- [ ] 1.4 契約：
  - C-1：第 1 格 `_keys.get()` 為 `None`、第 2 格可用時，`resolve_role` 回 200 選第 2 格，`skipped` 含第 1 格 `not_deployed`。
  - C-2：第 1 格 `slot.agent` 無授權、第 2 格有授權且可用時，`resolve_role` 回 200 選第 2 格。
  - C-3：全排光時回 409 `cooling`／`not_deployed`／`no_candidate`，含正確 `until` 與完整 `skipped`。
  - C-4：注入自訂 `AvailabilitySource` stub 可控制每格是否跳過與 `until`，且第一版不產生任何新上游呼叫。

## 2. PR-2：`lgw/signals.py` 擴充與 `lgw/fallback.py`（依存 PR-1 或可並行開發）

- [ ] 2.1 `lgw/signals.py`：補齊 `agent="agy"` 規則；新增 `scope`（`subscription`｜`model`）與統一分類入口；實作 `until` 截斷至 `now + 7d23h`。
- [ ] 2.2 `lgw/fallback.py`：實作 `open_with_fallback`、`AttemptRecord`、`FallbackResult` 與 process 內防風暴冷卻節流（`new_until <= cached_until + 30s` 略過 POST）。
- [ ] 2.3 契約（含拒絕條件）：
  - C-5：第 1 格開員失敗（`exhausted`）→ 登記冷卻 → 帶 `exclude` 再 `resolve_role` → 第 2 格開員成功，回 `ok=True` 與兩筆 `AttemptRecord`。
  - C-6（拒絕條件）：鏈走完（`resolve_role` 回 409）→ 立即停止，回 `error="exhausted_chain"`、`until` 與 `skipped`，**不無限重試**。
  - C-7（拒絕條件）：同一 `(subscription, model)` 絕不重複嘗試；`attempts` 達 `max_attempts` 立即停在 `error="max_attempts"`。
  - C-8（拒絕條件）：分類不明（`unknown`／`normal`）錯誤**不登記冷卻**（不呼叫 `POST /cooldown`）。
  - C-9（拒絕條件）：同一 `(subscription, model)` 在 `cached_until + 30s` 內同錯誤不重複發送 `POST /cooldown`。
  - C-10：`resets_at > now + 8 days` 時自動截斷至 `now + 7d23h`，不觸發 Gateway 400 `until_out_of_range`。
  - C-11：`transient` 錯誤不套 1 小時長冷卻（依決定：僅短冷卻 120s 或本輪跳過）。
  - C-12（安全）：`AttemptRecord`、`FallbackResult` 與 log 不含錯誤原文敏感內容或憑證，只存分類碼與 `until`。

## 3. PR-3：MLP 轉單（非本 repo，經 PMO 轉交 MyLinuxPool）

- [ ] 3.1 sidecar 開員流程改呼叫 `lgw.fallback.open_with_fallback(...)`，將實際啟動 agent 邏輯封裝為 `opener(resolved)`。
- [ ] 3.2 移除會誤殺同家族退路（如 `agy` Claude 管、`claude-personal`）的預設 `exclude_family`，僅在明確需求時傳入。
- [ ] 3.3 失敗回報 PM 時透傳 `FallbackResult.error`、`until`（下一格解除時刻）與 `attempts` 摘要（不含敏感原文）。
