# M1 后端认证实现说明

## 已实现

- `POST /api/v1/auth/register`、`POST /api/v1/auth/login`、`POST /api/v1/auth/logout`
- `GET/PATCH /api/v1/me`、`POST /api/v1/me/password`
- `GET /api/v1/spaces` 和 `GET /api/v1/spaces/{space_id}` 的最小读取
- 仅注册、登录和 `GET /api/v1/health` 允许匿名访问。退出、个人资料、空间读取及 `GET /api/v1/model/config` 均需有效会话。未配置模型密钥时，已登录用户可见 `configured: false`，仍可使用账户和手动空间读取功能。
- 服务端仅保存会话令牌的 SHA-256 摘要。Cookie 设置 HttpOnly、SameSite=Lax，HTTPS 下启用 Secure。退出撤销当前会话，改密撤销本人全部会话。

## 来源与限速

所有变更请求（含注册和登录）必须同时提供 `X-XINGXV-Request: 1` 和同源 `Origin`。例如从 `http://127.0.0.1:8080` 访问时，Origin 必须包含该协议、主机和端口。如果浏览器带有 `Sec-Fetch-Site`，仅接受 `same-origin`。校验失败返回 403 和 `csrf_failed`。

部署时只允许 Nginx 对外提供入口。代理须保留外部 Host（含非默认端口），并用连接来源地址覆盖 `X-Real-IP`。后端不读取 `X-Forwarded-For`，缺失或无效的 `X-Real-IP` 使用连接对端。若在代理终止 HTTPS，需设置 `XINGXV_COOKIE_SECURE=1`，令后端按 HTTPS 校验来源并设置 Secure。

同一来源的注册和登录分别限每 60 秒 10 次，按滑动窗口统计通过来源校验的请求，包含参数无效的请求。超限返回 429、`rate_limited` 和 `Retry-After` 秒数。单进程最多保留 4096 组来源与操作，满载时拒绝新增组，过期后释放。不同客户端可能共用同一代理出口。计数随进程重启清空，多进程部署前需改用共享限速。

## 错误响应

沿用 [API 约定](spec/api.md) 和原有 `error` 对象，包含 `code`、`message`、`stage`、`retryable`、`request_id`。请求标识同时返回在 `X-Request-ID` 头。429 和 503 标记为可重试，客户端应先核对写入结果。响应不回显请求体、凭据或数据库错误详情。

## 数据库接口

认证路由使用 `backend/migrations/001_initial.sql` 提供的 PostgreSQL 表，账户数据库用户需要对应的增删改查权限。

- `users(user_id uuid primary key, username text, password_hash text, created_at timestamptz, updated_at timestamptz)`
- `sessions(session_id uuid primary key, user_id uuid references users(user_id), token_digest bytea unique, expires_at timestamptz, revoked_at timestamptz null, created_at timestamptz)`
- `spaces(space_id text primary key)`

API 层仍使用 `login_name` 字段名，服务层将它映射到数据库的 `username` 列。

默认使用 PostgreSQL。`XINGXV_DATABASE_URL` 可直接指定连接串，否则使用 `/client/password`、`XINGXV_DB_*` 和现有 `db` 默认值。缺少数据库凭据、无法连接或存储类型无效时，依赖存储的操作和就绪检查返回 503。仅显式指定 `XINGXV_AUTH_STORE=memory` 才启用内存存储，仅供单测和无数据库本地开发。

注册和签发首个会话在同一事务中完成。Argon2id 口令计算放在事务外，登录签发会话前锁定账户并重新核对登录名、口令哈希。改名与改密按账户、当前会话的顺序加锁并复核权限。更新口令和撤销全部会话在同一事务中提交，避免已验证的旧凭证在改密后重新建立会话或覆盖新口令。

## 检查

```text
python -m pytest backend/tests/api -q
python -m compileall backend/main.py backend/app backend/tests/api
```

单测使用内存存储与模拟数据库连接。独立 Docker 环境可用 [账户联调脚本](../backend/tests/compose/check_accounts.py) 验证同源校验、双账户隔离和并发改密。
