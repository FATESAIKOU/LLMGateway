## 1. 核准與資料前置

- [ ] 1.1 本人決定 endpoint、公開讀者／授權模式及完整輪換欄位範圍，確認 route→op 固定映射是否符合不加特例，並核准設計；PMO 與 MLP 確認 harness 文法與 roles op 可讀全部資料。
- [ ] 1.2 PMO 建立 keys 庫首版，對照公開 fixture、`ROLES` 與 `SELECTABLE_ROLES` 執行實檔驗證並回報（C-1～C-3）。

## 2. PR 1：讀取與查詢（單獨合併安全）

- [ ] 2.1 加解析器及 fixture，嚴格驗證和漂移測試（C-1～C-3）；新增快照、provider、熱重載及三條查詢、route→op 映射和測試；在 `http.py` `_respond` 的 cooldown else 前增專屬分支，修改現有 200-only／resolve-only no-store 條件與 ApiError 路徑以涵蓋 C-7 指定業務回應，並對各狀態測標頭；同步 `tests/e2e_auth.py` 的 `ROUTE_TEMPLATES` 鏡像與請求表（C-7～C-10、C-13～C-16）；無名冊時新端點 503，舊端點與選模不變（C-6）。
- [ ] 2.2 更新 registry-errors delta、`lgwd/errors.py` 與 `lgwd/http.py` 路由及 `_match_route` docstring、`docs/deploy.md`、`docs/model-rotation.md`，核對 `lgwctl` layout、升級 dry-run 的舊版回滾與可選名冊缺檔：名冊存在時新版須通過驗證，缺檔不阻止升級；舊 tag 無解析器時不強制執行新解析器。測試損壞、缺檔和回滾。
- [ ] 2.3 依 C-5 加 `llmgwctl check` 的 roster 唯讀檢查與回滾相容測試；第一 PR 未同步前缺檔應提示 todo，不能使既有服務退化。

## 3. PR 2：同步（依 PR 1；單獨合併安全）

- [ ] 3.1 擴充 role-sync 和 timer，隔離兩檔、處理 status／SIGTERM／timeout、固定 warning 寫入 journal；測試 C-4～C-6 和 C-16。
- [ ] 3.2 PMO 審核實際資料不含金鑰及私人資訊；跑解析、同步、併發、HTTP、認證和回滾回歸及 `openspec validate role-roster --strict`；通知 MLP 在其 repo 驗 C-12。

兩 PR 分別可回滾：PR 1 無名冊時僅新查詢 503，PR 2 使用獨立檔且不改輪換 status 語意；新 sidecar 必須等資料就緒才啟用。若專案選單 PR，仍按以上順序實作測試，合併後一次具備完整功能。
