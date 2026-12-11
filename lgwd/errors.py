"""API 錯誤（design 決定 6；v5 的錯誤碼表見 design 決定 8 的取代）。HTTP 層把 ApiError 轉成狀態碼與 JSON。

訊息只用固定字串；不回顯請求裡的值（值永不進例外或 log）。

完整錯誤碼表（回覆 JSON 一律為 {"error": "<碼>", ...}）：
- 400 bad_request：JSON 解析失敗、body 不是物件、缺必填（保留 "missing": [...] 欄位）、
  角色路徑的 exclude_family 含不在輪換表任何格的 family 名（#471；附 "known_families": [...]，不回顯請求值）、
  登錄冷卻的 model 不是非空字串（null 除外——那是「沒給」）、超過 200 字元、
  以 agent 前綴開頭（`AGENTS` 的任一前綴，如 opencode/、claude-code/、agy/、codex/）、含 fnmatch 萬用字元，或不被該把的
  models.allow 涵蓋、
  resolve 的輸入形狀錯（未知 agent、data 不在 public／general／real、
  subscription＋exclude 同時給、subscription 與 provider 不一致）、
  400 no_model：resolve 的 model 省略且沒有候選能推導模型
- 400 invalid_until：until 不是 RFC 3339 字串（或型別不對）
- 400 until_out_of_range：until 在過去或超過 8 天以後
- 403 agent_not_allowed：agent 不在該筆的 agents 裡（resolve 的選把步驟 3 同用）
- 403 model_not_allowed：resolve 的 model 不被任何候選的 models.allow 涵蓋
- 403 privacy_not_allowed：resolve 宣告的 data 高於所有候選的 privacy（步驟 3.5）
- 403 forbidden：已驗章但 principal 權限不足（#222 D3a；所有授權 reason 的 body 逐 byte
  相同，不加任何標頭）。業務 policy 的三個 403 保留原 body，只有通過授權才會走到。
- 401 unauthorized：應用層認證失敗（warn／enforce；所有 reason 的 body 逐 byte 相同，
  不加 WWW-Authenticate；#222 D2 PR-6）
- 404 not_found：不存在的 id 或未知路徑（resolve 的未知 provider／未知 subscription 同用）
- 404 unknown_role：有效角色名冊中查無角色（只用在 `GET /v1/roster/{role}`；其他 404
  仍為 `not_found`）
- 409 not_deployed：key 尚未部署（local-login 的訂閱恆視為已部署，resolve 不會因它回此碼）；
  角色路徑（`resolve?role=`）也回，帶 `skipped`（見 registry-errors「角色路徑的 409」）
- 409 no_candidate：resolve 的 exclude 排除後沒有候選（舊路徑沒有恢復時刻）；角色路徑的
  同名碼帶 `skipped` 與 `until`（欄位存在、可為 null）
- 409 cooling：只有角色路徑（`resolve?role=`）在沒有可選格、且有冷卻類格時回，帶 `until`
  與 `skipped`（見 registry-errors「角色路徑的 409」）；舊路徑不回
- 413 body_too_large：body 超過 1 MB
- 429 rate_limited：已驗簽但超過該 key 的防重放配額（HTTP 層另加 Retry-After）
- 503 auth_unavailable：認證相依不可用（驗章工具／allowed_signers／防重放庫）
- 503 roles_unavailable：角色名冊或輪換表沒有有效快照（`/v1/roster`、
  `/v1/roster/{role}`、`/v1/rotation`；沿用 `resolve?role=` 的既有碼）
- 500 internal：伺服器內部非預期錯誤

舊路徑（resolve?agent=&provider=）沒有冷卻相關的錯誤碼：冷卻只是提示，不是閘門，舊路徑
不再因冷卻拒絕（design 決定 4）。角色路徑（resolve?role=）是例外：沒有可選格時回 409 cooling，
規則見 openspec/specs/registry-errors「角色路徑的 409」。
舊版 Gateway 的舊路徑仍可能在錯誤回覆裡帶 cooling（body 帶 until）；消費端要保留對那個碼的判讀
（見 lgw/client.py 的 legacy 註記）。
"""

from __future__ import annotations


class ApiError(Exception):
    """status：HTTP 狀態碼；code：錯誤碼字串；extra：附在回覆 JSON 的欄位。"""

    def __init__(self, status: int, code: str, **extra):
        super().__init__(code)
        self.status = status
        self.code = code
        self.extra = extra

    def body(self) -> dict:
        return {"error": self.code, **self.extra}


# 400：JSON 解析失敗、body 不是物件、缺必填（保留 missing 欄位，不含 detail 自由文字）
def bad_request(missing: list[str] | None = None) -> ApiError:
    extra = {}
    if missing:
        extra["missing"] = sorted(missing)
    return ApiError(400, "bad_request", **extra)


# 400：exclude_family 含不在輪換表任何格的 family 名（#471）。只附表內的已知清單（known_families），
# 不回顯呼叫方送的名字。
def unknown_family(known_families) -> ApiError:
    return ApiError(400, "bad_request", known_families=sorted(known_families))


# 400：until 不是 RFC 3339 字串（或型別不對）
def invalid_until() -> ApiError:
    return ApiError(400, "invalid_until")


# 400：until 在過去或超過 8 天以後
def until_out_of_range() -> ApiError:
    return ApiError(400, "until_out_of_range")


# 403：agent 不在該筆的 agents 裡
def agent_not_allowed() -> ApiError:
    return ApiError(403, "agent_not_allowed")


# 403：resolve 的 model 不被任何候選的 models.allow 涵蓋（政策守門，不代選）
def model_not_allowed() -> ApiError:
    return ApiError(403, "model_not_allowed")


# 403：resolve 宣告的 data 高於所有候選的 privacy（隱私不足；政策拒絕，不代選）
def privacy_not_allowed() -> ApiError:
    return ApiError(403, "privacy_not_allowed")


# 403：已驗章但 principal 權限不足（#222 D3a；C-906）。所有授權 reason 的 body 逐 byte
# 相同：只帶固定碼，不帶操作、agent、role 或原因。
def forbidden() -> ApiError:
    return ApiError(403, "forbidden")


# 401：應用層認證失敗（#222 D2 PR-6；C-603／C-604）。所有 reason 的 body 逐 byte
# 相同：只帶固定碼，不帶原因、公鑰、key ID；HTTP 層也不加 WWW-Authenticate。
def unauthorized() -> ApiError:
    return ApiError(401, "unauthorized")


# 404：不存在的 id 或未知路徑
def not_found() -> ApiError:
    return ApiError(404, "not_found")


# 404：有效角色名冊中查無角色（只給 GET /v1/roster/{role}；C-9）
def unknown_role() -> ApiError:
    return ApiError(404, "unknown_role")


# 503：角色名冊或輪換表沒有有效快照（C-7、C-14；沿用既有碼）
def roles_unavailable() -> ApiError:
    return ApiError(503, "roles_unavailable")


# 409：key 沒部署
def not_deployed() -> ApiError:
    return ApiError(409, "not_deployed")


# 400：resolve 的 model 省略且沒有候選能推導模型（不代選）
def no_model() -> ApiError:
    return ApiError(400, "no_model")


# 409：resolve 的 exclude 排除後沒有候選（沒有恢復時刻；不是冷卻）
def no_candidate() -> ApiError:
    return ApiError(409, "no_candidate")


# 413：body 超過 1 MB
def body_too_large() -> ApiError:
    return ApiError(413, "body_too_large")


# 429：已驗簽但超過該 key 的防重放配額（#222 D2 PR-6；C-603）。`Retry-After` 由
# HTTP 層依 `Verdict.retry_after` 加上，錯誤物件本身不含那個值。
def rate_limited() -> ApiError:
    return ApiError(429, "rate_limited")


# 503：認證相依不可用（驗章工具、allowed_signers、防重放庫；C-603）。enforce 才用。
def auth_unavailable() -> ApiError:
    return ApiError(503, "auth_unavailable")
