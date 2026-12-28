# M1 后端认证实现说明

## 已实现

- `POST /api/v1/auth/register`、`POST /api/v1/auth/login`、`POST /api/v1/auth/logout`
- `GET/PATCH /api/v1/me`、`POST /api/v1/me/password`
- `GET /api/v1/spaces` 和 `GET /api/v1/spaces/{space_id}` 的最小读取
- 会话令牌只以 SHA-256 摘要写入服务端，浏览器 Cookie 使用 HttpOnly、SameSite=Lax，Secure 由 `XINGXV_COOKIE_SECURE` 控制。修改密码会撤销账户所有会话。
- 未配置 `SILICONFLOW_API_KEY` 时 `/api/v1/model/config` 返回 `configured: false`，账户与手动空间读取仍可用。

## 数据库接口

认证路由使用 `backend/migrations/001_initial.sql` 提供的 PostgreSQL 表，账户数据库用户需要对应的增删改查权限。

- `users(user_id uuid primary key, username text, password_hash text, created_at timestamptz)`
- `sessions(session_id uuid primary key, user_id uuid references users(user_id), token_digest bytea unique, expires_at timestamptz, revoked_at timestamptz null, created_at timestamptz)`
- `spaces(space_id text primary key)`

API 层仍使用 `login_name` 字段名，服务层将它映射到数据库的 `username` 列。

`XINGXV_DATABASE_URL` 可直接指定连接串，否则使用 `/client/password`、`XINGXV_DB_*` 和现有 `db` 默认值。`XINGXV_AUTH_STORE=memory` 仅用于 API 单测和无数据库本地开发，不用于部署。

## 检查

```text
python -m pytest backend/tests/api -q
python -m compileall backend/main.py backend/model_gateway.py backend/app
```
