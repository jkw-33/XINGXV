"""Validated manual inputs and conversion to the static campus planner."""
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.campus import read_snapshot
from planner import PlannerTask, PlanRequest, deterministic_plan
from planner.loader import load_snapshot


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, **details):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


Key = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_.:-]+$")]
Second = Annotated[int, Field(strict=True, ge=0, le=86400)]
Positive = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
Title = Annotated[str, Field(max_length=200, pattern=r"^[^\x00]*$")]


class Task(Input):
    task_id: Key
    title: Title = ""
    kind: Literal["required", "optional", "fixed"] | None = None
    location_id: Key | None = None
    duration_seconds: Second | None = None
    window_start: Second | None = None
    window_end: Second | None = None
    fixed_start: Second | None = None
    fixed_end: Second | None = None
    priority: Positive = 1


class Content(Input):
    template: Literal["campus-day"] | None = None
    day: date | None = None
    start: Key | None = None
    earliest_start: Second | None = None
    latest_end: Second = 86400
    destination: Key | None = None
    tasks: list[Task] = Field(default_factory=list, max_length=10)


class Write(Input):
    operation_id: UUID


class Restore(Write):
    archive_operation_id: UUID


class Change(Write):
    expected_version: Positive


class Create(Write):
    space_id: Key = "campus"
    snapshot_id: UUID | None = None
    memory_id: UUID | None = None
    title: Title | None = None
    content: Content = Field(default_factory=Content)


class Edit(Change):
    memory_id: UUID | None = None
    title: Title | None = None
    content: Content | None = None


class Confirmation(Change):
    snapshot_id: UUID
    input_digest: str = Field(min_length=1, max_length=128)
    confirmed: StrictBool


class Progress(Change):
    location_id: Key
    current_time: Second
    completed: list[Key] = Field(default_factory=list, max_length=10)
    skipped: list[Key] = Field(default_factory=list, max_length=10)
    walk_seconds: Second | None = None


class Replan(Change):
    progress_id: UUID


def snapshot(db, space_id, snapshot_id):
    try:
        data = read_snapshot(db, space_id, snapshot_id)
    except ValueError as exc:
        raise ApiError(503, "snapshot_corrupt", "空间快照校验失败") from exc
    if not data:
        raise ApiError(404, "snapshot_not_found", "空间或已发布快照不存在")
    return data


def check_places(data, places):
    known = {p["location_id"] for p in data["locations"]}
    for place in places:
        if place is not None and place not in known:
            raise ApiError(422, "data_gap", "快照中缺少地点", location_id=place)


def draft_input(data, title, content, progress=None):
    missing = [k for k in ("day", "start", "earliest_start") if content[k] is None]
    tasks = content["tasks"]
    if not tasks and not content["destination"]:
        missing.append("tasks_or_destination")
    ids = [t["task_id"] for t in tasks]
    if len(set(ids)) != len(ids):
        raise ApiError(422, "duplicate_task", "事项 ID 重复")
    if progress:
        frozen = set(progress["completed"] + progress["skipped"])
        if frozen.intersection(ids) or any(content[k] != progress[p] for k, p in (
            ("start", "location_id"), ("earliest_start", "current_time"), ("day", "day")
        )):
            raise ApiError(409, "progress_conflict", "不能改写已记录的进度")
    check_places(data, [content["start"], content["destination"], *(t["location_id"] for t in tasks)])
    if (content["earliest_start"] or 0) > content["latest_end"]:
        raise ApiError(422, "invalid_interval", "出发时间晚于结束时间")
    for i, task in enumerate(tasks):
        fixed = task["kind"] == "fixed"
        required = ["kind", "location_id"]
        if fixed:
            required.extend(["fixed_start", "fixed_end"])
        elif task["kind"]:
            required.append("duration_seconds")
        absent = [f"tasks.{i}.{k}" for k in required if task[k] is None]
        missing.extend(absent)
        unused = ("window_start", "window_end") if fixed else ("fixed_start", "fixed_end")
        if task["kind"] and any(task[k] is not None for k in unused):
            raise ApiError(422, "invalid_task", "事项时间字段与类型不符")
        if not absent:
            try:
                planner_task(task)
            except ValueError as exc:
                raise ApiError(422, "invalid_task", "事项时长或时间区间无效") from exc
    return {"space_id": data["space_id"], "snapshot_id": data["snapshot_id"],
            "package_sha256": data["package_sha256"], "timezone": data["timezone"],
            "title": title, "content": content, "progress": progress, "missing_fields": missing}


def planner_task(task):
    return PlannerTask(**{**task, "duration_seconds": task["duration_seconds"] or 0})


def advance(draft, previous, payload):
    content = draft["content"]
    tasks = {t["task_id"]: t for t in content["tasks"]}
    done, skipped = set(previous["completed"]), set(previous["skipped"])
    ids = payload.completed + payload.skipped
    now = payload.current_time
    if (now < previous["current_time"] or len(set(ids)) != len(ids)
            or (done | skipped).intersection(ids) or set(ids) - tasks.keys()
            or any(tasks[i]["kind"] != "optional" for i in payload.skipped)):
        raise ApiError(422, "invalid_progress", "进度时间、事项或跳过条件无效")
    for key in payload.completed:
        task = tasks[key]
        if task["kind"] == "fixed" and now < task["fixed_end"]:
            raise ApiError(422, "invalid_progress", "固定事件尚未结束")
    return {"day": content["day"], "location_id": payload.location_id, "current_time": now,
            "completed": sorted(done.union(payload.completed)), "skipped": sorted(skipped.union(payload.skipped)),
            "walk_seconds": payload.walk_seconds}


def calculate(data, draft):
    package = {k: v for k, v in data.items() if k not in ("published_at", "snapshot_version", "package_sha256")}
    graph = load_snapshot(package)
    content = draft["content"]
    request = PlanRequest(graph, content["start"], content["earliest_start"], content["latest_end"],
                          tuple(map(planner_task, content["tasks"])), content["destination"], graph.snapshot_id)
    result = deterministic_plan(request).as_dict()
    edges = {e.edge_id: e for e in graph.edges}
    result["route"] = [
        {**step, "distance_mm": sum(edges[k].length_mm for k in step["edge_ids"]),
         "time_sources": [edges[k].time_source for k in step["edge_ids"]]}
        for step in result["steps"] if step["step_type"] == "travel"
    ]
    return result
