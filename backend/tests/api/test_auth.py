import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parents[2]))
import main  # noqa: E402


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("XINGXV_AUTH_STORE", "memory")
    main._store = main.MemoryStore()
    return TestClient(main.app)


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
    assert client.get("/api/v1/model/config").json()["configured"] is False
    assert register(client, "alice").status_code == 201
    assert client.get("/api/v1/spaces").json()["items"] == [{"space_id": "campus"}]

