"""M6 structured memory candidates and account isolation."""
import os
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest

ROOT = Path(__file__).parents[3]
import sys
sys.path.insert(0, str(ROOT / "backend"))
import main

URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="requires disposable DATABASE_URL")
HEADERS = {"Origin": "http://testserver:8080", "X-XINGXV-Request": "1"}


@pytest.fixture(scope="module")
def database():
    with psycopg.connect(URL) as db:
        for path in sorted((ROOT / "backend/migrations").glob("*.sql")):
            db.execute(path.read_text(encoding="utf8"))


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.delenv("XINGXV_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("XINGXV_DATABASE_URL", os.getenv("M4_TEST_API_URL", URL))
    monkeypatch.setattr(main, "_auth_limiter", main.AuthRateLimiter())
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.setattr(main, "_store", main.PostgresStore())
    with TestClient(main.app, base_url="http://testserver:8080", headers=HEADERS) as api:
        response = api.post("/api/v1/auth/register", json={
            "login_name": "m6_" + uuid4().hex, "password": uuid4().hex,
        })
        assert response.status_code == 201
        yield api


def candidate(client, operation_id=None):
    body = {
        "operation_id": operation_id or str(uuid4()), "entity_key": "lunch",
        "memory_type": "place_preference", "scope": {"day_type": "weekday"},
        "value": {"place_id": "cafeteria-1"},
        "source": {"kind": "user_feedback", "evidence": "手动确认"},
    }
    response = client.post("/api/v1/memory-candidates", json=body)
    assert response.status_code == 201, response.text
    return body, response.json()["candidate"]


def test_candidate_confirm_is_idempotent_and_can_be_disabled(client):
    body, row = candidate(client)
    replay = client.post("/api/v1/memory-candidates", json=body)
    assert replay.status_code == 201 and replay.json()["candidate"]["candidate_id"] == row["candidate_id"]
    assert len(client.get("/api/v1/memory-candidates").json()["items"]) == 1

    decision = {"operation_id": str(uuid4())}
    accepted = client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/confirm", json=decision)
    assert accepted.status_code == 200
    memory = accepted.json()["memory"]
    assert memory["status"] == "active"
    replay_decision = client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/confirm", json=decision)
    assert replay_decision.json() == accepted.json()
    assert len(client.get("/api/v1/memories").json()["items"]) == 1

    disabled = client.post(f"/api/v1/memories/{memory['memory_id']}/disable", json={"operation_id": str(uuid4())})
    assert disabled.json()["memory"]["status"] == "inactive"
    assert client.get("/api/v1/memories").json()["items"] == []
    assert client.get("/api/v1/memories?status=inactive").json()["items"][0]["memory_id"] == memory["memory_id"]


def test_rejected_candidate_never_creates_memory_and_delete_is_tombstone(client):
    _, row = candidate(client)
    rejected = client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/reject", json={"operation_id": str(uuid4())})
    assert rejected.status_code == 200 and rejected.json()["memory"] is None
    assert client.get("/api/v1/memories?status=all").json()["items"] == []
    assert client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/confirm", json={"operation_id": str(uuid4())}).status_code == 409

    _, accepted_row = candidate(client)
    accepted = client.post(f"/api/v1/memory-candidates/{accepted_row['candidate_id']}/confirm", json={"operation_id": str(uuid4())}).json()["memory"]
    deleted = client.request("DELETE", f"/api/v1/memories/{accepted['memory_id']}", json={"operation_id": str(uuid4())})
    assert deleted.status_code == 200 and deleted.json()["memory"]["status"] == "deleted"
    assert client.get("/api/v1/memories").json()["items"] == []


def test_memory_resources_are_account_scoped(client):
    _, row = candidate(client)
    client.cookies.clear()
    other = client.post("/api/v1/auth/register", json={"login_name": "m6_" + uuid4().hex, "password": uuid4().hex})
    assert other.status_code == 201
    assert client.get("/api/v1/memory-candidates").json()["items"] == []
    assert client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/reject", json={"operation_id": str(uuid4())}).status_code == 404


class FakeEmbeddingGateway:
    class Settings:
        embedding_model = "Qwen/test"
        embedding_dimensions = 4096
        embedding_version = "v1"

    configured = True
    settings = Settings()

    def embed(self, texts):
        assert texts
        return [[0.001] * 4096 for _ in texts]


def test_embedding_and_semantic_search_are_account_scoped(client, monkeypatch):
    _, row = candidate(client)
    accepted = client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/confirm",
                           json={"operation_id": str(uuid4())}).json()["memory"]
    monkeypatch.setattr(main, "SiliconFlowGateway", FakeEmbeddingGateway)
    embedded = client.post(f"/api/v1/memories/{accepted['memory_id']}/embed",
                           json={"operation_id": str(uuid4())})
    assert embedded.status_code == 200, embedded.text
    assert embedded.json()["status"] == "embedded"
    result = client.get("/api/v1/memories/search?semantic=true&query=cafeteria")
    assert result.status_code == 200 and result.json()["vector_search"] == "available"
    assert result.json()["items"][0]["memory_id"] == accepted["memory_id"]
    client.cookies.clear()
    other = client.post("/api/v1/auth/register", json={"login_name": "m6_" + uuid4().hex,
                                                        "password": uuid4().hex})
    assert other.status_code == 201
    assert client.get("/api/v1/memories/search?semantic=true&query=cafeteria").json()["items"] == []


def test_semantic_search_returns_non_literal_match_and_isolates_model_version(client, monkeypatch):
    """A semantic hit must not depend on a shared lexical token or stale model rows."""
    _, row = candidate(client)
    accepted = client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/confirm",
                           json={"operation_id": str(uuid4())}).json()["memory"]
    monkeypatch.setattr(main, "SiliconFlowGateway", FakeEmbeddingGateway)
    embedded = client.post(f"/api/v1/memories/{accepted['memory_id']}/embed",
                           json={"operation_id": str(uuid4())})
    assert embedded.status_code == 200, embedded.text

    # This phrase is intentionally absent from the memory's entity, type and value.
    semantic = client.post("/api/v1/memories/search", json={
        "query": "午餐地点偏好", "semantic": True, "limit": 10,
    })
    assert semantic.status_code == 200, semantic.text
    assert semantic.json()["vector_search"] == "available"
    assert [item["memory_id"] for item in semantic.json()["items"]] == [accepted["memory_id"]]
    assert semantic.json()["items"][0]["lexical_match"] is False

    # A changed embedding model version must not reuse the v1 row.
    monkeypatch.setattr(FakeEmbeddingGateway.Settings, "embedding_version", "v2")
    isolated = client.post("/api/v1/memories/search", json={
        "query": "完全不同的语义", "semantic": True, "limit": 10,
    })
    assert isolated.status_code == 200, isolated.text
    assert isolated.json()["vector_search"] == "available"
    assert isolated.json()["items"] == []


def test_semantic_search_degrades_without_key(client, monkeypatch):
    monkeypatch.setattr(main, "SiliconFlowGateway", lambda: type("Gateway", (), {"configured": False})())
    response = client.get("/api/v1/memories/search?semantic=true&query=lunch")
    assert response.status_code == 200
    assert response.json()["vector_search"] == "not_configured"


@pytest.fixture
def memory_id(client):
    _, row = candidate(client)
    return client.post(f"/api/v1/memory-candidates/{row['candidate_id']}/confirm",
                       json={"operation_id": str(uuid4())}).json()["memory"]["memory_id"]


def assert_no_embedding(memory_id):
    with psycopg.connect(URL) as db:
        assert db.execute("SELECT 1 FROM memory_embeddings WHERE memory_id=%s", (memory_id,)).fetchone() is None


@pytest.mark.parametrize("failure", ["short", "zero", "nan", "provider"])
def test_invalid_embedding_is_rejected_without_publishing(client, memory_id, monkeypatch, failure):
    class BadEmbeddingGateway(FakeEmbeddingGateway):
        def embed(self, texts):
            if failure == "provider":
                raise main.ModelGatewayError("synthetic provider failure")
            if failure == "short":
                return [[1.0] * 10]
            return [[float("nan") if failure == "nan" else 0.0] * 4096]

    monkeypatch.setattr(main, "SiliconFlowGateway", BadEmbeddingGateway)
    operation_id = str(uuid4())
    path = f"/api/v1/memories/{memory_id}/embed"
    response = client.post(path, json={"operation_id": operation_id})
    assert response.status_code == 503
    expected = "embedding_unavailable" if failure == "provider" else "embedding_invalid"
    assert response.json()["error"]["code"] == expected
    retry = client.post(path, json={"operation_id": operation_id})
    assert retry.status_code == 409
    assert retry.json()["error"]["code"] == "operation_terminal"
    assert_no_embedding(memory_id)

    result = client.post("/api/v1/memories/search", json={"query": "cafeteria", "semantic": True})
    assert result.status_code == 200
    assert result.json()["vector_search"] == "unavailable"
    hit, = result.json()["items"]
    assert hit["memory_id"] == memory_id and hit["lexical_match"] and hit["similarity"] is None


@pytest.mark.parametrize("action,status", [
    ("cancel", "cancelled"), ("delete", "cancelled"), ("disable", "failed"), ("timeout", "timed_out"),
])
def test_late_embedding_is_discarded(client, memory_id, monkeypatch, action, status):
    path = f"/api/v1/memories/{memory_id}"
    operation_id = str(uuid4())
    operation = f"/api/v1/operations/{operation_id}"

    class DelayedGateway(FakeEmbeddingGateway):
        def embed(self, texts):
            assert client.get(operation).json()["status"] == "running"
            if action == "timeout":
                with psycopg.connect(URL) as db:
                    db.execute("""UPDATE operations SET started_at=now()-interval '2 minutes'
                                  WHERE operation_id=%s""", (operation_id,))
                return super().embed(texts)
            change = {"operation_id": str(uuid4())}
            if action == "cancel":
                response = client.post(operation + "/cancel", json=change)
            elif action == "delete":
                response = client.request("DELETE", path, json=change)
            else:
                response = client.post(path + "/disable", json=change)
            assert response.status_code == 200
            return super().embed(texts)

    monkeypatch.setattr(main, "SiliconFlowGateway", DelayedGateway)
    result = client.post(path + "/embed", json={"operation_id": operation_id})
    assert result.status_code == 409
    expected = "memory_changed" if action == "disable" else "operation_terminal"
    assert result.json()["error"]["code"] == expected
    assert client.get(operation).json()["status"] == status
    assert_no_embedding(memory_id)


@pytest.mark.parametrize("field", ["query", "entity_key", "space_id"])
def test_search_rejects_nul_before_provider_call(client, monkeypatch, field):
    monkeypatch.setattr(main, "SiliconFlowGateway", lambda: pytest.fail("Invalid input reached the gateway"))
    body = {"semantic": True, "query": "lunch", field: "invalid\x00input"}
    path = "/api/v1/memories/search"
    for response in (client.post(path, json=body), client.get(path, params=body)):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_request"
