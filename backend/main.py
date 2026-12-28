from __future__ import annotations

import hashlib
import os
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from model_gateway import ModelSettings

app = FastAPI(title="XINGXV", docs_url=None, redoc_url=None, openapi_url=None)

PASSWORD_HASHER = PasswordHasher()
SESSION_COOKIE = "xingxv_session"
SESSION_TTL = timedelta(seconds=max(300, int(os.getenv("XINGXV_SESSION_TTL_SECONDS", "86400"))))
LOGIN_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.@+-]{2,127}$")


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class User:
    user_id: str
    login_name: str
    password_hash: str
    created_at: datetime


@dataclass(frozen=True)
class SessionUser:
    user: User
    session_id: str


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_login(value: str) -> str:
    return value.strip().casefold()


def digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_matches(password_hash: str, password: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def safe_user(user: User) -> dict[str, str]:
    return {
        "user_id": user.user_id,
        "login_name": user.login_name,
        "created_at": user.created_at.isoformat(),
    }


class MemoryStore:
    """Small deterministic store used by tests and local API-only development."""

    def __init__(self) -> None:
        self.users: dict[str, User] = {}
        self.by_login: dict[str, str] = {}
        self.sessions: dict[str, tuple[str, str, datetime, bool]] = {}
        self.spaces = {"campus"}

    def create_user(self, login_name: str, password_hash: str) -> User | None:
        if login_name in self.by_login:
            return None
        user = User(str(uuid.uuid4()), login_name, password_hash, utc_now())
        self.users[user.user_id] = user
        self.by_login[login_name] = user.user_id
        return user

    def find_user(self, login_name: str) -> User | None:
        user_id = self.by_login.get(login_name)
        return self.users.get(user_id) if user_id else None

    def get_user(self, user_id: str) -> User | None:
        return self.users.get(user_id)

    def update_user(self, user: User, *, login_name: str | None = None, password_hash: str | None = None) -> User | None:
        new_login = login_name or user.login_name
        if new_login != user.login_name and new_login in self.by_login:
            return None
        updated = User(user.user_id, new_login, password_hash or user.password_hash, user.created_at)
        self.users[user.user_id] = updated
        if new_login != user.login_name:
            del self.by_login[user.login_name]
            self.by_login[new_login] = user.user_id
        return updated

    def create_session(self, user_id: str, token_digest: str, expires_at: datetime) -> str:
        session_id = str(uuid.uuid4())
        self.sessions[session_id] = (user_id, token_digest, expires_at, False)
        return session_id

    def session_user(self, token_digest: str) -> SessionUser | None:
        now = utc_now()
        for session_id, (user_id, digest, expires_at, revoked) in self.sessions.items():
            if digest == token_digest and not revoked and expires_at > now:
                user = self.users.get(user_id)
                if user:
                    return SessionUser(user, session_id)
        return None

    def revoke_session(self, token_digest: str) -> None:
        for sid, (uid, digest, expires, revoked) in list(self.sessions.items()):
            if digest == token_digest:
                self.sessions[sid] = (uid, digest, expires, True)

    def revoke_user_sessions(self, user_id: str) -> None:
        for sid, (uid, digest, expires, revoked) in list(self.sessions.items()):
            if uid == user_id:
                self.sessions[sid] = (uid, digest, expires, True)

    def list_spaces(self) -> list[str]:
        return sorted(self.spaces)


class PostgresStore:
    """Repository for the M1 schema supplied by database migrations."""

    def __init__(self) -> None:
        self.database_url = os.getenv("XINGXV_DATABASE_URL")

    def connect(self) -> psycopg.Connection[Any]:
        if self.database_url:
            return psycopg.connect(self.database_url)
        password_file = Path("/client/password")
        if not password_file.exists():
            raise RuntimeError("database credentials are unavailable")
        return psycopg.connect(
            host=os.getenv("XINGXV_DB_HOST", "db"),
            dbname=os.getenv("XINGXV_DB_NAME", "xingxv"),
            user=os.getenv("XINGXV_DB_USER", "xingxv_api"),
            password=password_file.read_text().strip(),
            connect_timeout=2,
        )

    def create_user(self, login_name: str, password_hash: str) -> User | None:
        try:
            with self.connect() as db:
                row = db.execute(
                    "INSERT INTO users (user_id, login_name, password_hash) VALUES (%s, %s, %s) "
                    "ON CONFLICT (login_name) DO NOTHING RETURNING user_id, login_name, password_hash, created_at",
                    (uuid.uuid4(), login_name, password_hash),
                ).fetchone()
                return _row_user(row)
        except psycopg.errors.UniqueViolation:
            return None

    def find_user(self, login_name: str) -> User | None:
        with self.connect() as db:
            return _row_user(db.execute(
                "SELECT user_id, login_name, password_hash, created_at FROM users WHERE login_name = %s",
                (login_name,),
            ).fetchone())

    def get_user(self, user_id: str) -> User | None:
        with self.connect() as db:
            return _row_user(db.execute(
                "SELECT user_id, login_name, password_hash, created_at FROM users WHERE user_id = %s",
                (user_id,),
            ).fetchone())

    def update_user(self, user: User, *, login_name: str | None = None, password_hash: str | None = None) -> User | None:
        try:
            with self.connect() as db:
                row = db.execute(
                    "UPDATE users SET login_name = COALESCE(%s, login_name), password_hash = COALESCE(%s, password_hash) "
                    "WHERE user_id = %s RETURNING user_id, login_name, password_hash, created_at",
                    (login_name, password_hash, user.user_id),
                ).fetchone()
                return _row_user(row)
        except psycopg.errors.UniqueViolation:
            return None

    def create_session(self, user_id: str, token_digest: str, expires_at: datetime) -> str:
        session_id = str(uuid.uuid4())
        with self.connect() as db:
            db.execute(
                "INSERT INTO sessions (session_id, user_id, token_digest, expires_at) VALUES (%s, %s, %s, %s)",
                (session_id, user_id, token_digest, expires_at),
            )
        return session_id

    def session_user(self, token_digest: str) -> SessionUser | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT s.session_id, u.user_id, u.login_name, u.password_hash, u.created_at "
                "FROM sessions s JOIN users u ON u.user_id = s.user_id "
                "WHERE s.token_digest = %s AND s.revoked_at IS NULL AND s.expires_at > CURRENT_TIMESTAMP",
                (token_digest,),
            ).fetchone()
        if not row:
            return None
        return SessionUser(_row_user(row[1:]), str(row[0]))

    def revoke_session(self, token_digest: str) -> None:
        with self.connect() as db:
            db.execute("UPDATE sessions SET revoked_at = CURRENT_TIMESTAMP WHERE token_digest = %s", (token_digest,))

    def revoke_user_sessions(self, user_id: str) -> None:
        with self.connect() as db:
            db.execute("UPDATE sessions SET revoked_at = CURRENT_TIMESTAMP WHERE user_id = %s AND revoked_at IS NULL", (user_id,))

    def list_spaces(self) -> list[str]:
        with self.connect() as db:
            return [str(row[0]) for row in db.execute("SELECT space_id FROM spaces ORDER BY space_id")]


def _row_user(row: Any) -> User | None:
    if not row:
        return None
    return User(str(row[0]), str(row[1]), str(row[2]), row[3])


_store: MemoryStore | PostgresStore | None = None


def get_store() -> MemoryStore | PostgresStore:
    global _store
    if _store is None:
        backend = os.getenv("XINGXV_AUTH_STORE", "").casefold()
        if backend == "memory" or (backend == "" and not Path("/client/password").exists() and not os.getenv("XINGXV_DATABASE_URL")):
            _store = MemoryStore()
        else:
            _store = PostgresStore()
    return _store


def _error_payload(request: Request, code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"code": code, "message": message, "request_id": request.state.request_id}}


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", "").strip() or str(uuid.uuid4())
    request.state.request_id = request_id[:128]
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status_code, content=_error_payload(request, exc.code, exc.message))


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, str) else "request_failed"
    return JSONResponse(status_code=exc.status_code, content=_error_payload(request, detail, detail))


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content=_error_payload(request, "invalid_request", "请求参数无效"))


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login_name: str = Field(min_length=3, max_length=128)
    password: str = Field(min_length=8, max_length=256)

    @field_validator("login_name")
    @classmethod
    def valid_login(cls, value: str) -> str:
        normalized = normalize_login(value)
        if not LOGIN_PATTERN.fullmatch(normalized):
            raise ValueError("invalid login name")
        return normalized


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class MePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login_name: str | None = Field(default=None, min_length=3, max_length=128)

    @field_validator("login_name")
    @classmethod
    def valid_login(cls, value: str | None) -> str | None:
        if value is None:
            return value
        normalized = normalize_login(value)
        if not LOGIN_PATTERN.fullmatch(normalized):
            raise ValueError("invalid login name")
        return normalized


def _set_session_cookie(response: Response, token: str) -> None:
    secure = os.getenv("XINGXV_COOKIE_SECURE", "").casefold() in {"1", "true", "yes"}
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=int(SESSION_TTL.total_seconds()),
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, httponly=True, secure=os.getenv("XINGXV_COOKIE_SECURE", "").casefold() in {"1", "true", "yes"}, samesite="lax", path="/")


def _new_session(store: MemoryStore | PostgresStore, user: User) -> str:
    token = secrets.token_urlsafe(32)
    store.create_session(user.user_id, digest_token(token), utc_now() + SESSION_TTL)
    return token


def current_session(request: Request) -> SessionUser:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise ApiError(401, "unauthenticated", "需要登录")
    try:
        session = get_store().session_user(digest_token(token))
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "账户服务暂不可用") from exc
    if session is None:
        raise ApiError(401, "unauthenticated", "需要登录")
    return session


@app.post("/api/v1/auth/register", status_code=201)
def register(payload: Credentials, response: Response) -> dict[str, Any]:
    store = get_store()
    try:
        user = store.create_user(payload.login_name, PASSWORD_HASHER.hash(payload.password))
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "账户服务暂不可用") from exc
    if user is None:
        raise ApiError(409, "registration_unavailable", "无法完成注册")
    _set_session_cookie(response, _new_session(store, user))
    return {"user": safe_user(user)}


@app.post("/api/v1/auth/login")
def login(payload: Credentials, response: Response) -> dict[str, Any]:
    try:
        user = get_store().find_user(payload.login_name)
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "账户服务暂不可用") from exc
    if user is None or not password_matches(user.password_hash, payload.password):
        raise ApiError(401, "invalid_credentials", "登录名或密码错误")
    _set_session_cookie(response, _new_session(get_store(), user))
    return {"user": safe_user(user)}


@app.post("/api/v1/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        try:
            get_store().revoke_session(digest_token(token))
        except (OSError, psycopg.Error, RuntimeError) as exc:
            raise ApiError(503, "storage_unavailable", "账户服务暂不可用") from exc
    _clear_session_cookie(response)
    return None


@app.get("/api/v1/me")
def me(session: SessionUser = Depends(current_session)) -> dict[str, Any]:
    return {"user": safe_user(session.user)}


@app.patch("/api/v1/me")
def patch_me(payload: MePatch, session: SessionUser = Depends(current_session)) -> dict[str, Any]:
    if payload.login_name is None:
        return {"user": safe_user(session.user)}
    try:
        user = get_store().update_user(session.user, login_name=payload.login_name)
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "账户服务暂不可用") from exc
    if user is None:
        raise ApiError(409, "profile_update_unavailable", "无法更新账户资料")
    return {"user": safe_user(user)}


@app.post("/api/v1/me/password", status_code=204)
def change_password(payload: PasswordChange, response: Response, session: SessionUser = Depends(current_session)) -> None:
    if not password_matches(session.user.password_hash, payload.old_password):
        raise ApiError(400, "current_password_incorrect", "当前密码错误")
    if payload.old_password == payload.new_password:
        raise ApiError(400, "password_unchanged", "新密码必须不同")
    password_hash = PASSWORD_HASHER.hash(payload.new_password)
    try:
        store = get_store()
        user = store.update_user(session.user, password_hash=password_hash)
        if user is None:
            raise ApiError(404, "account_not_found", "账户不存在")
        store.revoke_user_sessions(user.user_id)
    except ApiError:
        raise
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "账户服务暂不可用") from exc
    _clear_session_cookie(response)
    return None


@app.get("/api/v1/spaces")
def spaces(session: SessionUser = Depends(current_session)) -> dict[str, Any]:
    del session
    try:
        return {"items": [{"space_id": space_id} for space_id in get_store().list_spaces()]}
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "空间服务暂不可用") from exc


@app.get("/api/v1/spaces/{space_id}")
def space(space_id: str, session: SessionUser = Depends(current_session)) -> dict[str, str]:
    del session
    try:
        if space_id not in get_store().list_spaces():
            raise ApiError(404, "space_not_found", "空间不存在")
    except ApiError:
        raise
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "空间服务暂不可用") from exc
    return {"space_id": space_id}


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    """Readiness includes the database, vector extension and initial space."""
    try:
        if isinstance(get_store(), MemoryStore):
            return {"status": "ok"}
        with get_store().connect() as db:
            ready = db.execute(
                "SELECT 1 FROM spaces WHERE space_id = 'campus' "
                "AND EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
            ).fetchone()
    except (OSError, psycopg.Error, RuntimeError):
        ready = None
    if not ready:
        raise HTTPException(status_code=503, detail="not_ready")
    return {"status": "ok"}


@app.get("/api/v1/model/config")
def model_config() -> dict[str, object]:
    """Expose safe model metadata so the UI can explain model availability."""
    try:
        return ModelSettings.from_env().public_description()
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="invalid_model_config") from exc
