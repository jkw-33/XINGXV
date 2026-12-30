"""A reviewed lunch preference participates in the immutable M4 input."""
import psycopg
import pytest

from test_manual import URL, client, confirm, count, database, register, write
from app import workflow

pytestmark = pytest.mark.skipif(not URL, reason="requires disposable DATABASE_URL")

DAY = {
    "template": "campus-day", "day": "2026-12-30", "start": "north-gate",
    "earliest_start": 35400, "latest_end": 46800,
    "tasks": [
        {"task_id": "class", "kind": "fixed", "location_id": "main-teaching-building",
         "fixed_start": 36000, "fixed_end": 41400},
        {"task_id": "lunch", "kind": "required", "location_id": "canteen-2",
         "window_start": 41400, "duration_seconds": 1200},
    ],
}


def preference(api, *, place="canteen-1", scope=None):
    body = write(entity_key="lunch", memory_type="place_preference",
                 value={"place_id": place, "extra": "private preference"},
                 scope=scope or {}, source={"kind": "manual", "text": "private context"})
    pending = api.post("/api/v1/memory-candidates", json=body).json()["candidate"]
    result = api.post(f"/api/v1/memory-candidates/{pending['candidate_id']}/confirm",
                      json=write(content_sha256=pending["content_sha256"]))
    assert result.status_code == 200, result.text
    return result.json()["memory"]["memory_id"]


def test_erasure_during_calculation_cancels_unpublished_plan(client, monkeypatch):
    mid = preference(client)
    draft = client.post("/api/v1/drafts", json=write(memory_id=mid, content=DAY)).json()["draft"]
    run_plan = workflow.run_plan

    def erase_before_publish(*args, **kwargs):
        result = run_plan(*args, **kwargs)
        assert client.request("DELETE", "/api/v1/memories/" + mid, json=write()).status_code == 200
        return result

    monkeypatch.setattr(workflow, "run_plan", erase_before_publish)
    outcome = confirm(client, draft).json()
    assert outcome["status"] == "cancelled" and outcome["result"]["code"] == "memory_changed"
    assert count(draft) == 0


def test_replan_requires_active_source_and_keeps_history(client):
    mid = preference(client, scope={"day_type": "weekday"})
    body = write(memory_id=mid, content=DAY)
    draft = client.post("/api/v1/drafts", json=body).json()["draft"]
    assert client.post("/api/v1/drafts", json=body).json()["draft"] == draft
    assert draft["content"]["tasks"][1]["location_id"] == "canteen-1"
    assert draft["memory_impact"] == [{"memory_id": mid, "task_id": "lunch",
                                     "content_version": 1, "location_id": "canteen-1"}]
    assert "private" not in str(draft)
    operation = confirm(client, draft).json()
    base = "/api/v1/plans/" + operation["result"]["plan_id"]
    first = client.get(base + "/versions/1").json()
    assert first["route"][-1]["to_place"] == "canteen-1"
    assert first["memory_impact"][0]["source_status"] == "active"
    assert "private" not in str(first)
    assert client.request("DELETE", "/api/v1/memories/" + mid, json=write()).status_code == 200
    assert confirm(client, draft).json() == operation and count(draft) == 1
    history = client.get(base + "/versions/1").json()
    assert history["memory_impact"][0]["source_status"] == "deleted"
    assert history["route"] == first["route"] and "private" not in str(history)
    feedback = write(expected_version=1, current_time=41400, location_id="main-teaching-building",
                     completed=["class"])
    progress = client.post(base + "/progress", json=feedback).json()
    updated = client.post(base + "/replan", json=write(
        expected_version=1, progress_id=progress["progress_id"])).json()["draft"]
    assert confirm(client, updated).json()["error"]["code"] == "memory_changed"
    assert count(updated) == 0
    remaining = updated["content"]
    remaining["tasks"][0]["location_id"] = "canteen-2"
    manual = client.patch("/api/v1/drafts/" + draft["draft_id"], json=write(
        expected_version=updated["version"], memory_id=None, content=remaining)).json()["draft"]
    assert "memory_impact" not in manual
    assert confirm(client, manual).json()["result"]["plan_version"] == 2
    second = client.get(base + "/versions/2").json()
    assert second["memory_impact"] == [] and second["route"][-1]["to_place"] == "canteen-2"


@pytest.mark.parametrize("change", ["disable", "version", "value", "expired"])
def test_confirmation_checks_current_preference(client, change):
    mid = preference(client)
    draft = client.post("/api/v1/drafts", json=write(content=DAY)).json()["draft"]
    assert draft["content"]["tasks"][1]["location_id"] == "canteen-2"
    path = "/api/v1/drafts/" + draft["draft_id"]
    adopted = client.patch(path, json=write(expected_version=1, memory_id=mid)).json()["draft"]
    renamed = client.patch(path, json=write(expected_version=2, title="change")).json()["draft"]
    assert renamed["memory_impact"] == adopted["memory_impact"]
    if change == "disable":
        assert client.post(f"/api/v1/memories/{mid}/disable", json=write()).status_code == 200
    else:
        with psycopg.connect(URL) as db:
            if change == "version":
                db.execute("UPDATE memories SET content_version=2 WHERE memory_id=%s", (mid,))
            elif change == "value":
                db.execute("""UPDATE memories SET value='{"place_id":"canteen-3"}'
                              WHERE memory_id=%s""", (mid,))
            else:
                db.execute("UPDATE memories SET applicable_to='2026-12-30 11:29+08' WHERE memory_id=%s",
                           (mid,))
    response = confirm(client, renamed)
    assert response.status_code == 409 and response.json()["error"]["code"] == "memory_changed"
    assert count(renamed) == 0


def test_preference_scope_and_account_isolation(client):
    mid = preference(client, scope={"day_type": "weekend"})
    body = write(content=DAY, memory_id=mid)
    assert client.post("/api/v1/drafts", json=body).status_code == 409
    invalid = preference(client, place="north-gate")
    assert client.post("/api/v1/drafts", json=write(content=DAY, memory_id=invalid)).status_code == 409
    assert client.get("/api/v1/workspace").json()["draft"] is None
    client.cookies.clear()
    register(client)
    assert client.post("/api/v1/drafts", json=body).status_code == 404
