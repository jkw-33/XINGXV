# 接口约定

下列是首版逻辑接口与验收契约。统一前缀 `/api/v1`，已接入的账户端点见[认证说明](../backend-m1.md)。业务语义见 [PRD](../PRD.md)。

## 会话和资源

除注册、登录和最小健康检查外均需有效会话。同源 Cookie 设置 HttpOnly、SameSite，HTTPS 下启用 Secure。所有变更校验来源并防止 CSRF。登录与注册限速。登录名重复不暴露私人资料。身份只来自服务端会话，禁止通过参数切换所有者。未登录返回 401，访问他人私有对象统一按不存在处理。

| 阶段 | 方法和资源 | 行为 |
| --- | --- | --- |
| M1 | POST /auth/register、/auth/login、/auth/logout | 注册、建立或撤销会话。响应不得泄漏凭据，认证令牌不作业务幂等缓存 |
| M1 | GET、PATCH /me，POST /me/password | 读取及修改本人资料，核对旧口令后改密 |
| M9 | GET /health/details | 需要会话的非敏感就绪诊断，不返回账户、凭据、数据库地址或模型网关地址 |
| M2 | GET /spaces、/spaces/{id}/snapshots/{snapshot_id}、/places | 默认快照、指定版本、地点候选与开放规则来源，查询明确空间和快照 |
| M1 | GET /model/config | 登录后返回 provider、configured、chat_model、embedding_model、embedding_dimensions，不返回密钥和网关地址 |
| M4 | GET /workspace | 返回当前账户最近的校园日草稿、计划版本摘要和最新手动反馈，用于刷新恢复 |
| M4 | POST /drafts，GET、PATCH /drafts/{id} | 新建、读取和按预期版本修改，返回缺项、有效条件、版本和确认摘要 |
| M9 | DELETE /drafts/{id}、POST /drafts/{id}/restore | 账户内归档草稿与 30 秒恢复窗口。两者均带 operation_id，恢复还需对应归档操作 ID，窗口过期或账户不匹配时拒绝 |
| M4 | POST /drafts/{id}/confirm-and-plan | 确认已展示的输入并启动一次规划，返回操作引用 |
| M4 | GET /operations/{id}，POST /operations/{id}/cancel | 仅所有者可查进度或取消运算，终态不能被迟到结果覆盖 |
| M4 | GET /plans/{id}/versions、/plans/{id}/versions/{version} | 按原快照读历史，返回路线、解释与风险 |
| M4 | POST /plans/{id}/progress、/plans/{id}/replan、/plans/{id}/cancel | 记录手动反馈、创建待确认的新草稿版本或取消计划，保留旧版 |
| M5 | POST /intent | 输入消息、会话和草稿版本，输出意图、实体候选、修改提案、依据、缺项与确认要求，不替用户确认 |
| M6 | GET /memories、/memory-candidates，POST /memory-candidates | 查询有效偏好、查看或提出候选 |
| M6 | POST /memory-candidates/{id}/confirm、/memory-candidates/{id}/reject、/memories/{id}/disable，DELETE /memories/{id} | 个人记忆操作独立确认，绑定目标版本与动作。拒绝候选不产生有效记忆 |
| M6 | POST /memories/search、/memories/{id}/embed | 按账户搜索或为已确认记忆生成向量 |

## 校园只读接口

`GET /health` 是公开的最小基础就绪检查，仅返回 `{"status":"ok"}` 或稳定的 `503 not_ready` 错误。`GET /health/details` 需要有效会话，返回数据库、pgvector、校园快照、模型配置状态和已应用迁移版本。它只返回状态枚举和迁移版本，不返回账户资料、密码哈希、数据库连接串、API 密钥、模型网关地址或底层异常。内存存储用于本地测试时，数据库报告为 `memory`，向量和校园检查报告为 `not_checked`。数据库、向量扩展或校园快照未就绪时，接口统一返回 `503 not_ready`。

以下路径使用统一前缀，均须登录。通过 `GET /spaces` 枚举空间，`GET /spaces/campus` 取得默认 snapshot_id、snapshot_version、时区、发布时间与包摘要。后续请求显式携带该版本，避免默认指针变化影响同次读取。

- `GET /spaces/{space_id}/snapshots/{snapshot_id}` 返回指定已发布包。跨空间或不存在的版本返回 404，摘要校验失败返回 503。
- `GET /places?space_id=campus&snapshot_id={uuid}&q=食堂` 在名称和别名中过滤，返回三个候选及快照、开放规则和来源。省略 q 时返回全部地点。该接口不替用户选定地点。

`GET /workspace` 只返回当前会话账户的最近一份 `template="campus-day"` 草稿、计划版本摘要和最新进度反馈。没有草稿时返回 `{"draft":null,"plan":null,"feedback":null}`。写入请求可带 `X-XINGXV-Account`，其值必须等于当前会话账户 ID，避免切号后的旧标签提交到新账户。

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

## M4 手动规划

手动接口使用 PostgreSQL 会话和已发布快照，不读取模型配置。下列写入均需独立的 UUID `operation_id`、同源 Cookie 和请求头，见[认证说明](../backend-m1.md)。同一请求的网络重试复用原 ID。不同动作、目标或内容复用同一 ID 返回 409 `idempotency_conflict`。

1. `POST /drafts` 返回 201，以下示例使用当时的默认校园快照。可另传 `snapshot_id` 固定已发布版本。允许空草稿。响应的 `draft` 包含 `draft_id`、`version`、`draft_version_id`、`status`、`title`、`content`、`space_id`、`snapshot_id`、`package_sha256`、`timezone`、`progress`、`missing_fields` 和 `input_digest`。通过 `GET /drafts/{id}` 读回。

```json
{
  "operation_id": "f4b93876-830f-4feb-adc5-5e45f05df17a",
  "space_id": "campus",
  "content": {
    "day": "2026-12-30",
    "start": "north-gate",
    "earliest_start": 28800,
    "tasks": [
      {"task_id": "visit", "kind": "required", "location_id": "main-teaching-building", "duration_seconds": 60}
    ],
    "destination": "parcel-station"
  }
}
```

2. `PATCH /drafts/{id}` 带当前草稿的 `expected_version`，可传 `title` 和整份 `content`。日期、起点、日内出发秒及至少一个事项或终点需在确认前补齐。`latest_end` 缺省 86400。事项最多 10 个，须带唯一稳定 `task_id`、地点和类型，可带标题。必做 `required` 和可选 `optional` 提供正时长，可带 `window_start`、`window_end` 和正整数 `priority`（默认 1）。固定事件 `fixed` 提供 `fixed_start` 与 `fixed_end`。地点用快照中的地点 ID。版本不符返回 409 和 `current_version`。
3. 按上方确认示例提交当前草稿的版本、快照、摘要和显式布尔值 `true`。缺项返回 422，快照或摘要不符返回 409。首个请求在事务外同步计算，返回 202 和 `{operation_id,status,result}`。并发请求可以得到 `running`，通过 `GET /operations/{id}` 查询。完成时 `result` 含 `plan_id`、`plan_version`、`plan_version_id` 和 `status`。同版不同 ID 合并到原操作，两个 ID 均可查。失败、取消、超时后原 ID 仍返回该终态，重新确认须换新 ID。
4. `POST /plans/{id}/progress` 携带计划的 `expected_version`、`current_time`、`location_id`，可带本次新增的 `completed` 和 `skipped` 事项 ID 数组及 `walk_seconds`。仅可跳过可选项。响应 201 含 `progress_id` 与累计进度 `feedback`。用最新 `progress_id` 和计划的 `expected_version` 提交 `POST /plans/{id}/replan`，202 返回待确认的 `draft`。进度锁定日期、当前位置、当前时刻与已处理的事项。复核剩余事项后再次确认，沿用计划 ID 追加版本。
5. `GET /plans/{id}/versions` 返回 `items` 版本摘要。按版本号读取详情可见输入 `draft`、`timeline`、`route`、`configuration`、`risks` 和 `unsat_reason`。每段路含节点、边、毫米距离、耗时秒与估算来源。取消运算用 `POST /operations/{id}/cancel`，携带本次取消的操作 ID。取消计划另带计划的 `expected_version`，取消后仍可查询历史。

规划计算由 API 进程内的独立 Python 子进程执行。每个 API 进程最多同时运行两次计算，默认单次预算五秒，取消探针间隔至少 250 毫秒。超时、取消、子进程异常和通信异常不会写入路线结果，分别返回稳定终态或 `planner_failed`。

### M5 意图提案

`POST /intent` 默认提供无密钥的确定性校园模板解析。请求体为 `message`，可带 `conversation_id`、`draft_id`、`draft_version` 和显式的 `use_model=true`。默认模式只读取当前账户的校园快照及草稿，不调用模型、不写入草稿，也不替用户确认。`use_model=true` 才会把必要消息、当前草稿摘要和校园地点候选发送到已配置的硅基流动对话模型。模型响应必须是契约 JSON，未知地点、越权字段或非法结构会被拒绝。未配置密钥返回 `503 model_not_configured`，供应商失败或非法响应返回 `503 model_unavailable`。响应固定包含 `intent`、`entities`、`proposals`、`evidence`、`missing_fields`、`requires_confirmation`、`conversation_id`、`draft` 和 `snapshot_id`。地点名称或别名匹配多个地点时返回全部候选并要求补充地点，提案只表示待审核的字段变更。携带过期 `draft_version` 返回 409 `version_conflict`，跨账户草稿按不存在处理。

### M6 记忆候选

候选接口只处理当前账户的结构化记录。`POST /memory-candidates` 需要 `operation_id`、`entity_key`、`memory_type` 和 JSON `value`，可带 `space_id`、`scope` 与 `source`。候选初始为 `pending`，重复同一操作 ID 与请求摘要会返回原候选。`POST /memory-candidates/{id}/confirm` 在一个事务内创建 `active` 记忆、写入接受记录并将候选标记为 `accepted`。`POST /memory-candidates/{id}/reject` 只标记候选为 `rejected`，不创建有效记忆。`POST /memories/{id}/disable` 将记忆设为 `inactive`，`DELETE /memories/{id}` 清除可检索内容、向量及关联候选和确认记录，仅留不可恢复的 `deleted` 标识。所有写操作都需要独立 `operation_id`，不同账户或不同请求不得复用。

`GET /memories/search` 默认按账户、状态、空间和实体做结构化过滤。工作台使用等价的 `POST /memories/search`，请求体为 `{query, semantic, space_id?, entity_key?, limit?}`，便于把语义检索明确绑定在一次同源交互中。传 `semantic=true` 时，服务只在已配置硅基流动向量模型的情况下发送查询文本，将当前账户中匹配字面子串的记录与余弦相似度至少 0.3 的记录合并，字面命中优先，再按相似度、更新时间和 ID 排序。未配置密钥或向量服务失败时保留结构化结果，并在 `vector_search` 返回 `not_configured` 或 `unavailable`。`POST /memories/{id}/embed` 需要 `operation_id`，先在事务外调用 Qwen 向量模型，再在短事务内写入 4096 维向量。记忆内容变化、停用或跨账户访问会拒绝写入。

搜索只返回适用期内的有效记录，`limit` 默认 20，POST 可选 1 至 50。查询返回 `lexical_match` 和可空的 `similarity`。向量须匹配提供方、模型 ID、版本、维度、内容版本、端点摘要和生成格式。旧客户端发起语义 GET 也必须携带同源信息和 `X-XINGXV-Request`。推荐使用 POST，避免查询进入 URL。

候选确认可附带 `content_sha256`，同范围已有偏好时返回 409。用户明确同意替换后可传 `replace_memory_id` 和原偏好的 `expected_version`，在同一事务中停用旧偏好。停用和删除也可传 `expected_version`。

校园模板草稿创建和修改接受顶层 `memory_id`，仅用于当前账户、适用范围与日期内的 `lunch` 地点偏好。传 null 解除绑定，省略时保持尚未更改的绑定。确认前及计算结束时均复核有效性。计划详情的 `memory_impact` 保留当时采用的地点与内容版本，`source_status` 反映当前状态。删除不会改写历史路线。
