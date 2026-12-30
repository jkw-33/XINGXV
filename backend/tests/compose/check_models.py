"""Verify model review, retrieval, planning and deletion only on the offline overlay."""
import argparse

from check_manual import browser, confirm, credentials, expect, write


def register_fixture_account(client):
    # Check the web and API containers independently before requesting inference.
    marker = client.get(client.headers["Origin"] + "/model-check.txt")
    if marker.status_code != 200 or marker.text.strip() != "xingxv-offline-fixture":
        raise RuntimeError("Refusing to run without the models.yaml offline web fixture")
    uid = expect(client.post("auth/register", json=credentials()), 201)["user"]["user_id"]
    client.headers["X-XINGXV-Account"] = uid
    config = expect(client.get("model/config"))
    if (config["configured"] is not True
            or config["chat_model"] != "offline/deepseek-ai/DeepSeek-V4-Flash"
            or config["embedding_model"] != "offline/Qwen/Qwen3-Embedding-8B"
            or config["embedding_dimensions"] != 4096):
        raise RuntimeError("Refusing to run against non-fixture models")


def semantic(client, query="午间用餐"):
    result = expect(client.post("memories/search", json={"query": query, "semantic": True}))
    assert result["vector_search"] == "available"
    return result["items"]


def run(port: int) -> None:
    with browser(port) as client, browser(port) as other:
        register_fixture_account(client)
        register_fixture_account(other)
        campus = expect(client.get("spaces/campus"))
        content = {
            "template": "campus-day", "day": "2026-12-30", "start": "north-gate",
            "earliest_start": 35880, "latest_end": 46800,
            "tasks": [
                {"task_id": "class", "kind": "fixed", "location_id": "main-teaching-building",
                 "fixed_start": 36000, "fixed_end": 41400},
                {"task_id": "lunch", "title": "private-note", "kind": "required",
                 "location_id": "canteen-2", "window_start": 41400, "duration_seconds": 1800},
            ],
        }
        draft = expect(client.post("drafts", json=write(
            snapshot_id=campus["snapshot_id"], title="private-note", content=content)), 201)["draft"]
        path = "drafts/" + draft["draft_id"]
        intent = expect(client.post("intent", json={
            "message": "午饭去一食堂", "draft_id": draft["draft_id"],
            "draft_version": draft["version"], "use_model": True,
        }))
        assert intent["intent"]["mode"] == "model"
        assert intent["requires_confirmation"] is True
        proposal, = intent["proposals"]
        assert proposal["action"] == "add_task" and proposal["path"] == "content.tasks"
        lunch = proposal["value"]
        assert lunch["task_id"] == "lunch" and lunch["location_id"] == "canteen-1"
        assert expect(client.get(path))["draft"] == draft
        assert expect(client.get("workspace"))["plan"] is None

        candidate = expect(client.post("memory-candidates", json=write(
            entity_key="lunch", memory_type="place_preference", value={"place_id": lunch["location_id"]},
            source={"kind": "user_feedback", "evidence": "synthetic"})), 201)["candidate"]
        assert candidate["status"] == "pending" and not expect(client.get("memories"))["items"]
        accept = f"memory-candidates/{candidate['candidate_id']}/confirm"
        expect(other.post(accept, json=write()), 404)
        memory = expect(client.post(accept, json=write(content_sha256=candidate["content_sha256"])))["memory"]
        mid = memory["memory_id"]
        resource = "memories/" + mid
        assert expect(client.post(resource + "/embed", json=write()))["status"] == "embedded"
        assert not expect(client.post("memories/search", json={"query": "午间用餐"}))["items"]
        hit, = semantic(client)
        assert hit["memory_id"] == mid and hit["lexical_match"] is False
        assert not semantic(client, "运动场")
        assert not semantic(other)
        expect(other.post(resource + "/embed", json=write()), 404)

        # Explicit adoption creates a new version on the same draft, not a plan.
        assert expect(client.get(path))["draft"] == draft
        updated = {**content, "tasks": [content["tasks"][0], lunch]}
        saved = expect(client.patch(path, json=write(
            expected_version=draft["version"], content=updated, memory_id=hit["memory_id"])))["draft"]
        assert saved["draft_id"] == draft["draft_id"] and saved["version"] == draft["version"] + 1
        assert saved["memory_impact"][0]["memory_id"] == mid
        assert expect(client.get("workspace"))["plan"] is None
        op = confirm(client, saved, "feasible")
        history = f"plans/{op['result']['plan_id']}/versions/1"
        before = expect(client.get(history))
        assert before["route"][-1]["to_place"] == "canteen-1"
        assert before["memory_impact"][0]["source_status"] == "active"
        for private in (path, history, "operations/" + op["operation_id"]):
            expect(other.get(private), 404)
        expect(other.request("DELETE", resource, json=write()), 404)

        deleted = expect(client.request("DELETE", resource, json=write(
            expected_version=memory["content_version"])))["memory"]
        assert deleted["status"] == "deleted" and deleted["value"] == {}
        assert not semantic(client)
        assert not expect(client.get("memory-candidates?status=all"))["items"]
        after = expect(client.get(history))
        assert after["memory_impact"][0]["source_status"] == "deleted"
        assert after["route"] == before["route"] and after["timeline"] == before["timeline"]
        for account in (client, other):
            assert account.post("auth/logout").status_code == 204
    print("PASS: offline intent review, semantic recall, explicit adoption and confirmation, "
          "account isolation, deletion and historical route")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, nargs="?", default=18085)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Checks require Python assertions, run without -O")
    run(args.port)
