# 移除 openrouter、opencode-go 兩管（#443）

上層：MyPMO#4（啟動 LLMGateway）、MyPMO#31（AiCompany 期 1）。

## Why

本人 2026-12-07 裁定（經 PMO）：`openrouter`、`opencode-go` 兩管**整個移除**，不只是不進
`/v1/availability`。兩管目前已沒有角色輪換在用，但 policy、provider、用量、key、checker
與文件仍留有分支；留著會讓 policy 載入、checker 與用量介面多一套不會用到的行為，也讓
升級時容易誤把舊管當成可用。

## What Changes

- **policy**：`SUBSCRIPTIONS` 移除 `openrouter`、`opencode-go` 與 openrouter 專屬驗證
  （agents 只能 opencode、models 只能 `*:free`）。舊政策檔仍含這兩管時**容忍並忽略**：
  從 subscriptions、roles.order、usage 三段剔除，啟動 log 記一行，不拒絕啟動。
- **providers／usage／keys／checker**：刪 `OpenRouterProvider`、`OpenCodeGoProvider`、
  `usage_openrouter.py`、OpenRouter 的 pipes 與用量金額機制、兩管的 `KEY_NAMES`、
  Go adapter 與 checker 的來源表；`opencode-zen` 不動（它與 `opencode-go` 共用
  `OPENCODE_ZEN_API_KEY`，只移除 go 的項目）。
- **registry**：`GET /v1/usage` 的 `weekly_used_usd`／`weekly_used_usd_fetched_at`
  **保留為 null**，對外欄位不變。
- **DB**：兩管的舊 `availability_snapshots`、`cooldowns`、`model_cooldowns` 列不遷移、
  不刪除；各端點只按政策 membership 讀取，舊列自然不會被讀到，也不報錯。
- **docs／tests／openspec**：更新部署與模型輪換文件，移除以兩管為主角的測試，新增
  「舊 policy 檔仍可載入」「舊 checker.json 仍可載入」「DB 有兩管舊列不報錯」
  「weekly_used_usd 仍為 null」契約測試。

## Capabilities

### Modified Capabilities
- `subscription-registry`：訂閱 id 集合、出廠 endpoint、agents 條款不再包含兩管。
- `usage-reporting`：移除 OpenRouter 取用量與金額，`weekly_used_usd` 兩鍵保留為 null。
- `model-rotation-survey`：調查範圍不再含 OpenRouter。

## Impact

`lgwd/policy.py`、`lgwd/providers.py`、`lgwd/usage.py`、`lgwd/keys.py`、
`lgwd/registry.py`、`lgwd/checker/{config,runner,adapters}.py`、`policy/default.json`、
`docs/deploy.md`、`docs/model-rotation.md`、`.claude/skills/model-rotation-survey/SKILL.md`、
`ops-scripts/mac-fallback/mac-fallback.conf.example` 與相關測試；新增本 change。
不改 `/v1` 欄位、socket 協定、`llmgwctl` 子命令。

## 不做（Not in scope）

- 不動 `opencode-zen`、`ollama-cloud`、Claude、agy、codex 的既有行為。
- 不讀、不動線上 keys 庫與 `/etc/llmgateway` 內容；舊 key 檔若仍有
  `OPENROUTER_API_KEY` 會整行忽略，不需先人工改檔。
- 不刪線上 DB 舊列、不寫資料遷移；舊列由讀取路徑忽略。
- 不動 `openspec/changes/archive/` 與 `docs/research/` 的歷史。
- 不改 `lgw/signals.py` 的 OpenRouter 402 分類規則（見 design）。
