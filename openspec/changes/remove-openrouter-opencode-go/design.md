# 設計：移除 openrouter、opencode-go 兩管（#443）

## 決定 1：舊 policy 檔容忍並忽略，不拒絕啟動

`load_policy` 在驗證前先剔除 `LEGACY_SUBSCRIPTIONS = ("opencode-go", "openrouter")`：
subscriptions 的兩筆、roles.order 裡的兩個 id、usage 段的兩筆。剔除後任何一段為空
（例如某角色的 order 只剩這兩管）就整段忽略該角色；有剔除時記一行
`lgwd.policy` log，內容只有固定 id。其他未知 id 仍照原本 fail-closed 拒收。

**為什麼**：本人裁定線上 policy 檔仍含兩管時要能一行升級，不先改檔也不卡啟動。只放寬
這兩個已知 id，不把「未知 id」也改成忽略，避免打錯的 policy 靜默生效。

**放棄的選項**：拒絕含兩管的舊檔（升級要先改 policy，與裁定相反）；忽略所有未知 id
（會讓 typo 靜默生效，fail-closed 消失）。

## 決定 2：key 檔對已移除的舊鍵名容忍並忽略

`KEY_NAMES` 刪 `openrouter` 與 `opencode-go` 兩筆；zen 仍用 `OPENCODE_ZEN_API_KEY`。
另外以 `LEGACY_KEY_NAMES = ("OPENROUTER_API_KEY",)` 容忍舊 key 檔：該行整行忽略，
不載入值、不記值，只記一行不含值的 INFO；其他未知鍵仍照舊 `KeyFileError`。
`key-sync` 的格式驗證（走 `KeyStore`）、`probe-keys` 的抽取（走 `lgwd.keys._parse`）
與 `lgwctl migrate` 的 `keys.env` 驗證都共用這份規則。

**為什麼**：本人裁定線上舊檔一律容忍、一行升級不能卡；不能要求 PMO 先人工改 keys 庫。
只放寬這一個已知舊鍵名，不把未知鍵改成靜默忽略。

**放棄的選項**：要求升級前先移除 `OPENROUTER_API_KEY`（違反裁定）；放寬 `_parse`
忽略所有未知鍵（弱化 key 檔驗證）。

## 決定 3：`weekly_used_usd` 兩鍵保留，恆為 null

`GET /v1/usage` 每筆仍輸出 `weekly_used_usd`、`weekly_used_usd_fetched_at`，值固定
null；`FetchResult`／`UsageService` 不再有金額欄位與 `reports_weekly_usd` 機制。

**為什麼**：本人裁定對外介面不變，嚴格檢查十二鍵的消費端不會壞。

**放棄的選項**：移除兩鍵（bump 介面）；保留金額計算但沒有來源（死碼）。

## 決定 4：DB 舊列不遷移、不刪除，讀取時自然忽略

`list_subscriptions`、`availability`、`usage`、`roles`、`resolve` 都以政策 membership
走訪；兩管不在政策裡，所以 `availability_snapshots`、`cooldowns`、`model_cooldowns`
的舊列不會被任何端點讀到。`llmgwctl upgrade` 不做 DB 清理。

**為什麼**：只讀路徑已能保證不報錯，沒有必要為此寫破壞性遷移；DB 不清也讓回滾到舊版
時舊列還在。代價是 DB 內會留著不會再被使用的列，列在報告給 PMO 決定是否日後另案清理。

**放棄的選項**：upgrade 時刪 `subscription IN (...)` 的列（多一個不可逆步驟；稽核表
本來就只追加，不宜由升級腳本動資料）。

## 決定 5：保留 `lgw/signals.py` 的 OpenRouter 402 分類

`signals.py` 只解析上游錯誤字串（402 帶 `openrouter` 或 `limit_source` 上下文），
不依賴訂閱是否存在，也不代表 Gateway 仍有 OpenRouter 管。

**為什麼**：上游錯誤分類是通用防禦；刪掉只會讓同樣的 402 落到較粗略的分類，沒有好處。
