# 客戶端自動切換（LLMGateway#390）

## Why

開員時額度用盡或限流仍需要人工切換。以確定性的客戶端迴圈分類開員失敗、嘗試登記冷卻並選下一把訂閱，縮短恢復時間。Gateway 已有的選格及 403 授權早退行為會讓 fallback 停止並阻止後續候選，不能宣稱此改動解決所有情況。

## What Changes

本設計的 v1 實作範圍僅 `lgw`：擴充失敗分類及 scope、冷卻時間與防風暴節流，提供 `OpenFailed` 和 `open_with_fallback`。沿用現有 `resolve_role`、`exclude` 和 `Client.cooldown`；本輪排除整把 subscription，即使失敗只影響單一模型。登記可以使用 model scope，讓後續獨立請求受既有 Gateway 模型冷卻機制保護。

本 change 不改 `lgwd`、HTTP 契約或 resolve 規格。Gateway 逐格容錯、`exclude_model`、上限揭露及 `AvailabilitySource` 留待後續 change，需求與 issue 提議見 design「後續」。既有政策上限可配置，8 天只是目前預設，非保證值。MyPMO#634 與 MLP 轉單見 design。

本 PR 只交付設計；實作和轉單依 tasks 拆 PR。不得記錄憑證或錯誤原文。
