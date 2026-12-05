## Why

本人改以每 30 分鐘的背景檢查提供簡單可用／不可用，讓呼叫方不必自行解讀配額；Antigravity 在 Gateway 主機由本人登入，以原版 CLI 試打兩管。

## What Changes

- 新增唯讀 `/v1/availability`，每訂閱或必要的管只回布林、檢查時間、來源及必要時固定原因碼與參考冷卻。
- 獨立 systemd timer 啟動 checker，API 優先，無 API 的指定管短請求；Zen 僅手動標記。
- 成功檢查原子清除同一管在檢查開始前的手動或限流冷卻；後來登記者不被消除。
- 分期實作，保留既有 usage 契約；#390 v1 不讀此端點，未來 AvailabilitySource 可接入。

## Capabilities

### New Capabilities
- `usage-query`: 背景可用性檢查及唯讀快照。

### Modified Capabilities
- 無；既有 usage-reporting 保持相容且不再受本 change 修改。

## Impact

新增 checker、受限本機寫入介面、timer、主機憑證及維運程序；不變更 auto-switch。真實帳號和模型測試需要本人操作與授權，CLI 限制未驗證前不可啟用相應 probe。
