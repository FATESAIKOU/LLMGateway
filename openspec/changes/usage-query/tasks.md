## 1. PR 1：快照與 API

- [ ] 1.1 實作受限原子快照寫入、唯讀端點、固定錯誤碼、Zen 手動標記與冷卻並行語意（C-1、C-4、C-5、C-7）。
- [ ] 1.2 systemd timer、單實例鎖、隔離及假時鐘測試（C-2、C-3）。
- [ ] 1.3 Ollama 新舊 balance 與 Go API adapter；確認實際 schema，資料不足 fail closed。
- [ ] 1.4 沿用 OpenRouter adapter；Claude 個人 statusline 需符合 probe 預算且真機驗證 setup-token。
- [ ] 1.5 回歸既有 usage-reporting、#390 邊界與 canary 測試（C-8）。

## 2. PR 2：probe

- [ ] 2.1 加入 Claude 公司短 request，確認模型、硬上限、禁工具、禁重試，否則停用（C-3、C-6）。
- [ ] 2.2 模擬限流、認證、逾時、解析錯誤及各管隔離；測每日輪數與上限。

## 3. PR 3：agy

- [ ] 3.1 釐清 `-p` 守門與官方支援、條款、硬 token 上限、兩管模型及桶；不可繞過守門，缺條件時保持停用。
- [ ] 3.2 本人單次授權安裝與登入後驗證兩管、錯誤碼、登入過期通知與撤銷；AI 不讀登入檔。

## 4. 選配 Codex

- [ ] 4.1 本人單次授權獨立登入後驗證 app-server schema；不能取時 false，短 request fallback 須先滿足 probe 上限。
- [ ] 4.2 嚴格 validate，完成 fake adapter／競態／憑證 canary 測試與部署回退文件。
