# tasks：確定性自動模型切換（LLMGateway#390）

契約編號 `A-n`（auto-switch；避免與 #389 的 `C-n` 撞號）為各 PR 測試與驗收的最小可驗單位；測試名稱或註解應標註 `A-n`。PR-0 為本設計（只寫文件）。

## 0. PR-0：本設計（文件）

- [ ] 0.1 完成 `openspec/changes/auto-switch/`（`proposal.md`、`design.md`、`specs/auto-switch/spec.md`、`tasks.md`）。判準：`openspec validate auto-switch --strict` 通過。

## 1. PR-1：Gateway 修復早退與可插拔 `AvailabilitySource`（依存 PR-0）

- [ ] 1.1 `lgwd/availability.py`：定義 `AvailabilityStatus(state, until, reason)` 與 `AvailabilitySource` 協定，並實作第一版 `LocalStateAvailabilitySource`（使用現有 `cooldown`、`model_cooldowns` 與 `exhausted_until`）；`reason` 與現行 evaluate 字串逐字相同。
- [ ] 1.2 `lgwd/registry.py`（`resolve_role`）：照 design D5 偽碼改為逐格迴圈（evaluate → key → authz，失敗記 `skipped` 並進下一格）；可用性判斷改透過 `AvailabilitySource.status()`；新增 `exclude_model` 參數（`lgwd/http.py` 解析 `exclude_model=<subscription>/<model>`，可重複）；回應與 409 加性欄位 `cooldown_max_ahead_seconds`。
- [ ] 1.3 `lgwd/http.py` & `lgwd/registry.py`：`authz(slot.agent)` 失敗不再 403 早退，改記 `skipped`（`forbidden`）；全排光且全部因 `forbidden` 時才回 403。
- [ ] 1.4 契約：
  - A-1：第 1 格 `_keys.get()` 為 `None`（stub 注入）、第 2 格可用時，`resolve_role` 回 200 選第 2 格，`skipped` 含第 1 格 `not_deployed`。
  - A-2：第 1 格 `slot.agent` 無授權、第 2 格有授權且可用時，回 200 選第 2 格（enforce＋principal）。
  - A-3：全排光時回 409 `cooling`／`not_deployed`／`no_candidate`，含正確 `until` 與完整 `skipped`。
  - A-4：注入自訂 `AvailabilitySource` stub 可控制每格是否跳過與 `until`，第一版不產生新上游呼叫；正例：整把冷卻、單模型冷卻、用量用盡的 `skipped[].reason` 與既有值（`subscription_cooling`／`model_cooling`／`usage_exhausted`）逐字相同，409 分桶與升級前相同。
  - A-13：`exclude_model=<sub>/<model>` 只排除該格（`skipped` reason `excluded_model`），同訂閱其他模型仍可選；不帶時行為與升級前相同。
  - A-14：請求缺省 `data` 時有效等級＝`real`（與 role floor 取較嚴者）。

## 2. PR-2：`lgw/signals.py` 擴充與 `lgw/fallback.py`（依存 PR-1；PR-1 前 `policy_rejected` 不代表全鏈不可用）

- [ ] 2.0 排序：#390 PR-2 的 `Signal` 欄位（`scope`、統一分類入口）**先於** #389 5.1（白名單 `signal` 欄位）；#389 5.1 依存本項。
- [ ] 2.1 `lgw/signals.py`：補齊 `agent="agy"` 規則；新增 `scope`（`subscription`｜`model`）與統一分類入口；`to_cooldown_body(max_ahead_seconds=...)` 截斷至上限減 1 小時；`agy_quota` 映射 `other_quota_signal`。
- [ ] 2.2 `lgw/fallback.py`：實作 `open_with_fallback`、`OpenFailed`、`ResolvedHandle`、`SlotInfo`、`AttemptRecord`、`FallbackResult`，與 process 內防風暴節流（相同窗口＋60 秒 TTL）；`Client.resolve_role` 補 `exclude_model`。
- [ ] 2.3 契約（含拒絕條件）：
  - A-5：第 1 格開員失敗（`exhausted`）→ 登記冷卻 → 帶 `exclude` 再 `resolve_role` → 第 2 格成功，回 `ok=True` 與兩筆 `AttemptRecord`。
  - A-6（拒絕條件）：`resolve_role` 回 409 → 立即停止，回 `error="exhausted_chain"`、`until` 與 `skipped`，不無限重試。
  - A-7（拒絕條件）：同一 `(subscription, model)` 絕不重複嘗試；達 `max_attempts` 立即停在 `error="max_attempts"`。
  - A-8（拒絕條件）：`unknown`（含 opener 拋 `OpenFailed` 以外的例外）不呼叫 `POST /cooldown`，本輪以 `exclude_model` 排除該 `(subscription, model)` 並續試下一格。
  - A-9（拒絕條件）：同 `(subscription, model)` 相同窗口（`new_until <= cached_until + 30s`）且快取未逾 60 秒不重送 `POST /cooldown`；快取逾 60 秒則重送。
  - A-10：`resets_at` 超過 Gateway 提供的 `cooldown_max_ahead_seconds` 時截斷至上限減 1 小時；負例：政策上限改小（如 86400）時截斷值隨之改小，不觸發 400 `until_out_of_range`；取不到上限值時退回 3600 秒預設。
  - A-11：`transient` 登記單模型（帶 `model`）120 秒冷卻，不整把冷卻、不套 1 小時。
  - A-12（安全）：`AttemptRecord`、`FallbackResult` 與 log 不含錯誤原文或憑證，只存分類碼與 `until`；負例：`repr`／`str`／`json` 序列化 `FallbackResult` 不含任何 env 值；`OpenFailed` 的 `repr` 不含 `text`。
  - A-15：`opener` 拋 `OpenFailed(agent, text)` 才進分類；`text` 不進 `AttemptRecord`。

## 3. PR-3：MLP 轉單（非本 repo，經 PMO 轉交 MyLinuxPool）

- [ ] 3.1 sidecar 開員流程改呼叫 `lgw.fallback.open_with_fallback(...)`，將實際啟動 agent 邏輯封裝為 `opener(handle)`。
- [ ] 3.2 移除會誤殺同家族退路（如 `agy` Claude 管、`claude-personal`）的預設 `exclude_family`，僅在明確需求時傳入。
- [ ] 3.3 失敗回報 PM 時透傳 `FallbackResult.error`、`until`（下一格解除時刻）與 `attempts` 摘要（不含敏感原文）。
- [ ] 3.4（#634-1）sidecar／Atelier 依 repo 能見度帶對 `data`（私有 repo→`real`），不靠 PM 記得。
- [ ] 3.5（#634-2）role open 的 agy 隊員 harness 回「沒有未完成的工作」不做事（sidecar／harness 問題）；附觀察：審查隊員被限流換模型後掉任務脈絡，換把重開須帶入任務簡報。
- [ ] 3.6（#634-3）agy 隊員以 Gateway 回傳的 model 原樣開（agy 的 effort 已在 model 後綴內，輪換表 agy 格 `effort` 必為 `null`），不再套 `<model>-<effort>`；MLP 的 `review_eligible_models` 與輪換表 rev 鏈對齊。
