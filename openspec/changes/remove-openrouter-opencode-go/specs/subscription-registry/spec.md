## REMOVED Requirements

### Requirement: opencode-zen 與 groq 的出廠 endpoint
**Reason**: #443 移除 `opencode-go`；原有的 `opencode-go` endpoint scenario 不再適用。
**Migration**: 改由新增的「opencode-zen 與 groq 的出廠 endpoint（#443）」涵蓋 zen 與 groq 的 endpoint。

### Requirement: 共通 JSON 的 agents 條款
**Reason**: #443 移除 `openrouter`；原 requirement 的 openrouter 條款與兩個 scenario 不再適用。
**Migration**: 改由新增的「共通 JSON 的 agents 條款（#443）」涵蓋 Claude 與 local-login 的 agents 限制。

## MODIFIED Requirements

### Requirement: 出廠 endpoint 的形狀
出廠 endpoint SHALL 為：`ollama-cloud` 的 `https://ollama.com` 可以直接當 Claude Code 的 `ANTHROPIC_BASE_URL`（Anthropic 相容的 base）；它的 OpenAI 相容路徑由呼叫方自己組（例如再接 `/v1`）。

#### Scenario: Claude Code 拿到 ollama-cloud 的 endpoint
- **WHEN** Claude Code 的 driver 拿到 `ollama-cloud` 的 `endpoint`
- **THEN** 直接當 `ANTHROPIC_BASE_URL` 用（這個值是 Anthropic 相容的 base）

### Requirement: 訂閱 id 是固定集合
`id` MUST 是 `lgwd/policy.py` 的 `SUBSCRIPTIONS` 常數裡的值（`claude-personal`、`claude-company`、`opencode-zen`、`groq`、`ollama-cloud`、`antigravity-gemini`、`antigravity-claude-oss`、`chatgpt-personal`）。`openrouter`、`opencode-go` 已於 #443 移除。

舊政策檔仍含 `openrouter`、`opencode-go` 時，載入 MUST 容忍並忽略：從 `subscriptions`、`roles.order`、`usage` 三段剔除，記一行不含其他內容的 log，MUST NOT 拒絕啟動。剔除後為空的 `roles` 項目一併忽略。這兩個 id 以外的未知鍵仍 MUST 使政策載入失敗。

#### Scenario: 未知的訂閱鍵
- **WHEN** 政策檔 `subscriptions` 有不在 `SUBSCRIPTIONS` 的鍵，且不是已移除的 `openrouter`／`opencode-go`
- **THEN** 政策載入失敗（`PolicyError("policy.subscriptions has unknown key")`），lgwd 不啟動

#### Scenario: 舊政策檔仍含兩管
- **WHEN** 政策檔的 `subscriptions`、`roles.order`、`usage` 仍含 `openrouter` 或 `opencode-go`
- **THEN** 載入成功，兩管不出現在 `Policy.subscriptions`，roles.order 與 usage 也不含它們，並記一行 log

## ADDED Requirements

### Requirement: opencode-zen 與 groq 的出廠 endpoint（#443）
出廠 endpoint SHALL 為：`opencode-zen` 的 `https://opencode.ai/zen/v1`（OpenAI 相容的 base）；`groq` 的 `https://api.groq.com/openai/v1`（OpenAI 相容的 base）。

#### Scenario: opencode-zen 與 groq 的 endpoint
- **WHEN** 讀取 `opencode-zen` 與 `groq` 的 endpoint
- **THEN** 分別為 `https://opencode.ai/zen/v1` 與 `https://api.groq.com/openai/v1`

### Requirement: 共通 JSON 的 agents 條款（#443）
Claude 訂閱的 `agents` MUST 只有 `claude-code`；`kind` 為 `local-login` 的訂閱（`antigravity-gemini`、`antigravity-claude-oss`、`chatgpt-personal`）的 `agents` MUST 只有對應的 agent；政策載入 MUST 拒絕這兩類訂閱的 `agents` 不是剛好那一個值的政策檔，也 MUST 拒絕其他訂閱的 `agents` 含 local-login 的 agent。

#### Scenario: local-login 訂閱只給自己的 agent
- **WHEN** 讀取 `antigravity-gemini` 的描述
- **THEN** `agents` 只有 `agy`

#### Scenario: 政策檔把 local-login 的 agents 改寬
- **WHEN** 政策檔的 `antigravity-gemini.agents` 不是剛好 `["agy"]`
- **THEN** 政策載入失敗（`PolicyError`），lgwd 不啟動
