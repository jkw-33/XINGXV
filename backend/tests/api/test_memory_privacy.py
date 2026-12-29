"""Account-scoped deletion, receipt redaction and explicit replacement."""
import os
from pathlib import Path
import sys
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest

ROOT = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "backend"))
import main

URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="requires disposable DATABASE_URL")
ORIGIN = "http://testserver:8080"
CANDIDATES = "/api/v1/memory-candidates"
MEMORIES = "/api/v1/memories"
OPERATIONS = "/api/v1/operations/"


def write(**fields):
    return {"operation_id": str(uuid4()), **fields}


def register(api):
    response = api.post("/api/v1/auth/register", json={
        "login_name": "privacy_" + uuid4().hex, "password": uuid4().hex})
    assert response.status_code == 201


@pytest.fixture(scope="module")
def database():
    with psycopg.connect(URL) as db:
        for path in sorted((ROOT / "backend/migrations").glob("*.sql")):
            db.execute(path.read_text(encoding="utf8"))


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("XINGXV_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("XINGXV_DATABASE_URL", os.getenv("M4_TEST_API_URL", URL))
    monkeypatch.setattr(main, "_store", main.PostgresStore())
    monkeypatch.setattr(main, "_auth_limiter", main.AuthRateLimiter())
    with TestClient(main.app, base_url=ORIGIN, headers={"Origin": ORIGIN, "X-XINGXV-Request": "1"}) as api:
        register(api)
        yield api


def propose(client, value, **changes):
    payload = write(entity_key="lunch", memory_type="place_preference",
                    value={"place_id": value}, source={"kind": "manual"})
    payload.update(changes)
    response = client.post(CANDIDATES, json=payload)
    assert response.status_code == 201, response.text
    return payload, response.json()["candidate"]


def test_delete_clears_candidate_vectors_and_nested_receipts(client):
    marker = uuid4().hex
    body, candidate = propose(client, marker, entity_key=marker, memory_type=marker,
                              source={"evidence": marker}, scope={"where": marker})
    decision = write(content_sha256=candidate["content_sha256"])
    confirm = CANDIDATES + "/" + candidate["candidate_id"] + "/confirm"
    memory = client.post(confirm, json=decision).json()["memory"]
    mid = memory["memory_id"]
    url = MEMORIES + "/" + mid
    with psycopg.connect(URL) as db:
        db.execute("""INSERT INTO memory_embeddings
            (memory_id,user_id,content_version,provider,model,dimensions,embedding)
            SELECT memory_id,user_id,content_version,'siliconflow','test',4096,
                   array_fill(1::real,ARRAY[4096])::vector FROM memories WHERE memory_id=%s""", (mid,))

    wrapped, nested, disable, delete = [write() for _ in range(4)]
    for target, request in ((body, wrapped), (wrapped, nested)):
        response = client.post(OPERATIONS + target["operation_id"] + "/cancel", json=request)
        assert response.status_code == 200
    assert client.post(url + "/disable", json=disable).status_code == 200
    result = client.request("DELETE", url, json=delete)
    assert result.status_code == 200 and result.json()["memory"]["status"] == "deleted"
    assert client.request("DELETE", url, json=delete).json() == result.json()
    assert client.get(CANDIDATES + "?status=all").json()["items"] == []
    assert marker not in client.get(MEMORIES + "?status=all").text
    for request in (body, wrapped, nested, decision, disable, delete):
        receipt = client.get(OPERATIONS + request["operation_id"])
        assert receipt.status_code == 200 and marker not in receipt.text
    assert marker not in client.post(confirm, json=decision).text
    assert marker not in client.post(CANDIDATES, json=body).text
    assert client.get(CANDIDATES).json()["items"] == []
    with psycopg.connect(URL) as db:
        for table in ("memory_candidates", "memory_embeddings", "memory_confirmations"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE memory_id=%s", (mid,)).fetchone()


def test_explicit_replacement_and_stale_decisions(client):
    _, first = propose(client, "canteen-1")
    url = CANDIDATES + "/" + first["candidate_id"] + "/confirm"
    original = client.post(url, json=write()).json()["memory"]
    _, second = propose(client, "canteen-2")
    url = CANDIDATES + "/" + second["candidate_id"] + "/confirm"
    conflict = client.post(url, json=write())
    assert conflict.status_code == 409
    assert conflict.json()["error"]["existing"] == original
    decision = write(replace_memory_id=original["memory_id"], expected_version=1,
                     content_sha256=second["content_sha256"])
    for guard in ({"replace_memory_id": str(uuid4())}, {"expected_version": 2},
                  {"content_sha256": first["content_sha256"]}):
        assert client.post(url, json={**decision, **guard}).status_code == 409
    assert client.get(MEMORIES).json()["items"] == [original]
    updated = client.post(url, json=decision).json()["memory"]
    assert updated["value"]["place_id"] == "canteen-2"
    assert client.get(MEMORIES).json()["items"] == [updated]
    assert client.get(MEMORIES + "?status=inactive").json()["items"][0]["memory_id"] == original["memory_id"]
    assert client.post(url, json=decision).json()["memory"] == updated
    assert client.post(url, json={**decision, "expected_version": 3}).status_code == 409
    assert client.request("DELETE", MEMORIES + "/" + updated["memory_id"],
                          json=write(expected_version=2)).status_code == 409
    assert client.get(MEMORIES).json()["items"] == [updated]


def test_delete_account_isolation_and_invalid_space(client):
    payload, candidate = propose(client, "canteen-1")
    url = CANDIDATES + "/" + candidate["candidate_id"] + "/confirm"
    original = client.post(url, json=write()).json()["memory"]
    client.cookies.clear()
    register(client)
    assert client.request("DELETE", MEMORIES + "/" + original["memory_id"], json=write()).status_code == 404
    assert client.post(CANDIDATES, json={**payload, "space_id": uuid4().hex}).status_code == 422
    # The two accounts deliberately use the same operation ID.
    duplicate = client.post(CANDIDATES, json=payload).json()["candidate"]
    path = CANDIDATES + "/" + duplicate["candidate_id"] + "/confirm"
    own = client.post(path, json=write()).json()["memory"]
    assert client.request("DELETE", MEMORIES + "/" + own["memory_id"], json=write()).status_code == 200
    with psycopg.connect(URL) as db:
        rows = db.execute("SELECT result FROM operations WHERE operation_id=%s", (payload["operation_id"],)).fetchall()
        assert len(rows) == 2 and ({"candidate": candidate},) in rows
