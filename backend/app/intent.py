"""Deterministic, no-model intent proposals for the first manual M5 slice."""
from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.manual import ApiError
from app.workflow import latest


class IntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    draft_id: UUID | None = None
    draft_version: int | None = Field(default=None, ge=1)
    conversation_id: UUID | None = None


_CLOCK = re.compile(r"(?<!\d)(?P<h>\d{1,2})[:：](?P<m>\d{2})(?!\d)")
_START = re.compile(r"(?:从|由)\s*([^，。；,;\s]+)\s*(?:出发|开始)")


def _clock(message: str) -> int | None:
    match = _CLOCK.search(message)
    if not match:
        return None
    hour, minute = int(match["h"]), int(match["m"])
    if hour > 23 or minute > 59:
        return None
    return hour * 3600 + minute * 60


def _candidates(message: str, locations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    query = message.casefold()
    return sorted(
        (
            {"location_id": p["location_id"], "name": p["name"], "aliases": p.get("aliases", [])}
            for p in locations
            if p["name"].casefold() in query
            or any(alias.casefold() in query for alias in p.get("aliases", []))
        ),
        key=lambda item: item["location_id"],
    )


def _pick_start(message: str, locations: list[dict[str, Any]]) -> dict[str, Any] | None:
    match = _START.search(message)
    if not match:
        return None
    phrase = match.group(1).casefold()
    found = [
        p for p in locations
        if p["name"].casefold() == phrase
        or any(alias.casefold() == phrase for alias in p.get("aliases", []))
    ]
    return found[0] if len(found) == 1 else None


def propose(message: str, locations: list[dict[str, Any]], draft: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a stable proposal. This function never calls a model or writes state."""
    text = message.strip()
    candidates = _candidates(text, locations)
    entities: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []
    missing: list[str] = []
    evidence = [{"source": "message", "text": text}]

    if candidates:
        entities.append({"type": "location", "candidates": candidates})
    if len(candidates) > 1 and any(word in text for word in ("食堂", "午饭", "吃饭")):
        missing.append("location")
    elif len(candidates) == 1 and any(word in text for word in ("食堂", "午饭", "吃饭")):
        proposals.append({
            "action": "add_task",
            "path": "content.tasks",
            "value": {
                "task_id": "lunch",
                "title": "午饭",
                "kind": "required",
                "location_id": candidates[0]["location_id"],
                "duration_seconds": 1800,
            },
            "reason": "消息明确提到午饭地点，仍需用户确认后写入草稿。",
        })

    if any(word in text for word in ("取件", "快递")):
        parcel = next((p for p in locations if p["location_id"] == "parcel-station"), None)
        if parcel:
            proposals.append({
                "action": "add_task",
                "path": "content.tasks",
                "value": {"task_id": "parcel", "title": "取件", "kind": "optional",
                          "location_id": "parcel-station", "duration_seconds": 600, "priority": 1},
                "reason": "消息提到取件，按可选事项提出。",
            })

    start = _pick_start(text, locations)
    start_time = _clock(text)
    if start:
        proposals.append({"action": "set", "path": "content.start", "value": start["location_id"],
                          "reason": "消息明确了出发地点。"})
    elif "出发" in text and not start:
        missing.append("start")
    if start_time is not None:
        proposals.append({"action": "set", "path": "content.earliest_start", "value": start_time,
                          "reason": "消息包含明确的出发时刻。"})
    elif any(word in text for word in ("出发", "开始")):
        missing.append("earliest_start")

    if not draft and not any(word in text for word in ("行程", "安排", "午饭", "吃饭", "取件", "出发", "上课")):
        missing.append("intent")
    if draft:
        content = draft.get("content") or {}
        if content.get("day") is None:
            missing.append("day")
        if content.get("start") is None:
            missing.append("start")

    missing = sorted(set(missing))
    if proposals:
        name = "edit_draft"
    elif candidates:
        name = "select_location"
    elif missing == ["intent"]:
        name = "unknown"
    else:
        name = "clarify"
    return {
        "intent": {"name": name, "mode": "deterministic", "confidence": "high" if name != "unknown" else "low"},
        "entities": entities,
        "proposals": proposals,
        "evidence": evidence,
        "missing_fields": missing,
        "requires_confirmation": bool(proposals),
    }


def resolve_draft(db, uid: str, draft_id: UUID, draft_version: int | None) -> dict[str, Any]:
    draft = latest(db, uid, draft_id)
    if draft_version is not None and draft_version != draft["version"]:
        raise ApiError(409, "version_conflict", "草稿版本已变化", current_version=draft["version"])
    return draft
