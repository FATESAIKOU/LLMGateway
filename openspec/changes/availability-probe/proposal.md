## Why
#419 批 2／3：批 1 以冷卻推算；本人決定五類（ollama-cloud、opencode-zen、claude-personal、chatgpt-personal、antigravity×2）一律每管真探測，冷卻推只在探測本身失敗時當退路。認證位置盡量集中抽出，且憑證值不經 AI、不進 repo、不上命令列。

## What Changes
- 新增無狀態 lgw-probe、API 探測（ollama、Zen）、CLI 容器 unit（codex、agy、claude 各一容器）與限權交接；checker 仍以既有身分經 socket 提交。
- 新增 root 的確定性抽取 `llmgwctl probe-keys sync`：從 keys.env 白名單抽 OLLAMA_API_KEY、OPENCODE_ZEN_API_KEY 到 checker-keys.env，抽 CLAUDE_PERSONAL_OAUTH_TOKEN（改名 CLAUDE_CODE_OAUTH_TOKEN）到 probe-cli-keys.env；由兩個 service 的 `ExecStartPre=-+` 每輪觸發。
- claude-personal 改為真探測（原版 Claude Code 於容器內）；openrouter、opencode-go、groq、claude-company 仍不探測、不輸出。
- **socket 加性修訂（PMO 12-06 已核可）**：commit 新增選用 `probed_at`（探測開始時刻）作 checked_at、重播保護（≤現有 checked_at 拒絕）與冷卻清除判斷（audit `ts` 對 `probed_at`）；刪除 Zen 非 manual commit 拒絕特例，較新 checked_at 勝；不加權限、不加持久狀態。
- PR 切分：PR-A1＝socket 修訂；PR-A2＝lgw-probe、API、probe-keys sync、checker 提交；PR-B＝CLI unit／容器。每個 PR 單獨合併安全。

## Capabilities
### Modified Capabilities
- `usage-query`: 無狀態探測、憑證抽取、交接、checker 與部署。

## Impact
checker、API adapter、`llmgwctl`、ops-scripts、units、部署文件及測試；新增兩個衍生檔與 provider 身分容器（provider 另持有 claude 訂閱 token），不更改 socket UID 與權限。`lgwd/availability_socket.py` 的 commit 增加選用欄位並刪一條 Zen 特例；批 1 讀取端 Zen 豁免改依 source。
