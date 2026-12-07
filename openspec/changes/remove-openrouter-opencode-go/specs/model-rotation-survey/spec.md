## REMOVED Requirements

### Requirement: OpenRouter 免費模型來源
**Reason**: #443 本人裁定移除 `openrouter` 管；模型輪換調查不再涵蓋 OpenRouter。
**Migration**: 免費模型調查只保留 OpenCode Zen；`docs/model-rotation.md` 已移除 OpenRouter 列。

## MODIFIED Requirements

### Requirement: 每格標籤規範
表格儲存格的標籤 SHALL 嚴格限定為以下五種標準標籤之一：`官方數字`（MUST 附 URL 與讀取日期）、`推估`、`共用`、`查不到`、`主觀`；資料不存在時 MUST 標為「查不到」，MUST NOT 填寫未經證實之猜測值；儲存格另允許填入特定固定狀態值 `待確認`（定義為 Zen 之 `:free` 與 pricing 不一致，無法判斷是否免費）或 `依訂閱`。

#### Scenario: 官方標籤規範
- **WHEN** 儲存格採納提供商公布之指標數字
- **THEN** 該儲存格包含「官方數字」標籤、來源 URL 與 YYYY-MM-DD 讀取日期三者

#### Scenario: 缺少資料不得猜測
- **WHEN** 官方或公開來源無相關指標數字
- **THEN** 儲存格明確標記為「查不到」，不填入猜測數值

### Requirement: 比例與能力評分欄填法
「比例」欄位 MUST 依提供商標記（Zen 官方未公布標「查不到」，Ollama Cloud、Claude 與 ChatGPT／codex 標「依訂閱」），不設定基準值；「terminal」與「coding」欄位採 AA Terminal-Bench 與 Coding Index，若頁面無法取得或未收錄 MUST 標為「查不到」；「抽象架構設計」欄位 MUST 採 AA Intelligence Index，榜上未收錄時才標記為「主觀」並填入 0–100 評分；同一模型在 AA 榜單有多個 effort 檔位時，各 AA 指標欄（含「綜合」）MUST 取最高檔分數。

#### Scenario: 比例欄填法
- **WHEN** 填寫各提供商之比例欄
- **THEN** Zen 填「查不到」、Ollama Cloud、Claude 與 ChatGPT／codex 填「依訂閱」

#### Scenario: 抽象架構設計欄填法
- **WHEN** 填寫模型之「抽象架構設計」欄位
- **THEN** 採 AA Intelligence Index 分數，榜上未收錄時標記為「主觀」並給予 0–100 評分

#### Scenario: AA 頁面抓不到時能力標查不到
- **WHEN** Terminal-Bench 或 Coding Index 公開頁面無法取得或未列入該模型
- **THEN** 對應欄位標記為「查不到」

#### Scenario: 多 effort 檔位取最高檔
- **WHEN** 某模型在 AA 榜單有 max 與 non-reasoning 兩個檔位（假分數 32／19）
- **THEN** 該格採 32（綜合欄同理）

### Requirement: 可用的 agent 與節流標記
「可用的 agent」欄位 MUST 依 Gateway 政策檔 `policy/default.json` 之各訂閱 `agents` 欄位填寫（Claude 列填 `claude-code`，Ollama Cloud 列填 `claude-code, opencode`，Zen 列填 `opencode`，ChatGPT／codex 列依 `chatgpt-personal.agents`，目前為 `codex`）；「計入週用量節流」欄位 Claude MUST 填「是（週）」、Ollama Cloud MUST 填「否（每月用量額度，官方數字）」（來源標記為官方公開文件 URL 與讀取日期）、ChatGPT／codex MUST 填「是（週，推估）」（保守政策分類，非已讀取週用量），免費模型 MUST 填「否」。

#### Scenario: 可用的 agent 填寫
- **WHEN** 填寫各提供商模型之可用的 agent
- **THEN** Claude 列為 `claude-code`，Ollama Cloud 列為 `claude-code, opencode`，Zen 列為 `opencode`，ChatGPT／codex 依 `chatgpt-personal.agents` 填 `codex`

#### Scenario: 計入週用量節流填寫
- **WHEN** 填寫節流欄位
- **THEN** Claude 填「是（週）」、Ollama Cloud 填「否（每月用量額度，官方數字）」、ChatGPT／codex 填「是（週，推估）」，免費模型填「否」
