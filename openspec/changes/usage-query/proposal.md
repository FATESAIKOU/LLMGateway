# Proposal: 查詢各訂閱的餘額／可用性（LLMGateway#389）

對應工單：`FATESAIKOU/LLMGateway#389`（層級 b，設計單；本 change 只產出設計與規格，不寫實作程式）。
上層計畫：`MyPMO#637`；下游依賴：`LLMGateway#390`（確定性程式依餘額／可用性與冷卻自動換鏈）。

## Why

目前選模型與排程時，呼叫方（人、PM、sidecar 與未來的 `#390` 自動換鏈程式）無法從單一唯讀介面看清各訂閱的實際可用性：

1. **既有用量端點資訊不全**：`GET /v1/usage` 鎖定 12 鍵精簡格式，不含冷卻、模型冷卻、同桶共用關係與資料新鮮度；`GET /v1/subscriptions` 不含同桶共用關係與明確的「可用／冷卻中／額度用盡／未知」四態分類；`GET /v1/roles/{role}` 不含用量與餘額。
2. **冷卻紀錄缺少上下文**：`cooldowns` 與 `model_cooldowns` 僅存 `(subscription, [model,] until)`，缺少登錄者（`recorded_by`）、登錄時間（`recorded_at`）、觸發原文摘要（`raw_text`）與結構化訊號碼（`signal`），事後難以判讀為何冷卻與由誰觸發。
3. **部分訂閱缺用量來源與同桶資訊未顯式化**：
   - `ollama-cloud` 新方案改為月美元額度後，現行 `lgwd/usage_ollama.py` 只解析 `included.session`／`included.weekly`，會回傳 `unknown (no_windows)`；
   - `opencode-zen`、`opencode-go`、`antigravity-gemini`、`antigravity-claude-oss`、`chatgpt-personal`（codex）皆因無公開 API 或屬 `local-login` 而回 `not_applicable (unavailable)`；
   - `antigravity-gemini` 共用「共用 Gemini 桶」、`antigravity-claude-oss` 共用「共用 Claude 桶」，現有介面未顯式表達同桶共用關係，導致單一模型冷卻無法提醒呼叫方同桶其餘模型共用額度。

## What Changes

1. **新增唯讀查詢介面**：
   - HTTP：`GET /v1/availability`，支援選填 query（`subscription`、`role`、`agent`、`data`），回傳 `as_of`、頂層 `buckets`（同桶共用關係與彙總提示）與 `subscriptions`（含 `availability_status`、用量與來源、補齊後的冷卻資訊、資料新鮮度 `freshness`）。
   - Client：`lgw.client.Client.availability(...)`。
   - CLI：`llmgwctl availability [--subscription ID] [--role ROLE --agent AGENT [--data LEVEL]] [--json]`。
2. **補齊冷卻登錄欄位與寫入路徑**：
   - `POST /v1/subscriptions/{id}/cooldown` 與 `lgw.client.Client.cooldown(...)` 新增選填欄位 `reporter`、`raw_text`、`signal`（完全向後相容既有 `{until[, model]}`）。
   - `llm.db` 的 `cooldowns`、`model_cooldowns`、`audit` 以 additive `ALTER TABLE ADD COLUMN` 補齊記錄欄位；`llmgwctl cooldown-clear --until`（replace）同步寫入 `recorded_by` 與 `recorded_at`。
3. **明確盤點各訂閱用量來源與缺口**：
   - 區分 `gateway_probe`、`sidecar_report`（預留語意）、`manual_cooldown`、`none` 四種來源種類，不能測的明寫 `unknown` 與原因，絕不猜測或補 `100%`。
   - `ollama-cloud` 新方案、`opencode-zen`／`opencode-go`、`agy`、`codex` 之未實作探測能力先標明為「缺口」，不在本次實作猜測端點。
4. **定義與 `resolve` 及 `#390` 的介面邊界**：
   - 查詢介面不改變 `GET /v1/resolve`（含 `?role=`）的任何行為；只提供客觀狀態事實給 `#390` 消費，切換演算法全屬 `#390`。

## What Does Not Change

- 不修改既有 `GET /v1/subscriptions`、`GET /v1/usage`、`GET /v1/roles/{role}`、`GET /v1/resolve` 的回應 schema、錯誤碼與選把邏輯。
- 不變更 `LGWD_AUTH_MODE` 預設值（維持 `off`，認證切換屬 `#222` 範圍）。
- 不實作 `#390` 的自動換鏈／模型切換演算法。
- 不讓 Gateway 意識專案名、不回傳或儲存任何憑證、機器位址或 `auth.json`。
- 本 change 不修改任何程式碼、測試或部署設定。

## Impact

- 需經非作者審查並由 PMO 向本人說明介面、確認開放問題定案後，才依 `tasks.md` 拆 PR（P1～P5）實作。
- 未來受影響模組：`lgwd/store.py`、`lgwd/registry.py`、`lgwd/http.py`、`lgwd/policy.py`、`lgwd/auth_registry.py`、`lgwd/auth_authz.py`、`lgw/client.py`、`lgw/signals.py`、`lgwctl/cli.py`、`lgwctl/availability.py`（新）、`lgwctl/cooldown_clear.py`。
