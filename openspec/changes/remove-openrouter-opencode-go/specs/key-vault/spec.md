## ADDED Requirements

### Requirement: 已移除訂閱的舊鍵名
key 檔若含已移除訂閱留下的舊鍵名（`LEGACY_KEY_NAMES`，至少 `OPENROUTER_API_KEY`），載入 MUST 整行忽略：不載入該值、不因它使載入失敗、不把值寫進 log／例外訊息；可記一行不含值的 INFO。其他未知鍵仍 MUST 照舊拒收（`KeyFileError`）。key-sync 的格式驗證、probe-keys 的抽取與 migrate 的 `keys.env` 驗證 MUST 採用同一份規則。

#### Scenario: 舊鍵被忽略且其他鍵正常
- **WHEN** key 檔含 `OPENROUTER_API_KEY=<值>` 與有效的 `OLLAMA_API_KEY`
- **THEN** `KeyStore` 載入成功，`OLLAMA_API_KEY` 可讀；舊鍵的值不出現在 log、例外或 repr

#### Scenario: 其他未知鍵仍拒收
- **WHEN** key 檔含 `LEGACY_KEY_NAMES` 以外、且不在 `KEY_NAMES` 的鍵
- **THEN** 載入失敗（`KeyFileError`），lgwd 不啟動
