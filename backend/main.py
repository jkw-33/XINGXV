from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.exceptions import HTTPException

from app.auth_guards import AuthRateLimiter, same_origin_write, secure_transport, source_address
from app.campus import read_snapshot
from app.intent import IntentRequest, model_error, model_propose, propose, resolve_draft
from app.manual import ApiError, Change, Confirmation, Create, Edit, Progress, Replan, Restore, Write, snapshot as load_intent_snapshot
from app.memory import (CandidateDecision, EmbeddingRequest, MemoryInput, MemorySearch,
                        _memory_action, claim_embedding, create_candidate, decide_candidate,
                        fail_embedding, finish_embedding, list_candidates, list_memories,
                        search_memories, _vector_literal)
from app.workflow import Workflow, latest, operation, require, versions
from model_gateway import ModelGatewayError, ModelNotConfigured, ModelSettings, SiliconFlowGateway

app = FastAPI(title="XINGXV", docs_url=None, redoc_url=None, openapi_url=None)

PASSWORD_HASHER = PasswordHasher()
SESSION_COOKIE = "xingxv_session"
SESSION_TTL = timedelta(seconds=max(300, int(os.getenv("XINGXV_SESSION_TTL_SECONDS", "86400"))))
LOGIN_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.@+-]{2,127}$")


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


def digest_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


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
        self.sessions: dict[str, tuple[str, bytes, datetime, bool]] = {}
        self.spaces = {"campus"}
        self._lock = Lock()

    def register(self, login_name: str, password_hash: str, token_digest: bytes) -> User | None:
        with self._lock:
            if login_name in self.by_login:
                return None
            user = User(str(uuid.uuid4()), login_name, password_hash, utc_now())
            self._insert_session(user.user_id, token_digest)
            self.users[user.user_id] = user
            self.by_login[login_name] = user.user_id
            return user

    def find_user(self, login_name: str) -> User | None:
        with self._lock:
            user_id = self.by_login.get(login_name)
            return self.users.get(user_id) if user_id else None

    def _insert_session(self, user_id: str, token_digest: bytes) -> None:
        self.sessions[str(uuid.uuid4())] = (user_id, token_digest, utc_now() + SESSION_TTL, False)

    def create_session(self, user: User, token_digest: bytes) -> bool:
        with self._lock:
            if self.users.get(user.user_id) != user:
                return False
            self._insert_session(user.user_id, token_digest)
            return True

    def session_user(self, token_digest: bytes) -> SessionUser | None:
        with self._lock:
            now = utc_now()
            for sid, (uid, digest, expires, revoked) in self.sessions.items():
                if digest == token_digest and not revoked and expires > now:
                    return SessionUser(self.users[uid], sid)
            return None

    def revoke_session(self, session: SessionUser) -> None:
        with self._lock:
            uid, digest, expires, _ = self.sessions[session.session_id]
            self.sessions[session.session_id] = (uid, digest, expires, True)

    def _active_user(self, session: SessionUser) -> User:
        uid, _, expires, revoked = self.sessions[session.session_id]
        user = self.users[uid]
        if (
            revoked or expires <= utc_now()
            or uid != session.user.user_id
            or user.password_hash != session.user.password_hash
        ):
            raise ApiError(401, "unauthenticated", "需要重新登录")
        return user

    def rename(self, session: SessionUser, login_name: str) -> User | None:
        with self._lock:
            user = self._active_user(session)
            if login_name != user.login_name and login_name in self.by_login:
                return None
            updated = replace(user, login_name=login_name)
            del self.by_login[user.login_name]
            self.by_login[login_name] = user.user_id
            self.users[user.user_id] = updated
            return updated

    def change_password(self, session: SessionUser, password_hash: str) -> None:
        with self._lock:
            user = self._active_user(session)
            self.users[user.user_id] = replace(user, password_hash=password_hash)
            for sid, (uid, digest, expires, revoked) in self.sessions.items():
                if uid == user.user_id and not revoked:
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
            raise OSError("database credentials are unavailable")
        return psycopg.connect(
            host=os.getenv("XINGXV_DB_HOST", "db"),
            dbname=os.getenv("XINGXV_DB_NAME", "xingxv"),
            user=os.getenv("XINGXV_DB_USER", "xingxv_api"),
            password=password_file.read_text().strip(),
            connect_timeout=2,
        )

    def register(self, login_name: str, password_hash: str, token_digest: bytes) -> User | None:
        with self.connect() as db:
            row = db.execute(
                "INSERT INTO users (user_id, username, password_hash) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING user_id, username, password_hash, created_at",
                (uuid.uuid4(), login_name, password_hash),
            ).fetchone()
            user = _row_user(row)
            if user:
                self._insert_session(db, user.user_id, token_digest)
            return user

    def find_user(self, login_name: str) -> User | None:
        with self.connect() as db:
            return _row_user(db.execute(
                "SELECT user_id, username, password_hash, created_at FROM users WHERE username = %s",
                (login_name,),
            ).fetchone())

    @staticmethod
    def _insert_session(db: psycopg.Connection[Any], user_id: str, token_digest: bytes) -> None:
        db.execute(
            "INSERT INTO sessions (session_id, user_id, token_digest, expires_at) "
            "VALUES (%s, %s, %s, CURRENT_TIMESTAMP + %s)",
            (uuid.uuid4(), user_id, token_digest, SESSION_TTL),
        )

    def create_session(self, user: User, token_digest: bytes) -> bool:
        # Argon2 runs outside the transaction. Serialize session issuance with password
        # changes and recheck both credentials after acquiring the account lock.
        with self.connect() as db:
            row = db.execute(
                "SELECT 1 FROM users WHERE user_id = %s AND username = %s AND password_hash = %s FOR UPDATE",
                (user.user_id, user.login_name, user.password_hash),
            ).fetchone()
            if not row:
                return False
            self._insert_session(db, user.user_id, token_digest)
            return True

    @staticmethod
    def _lock_session(db: psycopg.Connection[Any], session: SessionUser) -> None:
        # Always lock the account before its sessions. A concurrent logout may
        # have committed while the caller was verifying the old password.
        user = session.user
        current = db.execute(
            "SELECT 1 FROM users WHERE user_id = %s AND password_hash = %s FOR UPDATE",
            (user.user_id, user.password_hash),
        ).fetchone()
        if not current or not db.execute(
            "SELECT 1 FROM sessions WHERE session_id = %s AND user_id = %s "
            "AND revoked_at IS NULL AND expires_at > clock_timestamp() FOR UPDATE",
            (session.session_id, user.user_id),
        ).fetchone():
            raise ApiError(401, "unauthenticated", "需要重新登录")

    def rename(self, session: SessionUser, login_name: str) -> User | None:
        try:
            with self.connect() as db:
                self._lock_session(db, session)
                row = db.execute(
                    "UPDATE users SET username = %s, updated_at = CURRENT_TIMESTAMP "
                    "WHERE user_id = %s RETURNING user_id, username, password_hash, created_at",
                    (login_name, session.user.user_id),
                ).fetchone()
                return _row_user(row)
        except psycopg.errors.UniqueViolation:
            return None

    def change_password(self, session: SessionUser, password_hash: str) -> None:
        with self.connect() as db:
            self._lock_session(db, session)
            db.execute(
                "UPDATE users SET password_hash = %s, updated_at = CURRENT_TIMESTAMP WHERE user_id = %s",
                (password_hash, session.user.user_id),
            )
            db.execute(
                "UPDATE sessions SET revoked_at = CURRENT_TIMESTAMP WHERE user_id = %s AND revoked_at IS NULL",
                (session.user.user_id,),
            )

    def session_user(self, token_digest: bytes) -> SessionUser | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT s.session_id, u.user_id, u.username, u.password_hash, u.created_at "
                "FROM sessions s JOIN users u ON u.user_id = s.user_id "
                "WHERE s.token_digest = %s AND s.revoked_at IS NULL AND s.expires_at > CURRENT_TIMESTAMP",
                (token_digest,),
            ).fetchone()
        if not row:
            return None
        return SessionUser(_row_user(row[1:]), str(row[0]))

    def revoke_session(self, session: SessionUser) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE sessions SET revoked_at = CURRENT_TIMESTAMP "
                "WHERE session_id = %s AND user_id = %s AND revoked_at IS NULL",
                (session.session_id, session.user.user_id),
            )

    def list_spaces(self) -> list[str]:
        with self.connect() as db:
            return [str(row[0]) for row in db.execute("SELECT space_id FROM spaces ORDER BY space_id")]


def _row_user(row: Any) -> User | None:
    if not row:
        return None
    return User(str(row[0]), str(row[1]), str(row[2]), row[3])


_store: MemoryStore | PostgresStore | None = None
_store_lock = Lock()
_auth_limiter = AuthRateLimiter()


def get_store() -> MemoryStore | PostgresStore:
    global _store
    with _store_lock:
        if _store is None:
            backend = os.getenv("XINGXV_AUTH_STORE", "").casefold()
            if backend == "memory":
                _store = MemoryStore()
            elif backend in {"", "postgres", "postgresql"}:
                _store = PostgresStore()
            else:
                raise ApiError(503, "storage_unavailable", "账户存储配置无效")
        return _store


def _error_response(request: Request, status: int, code: str, message: str, *, headers=None, details=None) -> JSONResponse:
    resource = request.scope["path"].removeprefix("/api/v1/").split("/", 1)[0]
    stages = {"auth": "auth", "me": "auth", "spaces": "spaces", "places": "spaces", "model": "model", "health": "health"}
    stages.update({"intent": "intent", "memories": "memory", "memory-candidates": "memory", "drafts": "draft", "plans": "plan", "operations": "operation"})
    return JSONResponse(
        status_code=status,
        headers=headers,
        content={"error": {
            "code": code,
            "message": message,
            "stage": stages.get(resource, "request"),
            "retryable": status in {429, 503},
            "request_id": request.state.request_id,
            **(details or {}),
        }},
    )


@app.middleware("http")
async def request_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", request_id):
        request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    path = request.scope["path"]
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not same_origin_write(request):
        response = _error_response(request, 403, "csrf_failed", "请求来源校验失败")
    elif (
        request.method == "POST"
        and path in {"/api/v1/auth/register", "/api/v1/auth/login"}
        and (wait := _auth_limiter.retry_after(source_address(request), path))
    ):
        response = _error_response(
            request, 429, "rate_limited", "请求过于频繁，请稍后重试", headers={"Retry-After": str(wait)}
        )
    else:
        try:
            response = await call_next(request)
        except (OSError, psycopg.Error):
            response = _error_response(request, 503, "storage_unavailable", "账户服务暂不可用")
        except Exception as exc:
            logging.getLogger(__name__).error("request_id=%s exception=%s", request_id, type(exc).__name__)
            response = _error_response(request, 500, "internal_error", "服务内部错误")
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return _error_response(request, exc.status_code, exc.code, exc.message, details=exc.details)


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    code, message = {
        400: ("invalid_request", "请求参数无效"),
        404: ("not_found", "资源不存在"),
        405: ("method_not_allowed", "请求方法不受支持"),
    }.get(exc.status_code, ("request_failed", "请求失败"))
    return _error_response(request, exc.status_code, code, message, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    return _error_response(request, 422, "invalid_request", "请求参数无效")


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


def _set_session_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=secure_transport(request),
        samesite="lax",
        max_age=int(SESSION_TTL.total_seconds()),
        path="/",
    )


def _clear_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, httponly=True, secure=secure_transport(request), samesite="lax", path="/")


def current_session(request: Request) -> SessionUser:
    token = request.cookies.get(SESSION_COOKIE)
    session = get_store().session_user(digest_token(token)) if token else None
    if session is None:
        raise ApiError(401, "unauthenticated", "需要登录")
    return session


@app.post("/api/v1/auth/register", status_code=201)
def register(payload: Credentials, request: Request, response: Response) -> dict[str, Any]:
    token = secrets.token_urlsafe(32)
    user = get_store().register(payload.login_name, PASSWORD_HASHER.hash(payload.password), digest_token(token))
    if user is None:
        raise ApiError(409, "registration_unavailable", "无法完成注册")
    _set_session_cookie(request, response, token)
    return {"user": safe_user(user)}


@app.post("/api/v1/auth/login")
def login(payload: Credentials, request: Request, response: Response) -> dict[str, Any]:
    store = get_store()
    user = store.find_user(payload.login_name)
    token = secrets.token_urlsafe(32)
    if (
        user is None
        or not password_matches(user.password_hash, payload.password)
        or not store.create_session(user, digest_token(token))
    ):
        raise ApiError(401, "invalid_credentials", "登录名或密码错误")
    _set_session_cookie(request, response, token)
    return {"user": safe_user(user)}


@app.post("/api/v1/auth/logout", status_code=204)
def logout(request: Request, response: Response, session: SessionUser = Depends(current_session)) -> None:
    get_store().revoke_session(session)
    _clear_session_cookie(request, response)


@app.get("/api/v1/me")
def me(session: SessionUser = Depends(current_session)) -> dict[str, Any]:
    return {"user": safe_user(session.user)}


@app.patch("/api/v1/me")
def patch_me(payload: MePatch, session: SessionUser = Depends(current_session)) -> dict[str, Any]:
    if payload.login_name is None:
        return {"user": safe_user(session.user)}
    user = get_store().rename(session, payload.login_name)
    if user is None:
        raise ApiError(409, "profile_update_unavailable", "无法更新账户资料")
    return {"user": safe_user(user)}


@app.post("/api/v1/me/password", status_code=204)
def change_password(
    payload: PasswordChange, request: Request, response: Response, session: SessionUser = Depends(current_session)
) -> None:
    if not password_matches(session.user.password_hash, payload.old_password):
        raise ApiError(400, "current_password_incorrect", "当前密码错误")
    if payload.old_password == payload.new_password:
        raise ApiError(400, "password_unchanged", "新密码必须不同")
    get_store().change_password(session, PASSWORD_HASHER.hash(payload.new_password))
    _clear_session_cookie(request, response)


@app.get("/api/v1/spaces")
def spaces(session: SessionUser = Depends(current_session)) -> dict[str, Any]:
    del session
    try:
        return {"items": [{"space_id": space_id} for space_id in get_store().list_spaces()]}
    except (OSError, psycopg.Error, RuntimeError) as exc:
        raise ApiError(503, "storage_unavailable", "空间服务暂不可用") from exc


def _snapshot(space_id: str, snapshot_id: uuid.UUID | None = None) -> dict:
    store = get_store()
    if not isinstance(store, PostgresStore):
        raise ApiError(503, "snapshot_unavailable", "空间快照服务未启动")
    try:
        with store.connect() as db:
            data = read_snapshot(db, space_id, snapshot_id)
    except ValueError as exc:
        raise ApiError(503, "snapshot_corrupt", "空间快照校验失败") from exc
    if data is None:
        raise ApiError(404, "snapshot_not_found", "空间或已发布快照不存在")
    return data


@app.get("/api/v1/spaces/{space_id}")
def space(space_id: str, session: SessionUser = Depends(current_session)) -> dict[str, Any]:
    data = _snapshot(space_id)
    return {key: data[key] for key in (
        "space_id", "snapshot_id", "snapshot_version", "package_sha256", "published_at", "timezone",
    )}


@app.get("/api/v1/spaces/{space_id}/snapshots/{snapshot_id}")
def snapshot(space_id: str, snapshot_id: uuid.UUID, session: SessionUser = Depends(current_session)) -> dict:
    return _snapshot(space_id, snapshot_id)


@app.get("/api/v1/places")
def places(space_id: str, snapshot_id: uuid.UUID, q: str = "",
           session: SessionUser = Depends(current_session)) -> dict:
    data = _snapshot(space_id, snapshot_id)
    query = q.strip().casefold()
    matches = [
        place for place in data["locations"]
        if any(query in text.casefold() for text in (place["name"], *place["aliases"]))
    ]
    return {
        "space_id": space_id, "snapshot_id": snapshot_id, "items": matches,
        "access": data["access"], "source": data["source"],
    }


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    """Readiness includes the database, vector extension and initial space."""
    try:
        if isinstance(get_store(), MemoryStore):
            return {"status": "ok"}
        with get_store().connect() as db:
            ready = db.execute(
                "SELECT 1 FROM spaces WHERE space_id = 'campus' AND default_snapshot_id IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
            ).fetchone() and read_snapshot(db, "campus")
    except (ValueError, OSError, psycopg.Error, RuntimeError):
        ready = None
    if not ready:
        raise ApiError(503, "not_ready", "服务尚未就绪")
    return {"status": "ok"}


@app.get("/api/v1/health/details")
def health_details(session: SessionUser = Depends(current_session)) -> dict[str, object]:
    """Return authenticated, non-sensitive readiness diagnostics."""
    del session
    store = get_store()
    try:
        settings = ModelSettings.from_env()
        model_status = "configured" if settings.configured else "not_configured"
    except Exception:
        # Keep malformed environment diagnostics stable and free of details.
        model_status = "invalid"

    if isinstance(store, MemoryStore):
        if model_status == "invalid":
            raise ApiError(503, "not_ready", "服务尚未就绪")
        return {
            "status": "ok",
            "checks": {
                "database": "memory",
                "vector": "not_checked",
                "campus": "not_checked",
                "model": model_status,
            },
            "migrations": [],
        }

    try:
        with store.connect() as db:
            database_row = db.execute("SELECT 1").fetchone()
            vector_row = db.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
            ).fetchone()
            campus_row = db.execute(
                "SELECT 1 FROM spaces WHERE space_id = 'campus' "
                "AND default_snapshot_id IS NOT NULL"
            ).fetchone()
            snapshot = read_snapshot(db, "campus")
            migration_rows = db.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
    except Exception as exc:
        # Do not expose driver, host or SQL details in this diagnostic route.
        logging.getLogger(__name__).warning(
            "health details check failed: %s", type(exc).__name__
        )
        raise ApiError(503, "not_ready", "服务尚未就绪") from exc

    database_ok = bool(database_row)
    vector_ok = bool(vector_row and vector_row[0])
    campus_ok = bool(campus_row and snapshot)
    migrations = sorted(str(row[0]) for row in migration_rows if row and row[0])
    if not database_ok or not vector_ok or not campus_ok or model_status == "invalid":
        raise ApiError(503, "not_ready", "服务尚未就绪")
    return {
        "status": "ok",
        "checks": {
            "database": "ok",
            "vector": "ok",
            "campus": "ok",
            "model": model_status,
        },
        "migrations": migrations,
    }


@app.get("/api/v1/model/config")
def model_config(session: SessionUser = Depends(current_session)) -> dict[str, object]:
    """Expose safe model metadata so the UI can explain model availability."""
    try:
        return ModelSettings.from_env().public_description()
    except (TypeError, ValueError) as exc:
        raise ApiError(500, "invalid_model_config", "模型配置无效") from exc


def workflow(request: Request, session: SessionUser = Depends(current_session)) -> Workflow:
    # A stale tab must never submit its draft under a newly logged-in account.
    expected = request.headers.get("X-XINGXV-Account")
    if expected is not None and expected != str(session.user.user_id):
        raise ApiError(409, "account_changed", "账户已切换，请刷新页面")
    store = get_store()
    if not isinstance(store, PostgresStore):
        raise ApiError(503, "storage_unavailable", "草稿服务暂不可用")
    return Workflow(store, session)


@app.post("/api/v1/intent")
def intent(payload: IntentRequest, flow: Workflow = Depends(workflow)) -> dict[str, Any]:
    """Return a reviewable proposal without writing state. Model use is opt-in."""
    with flow.store.connect() as db:
        draft = None
        snapshot_id = None
        if payload.draft_id is not None:
            draft = resolve_draft(db, flow.uid, payload.draft_id, payload.draft_version)
            snapshot_id = uuid.UUID(str(draft["snapshot_id"]))
        data = load_intent_snapshot(db, "campus", snapshot_id)
    if payload.use_model:
        try:
            result = model_propose(payload.message, data["locations"], draft)
        except ModelGatewayError as exc:
            raise model_error(exc) from exc
        except ValueError as exc:
            raise ApiError(503, "invalid_model_config", "模型配置无效") from exc
        # The network call must never keep a transaction open or authorize stale data.
        with flow.write() as db:
            if draft:
                resolve_draft(db, flow.uid, payload.draft_id, draft["version"])
    else:
        result = propose(payload.message, data["locations"], draft)
    return {**result, "conversation_id": str(payload.conversation_id) if payload.conversation_id else None,
            "draft": {"draft_id": str(payload.draft_id), "version": draft["version"]} if draft else None,
            "snapshot_id": data["snapshot_id"]}


@app.get("/api/v1/workspace")
def read_workspace(flow: Workflow = Depends(workflow)):
    return flow.workspace()


@app.get("/api/v1/memories")
def read_memories(status: str = "active", flow: Workflow = Depends(workflow)):
    with flow.store.connect() as db:
        return list_memories(db, flow.uid, status)


@app.get("/api/v1/memories/search")
def search_memory_records(request: Request, query: str = "", status: str = "active",
                          space_id: str | None = None, entity_key: str | None = None,
                          semantic: bool = False, limit: int = 20, flow: Workflow = Depends(workflow)):
    if status != "active" or len(query) > 500 or "\x00" in query:
        raise ApiError(422, "invalid_request", "仅支持搜索有效记忆，查询最多 500 字")
    # Compatibility for existing clients. Never initiate a paid request via a browser link.
    if semantic and not same_origin_write(request):
        raise ApiError(403, "csrf_failed", "语义查询需同源请求")
    try:
        payload = MemorySearch(query=query, space_id=space_id, entity_key=entity_key,
                               semantic=semantic, limit=max(1, min(limit, 50)))
    except ValidationError as exc:
        raise ApiError(422, "invalid_request", "查询参数无效") from exc
    return search_private(payload, flow)


@app.post("/api/v1/memories/search")
def search_private(payload: MemorySearch, flow: Workflow = Depends(workflow)):
    literal = settings = None
    vector_status = "disabled"
    if payload.semantic and payload.query.strip():
        try:
            gateway = SiliconFlowGateway()
            if not gateway.configured:
                vector_status = "not_configured"
            elif gateway.settings.embedding_dimensions != 4096:
                vector_status = "unavailable"
            else:
                literal = _vector_literal(gateway.embed([payload.query.strip()])[0])
                settings = gateway.settings
                vector_status = "available"
        except (ModelGatewayError, ValueError, IndexError, TypeError):
            vector_status = "unavailable"
    with flow.write() as db:
        items = search_memories(db, flow.uid, payload, literal, settings)
    return {"items": items, "vector_search": vector_status}


@app.get("/api/v1/memory-candidates")
def read_memory_candidates(status: str = "pending", flow: Workflow = Depends(workflow)):
    with flow.store.connect() as db:
        return list_candidates(db, flow.uid, status)


@app.post("/api/v1/memory-candidates", status_code=201)
def create_memory_candidate(payload: MemoryInput, flow: Workflow = Depends(workflow)):
    with flow.write() as db:
        return create_candidate(db, flow.uid, payload)


@app.post("/api/v1/memory-candidates/{candidate_id}/confirm")
def confirm_memory_candidate(candidate_id: uuid.UUID, payload: CandidateDecision,
                             flow: Workflow = Depends(workflow)):
    with flow.write() as db:
        return decide_candidate(db, flow.uid, candidate_id, payload, "accepted")


@app.post("/api/v1/memory-candidates/{candidate_id}/reject")
def reject_memory_candidate(candidate_id: uuid.UUID, payload: CandidateDecision,
                            flow: Workflow = Depends(workflow)):
    with flow.write() as db:
        return decide_candidate(db, flow.uid, candidate_id, payload, "rejected")


@app.post("/api/v1/memories/{memory_id}/disable")
def disable_memory(memory_id: uuid.UUID, payload: CandidateDecision, flow: Workflow = Depends(workflow)):
    with flow.write() as db:
        return _memory_action(db, flow.uid, memory_id, payload, "disable")


@app.post("/api/v1/memories/{memory_id}/embed")
def embed_memory(memory_id: uuid.UUID, payload: EmbeddingRequest, flow: Workflow = Depends(workflow)):
    # Claim and read the immutable content, then release the database before the provider call.
    with flow.write() as db:
        row = db.execute(
            "SELECT memory_id,space_id,entity_key,memory_type,scope,value,content_version,status "
            "FROM memories WHERE user_id=%s AND memory_id=%s FOR UPDATE", (flow.uid, memory_id)
        ).fetchone()
        if not row:
            raise ApiError(404, "memory_not_found", "记忆不存在")
        if row[7] != "active":
            raise ApiError(409, "memory_inactive", "仅可为有效记忆生成向量")
        replay = claim_embedding(db, flow.uid, memory_id, payload, row[6])
        if replay is not None:
            return replay
        source = {"entity_key": row[2], "memory_type": row[3], "scope": row[4], "value": row[5]}
        content_version = row[6]
    try:
        gateway = SiliconFlowGateway()
        if gateway.settings.embedding_dimensions != 4096:
            raise ApiError(503, "embedding_config_invalid", "向量维度必须为 4096")
        vector = gateway.embed([json.dumps(source, ensure_ascii=False, sort_keys=True)])[0]
        try:
            _vector_literal(vector)
        except ModelGatewayError as exc:
            raise ApiError(503, "embedding_invalid", "向量响应维度或数值无效") from exc
        with flow.write() as db:
            return finish_embedding(db, flow.uid, memory_id, payload.operation_id,
                                    content_version, vector, gateway.settings)
    except ModelNotConfigured:
        error = ApiError(503, "model_not_configured", "尚未配置向量模型")
    except (ModelGatewayError, ValueError, IndexError, TypeError):
        error = ApiError(503, "embedding_unavailable", "向量服务暂不可用")
    except ApiError as exc:
        error = exc
    # Commit failure separately, even if a logout invalidated the original session.
    with flow.store.connect() as db:
        fail_embedding(db, flow.uid, payload.operation_id, error.code)
    raise error


@app.delete("/api/v1/memories/{memory_id}")
def delete_memory(memory_id: uuid.UUID, payload: CandidateDecision, flow: Workflow = Depends(workflow)):
    with flow.write() as db:
        return _memory_action(db, flow.uid, memory_id, payload, "delete")


@app.post("/api/v1/drafts", status_code=201)
def create_draft(payload: Create, flow: Workflow = Depends(workflow)):
    return flow.mutate("draft.create", None, payload)


@app.get("/api/v1/drafts/{draft_id}")
def read_draft(draft_id: uuid.UUID, flow: Workflow = Depends(workflow)):
    with flow.store.connect() as db:
        return {"draft": latest(db, flow.uid, draft_id)}


@app.delete("/api/v1/drafts/{draft_id}")
def archive_draft(draft_id: uuid.UUID, payload: Write, flow: Workflow = Depends(workflow)):
    return flow.archive_draft(draft_id, payload)


@app.post("/api/v1/drafts/{draft_id}/restore")
def restore_draft(draft_id: uuid.UUID, payload: Restore, flow: Workflow = Depends(workflow)):
    return flow.restore_draft(draft_id, payload)


@app.patch("/api/v1/drafts/{draft_id}")
def edit_draft(draft_id: uuid.UUID, payload: Edit, flow: Workflow = Depends(workflow)):
    return flow.mutate("draft.edit", draft_id, payload)


@app.post("/api/v1/drafts/{draft_id}/confirm-and-plan", status_code=202)
def confirm_draft(draft_id: uuid.UUID, payload: Confirmation, flow: Workflow = Depends(workflow)):
    return flow.confirm(draft_id, payload)


@app.get("/api/v1/operations/{operation_id}")
def read_operation(operation_id: uuid.UUID, flow: Workflow = Depends(workflow)):
    with flow.write() as db:
        return require(operation(db, flow.uid, operation_id))


@app.post("/api/v1/operations/{operation_id}/cancel")
def cancel_operation(operation_id: uuid.UUID, payload: Write, flow: Workflow = Depends(workflow)):
    return flow.mutate("operation.cancel", operation_id, payload)


@app.get("/api/v1/plans/{plan_id}/versions")
def read_plan_versions(plan_id: uuid.UUID, flow: Workflow = Depends(workflow)):
    with flow.store.connect() as db:
        return versions(db, flow.uid, plan_id)


@app.get("/api/v1/plans/{plan_id}/versions/{version}")
def read_plan_version(plan_id: uuid.UUID, version: int, flow: Workflow = Depends(workflow)):
    with flow.store.connect() as db:
        return versions(db, flow.uid, plan_id, version)


@app.post("/api/v1/plans/{plan_id}/progress", status_code=201)
def plan_progress(plan_id: uuid.UUID, payload: Progress, flow: Workflow = Depends(workflow)):
    return flow.mutate("plan.progress", plan_id, payload)


@app.post("/api/v1/plans/{plan_id}/replan", status_code=202)
def replan_plan(plan_id: uuid.UUID, payload: Replan, flow: Workflow = Depends(workflow)):
    return flow.mutate("plan.replan", plan_id, payload)


@app.post("/api/v1/plans/{plan_id}/cancel")
def cancel_plan(plan_id: uuid.UUID, payload: Change, flow: Workflow = Depends(workflow)):
    return flow.mutate("plan.cancel", plan_id, payload)
