"""Offline, contract-checking responses for the SDK running in the API container."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


def reply(path, body):
    if path == "/v1/chat/completions":
        assert body["model"] == "offline/deepseek-ai/DeepSeek-V4-Flash"
        facts = json.loads(body["messages"][-1]["content"])
        assert facts["message"] == "午饭去一食堂" and facts["draft"]["tasks"][-1]["location_id"] == "canteen-2"
        assert "private-note" not in json.dumps(body)
        proposal = {
            "intent": {"name": "edit_draft"}, "entities": [], "missing_fields": [],
            "evidence": [], "requires_confirmation": True,
            "proposals": [{"action": "add_task", "path": "content.tasks", "value": {
                "task_id": "lunch", "kind": "required", "location_id": "canteen-1", "duration_seconds": 1800,
            }}],
        }
        message = {"role": "assistant", "content": json.dumps(proposal)}
        return {"object": "chat.completion", "model": body["model"], "id": "fixture", "created": 1,
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
    assert path == "/v1/embeddings" and body["model"] == "offline/Qwen/Qwen3-Embedding-8B"
    assert body["dimensions"] == 4096 and body["encoding_format"] == "float"
    text, = body["input"]
    if text not in ("午间用餐", "运动场"):
        assert json.loads(text) == {"entity_key": "lunch", "memory_type": "place_preference",
                                    "value": {"place_id": "canteen-1"}, "scope": {}}
    # Orthogonal negative control distinguishes a real cosine filter from returning all records.
    vector = ([0.0, 1.0] if text == "运动场" else [1.0, 0.0]) + [0.0] * 4094
    return {"object": "list", "model": body["model"],
            "data": [{"object": "embedding", "index": 0, "embedding": vector}]}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.headers["Authorization"] == "Bearer local-synthetic-only"
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        data = json.dumps(reply(self.path, payload)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
