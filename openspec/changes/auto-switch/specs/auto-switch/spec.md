## Purpose

在現有 Gateway 契約上提供確定性的客戶端開員失敗切換與冷卻登記。

## ADDED Requirements

### Requirement: 客戶端切換迴圈

`lgw` SHALL 提供 `open_with_fallback`，依序 resolve、呼叫 opener、分類失敗、盡力登記冷卻，並以現有 `exclude` 排除整把 subscription 後重試。MUST 保留呼叫端原有排除條件及明確傳入的 family 排除；MUST NOT 修改 Gateway 或 HTTP 契約。

#### Scenario: 開員失敗後切換
- **WHEN** 第一把開員失敗且下一把可用
- **THEN** 嘗試登記適當冷卻，將第一把加入 exclude，重新 resolve 並開員

#### Scenario: 單模型失敗仍排除整把
- **WHEN** agy 某模型的額度用盡
- **THEN** 以 model scope 嘗試登記冷卻（model 一律取 resolve 選中格的 Gateway 原樣 id，不用 opener 或 caller 的值；若選中格拿不到 model 則不登記並記錄），本輪以 exclude 排除整把，同訂閱其他模型本輪也不選；後續獨立 resolve 可受成功登記的模型冷卻保護

#### Scenario: 停止與拒絕
- **WHEN** opener 成功、resolve 回 409、resolve 回 400（政策拒絕）／401／403／404、回 503 或發生傳輸／其他非 409 服務失敗、到達 max_attempts，或服務重選已嘗試的 subscription
- **THEN** 立即停止；409 頂層回 exhausted_chain、透傳 until/skipped，並以結構化 `gateway_error` 保留不含秘密的 Gateway 原始錯誤碼（非 409 時為 None）；resolve 回應的 400（政策拒絕）／401／403／404 回 policy_rejected，503 與傳輸／其他非 409 服務失敗回 unreachable，上限回 max_attempts，重選回 exhausted_chain；不再重試或登記

#### Scenario: A-11 首次 resolve 前已有整把冷卻
- **WHEN** 以 in-process lgwd＋假政策（與 `codex-subscription` C-11a／b 同一套）整合，預先登記 codex（chatgpt-personal）整把冷卻，同角色下一管符合權限、隱私及其他選格條件
- **THEN** 第一次 resolve 的 skipped 含 subscription_cooling，opener 恰呼叫一次且只開下一管；無下一管時 409 停止、opener 不呼叫；下一管授權拒絕 403 時停止並回 policy_rejected、opener 不呼叫

#### Scenario: A-6 保留 Gateway 409 原因
- **WHEN** Gateway 分別回 409 cooling（舊版 Gateway 判讀保留，見 `openspec/specs/registry-errors/spec.md:91-99`；新版冷卻情境由 skipped 中的 `subscription_cooling` 驗證）、no_candidate 或 not_deployed
- **THEN** 頂層停止類別均為 exhausted_chain，`gateway_error` 分別保留對應原始安全碼，並透傳 until/skipped

### Requirement: 分類與冷卻

`lgw` MUST 支援 agy 及既有 agent 分類，區分 subscription 與 model scope。#390 PR-1 MUST 在 `Classification` 加具預設值的 `scope` 並由 `classify` 填入，維持既有建構相容；本 change MUST NOT 修改 `Signal` 或在 cooldown 登記傳入 signal（與 #389 v3 無依存）。exhausted 無解析時間（含解析時刻落在過去或無效字串）時預設請求一小時，transient 請求 model scope 120 秒，unknown 或 normal MUST NOT 登記。請求時間 MUST 受可注入 max_ahead（預設 24 小時）截斷；此上限不保證 Gateway 政策接受。Gateway 同層有效期限為既有與新值較晚者，subscription 冷卻亦獨立生效。

#### Scenario: 上限與拒絕降級
- **WHEN** 解析時刻超過 max_ahead，或 cooldown 登記（`POST /v1/subscriptions/{id}/cooldown`）回應 400（例如 `until_out_of_range`）、Gateway 因政策上限、舊版不支援、其他錯誤或傳輸失敗而拒絕登記
- **THEN** 請求時刻截斷到 max_ahead；登記失敗時不登記、本輪仍排除該 subscription 並繼續，不改以整把冷卻登記

#### Scenario: 已有較長冷卻
- **WHEN** 已有模型冷卻長於新的 120 秒請求或另有整把冷卻
- **THEN** 既有較長期限與整把冷卻仍生效，120 秒不代表實際有效期限

### Requirement: 防風暴節流

成功登記的 process 內快取 MUST 依 subscription、scope 和 model（model scope 才使用）分 key 記錄 `(until, cached_at)`；從 `cached_at` 起算 60 秒內 `new_until` 不超過已登記 `until` 加 30 秒時略過重複登記。失敗 MUST NOT 快取。

#### Scenario: 不同範圍互不節流
- **WHEN** 同一 subscription 先登記 model 冷卻，隨後要求 subscription 冷卻，或順序相反
- **THEN** 兩個 scope 各自嘗試登記；同 scope 快取逾 60 秒重新登記

### Requirement: 秘密邊界

opener 成功回傳的 `OpenResult(info: dict)` MUST 只含呼叫者確認不含秘密的 JSON 值，MUST NOT 含憑證、env 或 handle。`OpenFailed` 的原文只用於分類，MUST NOT 出現在結果、例外 str/repr、格式化 traceback 或 log；MUST 只捕捉 `Exception`（`BaseException` 直接往外拋），非 `OpenFailed` 的 `Exception` 視為 unknown 且結果僅保留例外類別名稱（不含訊息 str／args），raise 時使用 `from None` 以避免隱式 exception context 外洩。結果 MUST NOT 含 handle 或 env。

#### Scenario: canary 不外洩
- **WHEN** handle、開員失敗文字或其他例外包含秘密 canary
- **THEN** 結果、例外字串、格式化 traceback 與 log 均不含 canary
