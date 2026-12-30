import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parents[2]))
import main  # noqa: E402
from app import auth_guards  # noqa: E402

ORIGIN = "http://testserver:8080"
HEADERS = {"Origin": ORIGIN, "X-XINGXV-Request": "1"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("XINGXV_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("XINGXV_AUTH_STORE", "memory")
    monkeypatch.setattr(main, "_store", main.MemoryStore())
    monkeypatch.setattr(main, "_auth_limiter", main.AuthRateLimiter())
    with TestClient(main.app, base_url=ORIGIN, headers=HEADERS) as api:
        yield api


def register(client, login_name, password="Strong-pass-123"):
    return client.post("/api/v1/auth/register", json={"login_name": login_name, "password": password})


def test_two_accounts_are_isolated(client):
    assert register(client, "alice").status_code == 201
    alice = client.cookies.get(main.SESSION_COOKIE)
    assert alice
    assert client.get("/api/v1/me?user_id=someone-else").json()["user"]["login_name"] == "alice"

    client.cookies.clear()
    assert register(client, "bob").status_code == 201
    assert client.get("/api/v1/me").json()["user"]["login_name"] == "bob"
    client.cookies.clear()
    client.cookies.set(main.SESSION_COOKIE, alice)
    assert client.get("/api/v1/me").json()["user"]["login_name"] == "alice"


def test_login_logout_and_cookie_attributes(client):
    assert register(client, "alice").status_code == 201
    client.cookies.clear()
    response = client.post("/api/v1/auth/login", json={"login_name": "ALICE", "password": "Strong-pass-123"})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "secure" not in cookie
    assert client.get("/api/v1/me").status_code == 200
    assert client.post("/api/v1/auth/logout").status_code == 204
    assert client.get("/api/v1/me").status_code == 401


def test_invalid_credentials_and_duplicate_registration_are_generic(client):
    assert register(client, "alice").status_code == 201
    client.cookies.clear()
    wrong = client.post("/api/v1/auth/login", json={"login_name": "alice", "password": "wrong-password"})
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_credentials"
    duplicate = register(client, "ALICE")
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "registration_unavailable"
    assert "alice" not in duplicate.text.lower()


def test_password_change_revokes_old_sessions(client):
    assert register(client, "alice").status_code == 201
    old_cookie = client.cookies.get(main.SESSION_COOKIE)
    response = client.post("/api/v1/me/password", json={"old_password": "Strong-pass-123", "new_password": "New-pass-456"})
    assert response.status_code == 204
    assert client.get("/api/v1/me").status_code == 401
    client.cookies.set(main.SESSION_COOKIE, old_cookie)
    assert client.get("/api/v1/me").status_code == 401
    client.cookies.clear()
    login = client.post("/api/v1/auth/login", json={"login_name": "alice", "password": "New-pass-456"})
    assert login.status_code == 200


def test_model_can_be_unconfigured_and_manual_space_read_still_works(client, monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    assert client.get("/api/v1/model/config").status_code == 401
    assert register(client, "alice").status_code == 201
    assert client.get("/api/v1/model/config").json()["configured"] is False
    assert client.get("/api/v1/spaces").json()["items"] == [{"space_id": "campus"}]


def test_health_details_requires_session_and_is_non_sensitive(client, monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    assert_error(client.get("/api/v1/health/details"), 401, "unauthenticated", "health")

    assert register(client, "alice").status_code == 201
    response = client.get("/api/v1/health/details")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {
        "database": "memory",
        "vector": "not_checked",
        "campus": "not_checked",
        "model": "not_configured",
    }
    assert body["migrations"] == []
    assert "password" not in response.text.lower()
    assert "siliconflow_api_key" not in response.text.lower()
    assert "database_url" not in response.text.lower()

    alice = body
    client.cookies.clear()
    assert register(client, "bob").status_code == 201
    bob = client.get("/api/v1/health/details").json()
    assert bob == alice
    assert "user_id" not in bob


def test_health_details_database_failure_is_stable_and_sanitized(client, monkeypatch):
    assert register(client, "alice").status_code == 201
    memory = main.get_store()

    class BrokenStore:
        def session_user(self, token_digest):
            return memory.session_user(token_digest)

        def connect(self):
            raise OSError("postgres://secret-user:secret-password@db/xingxv")

    monkeypatch.setattr(main, "get_store", lambda: BrokenStore())
    response = client.get("/api/v1/health/details")
    assert_error(response, 503, "not_ready", "health", True)
    assert "secret-password" not in response.text
    assert "postgres://" not in response.text


def test_health_details_postgres_migrations_are_sorted(client, monkeypatch):
    assert register(client, "alice").status_code == 201
    memory = main.get_store()

    class Result:
        def __init__(self, row=None, rows=None):
            self.row = row
            self.rows = rows or []

        def fetchone(self):
            return self.row

        def fetchall(self):
            return self.rows

    class Database:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query):
            if query == "SELECT 1":
                return Result((1,))
            if "pg_extension" in query:
                return Result((True,))
            if "default_snapshot_id" in query:
                return Result((1,))
            if "schema_migrations" in query:
                return Result(rows=[("005_memory_privacy",), ("001_initial",), ("003_m4_versions",)])
            raise AssertionError(query)

    class FakeStore:
        def session_user(self, token_digest):
            return memory.session_user(token_digest)

        def connect(self):
            return Database()

    monkeypatch.setattr(main, "get_store", lambda: FakeStore())
    monkeypatch.setattr(main, "read_snapshot", lambda db, space_id: {"snapshot_id": "snapshot"})
    response = client.get("/api/v1/health/details")
    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["vector"] == "ok"
    assert body["checks"]["campus"] == "ok"
    assert body["migrations"] == ["001_initial", "003_m4_versions", "005_memory_privacy"]


def assert_error(response, status, code, stage="auth", retryable=False):
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    assert error["stage"] == stage
    assert error["retryable"] is retryable
    assert error["message"]
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("method,path", [
    ("POST", "/auth/register"), ("POST", "/auth/login"), ("POST", "/auth/logout"),
    ("PATCH", "/me"), ("POST", "/me/password"),
])
def test_all_writes_require_same_origin_and_marker(client, method, path):
    client.headers.clear()
    for headers in [
        {"Origin": ORIGIN},
        {"X-XINGXV-Request": "1"},
        {**HEADERS, "X-XINGXV-Request": "0"},
        {**HEADERS, "Origin": "null"},
        {**HEADERS, "Origin": "https://testserver:8080"},
        {**HEADERS, "Origin": "http://testserver"},
        {**HEADERS, "Origin": "http://testserver:8081"},
        {**HEADERS, "Origin": "http://testserver.evil.invalid:8080"},
        {**HEADERS, "Origin": ORIGIN + "@evil.invalid"},
        {**HEADERS, "Sec-Fetch-Site": "cross-site"},
        [*HEADERS.items(), ("Origin", "http://evil.invalid")],
    ]:
        response = client.request(method, "/api/v1" + path, headers=headers)
        assert_error(response, 403, "csrf_failed")
    assert client.get("/api/v1/health").status_code == 200


def test_https_cookie_and_origin(client, monkeypatch):
    monkeypatch.setenv("XINGXV_COOKIE_SECURE", "1")
    assert_error(register(client, "alice"), 403, "csrf_failed")
    client.headers["Origin"] = "https://testserver:8080"
    response = register(client, "alice")
    assert response.status_code == 201
    assert "secure" in response.headers["set-cookie"].lower()


@pytest.mark.parametrize("action", ["login", "register"])
def test_rate_limit_by_source_before_validation(client, monkeypatch, action):
    monkeypatch.setattr(main, "_auth_limiter", main.AuthRateLimiter(limit=2, window=60))
    monkeypatch.setattr(auth_guards, "monotonic", lambda: 100.0)

    def attempt(ip, name="alice", route=action):
        return client.post("/api/v1/auth/" + route, json={"login_name": name},
                           headers={"X-Real-IP": ip, "X-Forwarded-For": name})

    assert attempt("::1").status_code == 422
    assert attempt("0:0:0:0:0:0:0:1", "bob").status_code == 422
    response = attempt("::1", "charlie")
    assert_error(response, 429, "rate_limited", retryable=True)
    assert response.headers["Retry-After"] == "60"
    assert attempt("192.0.2.1").status_code == 422
    other = "register" if action == "login" else "login"
    assert attempt("::1", route=other).status_code == 422
    monkeypatch.setattr(auth_guards, "monotonic", lambda: 160.0)
    assert attempt("::1").status_code == 422


def test_rate_limit_rejects_overflow_and_releases_expired_sources(monkeypatch):
    limiter = main.AuthRateLimiter(limit=1, capacity=1)
    monkeypatch.setattr(auth_guards, "monotonic", lambda: 5)
    assert limiter.retry_after("first", "login") == 0
    assert limiter.retry_after("next", "login") == 60
    assert limiter.retry_after("first", "login") == 60
    monkeypatch.setattr(auth_guards, "monotonic", lambda: 65)
    assert limiter.retry_after("next", "login") == 0


def test_storage_never_falls_back_to_memory(client, monkeypatch):
    monkeypatch.setattr(main, "_store", None)
    monkeypatch.delenv("XINGXV_AUTH_STORE", raising=False)
    monkeypatch.delenv("XINGXV_DATABASE_URL", raising=False)
    password_file = MagicMock()
    password_file.exists.return_value = False
    monkeypatch.setattr(main, "Path", lambda _: password_file)
    assert isinstance(main.get_store(), main.PostgresStore)
    assert_error(client.get("/api/v1/health"), 503, "not_ready", "health", True)
    response = client.post("/api/v1/auth/login", json={"login_name": "alice", "password": "Strong-pass-123"})
    assert_error(response, 503, "storage_unavailable", retryable=True)
    assert isinstance(main.get_store(), main.PostgresStore)
    password_file.read_text.assert_not_called()
    monkeypatch.setattr(main, "_store", None)
    monkeypatch.setenv("XINGXV_AUTH_STORE", "memroy")
    assert_error(client.get("/api/v1/health"), 503, "storage_unavailable", "health", True)


def test_sanitized_error_contract(client, monkeypatch):
    response = client.post("/api/v1/auth/login", json={"password": "never-echo"},
                           headers={"X-Request-ID": "test-id.1"})
    assert_error(response, 422, "invalid_request")
    assert response.json()["error"]["request_id"] == "test-id.1"
    assert "never-echo" not in response.text
    assert_error(client.get("/api/v1/missing"), 404, "not_found", "request")
    method_error = client.get("/api/v1/auth/login")
    assert_error(method_error, 405, "method_not_allowed")
    assert "POST" in method_error.headers["allow"]

    def fail(*args):
        raise main.psycopg.OperationalError("never-echo")

    monkeypatch.setattr(main.get_store(), "_insert_session", fail)
    response = register(client, "alice")
    assert_error(response, 503, "storage_unavailable", retryable=True)
    assert "never-echo" not in response.text
    assert main.get_store().find_user("alice") is None


def test_logout_and_expiry_deny_replay(client, monkeypatch):
    assert_error(client.post("/api/v1/auth/logout"), 401, "unauthenticated")
    assert register(client, "alice").status_code == 201
    token = client.cookies[main.SESSION_COOKIE]
    assert client.post("/api/v1/auth/logout").status_code == 204
    client.cookies.set(main.SESSION_COOKIE, token)
    assert_error(client.get("/api/v1/me"), 401, "unauthenticated")
    client.cookies.clear()
    assert register(client, "bob").status_code == 201
    later = main.utc_now() + main.SESSION_TTL + timedelta(seconds=1)
    monkeypatch.setattr(main, "utc_now", lambda: later)
    assert_error(client.get("/api/v1/model/config"), 401, "unauthenticated", "model")


def test_profile_and_password_isolation(client):
    assert register(client, "bob").status_code == 201
    bob = client.cookies[main.SESSION_COOKIE]
    assert register(client, "alice").status_code == 201
    first = client.cookies[main.SESSION_COOKIE]
    assert_error(client.patch("/api/v1/me", json={"login_name": "BOB"}), 409, "profile_update_unavailable")
    assert_error(client.patch("/api/v1/me", json={"user_id": "bob"}), 422, "invalid_request")
    changed = client.patch("/api/v1/me", json={"login_name": "NEW-ALICE"})
    assert changed.json()["user"]["login_name"] == "new-alice"
    second = client.post("/api/v1/auth/login", json={"login_name": "new-alice", "password": "Strong-pass-123"})
    assert second.status_code == 200
    second_token = client.cookies[main.SESSION_COOKIE]
    assert second_token != first
    for old, new, code in [
        ("wrong-password", "New-pass-456", "current_password_incorrect"),
        ("Strong-pass-123", "Strong-pass-123", "password_unchanged"),
    ]:
        response = client.post("/api/v1/me/password", json={"old_password": old, "new_password": new})
        assert_error(response, 400, code)
    assert client.post("/api/v1/me/password", json={
        "old_password": "Strong-pass-123", "new_password": "New-pass-456",
    }).status_code == 204
    for token in [first, second_token]:
        client.cookies.set(main.SESSION_COOKIE, token)
        assert_error(client.get("/api/v1/me"), 401, "unauthenticated")
    client.cookies.set(main.SESSION_COOKIE, bob)
    assert client.get("/api/v1/me").json()["user"]["login_name"] == "bob"
    old_login = client.post("/api/v1/auth/login", json={"login_name": "new-alice", "password": "Strong-pass-123"})
    assert_error(old_login, 401, "invalid_credentials")


@pytest.mark.parametrize("method,path,body,code", [
    ("create_session", "/auth/login", {"login_name": "alice", "password": "Strong-pass-123"}, "invalid_credentials"),
    ("change_password", "/me/password", {"old_password": "Strong-pass-123", "new_password": "Late-pass-789"},
     "unauthenticated"),
    ("rename", "/me", {"login_name": "late-update"}, "unauthenticated"),
])
def test_late_write_after_password_change_is_rejected(client, monkeypatch, method, path, body, code):
    assert register(client, "alice").status_code == 201
    token = client.cookies[main.SESSION_COOKIE]
    store = main.get_store()
    original = getattr(store, method)
    ready, release = Event(), Event()

    def paused(*args):
        ready.set()
        assert release.wait(timeout=10)
        return original(*args)

    monkeypatch.setattr(store, method, paused)
    with TestClient(main.app, base_url=ORIGIN, headers=HEADERS) as other, ThreadPoolExecutor(1) as pool:
        other.cookies.set(main.SESSION_COOKIE, token)
        send = other.patch if method == "rename" else other.post
        pending = pool.submit(send, "/api/v1" + path, json=body)
        try:
            assert ready.wait(timeout=10)
            monkeypatch.setattr(store, method, original)
            response = client.post("/api/v1/me/password", json={
                "old_password": "Strong-pass-123", "new_password": "Winner-pass-456",
            })
            assert response.status_code == 204
        finally:
            release.set()
        assert_error(pending.result(timeout=10), 401, code)

    assert store.session_user(main.digest_token(token)) is None
    assert len(store.sessions) == 1
    assert client.post("/api/v1/auth/login", json={
        "login_name": "alice", "password": "Winner-pass-456",
    }).status_code == 200


def test_postgres_revocation_failure_escapes_single_transaction(monkeypatch):
    # A mock verifies transaction scope only. Real locking/rollback needs PostgreSQL.
    monkeypatch.delenv("XINGXV_DATABASE_URL", raising=False)
    store = main.PostgresStore()
    db = MagicMock()
    db.__enter__.return_value = db
    connect = MagicMock(return_value=db)
    monkeypatch.setattr(store, "connect", connect)
    failure = main.psycopg.OperationalError("revocation failed")
    db.execute.side_effect = [MagicMock(), MagicMock(), MagicMock(), failure]
    user = main.User("uid", "alice", "previous-hash", main.utc_now())
    with pytest.raises(main.psycopg.OperationalError):
        store.change_password(main.SessionUser(user, "sid"), "updated-hash")
    connect.assert_called_once_with()
    assert db.__exit__.call_args.args[1] is failure
    assert "UPDATE users" in db.execute.call_args_list[2].args[0]
    assert "UPDATE sessions" in db.execute.call_args_list[3].args[0]
    db.commit.assert_not_called()


def test_model_errors_do_not_disclose_internal_details(client, monkeypatch, caplog):
    settings = MagicMock()
    monkeypatch.setattr(main, "ModelSettings", settings)
    assert_error(client.get("/api/v1/model/config"), 401, "unauthenticated", "model")
    settings.from_env.assert_not_called()
    assert register(client, "alice").status_code == 201
    for failure, code in [(ValueError, "invalid_model_config"), (RuntimeError, "internal_error")]:
        settings.from_env.side_effect = failure("never-echo")
        response = client.get("/api/v1/model/config")
        assert_error(response, 500, code, "model")
        assert "never-echo" not in response.text
        assert "never-echo" not in caplog.text


def test_credential_snapshot_rejected_after_rename_and_logout(client):
    assert register(client, "alice").status_code == 201
    store = main.get_store()
    token = client.cookies[main.SESSION_COOKIE]
    session = store.session_user(main.digest_token(token))
    assert client.patch("/api/v1/me", json={"login_name": "renamed"}).status_code == 200
    assert not store.create_session(session.user, main.digest_token("late-token"))
    assert client.post("/api/v1/auth/logout").status_code == 204
    with pytest.raises(main.ApiError) as exc:
        store.change_password(session, "unexpected-hash")
    assert exc.value.status_code == 401
    assert store.find_user("renamed").password_hash == session.user.password_hash
