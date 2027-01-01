# 模型輪換表

## 與訂閱分配的分工

- 這張表只管「哪個模型好」：能力、比例、額度標記與排序。它**不自動改**政策，也不決定哪個角色能用哪把訂閱。
- 角色×訂閱分配管「哪個角色、什麼資料等級可以用哪把訂閱、順序」：Gateway 政策檔的 `privacy`（每把訂閱的資料等級）與 `roles`（`floor`、`order`），由 `GET /v1/roles/{role}?agent=[&data=]` 讀出（`lgwctl usage --role …` 是它的呈現）。
- 兩者互不覆蓋：輪換表不列角色，分配表不列模型；改一張不等於改另一張。
- 挑模型時先由 `roles` 取候選訂閱（依 `rank`，資料等級不夠的已被 Gateway 篩掉、不會降級），再在這張表裡挑該把訂閱可用的模型。
- 分配表的規則與設計見 `openspec/changes/role-subscription-allocation/`，不在此重抄。
- privacy 現況（2026-11-28，本人核准；2026-12-07 #443 移除 `openrouter`、`opencode-go`）：agy 兩管（`antigravity-gemini`、`antigravity-claude-oss`）與 `chatgpt-personal` 為 `real`；免費的 `opencode-zen` 仍為 `public`，不碰真資料；`ollama-cloud`、`claude-personal` 不變。

這張表是 PMO／PM 挑模型的參考，**不自動改** `policy/default.json`；政策變更仍走獨立 PR。

由 `/model-rotation-survey` 每週手動更新（PMO 週例執行，有變化才開 PR，本人 comment 後再套用）。涵蓋五家：Zen 免費、Ollama Cloud（付費）、Claude（訂閱，只能用在原版 Claude Code）、ChatGPT／codex（訂閱，provider=openai，只用原版 Codex CLI）、agy（本機 `agy models`）。

## 依角色選格

`GET /v1/resolve?role=impl&task_length=short&data=public` 依角色表順序選第一個可用格；`task_length` 必填（`short` 或 `long`），`data` 缺省為 `real`。可用 `exclude`、`exclude_family` 排除訂閱或家族。`exclude_family` 的名字是輪換表裡的**模型家族**（`family` 是**模型線**，與 上層計畫 的 merge_check 一致，例如 `claude-haiku`、`claude-sonnet`、`openai`、`google`、`deepseek`…，以 `GET /v1/rotation` 為準），**不是 provider 名**（`anthropic` 不是 family）；含不在輪換表任何格的名字時，未知名回 400 `bad_request`，body 附 `known_families`（輪換表內所有格的 family 加上固定清單 claude-haiku／claude-sonnet／claude-opus／claude-fable；表內沒有格也視為已知）。審查者要避開作者的模型線時，`exclude_family` 填作者的模型線，例如 haiku 作者填 `claude-haiku`。以 `ref` 關聯請求。回覆的 `meta.skipped` 說明跳過原因。

`data` 由呼叫方判斷，Gateway 不認專案、不會推斷：**私有 repo、含私人資訊或不確定的任務一律傳 `data=real`**（`resolve?role=` 缺省也是 `real`）；`data=public` 只用於公開 repo 與假資料。錯標 `public` 可能挑到免費模型（例如 `privacy` 為 `public` 的 `opencode-zen`），而免費模型的資料訓練／保留條款不一，於此情境一律當作不碰真資料。提醒各 PM 用對等級由各 PM 負責（harness 另案）。

`resolve?role=` 使用角色輪換表的格序；既有 `GET /v1/roles/{role}` 依 policy 的 `roles.<role>.order` 回候選訂閱，兩者順序各自獨立。

#417 唯讀查詢：`GET /v1/rotation` 回 `resolve?role=` 實際使用的完整輪換表快照（與 resolve 同一份，不依 agent、data 或候選篩選；每格明列 agent、subscription、model、effort、tier、family、short_only、unscored）。`GET /v1/roster` 與 `GET /v1/roster/{role}` 回角色名冊屬性（單席、預設 harness id、是否必須明寫），不含模型。三者沿用既有 `roles` 操作授權，業務回應帶 `Cache-Control: no-store`。

## v5.1 角色區間（方案 B）

v5.1 尺（本人 2026-12-20 裁定方案 B：一律減 4；錨點 7 點、非 AA 官方換算）；原 v5.0.x 區間 25–40／33–46／42–51 保留為歷史。

| 角色 | v5.1 區間（方案 B） | 原 v5.0.x 區間（歷史） |
|---|---:|---:|
| impl | 21–36 | 25–40 |
| qa | 21–36 | 25–40 |
| rev | 29–42 | 33–46 |
| arch | 38–47 | 42–51 |

- **換算方法**：採 7 個同模型同 effort 錨點（Haiku medium 25→22、Sonnet low 26→23、Hydrogen low 27→22、Sonnet medium 31→28、Terra medium 38→34、Hydrogen medium 41→36、Neon low 44→39），Δ 平均 −4，下界取 `floor`、上界取 `ceil`。
- **限制**：樣本只有 7 點、高分段外推不穩、非 AA 官方換算。

### 現行輪換鏈在 B 下的逐格對照

表頭說明：現行輪換鏈逐格表的「舊界／A／B」欄是拿 **v5.1 新值**去比三組區間，不是拿舊值比舊界（下表只列 B）。**出界不等於違反政策、是否換鏈由本人另排。**

2026-12-22（#511）起 rev／arch 兩鏈的 claude-code 格（`claude-personal`、`claude-company`）改用 `claude-sonnet-5-6`（本人決定，經 PMO）；5.6 的分數 2026-12-25 已由 AA 榜單讀到（medium 49、high 54），下表四格已補。

| 角色 | 訂閱／模型／effort | v5.1 新值 | B 區間內／出界 |
|---|---|---|---|
| impl | `opencode-zen` / `deepseek-v4.1-flash-free` / high | 37（推估） | 出界 |
| impl | `opencode-zen` / `mimo-v2.6-flash-free` / 未指定 | 查不到 | 查不到 |
| impl | `opencode-zen` / `hy4-flash-free` / 未指定 | 查不到 | 查不到 |
| impl | `opencode-zen` / `muse-ember-1.1-free` / 未指定 | 查不到 | 查不到 |
| impl | `opencode-zen` / `nemotron-3.5-super-vl-free` / 未指定 | 13（推估） | 出界 |
| impl | `opencode-zen` / `nemotron-3.5-lightning-free` / 未指定 | 查不到 | 查不到 |
| impl | `chatgpt-personal` / `gpt-6.1-terra` / medium | 34 | 區間內 |
| impl | `antigravity-gemini` / `gemini-helium-low` / 未指定 | 25 | 區間內 |
| impl | `antigravity-claude-oss` / `claude-sonnet-5-5-low` / 未指定 | 23 | 區間內 |
| impl | `ollama-cloud` / `deepseek-v4.1-flash:1214` / high | 37 | 出界（高於上界 36） |
| impl | `claude-personal` / `claude-haiku-5-5` / medium | 22 | 區間內 |
| impl | `claude-company` / `claude-haiku-5-5` / medium | 22 | 區間內 |
| qa | `opencode-zen` / `deepseek-v4.1-flash-free` / high | 37（推估） | 出界 |
| qa | `chatgpt-personal` / `gpt-6.1-terra` / medium | 34 | 區間內 |
| qa | `antigravity-gemini` / `gemini-helium-low` / 未指定 | 25 | 區間內 |
| qa | `antigravity-claude-oss` / `claude-sonnet-5-5-low` / 未指定 | 23 | 區間內 |
| qa | `ollama-cloud` / `deepseek-v4.1-flash:1214` / high | 37 | 出界（高於上界 36） |
| qa | `claude-personal` / `claude-haiku-5-5` / medium | 22 | 區間內 |
| qa | `claude-company` / `claude-haiku-5-5` / medium | 22 | 區間內 |
| rev | `opencode-zen` / `deepseek-v4.1-flash-free` / high | 37（推估） | 區間內 |
| rev | `chatgpt-personal` / `gpt-6.1-terra` / medium | 34 | 區間內 |
| rev | `antigravity-gemini` / `gemini-helium-low` / 未指定 | 25 | 出界 |
| rev | `antigravity-gemini` / `gemini-4-neon-low` / 未指定 | 39 | 區間內 |
| rev | `antigravity-claude-oss` / `claude-sonnet-5-5-low` / 未指定 | 23 | 出界 |
| rev | `ollama-cloud` / `deepseek-v4.1-flash:1214` / high | 37 | 區間內 |
| rev | `claude-personal` / `claude-haiku-5-5` / medium | 22 | 出界 |
| rev | `claude-company` / `claude-haiku-5-5` / medium | 22 | 出界 |
| rev | `claude-personal` / `claude-sonnet-5-6` / medium | 49 | 出界 |
| rev | `claude-company` / `claude-sonnet-5-6` / medium | 49 | 出界 |
| arch | `chatgpt-personal` / `gpt-6.1-terra` / high | 38 | 區間內 |
| arch | `antigravity-gemini` / `gemini-helium-medium` / 未指定 | 40 | 區間內 |
| arch | `antigravity-claude-oss` / `claude-sonnet-5-5-high` / 未指定 | 38 | 區間內 |
| arch | `ollama-cloud` / `deepseek-v4.1-flash:1214` / high | 37 | 出界（低於下界 38） |
| arch | `claude-personal` / `claude-sonnet-5-6` / high | 54 | 出界 |
| arch | `claude-company` / `claude-sonnet-5-6` / high | 54 | 出界 |

**5.6 的四格目前都高於區間上界**（rev 29–42 對 medium 49；arch 38–47 對 high 54）；是否換格或調 effort 由本人另排。`opencode-zen` 的 `deepseek-v4.1-flash-free` 依推估值在 impl／qa 出界、rev 區間內；`nemotron-3.5-super-vl-free`（13，推估）在 impl 出界。

**2026-12-29 現況（#522）**：鏈上 4 個 Ollama 格（impl／qa／rev／arch）都是 `deepseek-v4.1-flash:1214`／high（37）。不用 max（40）：worker 上的 opencode 拒收 `:1214` 的 max（2026-12-29 小試兩次，見 LLMGateway#522）。無日期版 `deepseek-v4.1-flash` 與 `:1017` 不在鏈上，只留著驗舊審查行。1214 high（37）在 PMO 現行區間（IMPL 25–40、REV 25–46、ARCH 31–51；2026-12-29 讀取）內，換格依這組區間決定；上表是 2026-12-20 的 B 區間，對它則 impl／qa 高於上界 36、arch 低於下界 38，只有 rev 在內。

## 第二個 Claude 訂閱：claude-company（#464）

- 政策（`policy/default.json`）：`claude-company` 與 `claude-personal` 同型（只給原版 Claude Code、`privacy` real、`models.allow` `*`），`priority` 41（personal 為 40）；`availability_enabled` 為 false，不列入可用性探測，但 list／resolve 看得到。
- 角色順序：`roles.<role>.order` 裡每個 `claude-personal` 後面緊接 `claude-company`。
- 輪換表（`policy/role-rotation.default.json`）：每個 `claude-personal` 格後面緊接一格同 agent／model／effort／tier／family、訂閱為 `claude-company` 的格（先 personal，撞額度或冷卻再接 company）。
- 排序與冷卻：resolve 仍以 priority 排、冷卻不參與排序；personal 撞額度冷卻後，resolve 會落到 company。
- 金鑰未部署（`CLAUDE_COMPANY_OAUTH_TOKEN` 不在 `keys.env`）時，resolve 略過 company，不選它、不因它單獨報錯；公司訂閱關閉時只要拿掉該鍵，政策不用改。
- 線上輪換表（keys 庫的 `role-rotation.json`）須在升級之後由 PMO 依本檔 `roles` 內容更新；`test_n13a_roletable` 的 `ONLINE_ROLES_SHA256` 與線上同步改。
- 部署步驟見 `docs/deploy.md` §5.6a。

## 怎麼讀

- 「主觀」是 AI 判斷，不是實測。
- 每格標籤：
  - `官方數字`：來自官方或榜單，附 URL 與讀取日期。
  - `推估`：依資料推算，不是官方數字。
  - `共用`：額度是整個帳號共用，無法分到單一模型。
  - `查不到`：沒有公開資料；不填猜測值。
  - `主觀`：AI 判斷，不是實測。
- 另有兩個固定值：`待確認`（Zen 的 `:free` 與 pricing 兩者不一致，無法判斷是否免費）、`依訂閱`（Ollama Cloud、Claude、ChatGPT／codex 的額度隨訂閱方案而變，不寫額度）。
- Ollama Cloud 的「計入週用量節流」現行方案一律 `否（每月用量額度，官方數字）`：現行方案以每月用量額度計（Pro／Max／Team 每月含固定美元額度，Pay as you go 按用量付費），另有並行請求上限（Pay as you go／Pro 3、Max／Team 10），官方說切換到新方案後「the session and weekly limits of the old plans no longer apply」（https://ollama.com/pricing，2026-11-07）；官方未逐字寫「新方案無週上限」，「否」是由上述原文推得。帳號若仍是舊方案（以 `/api/balance` 實際回應為準），`GET /api/balance` 的 `included` 仍會回 `session`／`weekly`（https://docs.ollama.com/api/balance，2026-11-07）。
- 能力欄尺度 0–100：terminal＝AA Terminal-Bench、coding＝AA Coding Index、抽象架構設計＝AA Intelligence Index（榜上沒有才標「主觀」）。
- 比例欄不設基準，只標來源。
- 排序：以「綜合」由高到低；綜合只看 Intelligence Index，榜上沒有的標「主觀」並照該值排序。

## 表

標「主觀」的是 AI 判斷，非實測。**本輪（2026-12-25）綜合／抽象欄改讀目前的 AA Intelligence Index（v5.1／v5.1.1）**，與 v5.1 角色區間同一把尺；上一版（v5.0.x）的數字不可直接比。AA 目前沒有分數的模型標「主觀」：舊值 ≥15 減 3（本表 22 個同模型新舊值差的中位數，非 AA 官方換算），<15 沿用。terminal 欄為 AA Terminal-Bench 4.1（榜單或各模型頁內嵌資料，原值 0–1 乘 100；0 是 AA 的原值）。coding 欄一律「查不到」（榜單資料沒有 Coding Index）。排除：Zen 的 `jev-1.13`、`jev-1.14`、`jev-1.16`（輸入收費）不列；價格表列 Free 但 id 未出現在 `/inference/v1/models` 的 `tidepool-alpha-free` 不列。本輪變更：Zen 的 `subq-savant-1.4-free` 已不在價格表與 id 清單，移除；Ollama 新增 `nemotron-3.5-super`，並補列上輪未列的 `clef-2:35b-a3b`（兩者 AA 無同名分數，主觀）。Claude、ChatGPT／codex、agy 的模型集合沒有變化。**2027-01-01 週調查**：Zen 新增 `crux-alpha-free`、Ollama 新增 `kimi-k3.2-flash`；其餘模型集合與分數沒有變化（未改的列保留原讀取日期）。

| 模型名 | 比例 | terminal | coding | 抽象架構設計 | 綜合 | 提供商 | 可用的 agent | 計入週用量節流 | 來源與讀取日期 |
|---|---|---|---|---|---|---|---|---|---|
| `claude-opus-5-6` | 依訂閱 | 74（官方數字） | 查不到 | 65（官方數字） | 65（官方數字） | Claude | claude-code | 是（週） | 清單 https://platform.claude.com/docs/en/models/overview；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；單價與 `claude-opus-5-5` 相同（本人 2026-12-22 決定，經 PMO）；2026-12-25 |
| `claude-fable-5-2` | 依訂閱 | 62（官方數字） | 查不到 | 62（官方數字） | 62（官方數字） | Claude | claude-code | 是（週） | 清單 https://platform.claude.com/docs/en/models/overview；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；2026-12-25 |
| `gpt-6.3-astra` | 依訂閱 | 66（官方數字） | 查不到 | 61（官方數字） | 61（官方數字） | ChatGPT／openai | codex | 是（週，推估） | 模型／提供商 https://learn.chatgpt.com/docs/models；比例／節流 https://learn.chatgpt.com/docs/pricing；agent https://github.com/FATESAIKOU/LLMGateway/blob/main/policy/default.json（政策 allow 未列此 id）；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；2026-12-25 |
| `gpt-6.2-astra` | 依訂閱 | 65（官方數字） | 查不到 | 59（主觀） | 59（主觀） | ChatGPT／openai | codex | 是（週，推估） | 模型／提供商 https://learn.chatgpt.com/docs/models；比例／節流 https://learn.chatgpt.com/docs/pricing；agent https://github.com/FATESAIKOU/LLMGateway/blob/main/policy/default.json（政策 allow 未列此 id）；分數 目前 AA 沒有 Intelligence Index；舊值 62（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/models/gpt-6-2-astra（terminal 讀取 2026-12-28）；2026-12-25 |
| `claude-sonnet-5-6` | 依訂閱 | 63（官方數字） | 查不到 | 59（官方數字） | 59（官方數字） | Claude | claude-code | 是（週） | 清單 https://platform.claude.com/docs/en/models/overview；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；單價與 `claude-sonnet-5-5` 相同（本人 2026-12-22 決定，經 PMO）；2026-12-25 |
| `claude-opus-5-5` | 依訂閱 | 59（官方數字） | 查不到 | 55（官方數字） | 55（官方數字） | Claude | claude-code | 是（週） | 清單 https://platform.claude.com/docs/en/models/overview；分數 https://artificialanalysis.ai/models/claude-opus-5-5（Max）；terminal https://artificialanalysis.ai/models/claude-opus-5-5（terminal 讀取 2026-12-28）；2026-12-25 |
| `gpt-6.2-sol` | 依訂閱 | 60（官方數字） | 查不到 | 54（官方數字） | 54（官方數字） | ChatGPT／openai | codex | 是（週，推估） | 模型／提供商 https://learn.chatgpt.com/docs/models；比例／節流 https://learn.chatgpt.com/docs/pricing；agent https://github.com/FATESAIKOU/LLMGateway/blob/main/policy/default.json；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；2026-12-25 |
| `gpt-6-astra` | 依訂閱 | 59（官方數字） | 查不到 | 54（主觀） | 54（主觀） | ChatGPT／openai | codex | 是（週，推估） | 模型／提供商 https://learn.chatgpt.com/docs/models；比例／節流 https://learn.chatgpt.com/docs/pricing；agent https://github.com/FATESAIKOU/LLMGateway/blob/main/policy/default.json；分數 目前 AA 沒有 Intelligence Index；舊值 57（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/models/gpt-6-astra（terminal 讀取 2026-12-28）；2026-12-25 |
| `claude-sonnet-5-5` | 依訂閱 | 66（官方數字） | 查不到 | 52（官方數字） | 52（官方數字） | Claude | claude-code | 是（週） | 清單 https://platform.claude.com/docs/en/models/overview；分數 https://artificialanalysis.ai/models/claude-sonnet-5-5（Max）；terminal https://artificialanalysis.ai/models/claude-sonnet-5-5（terminal 讀取 2026-12-28）；2026-12-25 |
| `gpt-6.1-sol` | 依訂閱 | 57（官方數字） | 查不到 | 52（主觀） | 52（主觀） | ChatGPT／openai | codex | 是（週，推估） | 模型／提供商 https://learn.chatgpt.com/docs/models；比例／節流 https://learn.chatgpt.com/docs/pricing；agent https://github.com/FATESAIKOU/LLMGateway/blob/main/policy/default.json；分數 目前 AA 沒有 Intelligence Index；舊值 55（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/models/gpt-6-1-sol（terminal 讀取 2026-12-28）；2026-12-25 |
| `gpt-6.1-terra` | 依訂閱 | 57（官方數字） | 查不到 | 47（官方數字） | 47（官方數字） | ChatGPT／openai | codex | 是（週，推估） | 模型／提供商 https://learn.chatgpt.com/docs/models；比例／節流 https://learn.chatgpt.com/docs/pricing；agent https://github.com/FATESAIKOU/LLMGateway/blob/main/policy/default.json；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；2026-12-25 |
| `kimi-k3.2-flash` | 依訂閱 | 59（官方數字） | 查不到 | 44（官方數字） | 44（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔；Low 28／Medium 33／High 39／Xhigh 41／Max 44）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2027-01-01 |
| `kimi-k3.1-pro` | 依訂閱 | 69（官方數字） | 查不到 | 43（官方數字） | 43（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `deepseek-v4.1-flash:1214` | 依訂閱 | 56（官方數字） | 查不到 | 40（官方數字） | 40（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `deepseek-v4.1-flash-free` | 查不到 | 56（推估） | 查不到 | 40（推估） | 40（推估） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 https://artificialanalysis.ai/leaderboards/models；價格表顯示名為「DeepSeek V4.1 Flash 1214 Free」，取 AA DeepSeek V4.1 Flash 1214 Max，上游版本未驗；2026-12-25 |
| `kimi-k3` | 依訂閱 | 13（官方數字） | 查不到 | 39（主觀） | 39（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 42（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/kimi-k3（terminal 讀取 2026-12-28）；2026-12-25 |
| `glm-5.4` | 依訂閱 | 46（官方數字） | 查不到 | 37（官方數字） | 37（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `muse-ember-1.1-free` | 查不到 | 54（推估） | 查不到 | 37（推估） | 37（推估） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 https://artificialanalysis.ai/leaderboards/models；AA 同名 Muse Ember 1.1（Max），上游版本未驗；2026-12-25 |
| `ergo` | 依訂閱 | 50（官方數字） | 查不到 | 35（官方數字） | 35（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `claude-haiku-5-5` | 依訂閱 | 34（官方數字） | 查不到 | 34（官方數字） | 34（官方數字） | Claude | claude-code | 是（週） | 清單 https://platform.claude.com/docs/en/models/overview；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；2026-12-25 |
| `hy4` | 依訂閱 | 38（官方數字） | 查不到 | 32（官方數字） | 32（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `kimi-k2.7-code` | 依訂閱 | 1（官方數字） | 查不到 | 32（主觀） | 32（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 35（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `deepseek-v4.1-flash:1017` | 依訂閱 | 32（官方數字） | 查不到 | 31（官方數字） | 31（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017（Max）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017（terminal 讀取 2026-12-28）；2026-12-25 |
| `deepseek-v4.1-flash` | 依訂閱 | 查不到 | 查不到 | 29（主觀） | 29（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 32（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `glm-5.3` | 依訂閱 | 41（官方數字） | 查不到 | 29（主觀） | 29（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 32（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/glm-5-3（terminal 讀取 2026-12-28）；2026-12-25 |
| `inkling-2-small` | 依訂閱 | 14（官方數字） | 查不到 | 28（官方數字） | 28（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `kimi-k2.6` | 依訂閱 | 1（官方數字） | 查不到 | 27（主觀） | 27（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 30（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/kimi-k2-6（terminal 讀取 2026-12-28）；2026-12-25 |
| `mimo-v2.6-pro` | 依訂閱 | 36（官方數字） | 查不到 | 27（官方數字） | 27（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `minimax-m3.1-flash` | 依訂閱 | 26（官方數字） | 查不到 | 26（主觀） | 26（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 29（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `glm-5.3-flash` | 依訂閱 | 33（官方數字） | 查不到 | 26（官方數字） | 26（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `big-pickle` | 查不到 | 查不到 | 查不到 | 25（主觀） | 25（主觀） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 目前 AA 沒有 Intelligence Index；舊值 28（v5.0.x）減 3 的 AI 判斷；2026-12-25 |
| `gpt-6-luna` | 依訂閱 | 13（官方數字） | 查不到 | 24（官方數字） | 24（官方數字） | ChatGPT／openai | codex | 是（週，推估） | 模型／提供商 https://learn.chatgpt.com/docs/models；比例／節流 https://learn.chatgpt.com/docs/pricing；agent https://github.com/FATESAIKOU/LLMGateway/blob/main/policy/default.json；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；2026-12-25 |
| `mimo-v2.6-flash` | 依訂閱 | 24（官方數字） | 查不到 | 24（主觀） | 24（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 27（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `mimo-v2.6-flash-free` | 查不到 | 24（推估） | 查不到 | 24（主觀） | 24（主觀） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 目前 AA 沒有 Intelligence Index；舊值 27（v5.0.x）換算的 AI 判斷；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；2026-12-25 |
| `mistral-large-4` | 依訂閱 | 25（官方數字） | 查不到 | 24（官方數字） | 24（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `glm-5.2` | 依訂閱 | 1（官方數字） | 查不到 | 22（主觀） | 22（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 25（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/glm-5-2（terminal 讀取 2026-12-28）；2026-12-25 |
| `muse-spark-open` | 依訂閱 | 8（官方數字） | 查不到 | 22（主觀） | 22（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 25（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `hy4-flash-free` | 查不到 | 17（推估） | 查不到 | 22（推估） | 22（推估） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 價格表顯示名為「Hy4.1 flash Free」，綜合與抽象取自 AA 同名模型 Tencent Hy4 Flash（22，https://artificialanalysis.ai/models/tencent-hy4-flash，2026-12-28 讀取；版本不同，僅作參考）；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；2026-12-25 |
| `deepseek-v4-pro:0813` | 依訂閱 | 14（官方數字） | 查不到 | 20（主觀） | 20（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 23（v5.0.x）減 3 的 AI 判斷；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `minimax-m3` | 依訂閱 | 2（官方數字） | 查不到 | 16（主觀） | 16（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 19（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/minimax-m3（terminal 讀取 2026-12-28）；2026-12-25 |
| `beam` | 依訂閱 | 3（官方數字） | 查不到 | 15（官方數字） | 15（官方數字） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 https://artificialanalysis.ai/leaderboards/models（取最高 effort 檔）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `clef-2:35b-a3b` | 依訂閱 | 查不到 | 查不到 | 15（主觀） | 15（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 AA 榜單沒有同名模型，AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `nemotron-3-super` | 依訂閱 | 查不到 | 查不到 | 14（主觀） | 14（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；沿用舊值 14（低分段不換算）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `nemotron-3.5-super-vl-free` | 查不到 | 0（推估） | 查不到 | 13（推估） | 13（推估） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 https://artificialanalysis.ai/leaderboards/models；AA 同名 Nemotron 3.5 Super VL，上游版本未驗；2026-12-25 |
| `nemotron-3.5-super` | 依訂閱 | 查不到 | 查不到 | 13（主觀） | 13（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 AA 榜單沒有同名模型，AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `clef:27b` | 依訂閱 | 查不到 | 查不到 | 12（主觀） | 12（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 15（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `gpt-oss:20b` | 依訂閱 | 0（官方數字） | 查不到 | 12（主觀） | 12（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；舊值 15（v5.0.x）減 3 的 AI 判斷；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/gpt-oss-20b（terminal 讀取 2026-12-28）；2026-12-25 |
| `nemotron-3-ultra` | 依訂閱 | 1（官方數字） | 查不到 | 12（主觀） | 12（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；沿用舊值 12（低分段不換算）；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |
| `flint-v1.1-free` | 查不到 | 查不到 | 查不到 | 12（主觀） | 12（主觀） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 目前 AA 沒有 Intelligence Index；沿用舊值 12（低分段不換算）；2026-12-25 |
| `iceman-free` | 查不到 | 查不到 | 查不到 | 10（主觀） | 10（主觀） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 目前 AA 沒有 Intelligence Index；沿用舊值 10（低分段不換算）；2026-12-25 |
| `jev-1.13-free` | 查不到 | 查不到 | 查不到 | 10（主觀） | 10（主觀） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 目前 AA 沒有 Intelligence Index；沿用舊值 10（低分段不換算）；2026-12-25 |
| `crux-alpha-free` | 查不到 | 查不到 | 查不到 | 10（主觀） | 10（主觀） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 AA 榜單沒有，匿名模型暫給 10（比照 iceman-free 的 AI 判斷，無實測依據）；官方註明資料可能用於訓練、勿送個人或機密資料；2027-01-01 |
| `nemotron-3.5-lightning-free` | 查不到 | 1（推估） | 查不到 | 6（主觀） | 6（主觀） | Zen | opencode | 否 | 價格表 https://opencode.ai/docs/console/models/（/docs/zen/ 轉到此）；id 核對 https://opencode.ai/inference/v1/models；分數 目前 AA 沒有 Intelligence Index；沿用舊值 6（低分段不換算）；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；2026-12-25 |
| `gpt-oss:120b` | 依訂閱 | 0（官方數字） | 查不到 | 4（主觀） | 4（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；沿用舊值 4（低分段不換算）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；terminal https://artificialanalysis.ai/models/gpt-oss-120b（terminal 讀取 2026-12-28）；2026-12-25 |
| `gemma4:31b` | 依訂閱 | 0（官方數字） | 查不到 | 4（主觀） | 4（主觀） | Ollama Cloud | claude-code, opencode | 否（每月用量額度，官方數字） | 清單 https://ollama.com/api/tags；分數 目前 AA 沒有 Intelligence Index；沿用舊值 4（低分段不換算）；terminal https://artificialanalysis.ai/leaderboards/models（Terminal-Bench 4.1）；節流 https://ollama.com/pricing、https://docs.ollama.com/api/balance；2026-12-25 |

## AA Intelligence Index 分數對照（v5.0.1，讀取日期 2026-11-14；§② 的 gemini-4-neon 四列為 2026-11-20，另於 2026-12-04 以 v5.0.2 重讀）

- (a) 這些分數是 AA Intelligence Index **v5.0.1**（2026-11-14 讀取），與外部文件 上層計畫 handbook/model-rotation.md（v4.3.2 尺度，不在本 repo）不是同一把尺，兩邊數字不可直接比；
- (b) 本節是 2026-11-14 的補充對照（gemini-4-neon 在 11-18 才上榜，那四列是 2026-11-20 讀取）；（2026-12-25 起上表改讀 v5.1／v5.1.1，與本節不同時以上表為準；本節留作歷史。）
- (c) 28／33／27（glm／deepseek／mimo）在 v5.0.1 是對的，deepseek 的 33 是 1017 Max 的值，無日期版 `deepseek-v4.1-flash` 在 AA 為 deprecated／null，只能當推估。

### ① codex（chatgpt-personal allow；可用性依 learn.chatgpt.com/docs/models）

| 模型 | effort | AA 分數 | 來源 URL＋日期 | 官方／推估 | 可否在 ChatGPT 登入的 Codex 使用 |
|---|---|---|---|---|---|
| `gpt-6.1-sol` | Low | 35 | https://artificialanalysis.ai/models/gpt-6-1-sol ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-sol`；已實測） |
| `gpt-6.1-sol` | Medium | 46 | https://artificialanalysis.ai/models/gpt-6-1-sol ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-sol`；已實測） |
| `gpt-6.1-sol` | High | 50 | https://artificialanalysis.ai/models/gpt-6-1-sol ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-sol`；已實測） |
| `gpt-6.1-sol` | Xhigh | 52 | https://artificialanalysis.ai/models/gpt-6-1-sol ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-sol`；已實測） |
| `gpt-6.1-sol` | Max | 55 | https://artificialanalysis.ai/models/gpt-6-1-sol ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-sol`；已實測） |
| `gpt-6.1-terra` | Non-reasoning | 31 | https://artificialanalysis.ai/models/gpt-6-1-terra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-terra`，需 Codex CLI ≥ 0.159.0） |
| `gpt-6.1-terra` | Low | 29 | https://artificialanalysis.ai/models/gpt-6-1-terra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-terra`，需 Codex CLI ≥ 0.159.0） |
| `gpt-6.1-terra` | Medium | 38 | https://artificialanalysis.ai/models/gpt-6-1-terra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-terra`，需 Codex CLI ≥ 0.159.0） |
| `gpt-6.1-terra` | High | 42 | https://artificialanalysis.ai/models/gpt-6-1-terra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-terra`，需 Codex CLI ≥ 0.159.0） |
| `gpt-6.1-terra` | Xhigh | 45 | https://artificialanalysis.ai/models/gpt-6-1-terra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-terra`，需 Codex CLI ≥ 0.159.0） |
| `gpt-6.1-terra` | Max | 51 | https://artificialanalysis.ai/models/gpt-6-1-terra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6.1-terra`，需 Codex CLI ≥ 0.159.0） |
| `gpt-6-astra` | Low | 43 | https://artificialanalysis.ai/models/gpt-6-astra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6-astra`；CLI / IDE 支援） |
| `gpt-6-astra` | Medium | 52 | https://artificialanalysis.ai/models/gpt-6-astra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-astra` | High | 55 | https://artificialanalysis.ai/models/gpt-6-astra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-astra` | Xhigh | 55 | https://artificialanalysis.ai/models/gpt-6-astra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-astra` | Max | 57 | https://artificialanalysis.ai/models/gpt-6-astra ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-luna` | Non-reasoning | 9 | https://artificialanalysis.ai/models/gpt-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（官方推薦模型；支援 `codex -m gpt-6-luna`；已實測） |
| `gpt-6-luna` | Low | 10 | https://artificialanalysis.ai/models/gpt-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-luna` | Medium | 18 | https://artificialanalysis.ai/models/gpt-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-luna` | High | 21 | https://artificialanalysis.ai/models/gpt-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-luna` | Xhigh | 23 | https://artificialanalysis.ai/models/gpt-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-luna` | Max | 28 | https://artificialanalysis.ai/models/gpt-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字 | 可（同上） |
| `gpt-6-sol` | Max | 44 | https://artificialanalysis.ai/models/gpt-6-sol ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字（AA 已 deprecated） | 待驗 / 歷史候選（官方頁面未列入 Recommended models；仍是 gpt-5.4 的官方替換建議） |
| `gpt-6-sol` | Low / Medium / High / Xhigh / Non-reasoning | 查不到 | https://artificialanalysis.ai/models/gpt-6-sol；2026-11-14 | 查不到（AA 頁面 null，AA 已 deprecated） | 待驗 / 歷史候選（同上） |
| `gpt-5.5` | 所有 effort（Low / Medium / High / Xhigh / Non-reasoning） | 查不到 | https://artificialanalysis.ai/models/gpt-5-5 ＋ https://learn.chatgpt.com/docs/models#gpt-55-retirement；2026-11-14 | 查不到（AA v5.0.1 頁面全為 null，AA 已 deprecated） | 否（官方已於 2026-10-14 從 ChatGPT 登入之 Codex 正式退役；API key 登入不受影響） |
| `gpt-5.6-luna` | Max | 24 | https://artificialanalysis.ai/models/gpt-5-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 官方數字（AA 已 deprecated） | 查不到（ChatGPT / Codex 官方文件未列出此模型；訂閱可用性查不到） |
| `gpt-5.6-luna` | Low / Medium / High / Xhigh / Non-reasoning | 查不到 | https://artificialanalysis.ai/models/gpt-5-6-luna ＋ https://learn.chatgpt.com/docs/models；2026-11-14 | 查不到（AA 頁面 null，AA 已 deprecated） | 查不到（同上） |

※ policy 的 chatgpt-personal allow 實為 7 個（含 `gpt-5.5`）。

### ② agy（antigravity 可見模型；實際 allow 見 `policy/default.json`）

**現況（2026-11-28，歷史；3.8 Flash／Argon／gpt-oss 已於 2026-12-04 退出，見下）**：agy 分兩管——`antigravity-gemini`（Gemini 系：flash、neon、carbon、argon、hydrogen、orchestrator，共 20 個 id）與 `antigravity-claude-oss`（Claude Opus／Sonnet 5.5 共 6 個 id，加 `gpt-oss-120b-medium`），分組依 `agy models` 原樣輸出；兩管都是 `real`。`gemini-4-neon` 的 low／medium／high／xhigh 四格都已在 allow 內（先前只放 low）。下面的表與分數仍是當時的評估，不因分管而改。

**現況（2026-12-04）**：本機 `agy models`（agy 1.5.13，讀取日期 2026-12-04）原樣輸出共 20 個 id，`gemini-3.8-flash-*`（3 個）、`gemini-4-argon-*`（3 個）與 `gpt-oss-120b-medium` 都已不列；Gemini 管從 20 個 id 降為 14 個，總數從 26 降為 20：

```
gemini-4-neon-high	Gemini 4 Neon (High)
gemini-4-neon-xhigh	Gemini 4 Neon (XHigh)
gemini-4-neon-medium	Gemini 4 Neon (Medium)
gemini-4-neon-low	Gemini 4 Neon (Low)
gemini-4-carbon-medium	Gemini 4 Carbon (Medium)
gemini-4-carbon-high	Gemini 4 Carbon (High)
gemini-4-carbon-low	Gemini 4 Carbon (Low)
gemini-4-hydrogen-high	Gemini 4 Hydrogen (High)
gemini-4-hydrogen-xhigh	Gemini 4 Hydrogen (XHigh)
gemini-4-hydrogen-medium	Gemini 4 Hydrogen (Medium)
gemini-4-hydrogen-low	Gemini 4 Hydrogen (Low)
gemini-pro-orchestrator-neon	Orchestrator (Neon)
gemini-pro-orchestrator	Orchestrator (Carbon)
gemini-pro-orchestrator-argon	Orchestrator (Argon)
claude-opus-5-5-low	Claude Opus 5.5 (Low)
claude-opus-5-5-medium	Claude Opus 5.5 (Medium)
claude-opus-5-5-high	Claude Opus 5.5 (High)
claude-sonnet-5-5-low	Claude Sonnet 5.5 (Low)
claude-sonnet-5-5-medium	Claude Sonnet 5.5 (Medium)
claude-sonnet-5-5-high	Claude Sonnet 5.5 (High)
```

**現況（2026-12-20）**：本機 worker 執行 `agy models`（讀取日期 2026-12-20）原樣輸出共 23 個 id：

```text
Fetching available models...
gemini-4-neon-high	Gemini Neon (High)
gemini-4-neon-xhigh	Gemini Neon (XHigh)
gemini-4-neon-medium	Gemini Neon (Medium)
gemini-4-neon-low	Gemini Neon (Low)
gemini-4-carbon-medium	Gemini Carbon (Medium)
gemini-4-carbon-high	Gemini Carbon (High)
gemini-4-carbon-low	Gemini Carbon (Low)
gemini-helium-high	Gemini Helium (High)
gemini-helium-xhigh	Gemini Helium (XHigh)
gemini-helium-medium	Gemini Helium (Medium)
gemini-helium-low	Gemini Helium (Low)
gemini-4-hydrogen-high	Gemini Hydrogen (High)
gemini-4-hydrogen-xhigh	Gemini Hydrogen (XHigh)
gemini-4-hydrogen-medium	Gemini Hydrogen (Medium)
gemini-4-hydrogen-low	Gemini Hydrogen (Low)
gemini-pro-orchestrator-neon	Orchestrator (Neon)
gemini-pro-orchestrator	Orchestrator (Carbon)
claude-opus-5-5-low	Claude Opus 5.5 (Low)
claude-opus-5-5-medium	Claude Opus 5.5 (Medium)
claude-opus-5-5-high	Claude Opus 5.5 (High)
claude-sonnet-5-5-low	Claude Sonnet 5.5 (Low)
claude-sonnet-5-5-medium	Claude Sonnet 5.5 (Medium)
claude-sonnet-5-5-high	Claude Sonnet 5.5 (High)
```

與 2026-12-04 清單比對，差異如下，其餘同 12-04：

- 新增：`gemini-helium-low`、`gemini-helium-medium`、`gemini-helium-high`、`gemini-helium-xhigh`（4 個 id）
- 減少：`gemini-pro-orchestrator-argon`（1 個 id）

**2026-12-04 #386 輪換鏈（本人裁定）**：`policy/role-rotation.default.json` 的 rev 鏈在 `gemini-4-hydrogen-medium`（41）之後加入 `gemini-4-neon-low`（44，落在 review 區間 33–46）；arch 鏈維持 `gemini-4-hydrogen-high`；impl／qa 鏈原本的 agy 格（`gemini-3.8-flash-medium`）已移除，Neon 的 medium／high／xhigh 不進鏈。`policy/default.json` 的 Gemini 管 `models.default` 由 `gemini-3.8-flash-low` 改為 `gemini-4-hydrogen-low`（allow 內 effort 最低的一格）。

**2026-12-04 #388 輪換鏈（本人裁定）**：`policy/role-rotation.default.json` 的 impl／qa 鏈刪掉 3 格已退出的免費模型（`glm-5.3-flash-free`、`tidepool-alpha-free`、`recursive/flint-v1.0:free`），並在原 `flint-v1.0` 的位置改放 `recursive/flint-v1.1:free`（屬性與分數沿用 v1.0，不另加分數欄）；rev／arch 鏈不動。`policy/default.json` 的 allow 不用改：zen 的 `*-free` 與 openrouter 的 `*:free` 已涵蓋新模型。

**2026-12-06 #425／#428 輪換表對齊線上**：`policy/role-rotation.default.json` 與線上 keys 庫表逐格對齊（PMO 12-06 提供全文）：impl 11 格、qa 6 格、rev 8 格（agy sonnet-low、claude-code haiku medium 兩條 Claude 線，尾端再加 claude-code sonnet medium 救火格）、arch 5 格（codex terra、agy hydrogen-medium、agy sonnet-medium、ollama max、claude-code sonnet medium；無 opus）；impl／qa 不含 OpenRouter 免費模型（free-models-per-day 額度用完隊員空轉，且 openrouter 已不在 `/v1/availability`，Gateway 判斷不了它能不能用）；claude 格的 `family` 是模型線（`claude-haiku`／`claude-sonnet`）。repo 預設表只是無同步表時的 fallback 與測試基準，線上以 keys 庫為準。

**3.8 Flash／Argon 的退出（2026-12-04 查證）**：查不到官方退出公告原文——`agy changelog`（本機執行，2026-12-04）沒有 3.8 Flash 或 Argon 退出／移除的條目（只有 1.1.25 的「Added Gemini 3.8 Flash to the model catalog when connecting with a `GEMINI_API_KEY`」、1.4.3 的「Fixed Gemini 4 Argon not shown in `/model` and `--model`…」等加入／修正條目），antigravity.google 的 blog 與 `/docs/changelog` 也沒有。官方文件目前仍把兩者列為 Enterprise 專屬：`/docs/models` 的可用性表把 Gemini 4 Argon、Gemini 3.8 Flash 在 Free／Plus／Pro／Ultra 全標 ❌、Enterprise 標 ✅，`/docs/enterprise` 的支援模型表也列 `gemini-4-argon`、`gemini-3.8-flash`（皆 2026-12-04 讀取）。所以目前能確認的只有「本帳號（Pro 管線）的 `agy models` 不再列出、官方文件把它們降為 Enterprise 專屬」；沒有官方逐字公告說明何時、用什麼方式退出。**推論**（未驗）：consumer 方案不再提供，Enterprise 仍提供。

**額度**：官方 `agy` 的 `/usage` 文件（https://antigravity.google/docs/cli/commands/usage/ ，2026-12-04 讀取）寫「Model quotas: Your remaining quota for each model group, such as Gemini models (Gemini Flash and Gemini Pro) and Claude and GPT models. The models in a group share a weekly limit and a five-hour limit.」；`/docs/plans`（2026-12-04 讀取）寫 paid Google AI Pro「Access to frontier Gemini models—including Gemini 4 Neon, Gemini 4 Carbon, and Gemini 4 Hydrogen—within your shared Gemini quota」，`/docs/models` 也寫 Gemini 4 Carbon「is included on paid Google AI Pro plans … within the shared Gemini quota」。**2026-12-04 更新**：本節 2026-11-28 版曾寫「官方沒有逐字點名 Neon 屬於『Gemini models』組」，現在 `/docs/plans` 已逐字把 Neon 列進 shared Gemini quota，所以「Neon 吃 Gemini 這一管、與 flash 共用同一個週上限與 5 小時上限」已有官方逐字依據，不再只靠本人提醒（上層計畫#451）。**推論**（未驗）：同管用盡時上游會同時拒絕這些模型；Gateway 的冷卻是逐模型登錄的（`openspec/specs/subscription-cooldown`），一支撞 429 不會讓另一支自動顯示冷卻，派工要自己避開。把 neon 排進 review／架構師來源時，會與同管其他用途（含 carbon、hydrogen）搶同一份額度，不要把它當成獨立額度來源。

| 模型 | effort | AA 分數 | 來源 URL＋日期 | 官方／推估 |
|---|---|---|---|---|
| `gemini-3.8-flash` | low | 23 | https://artificialanalysis.ai/models/gemini-3-8-flash；2026-11-14 | 官方數字；已退出（見 §② 現況 2026-12-04） |
| `gemini-3.8-flash` | medium | 30 | https://artificialanalysis.ai/models/gemini-3-8-flash；2026-11-14 | 官方數字；已退出（見 §② 現況 2026-12-04） |
| `gemini-3.8-flash` | high | 31 | https://artificialanalysis.ai/models/gemini-3-8-flash；2026-11-14 | 官方數字；已退出（見 §② 現況 2026-12-04） |
| `gemini-4-hydrogen` | low | 27 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-11-14 | 官方數字 |
| `gemini-4-hydrogen` | medium | 41 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-11-14 | 官方數字 |
| `gemini-4-hydrogen` | high | 51 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-11-14 | 官方數字 |
| `gemini-4-hydrogen` | xhigh | 54 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-11-14 | 官方數字 |
| `gemini-4-argon` | low | 查不到 | https://artificialanalysis.ai/models/gemini-4-argon；2026-11-14 | 查不到（官方未測）；已退出（見 §② 現況 2026-12-04） |
| `gemini-4-argon` | medium | 48 | https://artificialanalysis.ai/models/gemini-4-argon；2026-11-14 | 官方數字；已退出（見 §② 現況 2026-12-04） |
| `gemini-4-argon` | high | 50 | https://artificialanalysis.ai/models/gemini-4-argon；2026-11-14 | 官方數字；已退出（見 §② 現況 2026-12-04） |
| `gemini-4-neon` | low | 44 | https://artificialanalysis.ai/models/gemini-4-neon；2026-11-20 | 官方數字（AA Intelligence Index v5.0.1）；額度與 flash 同管（見本節開頭）；2026-12-04 於 v5.0.2 同值 |
| `gemini-4-neon` | medium | 55 | https://artificialanalysis.ai/models/gemini-4-neon；2026-11-20 | 官方數字（AA Intelligence Index v5.0.1）；額度與 flash 同管（見本節開頭）；2026-12-04 於 v5.0.2 同值 |
| `gemini-4-neon` | high | 60 | https://artificialanalysis.ai/models/gemini-4-neon；2026-11-20 | 官方數字（AA Intelligence Index v5.0.1）；額度與 flash 同管（見本節開頭）；2026-12-04 於 v5.0.2 同值 |
| `gemini-4-neon` | xhigh | 61 | https://artificialanalysis.ai/models/gemini-4-neon；2026-11-20 | 官方數字（AA Intelligence Index v5.0.1）；額度與 flash 同管（見本節開頭）；2026-12-04 於 v5.0.2 為 62（差 1） |
| `claude-sonnet-5-5` | low | 26 | https://artificialanalysis.ai/models/claude-sonnet-5-5；2026-11-14 | 官方數字 |
| `claude-sonnet-5-5` | medium | 31 | https://artificialanalysis.ai/models/claude-sonnet-5-5；2026-11-14 | 官方數字 |
| `claude-sonnet-5-5` | high | 42 | https://artificialanalysis.ai/models/claude-sonnet-5-5；2026-11-14 | 官方數字 |
| `claude-opus-5-5` | low | 35 | https://artificialanalysis.ai/models/claude-opus-5-5；2026-11-14 | 官方數字 |
| `claude-opus-5-5` | medium | 48 | https://artificialanalysis.ai/models/claude-opus-5-5；2026-11-14 | 官方數字 |
| `claude-opus-5-5` | high | 52 | https://artificialanalysis.ai/models/claude-opus-5-5；2026-11-14 | 官方數字 |

#### AA Intelligence Index v5.1 重讀（2026-12-20 讀取）

AA 已將 Intelligence Index 由 v5.0.1／v5.0.2 升級為 **v5.1**（納入 9 項評測：AA-Briefcase v1.1、AutomationBench-AA v1.5、Terminal-Bench 4.1、FrontierCode-AA 2.0、AA-Omniscience v1.1、GDP.pdf v1.1、HLE-Diamond、FrontierPhysics 等），因此同模型分數與上表（v5.0.1／v5.0.2）不同。下表為 **v5.1 尺度**；各角色區間已換算為 **v5.1 尺**（impl／qa 21–36、rev 29–42、arch 38–47；本人 2026-12-20 裁定方案 B：一律減 4；錨點 7 點、非 AA 官方換算；原 v5.0.x 區間 25–40／33–46／42–51 保留為歷史）。下表保留上表歷史分數不覆蓋，另列 v5.1 實測值（各 effort 檔之每任務成本於靜態 HTML 未見逐檔數值，標「查不到」）：

| 模型 | effort | AA v5.1 分數（原值） | 每任務成本 | 來源 URL＋日期 | 備註 |
|---|---|---|---|---|---|
| `gemini-helium` | low | 25（25.11） | 查不到 | https://artificialanalysis.ai/models/gemini-helium；2026-12-20 | — |
| `gemini-helium` | medium | 40（39.92） | 查不到 | https://artificialanalysis.ai/models/gemini-helium；2026-12-20 | — |
| `gemini-helium` | high | 50（49.81） | 查不到 | https://artificialanalysis.ai/models/gemini-helium；2026-12-20 | — |
| `gemini-helium` | xhigh | 55（54.76） | 查不到 | https://artificialanalysis.ai/models/gemini-helium；2026-12-20 | — |
| `gemini-4-hydrogen` | low | 22（22.03） | 查不到 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-12-20 | v5.0.1 原為 27 |
| `gemini-4-hydrogen` | medium | 36（35.98） | 查不到 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-12-20 | v5.0.1 原為 41 |
| `gemini-4-hydrogen` | high | 47（46.77） | 查不到 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-12-20 | v5.0.1 原為 51 |
| `gemini-4-hydrogen` | xhigh | 50（49.93） | 查不到 | https://artificialanalysis.ai/models/gemini-4-hydrogen；2026-12-20 | v5.0.1 原為 54 |
| `gemini-4-neon` | low | 39（38.80） | 查不到 | https://artificialanalysis.ai/models/gemini-4-neon；2026-12-20 | v5.0.1 原為 44 |
| `gemini-4-neon` | medium | 51（50.51） | 查不到 | https://artificialanalysis.ai/models/gemini-4-neon；2026-12-20 | v5.0.1 原為 55 |
| `gemini-4-neon` | high | 57（56.83） | 查不到 | https://artificialanalysis.ai/models/gemini-4-neon；2026-12-20 | v5.0.1 原為 60 |
| `gemini-4-neon` | xhigh | 59（59.10） | 查不到 | https://artificialanalysis.ai/models/gemini-4-neon；2026-12-20 | v5.0.1 原為 61／v5.0.2 原為 62 |

#### AA v5.1.x 補讀（2026-12-25）

本機 `agy models`（agy 1.6.1，2026-12-25）與 2026-12-20 清單相同（23 個 id）。下表只列與上表不同或先前未列的分數；其餘 v5.1 分數不變。

| 模型 | effort | AA 分數（原值） | 12-20 值 | 來源＋日期 |
|---|---|---|---|---|
| `gemini-4-neon` | xhigh | 59（59.39） | 59（59.10） | https://artificialanalysis.ai/leaderboards/models；2026-12-25 |
| `gemini-4-hydrogen` | medium | 36（36.39） | 36（35.98） | https://artificialanalysis.ai/leaderboards/models；2026-12-25 |
| `gemini-4-hydrogen` | high | 47（47.27） | 47（46.77） | https://artificialanalysis.ai/leaderboards/models；2026-12-25 |
| `gemini-4-hydrogen` | xhigh | 51（50.89） | 50（49.93） | https://artificialanalysis.ai/leaderboards/models；2026-12-25 |
| `gemini-4-carbon` | low | 50（50.29） | 未列 | https://artificialanalysis.ai/leaderboards/models；2026-12-25 |
| `gemini-4-carbon` | medium | 53（53.47） | 未列 | https://artificialanalysis.ai/leaderboards/models；2026-12-25 |
| `gemini-4-carbon` | high | 55（55.32） | 未列 | https://artificialanalysis.ai/leaderboards/models；2026-12-25 |
| `gemini-helium` | high | 50（50.08） | 50（49.81） | https://artificialanalysis.ai/models/gemini-helium；2026-12-28 讀取 |
| `gemini-helium` | xhigh | 55（55.31） | 55（54.76） | https://artificialanalysis.ai/models/gemini-helium；2026-12-28 讀取 |

#### 已採行（本人 2026-12-20 裁定：Google 發表 helium 就是來取代 Hydrogen）

換 helium 的理由：本人裁定（Google 發表 helium 就是來取代 hydrogen），且同在 v5.1 尺度下 helium 每一檔都高於 hydrogen 同檔（low 25.11 > 22.03、medium 39.92 > 35.98、high 49.81 > 46.77、xhigh 54.76 > 49.93）。

1. **policy/default.json**：`antigravity-gemini.models.allow` 加入 `gemini-helium-low`、`gemini-helium-medium`、`gemini-helium-high`、`gemini-helium-xhigh`；`gemini-4-hydrogen-*` 四格仍留在 allow，`models.default` 由 `gemini-4-hydrogen-low` 改為 `gemini-helium-low`。
2. **policy/role-rotation.default.json**（hydrogen 不再在輪換中）：
   - **impl**：`gemini-4-hydrogen-low` → `gemini-helium-low`
   - **qa**：`gemini-4-hydrogen-low` → `gemini-helium-low`
   - **rev**：`gemini-4-hydrogen-low` → `gemini-helium-low`（`gemini-4-neon-low` 維持不動）
   - **arch**：`gemini-4-hydrogen-medium` → `gemini-helium-medium`

註：外部文件 上層計畫 handbook/model-rotation.md（v4.3.2 尺度，不在本 repo）曾標記 hydrogen medium「≈45（推估）」、argon medium「≈44（推估）」，AA 目前官方值為 41／48（v5.0.1）。另 Claude 系列在 AA 另有較高檔位（`claude-sonnet-5-5` Xhigh 50、Max 55；`claude-opus-5-5` Xhigh 57、Max 59），Antigravity 政策未列此 effort。

agy 可見但不放行（#217，2026-11-20）：下列在 agy 的模型清單裡看得到（orchestrator 兩個是 agy 1.5.13 在 PMO 帳號的清單，帳號／版本條件見下），但**不在** `policy/default.json` 的 allow，resolve 會 403，不進輪換。**2026-12-04 補記**：`gpt-oss-120b-medium` 已不在 `agy models`（見本節開頭現況）；`gemini-4-neon` 的 medium／high／xhigh 自 2026-11-28 起已在 allow 內，下面第一條保留為 #217 當時的判斷紀錄。

- `gemini-4-neon` medium（55）、high（60）、xhigh（61）：分數高於期七三個區間（impl／qa 25–40、review 33–46、架構師 42–51，原 v5.0.x 尺；上層計畫#383 的輪換表定義，本 repo 只寫聯集 25–51）；只放行 low（44，落在 review 與架構師區間）。既有 allow 的 `gemini-4-hydrogen-xhigh`（54）、`claude-opus-5-5-high`（52）早於期七，這次沒有調整；本判準只用在新增。
- `gemini-pro-orchestrator-neon`（Orchestrator (Neon)）、`gemini-pro-orchestrator-g1-pro`（Orchestrator (Argon)）：AA 無分數（`gemini-pro-orchestrator-neon` 的 AA 頁面 404、榜上沒有）；是組合管線而非單一模型，用量可能重複計算。官方 `agy changelog`（1.5.10 條）寫：Orchestrator 以 Carbon 或 Argon 規劃、交給 Gemini 4 Hydrogen (High) 執行，且只在 Gemini Enterprise／ADC 登入出現；官方 blog〈Gemini 4 Neon in Google Antigravity〉（2026-11-18，https://antigravity.google/blog/gemini-4-neon-in-google-antigravity ）寫 Orchestrator 現在支援 Neon 當 planner、Hydrogen 當 executor（官方 changelog 1.5.10 條只寫過 Carbon／Argon 規劃）。所以「組合管線」成立，結論仍是不放（AA 無分數、非單一模型、用量可能重複計算、不能指定 effort）。
- `gpt-oss-120b-medium`：AA 上 `gpt-oss-120b` 為 High 4（沒有 medium 檔，2026-11-20 讀取），遠低於期七區間（下限 25，原 v5.0.x 尺），且不在輪換。**已退出**（2026-12-04 起不在 `agy models`，也不再列於 allow）。

### ③ 免費（v5.0.1，官方）

| 模型 | effort | AA 分數 | 來源 URL＋日期 | 官方／推估 |
|---|---|---|---|---|
| `glm-5.3-flash-free` | 未命名 reasoning | 28 | https://artificialanalysis.ai/models/glm-5-3-flash ＋ https://artificialanalysis.ai/leaderboards/models；2026-11-14 | 官方數字 |
| `deepseek-v4.1-flash-free` | Non-reasoning | 19 | https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017 ＋ https://artificialanalysis.ai/leaderboards/models；2026-11-14 | 官方數字（對應 1017；Zen 實際版本與 effort 查不到） |
| `deepseek-v4.1-flash-free` | High | 29 | https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017 ＋ https://artificialanalysis.ai/leaderboards/models；2026-11-14 | 官方數字（對應 1017；Zen 實際版本與 effort 查不到） |
| `deepseek-v4.1-flash-free` | Max | 33 | https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017 ＋ https://artificialanalysis.ai/leaderboards/models；2026-11-14 | 官方數字（對應 1017；Zen 實際版本與 effort 查不到） |
| `mimo-v2.6-flash-free` | 未命名 reasoning | 27 | https://artificialanalysis.ai/models/mimo-v2-6-flash ＋ https://artificialanalysis.ai/leaderboards/models；2026-11-14 | 官方數字 |

註：GLM-5.3-Flash 與 MiMo-V2.6-Flash 在 AA 頁面皆為 reasoning 模型（`isReasoning:true`），未命名 effort。Zen 的 `deepseek-v4.1-flash-free` 實際上線版本及 effort 查不到（Zen 公開端點回傳 403）。2026-12-25 起價格表標明上游是 1214、端點可讀，見大表。

### ④ Ollama Cloud 與 Claude

| 模型 | effort | AA 分數 | 來源 URL＋日期 | 官方／推估 |
|---|---|---|---|---|
| `deepseek-v4.1-flash:1214` | Non-reasoning | 25 | https://artificialanalysis.ai/leaderboards/models；2026-12-29 | 官方數字 |
| `deepseek-v4.1-flash:1214` | Low | 35 | https://artificialanalysis.ai/leaderboards/models；2026-12-29 | 官方數字 |
| `deepseek-v4.1-flash:1214` | Medium | 查不到 | https://artificialanalysis.ai/leaderboards/models；2026-12-29 | 查不到（榜上沒有這一檔） |
| `deepseek-v4.1-flash:1214` | High | 37 | https://artificialanalysis.ai/leaderboards/models；2026-12-29 | 官方數字（鏈上現用） |
| `deepseek-v4.1-flash:1214` | Max | 40 | https://artificialanalysis.ai/leaderboards/models；2026-12-29 | 官方數字（不用：worker 的 opencode 拒收 `:1214` 的 max） |
| `deepseek-v4.1-flash`（ollama-cloud 無日期舊版） | Max | 查不到 | https://artificialanalysis.ai/models/deepseek-v4-1-flash；2026-11-14 | 查不到（AA 頁面 null，AA 已 deprecated；上表寫 33（官方數字），AA v5.0.1 該版本為 null，故本節標「查不到」，33 僅 1017 Max 的值可作推估） |
| `deepseek-v4.1-flash:1017` | Max | 33 | https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017；2026-11-14 | 官方數字 |
| `deepseek-v4.1-flash`（無日期） | Max | 33 | https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017；2026-11-14 | 推估（依據 1017 Max，非官方） |
| `claude-haiku-5-5` | Low | 19 | https://artificialanalysis.ai/models/claude-haiku-5-5；2026-11-14 | 官方數字 |
| `claude-haiku-5-5` | Medium | 25 | https://artificialanalysis.ai/models/claude-haiku-5-5；2026-11-14 | 官方數字 |
| `claude-haiku-5-5` | High | 30 | https://artificialanalysis.ai/models/claude-haiku-5-5；2026-11-14 | 官方數字 |
| `claude-haiku-5-5` | Xhigh | 35 | https://artificialanalysis.ai/models/claude-haiku-5-5；2026-11-14 | 官方數字 |
| `claude-haiku-5-5` | Max | 36 | https://artificialanalysis.ai/models/claude-haiku-5-5；2026-11-14 | 官方數字 |
| `claude-sonnet-5-5` | High（Default Fallback） | 42 | https://artificialanalysis.ai/models/claude-sonnet-5-5；2026-11-14 | 官方數字 |
| `claude-opus-5-5` | Medium（Default Fallback） | 48 | https://artificialanalysis.ai/models/claude-opus-5-5；2026-11-14 | 官方數字 |

註：既有表的 Haiku 36 在 v5.0.1 對應 Max 檔。

註（#522）：本表 `deepseek-v4.1-flash:1017` 與無日期版的列是 v5.0.1 舊尺（2026-11-14），**不可直接和 `:1214` 的列比**；1214 的 5 列為 2026-12-29 讀取的 AA Intelligence Index v5.1 官方數字。

### 沒查到／不確定

照 AA-TABLE.md 與查證報告：
- `recursive/flint-v1.1:free`：#392 分數確定結果為 AA 查不到，維持 12（主觀）、`unscored`／`short_only`；AA 新增條目時重新查證。
- 外部文件 上層計畫 handbook/model-rotation.md（v4.3.2 尺度，不在本 repo）數字的歷史出處（42／38／≈36·39）：查不到，不能當現行官方值。
- Zen 免費版的實際上游版本／effort：查不到（Zen 公開端點 403）。2026-12-25 起價格表標明上游是 1214、端點可讀，見大表。2026-12-29 官方頁 https://opencode.ai/docs/console/models/ 仍標為「DeepSeek V4.1 Flash 1214 Free」（文件標示；實際回應的版本未驗）。
- GLM／MiMo 的「未命名 reasoning」對應哪個 effort：查不到。
- `gemini-4-argon-low`：查不到（AA 官方僅測 Medium 與 High）。
- `gpt-5.5` 在 AA v5.0.1 之分數：查不到（所有 effort 皆為 null）。
- `gpt-5.6-luna` 之非 Max effort 分數及 Codex 可用性：查不到（非 Max 為 null，官方文件未列）。
- `gpt-6-sol` 之非 Max effort 分數：查不到（非 Max 為 null）。
- Ollama Cloud 無日期版 `deepseek-v4.1-flash` 的官方分數：查不到（AA 頁面已 deprecated 且 null；33 是 1017 Max 的值，僅可當推估）。

## ChatGPT／codex 公開調查（2026-11-08）

本輪僅補查第五家，其他四家保留各列原讀取日期。worker 主模型為 `gpt-6.1-sol`、次模型為 `gpt-6-luna`（主觀：本單輪換建議，非 AA 名次）。官方亦列 `gpt-6.1-terra`、`gpt-6-astra`、`gpt-6-sol` 為公開候選；能否在特定登入使用仍待驗。`gpt-5.6-luna` 的訂閱可用性查不到。來源：https://learn.chatgpt.com/docs/models、https://learn.chatgpt.com/docs/pricing，讀取日期 2026-11-08。

`gpt-5.5` 已於 2026-10-14 從 ChatGPT 登入的 Codex 退役（官方數字），API key 使用不受此項退役影響；不列為訂閱可用模型。來源：https://learn.chatgpt.com/docs/models#gpt-55-retirement，讀取日期 2026-11-08。

額度／冷卻：公開文件有 5 小時窗口且部分方案例外，可能另有每週上限；本機與雲端用量共用（共用），不可推定不同模型共用單一桶。比例不估 token 數。「是（週，推估）」是保守的週節流分類；U0 目前回 `not_applicable`，並不表示已取得週用量或沒有上限。重置時刻與實際冷卻長度查不到，不由公開窗口長度推算。來源：https://learn.chatgpt.com/docs/pricing，讀取日期 2026-11-08；U0 契約見 [design Q7／Q8](../openspec/changes/codex-subscription/design.md)。

## chatgpt-personal allow 清單的實測狀態

以下為既有實測交接狀態，非本輪登入測試；allow 表示政策允許，不保證上游接受。本單不改政策。

| 模型 | 狀態 | 依據 |
|---|---|---|
| `gpt-6.1-sol` | 已實測 | 主機池#797 B 段（依工作簡報交接，非本輪重驗） |
| `gpt-6-luna` | 已實測 | 主機池#797 B 段（依工作簡報交接，非本輪重驗） |
| `gpt-6.1-terra` | 待驗 | policy allow；官方候選不等同實測 |
| `gpt-6-astra` | 待驗 | policy allow；官方候選不等同實測 |
| `gpt-6-sol` | 待驗 | policy allow；官方候選不等同實測 |
| `gpt-5.5` | 待驗 | allow 仍列出，但官方已退役；不建議再登入試此 id |
| `gpt-5.6-luna` | 待驗 | allow 仍列出，公開訂閱可用性查不到 |

清單與 agent 依據：[policy/default.json](../policy/default.json) 的 `chatgpt-personal.models.allow` 與 `agents=["codex"]`（2026-11-08 讀取）；退役及公開可用性來源同上官方 models 頁（2026-11-08）。

## 比較方法

目的：在試用期滿（約 2026-12-07）前比較「Codex 能否取代 Ollama Cloud」。建議每次執行在該工單的工作報告記錄 `provider`、`agent`、完整 `model`、實際 `effort`（未指定時記「預設（未指定）」；指定後仍無法確認才填「查不到」，不從模型名猜）、客戶端版本、任務類型、起訖時間、測試／驗收結果、人工修正次數、重試次數、額度中斷與恢復等待時間。敏感的用量記錄只存私有工作紀錄，公開報告僅放去識別化結果。effort 由誰決定另有 主機池 工單，本單不定，通用的 effort 介面待 tui／herdr 與 agy／codex 都上線後統一做；在那之前一律記「預設（未指定）」；Gateway 不把 effort 編入 model id。

建議挑相同基準版本、相同輸入、相同工具及驗收條件的實作與 QA 任務，Codex 與 Ollama Cloud 配對比較，分開統計不同 model＋effort；交錯執行順序、涵蓋多種難度並重複試跑，避免一次成功或最高 effort 榜分代表日常表現。先約定通過率、人工修正時間與交付時間的接受門檻，再記錄樣本數、失敗原因及額度中斷；證據不足就延後取代結論。AA 最高 effort 分數只作選模參考，不代替此驗收。

**2026-12-20 #496／#497 輪換鏈（本人裁定，MyPMO#818）**：arch 鏈 4 格調進 v5.1 區間 38–47（`gpt-6.1-terra` medium→high 34→38；agy `claude-sonnet-5-5-medium`→`-high` 28→38；claude-personal／company `claude-sonnet-5-5` medium→high 28→38，v5.1 分數取自 #496 報告）；rev 鏈 6 格出界格維持不調（B 維持），rev 鏈的每個管（zen、chatgpt、antigravity-gemini、antigravity-claude-oss、ollama-cloud、claude-personal、claude-company）仍有格、沒有空出；之後挑格優先選區間內最便宜的。
