"""M5 deterministic intent proposals against disposable PostgreSQL."""
import json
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
from app import campus
from app.intent import _sanitize_model
from model_gateway import ModelResponseError

URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="requires disposable DATABASE_URL")
ORIGIN = "http://testserver:8080"
HEADERS = {"Origin": ORIGIN, "X-XINGXV-Request": "1"}


@pytest.fixture(scope="module")
def database():
    with psycopg.connect(URL) as db:
        for path in sorted((ROOT / "backend/migrations").glob("*.sql")):
            db.execute(path.read_text(encoding="utf8"))
        raw = json.loads((ROOT / "spaces/campus/m2_snapshot.json").read_text(encoding="utf8"))
        campus.publish(db, raw, campus.digest(raw))


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("XINGXV_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("XINGXV_DATABASE_URL", os.getenv("M4_TEST_API_URL", URL))
    monkeypatch.setattr(main, "_auth_limiter", main.AuthRateLimiter())
    monkeypatch.setattr(main, "_store", main.PostgresStore())
    with TestClient(main.app, base_url=ORIGIN, headers=HEADERS) as api:
        response = api.post("/api/v1/auth/register", json={"login_name": "m5_" + uuid4().hex,
                                                           "password": uuid4().hex})
        assert response.status_code == 201
        yield api


def test_intent_is_deterministic_and_requires_review(client):
    response = client.post("/api/v1/intent", json={"message": "09:30 从北门出发去主教学楼上课，午饭去食堂"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["intent"]["mode"] == "deterministic"
    assert body["requires_confirmation"] is True
    assert body["missing_fields"] == ["location"]
    ids = {item["location_id"] for item in body["entities"][0]["candidates"]}
    assert {"canteen-1", "canteen-2", "canteen-3"}.issubset(ids)
    assert body["proposals"][0]["path"] == "content.start"


def test_intent_draft_version_and_account_isolation(client):
    draft = client.post("/api/v1/drafts", json={
        "operation_id": str(uuid4()), "content": {"day": "2026-12-30", "start": "north-gate",
        "earliest_start": 28800, "destination": "main-teaching-building"},
    }).json()["draft"]
    conflict = client.post("/api/v1/intent", json={"message": "去主教学楼", "draft_id": draft["draft_id"],
                                                   "draft_version": 2})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "version_conflict"
    ok = client.post("/api/v1/intent", json={"message": "去主教学楼", "draft_id": draft["draft_id"],
                                             "draft_version": 1})
    assert ok.status_code == 200 and ok.json()["draft"]["version"] == 1


def test_model_mode_is_explicit_and_uses_reviewable_mock(client, monkeypatch):
    calls = []

    def fake(message, locations, draft):
        calls.append((message, len(locations), draft))
        return {"intent": {"name": "clarify", "mode": "model", "confidence": "medium"},
                "entities": [], "proposals": [], "evidence": [{"source": "model"}],
                "missing_fields": ["location"], "requires_confirmation": False}

    monkeypatch.setattr(main, "model_propose", fake)
    response = client.post("/api/v1/intent", json={"message": "帮我安排午饭", "use_model": True})
    assert response.status_code == 200
    assert response.json()["intent"]["mode"] == "model"
    assert calls and calls[0][1] == 17 and calls[0][2] is None


def test_model_mode_requires_key_when_not_configured(client):
    response = client.post("/api/v1/intent", json={"message": "午饭", "use_model": True})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "model_not_configured"


def test_model_mode_maps_provider_failure_and_rejects_unknown_locations(client, monkeypatch):
    def unavailable(*args, **kwargs):
        raise ModelResponseError("private provider detail")

    monkeypatch.setattr(main, "model_propose", unavailable)
    response = client.post("/api/v1/intent", json={"message": "午饭", "use_model": True})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "model_unavailable"
    with pytest.raises(ModelResponseError):
        _sanitize_model({"intent": {"name": "clarify"}, "entities": [{"candidates": [{"location_id": "nope"}]}],
                        "proposals": [], "evidence": [], "missing_fields": [], "requires_confirmation": False},
                       [{"location_id": "north-gate", "name": "北门", "aliases": []}])
