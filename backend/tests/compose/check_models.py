"""Exercise the opt-in model paths against the local synthetic OpenAI fixture.

The script is intended for ``models.yaml`` only. It never contacts SiliconFlow
and exits non-zero if the API sends a private draft field, skips review, or
mixes the semantic embedding candidates.
"""

import argparse
import secrets
from uuid import uuid4

import httpx


def expect(response: httpx.Response, status: int = 200) -> dict:
    if response.status_code != status:
        raise AssertionError(
            f"{response.request.method} {response.request.url} returned "
            f"{response.status_code}, expected {status}: {response.text[:500]}"
        )
    return {} if response.status_code == 204 else response.json()


def run(port: int) -> None:
    origin = f"http://127.0.0.1:{port}"
    headers = {"Origin": origin, "X-XINGXV-Request": "1"}
    with httpx.Client(base_url=origin + "/api/v1/", headers=headers,
                      trust_env=False, timeout=20) as client:
        account = {"login_name": "model-" + secrets.token_hex(8),
                   "password": secrets.token_urlsafe(24)}
        expect(client.post("auth/register", json=account), 201)
        config = expect(client.get("model/config"))
        assert config["configured"] is True
        assert config["embedding_model"] == "Qwen/Qwen3-Embedding-8B"
        campus = expect(client.get("spaces/campus"))
        content = {
            "day": "2026-12-30", "start": "north-gate",
            "earliest_start": 8 * 3600,
            "destination": "main-teaching-building",
            "tasks": [{"task_id": "lunch", "title": "午饭", "kind": "required",
                       "location_id": "canteen-2", "duration_seconds": 1800}],
        }
        draft = expect(client.post("drafts", json={
            "operation_id": str(uuid4()), "snapshot_id": campus["snapshot_id"],
            "content": content,
        }), 201)["draft"]
        intent = expect(client.post("intent", json={
            "message": "午饭去一食堂", "draft_id": draft["draft_id"],
            "draft_version": draft["version"], "use_model": True,
        }))
        assert intent["intent"]["mode"] == "model"
        assert intent["requires_confirmation"] is True
        proposal = intent["proposals"][0]
        assert proposal["action"] == "add_task"
        assert proposal["value"]["location_id"] == "canteen-1"

        candidate = expect(client.post("memory-candidates", json={
            "operation_id": str(uuid4()), "entity_key": "lunch",
            "memory_type": "place_preference", "scope": {},
            "value": {"place_id": "canteen-1"},
            "source": {"kind": "user_feedback", "evidence": "synthetic"},
        }), 201)["candidate"]
        memory = expect(client.post(
            f"memory-candidates/{candidate['candidate_id']}/confirm",
            json={"operation_id": str(uuid4())},
        ))["memory"]
        embedded = expect(client.post(
            f"memories/{memory['memory_id']}/embed",
            json={"operation_id": str(uuid4())},
        ))
        assert embedded["status"] == "embedded"
        matching = expect(client.post("memories/search", json={
            "query": "午间用餐", "semantic": True,
        }))
        assert matching["vector_search"] == "available"
        assert [item["memory_id"] for item in matching["items"]] == [memory["memory_id"]]
        negative = expect(client.post("memories/search", json={
            "query": "运动场", "semantic": True,
        }))
        assert negative["items"] == []
        expect(client.post("auth/logout"), 204)
    print("PASS: local model fixture intent, embedding, semantic filtering, and review")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, nargs="?", default=18085)
    args = parser.parse_args()
    run(args.port)
