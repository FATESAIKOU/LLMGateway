對應工單：LLMGateway#390（c 級設計；只寫文件，實作拆成 tasks 的 PR-1～PR-2 與 MLP 轉單）。上層：MyPMO#31「AiCompany 期 1」、MyPMO#4「啟動 LLMGateway」。

## Why

本人（12-05）明確指示：「模型切換靠確定性程式要快點上——一直沒辦法好好切換。」目前額度用完或冷卻時仍仰賴人工或 PM 手動切換，且近期發生「codex 冷卻、Ollama 用盡時，開審查隊員被拒而非落到 agy 的 Claude 管」之事故。

經查證現況，問題來自兩端：
1. **Gateway 側（`lgwd/registry.py:324` `resolve_role`）**：雖已會逐格檢查輪換鏈（線上輪換表：免費 → codex → agy → ollama-cloud → claude）並回傳 `skipped`，但若某格通過 `evaluate()` 後在取 key（L385-392）或授權（`lgwd/http.py:533-539`）階段失敗，會**直接中斷並回 409 `not_deployed` 或 403 `forbidden`**，不繼續嘗試後續格。
2. **呼叫端與函式庫側（`lgw`＋sidecar）**：`resolve_role` 回 200 後若實際開員失敗，呼叫端沒有「失敗分類 → 登記冷卻 → 帶 `exclude` 重試下一格」的確定性迴圈；`lgw/signals.py` 也缺少 `agy` 規則、整把/單模型冷卻範圍區分、短冷卻與 上限截斷（上限由 Gateway 提供，不寫死）。

## What Changes

- **可插拔可用性來源（`AvailabilitySource`）**：在 `lgwd` 定義 `AvailabilitySource.status(subscription, model, now) -> AvailabilityStatus(state, until)` 介面。第一版實作只用現有訊號（`cooldown`、`model_cooldowns` 與 `usage` 的 `exhausted_until`），不依賴 `#389`（`usage-query`），`#389` 抓取器是其資料來源之一（寫入同一份快取／冷卻表），不需實作該介面；兩者關係見 design D6。`AvailabilityStatus` 保留 `reason` 三分，既有 409／`skipped[].reason` 字串不變。
- **修復 `resolve_role` 早退**：將 `not_deployed`（key 遺失）與 `authz`（slot agent 權限檢查）納入逐格選取迴圈，失敗時記錄進 `skipped` 並繼續嘗試下一格，全排光才回 `409`（帶 `until` 與 `skipped`）或 `403`。
- **客戶端確定性切換器（`lgw/fallback.py`）**：提供 `open_with_fallback(...)`，執行 `resolve_role → opener(resolved) → 失敗分類 → 登記冷卻（含防風暴去重）→ 帶 exclude 重試`，直到開員成功、鏈走完（回 `exhausted_chain` 與下一格解除時刻 `until`）、政策拒絕或達嘗試上限。
- **擴充 `lgw/signals.py`**：補齊 `agy` 額度／限流規則、區分 `scope`（`subscription` vs `model`）、區分 `exhausted`／`transient`／`unknown` 各自對應的冷卻動作與預設 TTL，並加上 Gateway 8 天 `until` 上限截斷。
- **併入 MyPMO#634**：design §5 列 Gateway 側核對與轉單事項。
- **MLP 轉單範圍（非本 repo）**：列出 sidecar 接入 `open_with_fallback` 與移除不必要 `exclude_family` 的轉單需求，經 PMO 轉交 MLP。

## 不做

- 不在本 change 修改任何程式碼、測試或政策檔（只產出設計文件）。
- 不依賴 `#389` 用量抓取器，不碰 `openspec/changes/usage-query/`；#390 的 `resolve_role` 改動是唯一動 resolve 的 change（#389 本身不改）。
- 不引入任何新的上游 HTTP 呼叫或憑證讀取。
- 不在 log、audit 或回傳結構中記錄錯誤原文裡的敏感內容或憑證（只記分類碼）。
- 不在本 repo 實作 sidecar（MLP repo 的開員程式）。
