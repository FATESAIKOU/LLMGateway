## 為什麼

MLP sidecar 需要查角色屬性，但 Gateway 目前只在程式中固定角色，沒有可查詢的名冊。#417 是未經本人核准的 b 提案；本文是設計草稿，不代表授權實作。

## 變更

新增獨立 `role-roster.json`，沿用 role-sync 分發；建議以既有 `roles` op 授權唯讀 `GET /v1/roster`、`GET /v1/roster/{role}` 與 `GET /v1/rotation`，分別公開角色定義與現行完整輪換表。名冊描述角色是否單席、預設完整 harness id 與是否必須明寫 harness；不記 id，不執行單席或 harness 規則。輪換表的選模行為、resolve、現有 roles 端點與 `ROLES` 維持原狀。名冊首版由 PMO 在私有 keys 庫建立。

## 影響

涉及 role-sync、記憶體載入、HTTP 路由與測試；不新增權限或持久狀態。MLP 需按固定錯誤碼辨識新舊 Gateway。後續工單才考慮由名冊導出 `ROLES`。
