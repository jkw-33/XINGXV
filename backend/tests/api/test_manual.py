"""M4 HTTP and concurrency checks against a disposable PostgreSQL/pgvector database."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from threading import Event
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest

ROOT = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "backend"))
import main
from app import campus, workflow

URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="requires disposable DATABASE_URL")
ORIGIN = "http://testserver:8080"
HEADERS = {"Origin": ORIGIN, "X-XINGXV-Request": "1"}
CONTENT = {"day": "2026-12-30", "start": "north-gate", "earliest_start": 28800,
           "destination": "main-teaching-building"}


def write(**values):
    return {"operation_id": str(uuid4()), **values}


def register(client):
    r = client.post("/api/v1/auth/register", json={"login_name": "m4_" + uuid4().hex, "password": uuid4().hex})
    assert r.status_code == 201
    return r.json()["user"]["user_id"]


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
        register(api)
        yield api


def create(api, content=CONTENT):
    body = write(content=content)
    r = api.post("/api/v1/drafts", json=body)
    assert r.status_code == 201, r.text
    assert api.post("/api/v1/drafts", json=body).json() == r.json()
    return r.json()["draft"]


def confirmation(d):
    return write(expected_version=d["version"], snapshot_id=d["snapshot_id"],
                 input_digest=d["input_digest"], confirmed=True)


def confirm(api, draft, body=None):
    return api.post(f"/api/v1/drafts/{draft['draft_id']}/confirm-and-plan", json=body or confirmation(draft))


def count(d):
    with psycopg.connect(URL) as db:
        return db.execute("SELECT count(*) FROM plan_versions WHERE draft_version_id=%s",
                          (d["draft_version_id"],)).fetchone()[0]


def test_no_model_edit_progress_replan_and_history(client):
    assert not client.get("/api/v1/model/config").json()["configured"]
    incomplete = create(client, {})
    assert confirm(client, incomplete).json()["error"]["code"] == "missing_fields"
    path = "/api/v1/drafts/" + incomplete["draft_id"]
    tasks = [{"task_id": "visit", "kind": "required", "duration_seconds": 60,
              "location_id": "main-teaching-building"}]
    body = write(content={**CONTENT, "tasks": tasks, "destination": "parcel-station"}, expected_version=1)
    draft = client.patch(path, json=body).json()["draft"]
    assert draft["version"] == 2 and count(draft) == 0
    assert client.patch(path, json=body).json()["draft"] == draft
    assert confirm(client, incomplete).json()["error"]["current_version"] == 2
    request = confirmation(draft)
    result = confirm(client, draft, request).json()
    assert result["status"] == "completed", result
    pid = result["result"]["plan_id"]
    base = "/api/v1/plans/" + pid
    old = client.get(base + "/versions/1").json()
    assert (old["route"][0]["distance_mm"], old["route"][0]["duration_seconds"]) == (200000, 120)
    feedback = write(expected_version=1, current_time=29000, location_id="main-teaching-building",
                     completed=["visit"], walk_seconds=130)
    progress = client.post(base + "/progress", json=feedback).json()
    assert client.post(base + "/progress", json=feedback).json() == progress
    assert client.post(base + "/progress", json={**feedback, **write()}).status_code == 422
    replan = write(expected_version=1, progress_id=progress["progress_id"])
    updated = client.post(base + "/replan", json=replan).json()["draft"]
    assert updated["progress"]["completed"] == ["visit"]
    assert updated["content"]["tasks"] == [] and updated["content"]["earliest_start"] == 29000
    assert client.get(base + "/versions/2").status_code == 404
    assert confirm(client, draft, request).json() == result
    second = confirm(client, updated).json()["result"]
    assert second["plan_id"] == pid and second["plan_version"] == 2
    assert client.get(base + "/versions/2").json()["route"][0]["from_place"] == "main-teaching-building"
    assert [v["version"] for v in client.get(base + "/versions").json()["items"]] == [1, 2]
    assert client.post(base + "/cancel", json=write(expected_version=2)).status_code == 200
    assert client.get(base + "/versions/1").json() == old


def test_draft_archive_restore_is_idempotent_and_account_scoped(client):
    draft = create(client)
    path = "/api/v1/drafts/" + draft["draft_id"]
    archive = write()
    archived = client.request("DELETE", path, json=archive)
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert client.request("DELETE", path, json=archive).json() == archived.json()
    assert client.get(path).json()["draft"]["status"] == "archived"

    restore_body = write(archive_operation_id=archive["operation_id"])
    restored = client.post(path + "/restore", json=restore_body)
    assert restored.status_code == 200
    assert restored.json() == {"draft_id": draft["draft_id"], "status": "editing", "restored": True}
    replay = client.post(path + "/restore", json=restore_body)
    assert replay.status_code == 200 and replay.json() == restored.json()


@pytest.mark.parametrize("cancel", [False, True])
def test_concurrent_confirmation_and_late_result(client, monkeypatch, cancel):
    draft = create(client)
    first, other = confirmation(draft), confirmation(draft)
    entered, release = Event(), Event()
    calculate = workflow.run_plan

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return calculate(*args, **kwargs)

    monkeypatch.setattr(workflow, "run_plan", pause)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(confirm, client, draft, first)
        try:
            assert entered.wait(5)
            for body in (first, other):
                running = confirm(client, draft, body).json()
                assert running == {"operation_id": first["operation_id"], "status": "running", "result": None}
            assert count(draft) == 0
            if cancel:
                url = "/api/v1/operations/" + other["operation_id"] + "/cancel"
                assert client.post(url, json=write()).json()["status"] == "cancelled"
        finally:
            release.set()
        result = future.result().json()
    assert result["status"] == ("cancelled" if cancel else "completed")
    assert count(draft) == int(not cancel)
    for body in (first, other):
        assert confirm(client, draft, body).json() == result
        assert client.get("/api/v1/operations/" + body["operation_id"]).json() == result
    conflict = confirm(client, draft, {**other, "confirmed": False})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
    if not cancel:
        assert confirm(client, draft).json() == result


def test_failed_operation_is_terminal_new_id_retries(client, monkeypatch):
    draft = create(client)
    body = confirmation(draft)

    def fail(*args, **kwargs):
        raise RuntimeError("private detail")

    with monkeypatch.context() as patch:
        patch.setattr(workflow, "run_plan", fail)
        failed = confirm(client, draft, body).json()
    assert failed["status"] == "failed" and "private detail" not in str(failed)
    assert count(draft) == 0 and confirm(client, draft, body).json() == failed
    assert confirm(client, draft).json()["status"] == "completed"
    assert count(draft) == 1 and confirm(client, draft, body).json() == failed


def test_owner_only_and_request_id(client):
    draft = create(client)
    request = confirmation(draft)
    op = confirm(client, draft, request).json()
    base = "/api/v1/plans/" + op["result"]["plan_id"]
    path = "/api/v1/drafts/" + draft["draft_id"]
    client.cookies.clear()
    assert client.get(path).status_code == 401
    register(client)
    for url in (path, base + "/versions", base + "/versions/1", "/api/v1/operations/" + op["operation_id"]):
        r = client.get(url, headers={"X-Request-ID": "other.account"})
        assert r.status_code == 404 and r.json()["error"]["request_id"] == "other.account"
    assert client.patch(path, json=write(expected_version=1, title="other")).status_code == 404
    assert confirm(client, draft, request).status_code == 404
    assert client.post(base + "/progress", json=write(expected_version=1, current_time=30000,
                                                      location_id="north-gate")).status_code == 404
    assert client.post(base + "/replan", json=write(expected_version=1, progress_id=str(uuid4()))).status_code == 404
    assert client.post("/api/v1/drafts", json=write(operation_id=request["operation_id"])).status_code == 201
    assert count(draft) == 1


def test_expired_confirmation_and_proven_conflict(client):
    draft = create(client, {**CONTENT, "latest_end": 28801})
    for change in ({"confirmed": False}, {"input_digest": "stale"}, {"snapshot_id": str(uuid4())}):
        response = confirm(client, draft, {**confirmation(draft), **change})
        assert response.status_code == (422 if "confirmed" in change else 409)
    assert count(draft) == 0
    op = confirm(client, draft).json()
    pid = op["result"]["plan_id"]
    old = client.get(f"/api/v1/plans/{pid}/versions/1").json()
    assert old["status"] == "infeasible" and old["unsat_reason"]["reasons"] and not old["route"]


@pytest.mark.parametrize("change", ["snapshot", "edit", "timeout"])
def test_running_confirmation_rechecks_source(client, monkeypatch, change):
    draft = create(client)
    body = confirmation(draft)
    calculate = workflow.run_plan

    def during_calculation(data, frozen, **kwargs):
        if change == "edit":
            assert client.patch("/api/v1/drafts/" + draft["draft_id"],
                                json=write(expected_version=1, title="edited")).status_code == 200
        elif change == "timeout":
            with psycopg.connect(URL) as db:
                db.execute("""UPDATE operations SET started_at=now()-interval '2 minutes'
                              WHERE operation_id=%s""", (body["operation_id"],))
        else:
            raw = json.loads((ROOT / "spaces/campus/m2_snapshot.json").read_text(encoding="utf8"))
            raw["snapshot_id"] = str(uuid4())
            for edge in raw["edges"]:
                edge["snapshot_id"] = raw["snapshot_id"]
            with psycopg.connect(URL) as db:
                campus.publish(db, raw, campus.digest(raw))
        return calculate(data, frozen, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(workflow, "run_plan", during_calculation)
            result = confirm(client, draft, body).json()
        if change == "snapshot":
            pid = result["result"]["plan_id"]
            assert client.get("/api/v1/spaces/campus").json()["snapshot_id"] != draft["snapshot_id"]
            assert client.get(f"/api/v1/plans/{pid}/versions/1").json()["snapshot_id"] == draft["snapshot_id"]
        else:
            assert count(draft) == 0
            assert result["status"] == ("timed_out" if change == "timeout" else "cancelled")
            assert confirm(client, draft, body).json() == result
            if change == "timeout":
                assert confirm(client, draft).json()["status"] == "completed"
    finally:
        if change == "snapshot":
            with psycopg.connect(URL) as db:
                campus.activate(db, draft["snapshot_id"])


@pytest.mark.parametrize("outcome,status", [("data_gap", "failed"), ("timed_out", "timed_out"),
                                             ("cancelled", "cancelled")])
def test_non_results_do_not_publish(client, monkeypatch, outcome, status):
    draft = create(client)
    body = confirmation(draft)
    monkeypatch.setattr(workflow, "run_plan", lambda *_, **kw: {"status": outcome})
    result = confirm(client, draft, body).json()
    assert result["status"] == status and count(draft) == 0
    assert confirm(client, draft, body).json() == result


def test_write_failure_rolls_back_whole_plan(client, monkeypatch):
    draft = create(client)
    request = confirmation(draft)
    original = workflow.publish

    def abort(db, *args):
        original(db, *args)
        db.execute("SELECT 1/0")

    with monkeypatch.context() as patch:
        patch.setattr(workflow, "publish", abort)
        failed = confirm(client, draft, request).json()
    assert failed["status"] == "failed" and failed["result"]["code"] == "plan_write_failed"
    with psycopg.connect(URL) as db:
        assert not db.execute("SELECT 1 FROM plans WHERE draft_id=%s", (draft["draft_id"],)).fetchone()
    assert confirm(client, draft, request).json() == failed
    assert confirm(client, draft).json()["result"]["plan_version"] == 1
    assert count(draft) == 1

def test_workspace_latest_owned_template_and_account_guard(client):
    empty = {"draft": None, "plan": None, "feedback": None}
    assert client.get("/api/v1/workspace").json() == empty
    user = client.get("/api/v1/me").json()["user"]["user_id"]
    draft = create(client, {**CONTENT, "template": "campus-day"})
    assert client.get("/api/v1/workspace").json()["draft"] == draft
    result = confirm(client, draft).json()["result"]
    create(client)
    stored = client.get("/api/v1/workspace").json()
    assert stored["plan"]["plan_id"] == result["plan_id"]
    assert stored["draft"]["status"] == "confirmed"
    client.cookies.clear()
    register(client)
    assert client.get("/api/v1/workspace").json() == empty
    stale = client.post("/api/v1/drafts", headers={"X-XINGXV-Account": user},
                        json=write(content=CONTENT))
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "account_changed"
