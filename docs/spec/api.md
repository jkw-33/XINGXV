# 接口约定

下列是首版逻辑接口与验收契约。统一前缀 `/api/v1`，已接入的账户端点见[认证说明](../backend-m1.md)。业务语义见 [PRD](../PRD.md)。

## 会话和资源

除注册、登录和最小健康检查外均需有效会话。同源 Cookie 设置 HttpOnly、SameSite，HTTPS 下启用 Secure。所有变更校验来源并防止 CSRF。登录与注册限速。登录名重复不暴露私人资料。身份只来自服务端会话，禁止通过参数切换所有者。未登录返回 401，访问他人私有对象统一按不存在处理。

| 阶段 | 方法和资源 | 行为 |
| --- | --- | --- |
| M1 | POST /auth/register、/auth/login、/auth/logout | 注册、建立或撤销会话。响应不得泄漏凭据，认证令牌不作业务幂等缓存 |
| M1 | GET、PATCH /me，POST /me/password | 读取及修改本人资料，核对旧口令后改密 |
| M2 | GET /spaces、/spaces/{id}/snapshots/{snapshot_id}、/places | 默认快照、指定版本、地点候选与开放规则来源，查询明确空间和快照 |
| M1 | GET /model/config | 登录后返回 provider、configured、chat_model、embedding_model、embedding_dimensions，不返回密钥和网关地址 |
| M4 | POST /drafts，GET、PATCH /drafts/{id} | 新建、读取和按预期版本修改，返回缺项、有效条件、版本和确认摘要 |
| M4 | POST /drafts/{id}/confirm-and-plan | 确认已展示的输入并启动一次规划，返回操作引用 |
| M4 | GET /operations/{id}，POST /operations/{id}/cancel | 仅所有者可查进度或取消运算，终态不能被迟到结果覆盖 |
| M4 | GET /plans/{id}/versions、/plans/{id}/versions/{version} | 按原快照读历史，返回路线、解释与风险 |
| M4 | POST /plans/{id}/progress、/plans/{id}/replan、/plans/{id}/cancel | 记录手动反馈、创建待确认的新草稿版本或取消计划，保留旧版 |
| M5 | POST /intent | 输入消息、会话和草稿版本，输出意图、实体候选、修改提案、依据、缺项与确认要求，不替用户确认 |
| M6 | GET /memories、/memory-candidates，POST /memory-candidates | 查询有效偏好、查看或提出候选 |
| M6 | POST /memory-candidates/{id}/confirm、/memory-candidates/{id}/reject、/memories/{id}/disable，DELETE /memories/{id} | 个人记忆操作独立确认，绑定目标版本与动作。拒绝候选不产生有效记忆 |

## 校园只读接口

以下路径使用统一前缀，均须登录。通过 `GET /spaces` 枚举空间，`GET /spaces/campus` 取得默认 snapshot_id、snapshot_version、时区、发布时间与包摘要。后续请求显式携带该版本，避免默认指针变化影响同次读取。

- `GET /spaces/{space_id}/snapshots/{snapshot_id}` 返回指定已发布包。跨空间或不存在的版本返回 404，摘要校验失败返回 503。
- `GET /places?space_id=campus&snapshot_id={uuid}&q=食堂` 在名称和别名中过滤，返回三个候选及快照、开放规则和来源。省略 q 时返回全部地点。该接口不替用户选定地点。

## 请求示例

对同一草稿的确认只执行一次。下例为已登录用户点击确认后的业务字段，摘要由后端在展示草稿时提供。

```json
{
  "operation_id": "8ed1b1be-02bb-412d-aafa-f665b7090e66",
  "expected_version": 3,
  "snapshot_id": "35263238-bd89-4a21-8305-cd90f505fe74",
  "input_digest": "example-digest-v3",
  "confirmed": true
}
```

写操作使用客户端生成的操作 ID，资源修改另带预期版本。会话建立与撤销采用认证自身的防重放和撤销机制。提交确认必须经后端重新校验会话、草稿、缺项、快照与展示摘要，禁止模型工具合成授权。通过后返回 202 与操作 ID。重试规则见[事务契约](database.md)。

## 状态和错误

- 操作从 `queued` 到 `running`，终态为 `completed`、`failed`、`timed_out` 或 `cancelled`。完成时业务结果为 `feasible` 或 `infeasible`。超时与取消不得返回正式路线。
- 409 区分版本冲突、确认过期和幂等键内容不一致。422 区分缺项、歧义与超限。数据缺失用 `data_gap` 指明字段或路段。模型响应非法、上游超时与工具失败分别标识阶段，保留用户草稿。
- 错误统一包含稳定错误码、可读说明、阶段、可重试性和请求标识。仅在获准访问时返回字段、实体和当前版本。不得以模型生成文本充当错误码。
- 前端仅消费当前账户与视图匹配的响应，以请求序号丢弃晚到内容。模型停用时表单、历史和规划接口独立工作。
