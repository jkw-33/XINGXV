"""Exercise the no-key workflow on isolated Compose ports with synthetic accounts."""
import argparse
import secrets
from uuid import uuid4

import httpx


def browser(port: int) -> httpx.Client:
    origin = f"http://127.0.0.1:{port}"
    return httpx.Client(base_url=origin + "/api/v1/", trust_env=False, timeout=15,
                        headers={"Origin": origin, "X-XINGXV-Request": "1"})


def credentials():
    return {"login_name": "manual-" + secrets.token_hex(8), "password": secrets.token_urlsafe(24)}


def expect(response, status=200):
    if response.status_code != status:
        raise AssertionError(f"{response.request.method} {response.request.url.path} "
                             f"returned {response.status_code}, expected {status}")
    return response.json()


def register(client, data):
    uid = expect(client.post("auth/register", json=data), 201)["user"]["user_id"]
    client.headers["X-XINGXV-Account"] = uid
    if expect(client.get("model/config"))["configured"] is not False:
        raise RuntimeError("Run only on a disposable deployment without a model key")
    return uid


def write(**fields):
    return {"operation_id": str(uuid4()), **fields}


def confirm(client, draft, expected):
    path = f"drafts/{draft['draft_id']}/confirm-and-plan"
    body = write(expected_version=draft["version"], snapshot_id=draft["snapshot_id"],
                 input_digest=draft["input_digest"], confirmed=True)
    operation = expect(client.post(path, json=body), 202)
    assert operation["status"] == "completed"
    assert operation["result"]["status"] == expected
    assert expect(client.post(path, json=body), 202) == operation
    return operation


def check(port: int, other_port: int | None = None):
    data = credentials()
    classroom = "main-teaching-building"
    with browser(port) as alice, browser(port) as bob:
        uid = register(alice, data)
        content = {
            "template": "campus-day", "day": "2026-12-30", "start": "north-gate",
            "earliest_start": 9 * 3600 + 59 * 60, "latest_end": 13 * 3600,
            "tasks": [
                {"task_id": "class", "title": "上课", "kind": "fixed", "location_id": classroom,
                 "fixed_start": 36000, "fixed_end": 41400},
                {"task_id": "lunch", "title": "午饭", "kind": "required", "location_id": "canteen-2",
                 "window_start": 41400, "duration_seconds": 1800},
            ],
        }
        draft = expect(alice.post("drafts", json=write(content=content)), 201)["draft"]
        path = "drafts/" + draft["draft_id"]
        message = {"message": "从北门出发，午饭去二食堂", "draft_id": draft["draft_id"],
                   "draft_version": draft["version"]}
        failed = expect(alice.post("intent", json={**message, "use_model": True}), 503)
        assert failed["error"]["code"] == "model_not_configured"
        assert expect(alice.post("intent", json=message))["intent"]["mode"] == "deterministic"
        assert expect(alice.get(path))["draft"] == draft
        assert expect(alice.get("workspace"))["plan"] is None

        conflict = confirm(alice, draft, "infeasible")
        pid = conflict["result"]["plan_id"]
        plan = "plans/" + pid
        history = plan + "/versions"
        first = expect(alice.get(history + "/1"))
        assert first["unsat_reason"]["reasons"] and not first["route"]
        changed = write(expected_version=draft["version"], content={**content, "earliest_start": 35880})
        corrected = expect(alice.patch(path, json=changed))["draft"]
        expect(alice.get(history + "/2"), 404)
        active = confirm(alice, corrected, "feasible")
        assert active["result"]["plan_id"] == pid and active["result"]["plan_version"] == 2
        second = expect(alice.get(history + "/2"))
        leg = second["route"][0]
        assert (leg["from_place"], leg["to_place"]) == ("north-gate", classroom)
        assert (leg["distance_mm"], leg["duration_seconds"], leg["end"]) == (200000, 120, 36000)

        feedback = write(expected_version=2, completed=["class"], current_time=41400,
                         location_id=classroom, walk_seconds=120)
        progress = expect(alice.post(plan + "/progress", json=feedback), 201)
        request = write(expected_version=2, progress_id=progress["progress_id"])
        updated = expect(alice.post(plan + "/replan", json=request), 202)["draft"]
        assert updated["progress"]["completed"] == ["class"]
        assert [task["task_id"] for task in updated["content"]["tasks"]] == ["lunch"]
        expect(alice.get(history + "/3"), 404)
        final = confirm(alice, updated, "feasible")
        assert final["result"]["plan_id"] == pid and final["result"]["plan_version"] == 3
        assert expect(alice.get(history + "/3"))["route"][0]["from_place"] == classroom
        assert expect(alice.get(history + "/1")) == first
        assert expect(alice.get(history + "/2")) == second
        assert [v["version"] for v in expect(alice.get("workspace"))["plan"]["items"]] == [1, 2, 3]

        def isolated(client):
            assert expect(client.get("workspace")) == {"draft": None, "plan": None, "feedback": None}
            for resource in (path, history, history + "/2", "operations/" + active["operation_id"]):
                expect(client.get(resource), 404)

        register(bob, credentials())
        isolated(bob)
        if other_port is not None:
            with browser(other_port) as other:
                expect(other.post("auth/login", json=data), 401)
                other_uid = register(other, data)
                assert uid != other_uid
                isolated(other)
                assert expect(alice.get(history + "/2")) == second
                assert other.post("auth/logout").status_code == 204
            print("PASS: separate deployments, same login name, independent account and history")
        for client in (alice, bob):
            assert client.post("auth/logout").status_code == 204
        print("PASS: no-key fallback, 09:59 conflict, 09:58 on time (200 m / 120 s), "
              "progress, replan, immutable history and account isolation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, nargs="?", default=18084)
    parser.add_argument("other_port", type=int, nargs="?")
    args = parser.parse_args()
    if args.port == args.other_port:
        parser.error("Use two distinct test ports")
    if not __debug__:
        parser.error("Checks require Python assertions, run without -O")
    check(args.port, args.other_port)
