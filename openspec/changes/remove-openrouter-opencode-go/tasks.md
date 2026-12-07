# 工作：移除 openrouter、opencode-go 兩管（#443）

- [x] 1. `lgwd/policy.py`：`SUBSCRIPTIONS` 移除兩管與 openrouter 專屬驗證；新增
      `_drop_legacy` 容忍舊檔（subscriptions／roles.order／usage，一行 log）。
- [x] 2. `lgwd/providers.py`、`lgwd/usage.py`、`lgwd/usage_openrouter.py`、`lgwd/keys.py`：
      刪兩個 provider、OpenRouter pipes／金額機制與兩管的 key 項目；`opencode-zen` 不動。
- [x] 3. `lgwd/checker/{config,runner,adapters}.py`：刪 Go adapter、來源表項目與環境 key
      讀取；舊 `checker.json` 的兩管鍵仍可載入並被跳過。
- [x] 4. `lgwd/registry.py`：`weekly_used_usd` 兩鍵固定 null；移除金額投影。
- [x] 5. `policy/default.json`：刪兩管與 roles.order 的兩格。
- [x] 6. 測試：刪 `tests/test_usage_openrouter.py`，改寫受影響測試；新增
      「舊 policy 檔含兩管仍可載入」「舊 checker.json 含兩管鍵可載入」
      「DB 有兩管舊列各端點不報錯」「weekly_used_usd 仍為 null」。
- [x] 7. 文件：`docs/deploy.md`、`docs/model-rotation.md`、
      `.claude/skills/model-rotation-survey/SKILL.md`、`ops-scripts/mac-fallback` 範例。
- [x] 8. openspec delta：`subscription-registry`、`usage-reporting`、
      `model-rotation-survey`、`key-vault`。
- [x] 9. 修正（PM 驗收）：`lgwd/keys.py` 新增 `LEGACY_KEY_NAMES`，key 檔的舊鍵名
      整行忽略；`key-sync`（走 `KeyStore`）、`probe-keys`（走 `_parse`）與
      `lgwctl/migrate` 的 `keys.env` 驗證共用同一規則；補容忍與值不外洩測試，
      docs 改為「舊鍵會被忽略」。
- [ ] 10. 部署：PMO 直接以 `llmgwctl upgrade --tag lgw-v0.11.9` 升級；舊 policy 檔、
      舊 `checker.json`、舊 key 檔（含 `OPENROUTER_API_KEY`）與 DB 舊列都容忍。
      升級後核對 `/v1/usage` 十二鍵與 `llmgwctl availability` 成員；舊 policy 檔含兩管
      應只出現一行 log，舊 key 檔的舊鍵也應只出現一行不含值的 log。
