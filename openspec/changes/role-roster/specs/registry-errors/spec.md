## MODIFIED Requirements

### Requirement: 404 與 409 not_deployed
未知路徑，或不存在的 subscription id（resolve 的未知 provider／未知 `subscription` 同用）MUST 回 404 `not_found`。有效角色名冊中查無角色的 `GET /v1/roster/{role}` MUST 回 404 `unknown_role`。key 尚未部署 MUST 回 409 `not_deployed`（`kind` 為 `local-login` 的訂閱沒有憑證，但 resolve 不會因它回 409）。

#### Scenario: 404 與 409 not_deployed：未知 provider
- **WHEN** 以 `provider=NoSuchProvider` resolve
- **THEN** 回 404 `not_found`

#### Scenario: 沒有憑證的訂閱不是 not_deployed 的錯誤
- **WHEN** 以 `agent=agy&provider=google` resolve `antigravity`
- **THEN** 回 200（不是 409 `not_deployed`）

#### Scenario: 名冊角色不存在與未知路徑
- **WHEN** 有效名冊中找不到查詢角色，或請求未知路徑
- **THEN** 前者回 404 `unknown_role`，後者回 404 `not_found`
