"""M5 parser tests and proposal API checks against disposable PostgreSQL."""
from datetime import date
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
from app import campus, intent
from app.intent import _sanitize_model, model_propose, propose
from model_gateway import ModelResponseError

URL = os.getenv("DATABASE_URL")
ORIGIN = "http://testserver:8080"
HEADERS = {"Origin": ORIGIN, "X-XINGXV-Request": "1"}


@pytest.fixture(scope="module")
def database():
    if not URL:
        pytest.skip("requires disposable DATABASE_URL")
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
    client.cookies.clear()
    assert client.post("/api/v1/auth/register", json={"login_name": "m5_" + uuid4().hex,
                                                      "password": uuid4().hex}).status_code == 201
    rejected = client.post("/api/v1/intent", json={"message": "午饭", "draft_id": draft["draft_id"],
                                                   "draft_version": 1, "use_model": True})
    assert rejected.status_code == 404


def test_model_mode_is_explicit_and_uses_reviewable_mock(client, monkeypatch):
    calls = []

    def fake(message, locations, draft):
        calls.append((message, len(locations), draft))
        return {"intent": {"name": "clarify", "mode": "model", "confidence": "medium"},
                "entities": [], "proposals": [], "evidence": [{"source": "model"}],
                "missing_fields": ["location"], "requires_confirmation": False}

    monkeypatch.setattr(main, "model_propose", fake)
    assert client.post("/api/v1/intent", json={"message": "去二食堂"}).status_code == 200
    for bad in ({"message": " "}, {"message": "取件", "use_model": 1},
                {"message": "取件", "draft_version": 1}):
        assert client.post("/api/v1/intent", json=bad).status_code == 422
    assert not calls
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


@pytest.fixture(scope="module")
def places():
    return json.loads((ROOT / "spaces/campus/m2_snapshot.json").read_text(encoding="utf8"))["locations"]


def test_multiple_edits_are_targeted_and_preserve_lunch_duration(places):
    content = {"day": "2027-01-01", "start": "north-gate", "earliest_start": 35000, "tasks": [
        {"task_id": "lunch", "location_id": "canteen-3", "duration_seconds": 2700},
        {"task_id": "parcel", "location_id": "parcel-station"}]}
    result = propose("别取快递了，把午饭改到二食堂", places, {"content": content})
    meal, parcel = result["proposals"]
    assert not result["missing_fields"] and result["requires_confirmation"]
    assert meal["value"]["location_id"] == "canteen-2" and meal["value"]["duration_seconds"] == 2700
    assert parcel["action"] == "remove_task" and parcel["value"] == "parcel"
    assert content["tasks"][0]["location_id"] == "canteen-3"
    assert [c["name"] for c in result["entities"][0]["candidates"]] == ["二食堂"]


def test_ambiguous_meal_and_relative_day(places, monkeypatch):
    monkeypatch.setattr(intent, "_today", lambda: date(2026, 12, 31))
    result = propose("明天十点去主教上课，十一点半下课，午饭后顺路取快递", places)
    assert result["proposals"][0]["value"] == "2027-01-01"
    assert result["proposals"][1]["value"]["task_id"] == "parcel"
    assert set(result["missing_fields"]) == {"start", "earliest_start", "location", "max_detour_seconds"}
    assert not any(p["path"] == "content.earliest_start" for p in result["proposals"])


def test_starts_and_canteens_are_resolved_independently(places):
    result = propose("09:55 从北校门出发，10:00上课，午饭去第二食堂，取消取件", places)
    start, time, lunch, parcel = result["proposals"]
    assert start["value"] == "north-gate" and time["value"] == 35700
    assert lunch["value"]["location_id"] == "canteen-2"
    assert parcel["action"] == "remove_task" and not result["missing_fields"]
    for message in ("从北门出发，10:00上课", "从北门出发10:00上课", "从北门出发，11:30吃午饭"):
        body = propose(message, places)
        assert "earliest_start" in body["missing_fields"]
        assert all(p["path"] != "content.earliest_start" for p in body["proposals"])


@pytest.fixture
def reply():
    return {"intent": {"name": "edit_draft"}, "entities": [], "proposals": [],
            "evidence": [], "missing_fields": [], "requires_confirmation": False}


@pytest.mark.parametrize("field,bad", [
    ("intent", {"name": []}),
    ("entities", [{"type": "location", "candidates": None}]),
    ("entities", [{"type": "location", "candidates": [{"location_id": "north-gate", "tool": "x"}]}]),
    ("proposals", [{"action": "set", "path": "content.start", "value": "unknown-place"}]),
    ("proposals", [{"action": "set", "path": "content.earliest_start", "value": True}]),
    ("proposals", [{"action": "set", "path": "content.day", "value": "2026-02-30"}]),
    ("proposals", [{"action": "set", "path": "content.tasks", "value": "parcel"}]),
    ("proposals", [{"action": "remove_task", "path": "content.tasks", "value": "class"}]),
    ("proposals", [{"action": "add_task", "path": "content.tasks", "value": {**intent._parcel(), "confirmed": True}}]),
    ("proposals", [{"action": "add_task", "path": "content.tasks", "value": intent._meal("north-gate", 1800)}]),
    ("evidence", [{"source": "model", "execute": True}]),
    ("missing_fields", [{"target": "draft.confirm"}]),
])
def test_nested_model_fields_are_validated(places, reply, field, bad):
    with pytest.raises(ModelResponseError):
        _sanitize_model({**reply, field: bad}, places)


def test_model_proposal_uses_minimal_draft_and_forces_review(places, reply):
    reply["proposals"] = [{"action": "add_task", "path": "content.tasks", "value": intent._parcel()}]
    draft = {"title": "private-note", "content": {"day": "2027-01-02", "tasks": [
        {"task_id": "lunch", "title": "private-title"}, {"task_id": "private-task"}]}}

    class Gateway:
        def chat(self, messages):
            assert "private-" not in json.dumps(messages)
            return json.dumps(reply)

    result = model_propose("取件", places, draft, Gateway())
    assert result["requires_confirmation"] and result["proposals"][0]["value"] == intent._parcel()


@pytest.mark.parametrize("raw", ["not-json", '{"a":1,"a":2}', "[" * 2000, None])
def test_bad_gateway_payload_is_a_controlled_error(places, raw):
    class Gateway:
        def chat(self, messages):
            return raw

    with pytest.raises(ModelResponseError):
        model_propose("取件", places, gateway=Gateway())
