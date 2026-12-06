## Why
#419 批 1：目前未檢查與過期快照都呈現 false 和狀態碼，不能回答本人要的二元可用性。無新探測的情況下，以既有整管冷卻作推算；這是有風險的樂觀推算。

## What Changes
- 保留 schema 1 及相容欄位，排除特殊 reason；無有效快照時以整管冷卻推算。
- 使用既有 availability_enabled 標記不輸出的管，不新增旗標；出廠政策只調整 openrouter、opencode-go，groq、claude-company 原不在出廠政策；checker 不再提交未檢查／停用結果。
- 更動 stale fail-closed、停用及 socket 故障的讀取行為；保留手動 Zen 和舊 socket 協定。批 2／3 的探測與登入不在本批。

## Capabilities
### Modified Capabilities
- `usage-query`: availability 讀取、checker 停用及故障語意。

## Impact
`lgwd/registry.py`、`lgwd/checker/runner.py`、出廠政策、相關測試與 `lgwctl availability` 文件／驗證；無 schema migration、權限或新探測。對外欄位語意與成員有破壞性變更，即使欄位名稱保留亦需本人核准。
