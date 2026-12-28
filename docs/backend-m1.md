# M1 后端认证实现说明

## 已实现

- `POST /api/v1/auth/register`、`POST /api/v1/auth/login`、`POST /api/v1/auth/logout`
- `GET/PATCH /api/v1/me`、`POST /api/v1/me/password`
- `GET /api/v1/spaces` 和 `GET /api/v1/spaces/{space_id}` 的最小读取
- 会话令牌只以 SHA-256 摘要写入服务端，浏览器 Cookie 使用 HttpOnly、SameSite=Lax，Secure 由 `XINGXV_COOKIE_SECURE` 控制。修改密码会撤销账户所有会话。
- 未配置 `SILICONFLOW_API_KEY` 时 `/api/v1/model/config` 返回 `configured: false`，账户与手动空间读取仍可用。

## 数据库迁移接口假设

认证路由假定后续迁移提供以下 PostgreSQL 对象，账户数据库用户拥有对应的增删改查权限。当前提交没有修改 `backend/init.sql` 或迁移文件。

- `users(user_id uuid primary key, login_name text unique, password_hash text, created_at timestamptz default current_timestamp)`
- `sessions(session_id uuid primary key, user_id uuid references users(user_id), token_digest text unique, expires_at timestamptz, revoked_at timestamptz null, created_at timestamptz default current_timestamp)`
- `spaces(space_id text primary key)`，该表已由现有初始化提供

`XINGXV_DATABASE_URL` 可直接指定连接串，否则使用 `/client/password`、`XINGXV_DB_*` 和现有 `db` 默认值。`XINGXV_AUTH_STORE=memory` 仅用于 API 单测和无数据库本地开发，不用于部署。

## 检查

```text
python -m pytest backend/tests/api -q
python -m compileall backend/main.py backend/model_gateway.py backend/app
```
