"""Account-scoped structured memory candidates and confirmations.

Vector generation is intentionally outside this first M6 slice.  Candidates
carry their structured source so a user can inspect and confirm them before a
memory becomes active.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.manual import ApiError
from model_gateway import ModelGatewayError, ModelNotConfigured, SiliconFlowGateway


class MemoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID
    space_id: str | None = "campus"
    entity_key: str = Field(min_length=1, max_length=200)
    memory_type: str = Field(min_length=1, max_length=100)
    scope: dict[str, Any] = Field(default_factory=dict)
    value: dict[str, Any]
    source: dict[str, Any] = Field(default_factory=dict)


class CandidateDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_digest(*, space_id: str | None, entity_key: str, memory_type: str,
                   scope: dict[str, Any], value: dict[str, Any], source: dict[str, Any]) -> str:
    return hashlib.sha256(_json({
        "space_id": space_id, "entity_key": entity_key, "memory_type": memory_type,
        "scope": scope, "value": value, "source": source,
    }).encode("utf-8")).hexdigest()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _memory(row) -> dict[str, Any]:
    return {
        "memory_id": str(row[0]), "space_id": row[1], "entity_key": row[2],
        "memory_type": row[3], "scope": row[4], "value": row[5],
        "content_version": row[6], "status": row[7],
        "applicable_from": _iso(row[8]), "applicable_to": _iso(row[9]),
        "created_at": _iso(row[10]), "updated_at": _iso(row[11]),
    }


def _candidate(row) -> dict[str, Any]:
    return {
        "candidate_id": str(row[0]), "space_id": row[1], "entity_key": row[2],
        "memory_type": row[3], "scope": row[4], "value": row[5], "source": row[6],
        "content_sha256": row[7], "status": row[8], "memory_id": str(row[9]) if row[9] else None,
        "created_at": _iso(row[10]), "updated_at": _iso(row[11]),
    }


def list_memories(db, user_id: str, status: str = "active") -> dict[str, Any]:
    if status not in {"active", "inactive", "deleted", "all"}:
        raise ApiError(422, "invalid_memory_status", "记忆状态无效")
    where = "" if status == "all" else " AND status=%s"
    params: tuple[Any, ...] = (user_id,) if status == "all" else (user_id, status)
    rows = db.execute(
        "SELECT memory_id,space_id,entity_key,memory_type,scope,value,content_version,status,"
        "applicable_from,applicable_to,created_at,updated_at FROM memories "
        "WHERE user_id=%s" + where + " ORDER BY updated_at DESC, memory_id", params).fetchall()
    return {"items": [_memory(row) for row in rows], "vector_search": "not_configured"}


def _memory_text(row) -> str:
    return _json({"entity_key": row[2], "memory_type": row[3], "scope": row[4], "value": row[5]})


def _vector_literal(vector: list[float]) -> str:
    if len(vector) != 4096 or any(not math.isfinite(value) for value in vector):
        raise ModelGatewayError("embedding dimensions are invalid")
    return "[" + ",".join(format(float(value), ".12g") for value in vector) + "]"


def _memory_row(db, user_id: str, memory_id: UUID):
    return db.execute(
        "SELECT memory_id,space_id,entity_key,memory_type,scope,value,content_version,status,"
        "applicable_from,applicable_to,created_at,updated_at FROM memories "
        "WHERE user_id=%s AND memory_id=%s", (user_id, memory_id)).fetchone()


def _embedding_digest(memory_id: UUID, content_version: int) -> str:
    return hashlib.sha256(_json(["memory.embed", str(memory_id), content_version]).encode()).hexdigest()


def claim_embedding(db, user_id: str, memory_id: UUID, payload: EmbeddingRequest,
                    content_version: int):
    digest = _embedding_digest(memory_id, content_version)
    replay = _claim(db, user_id, payload.operation_id, "memory.embed", memory_id, digest)
    if replay is not None:
        return replay
    return None


def finish_embedding(db, user_id: str, memory_id: UUID, operation_id: UUID,
                     content_version: int, vector: list[float], settings) -> dict[str, Any]:
    if settings.embedding_dimensions != 4096:
        raise ApiError(503, "embedding_config_invalid", "向量维度必须为 4096")
    literal = _vector_literal(vector)
    current = _memory_row(db, user_id, memory_id)
    if not current or current[6] != content_version or current[7] != "active":
        raise ApiError(409, "memory_changed", "记忆已变化，请重新生成向量")
    db.execute(
        "INSERT INTO memory_embeddings(memory_id,user_id,content_version,provider,model,model_version,"
        "dimensions,embedding,generation_config) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector,%s) "
        "ON CONFLICT (memory_id,content_version,provider,model,model_version,dimensions) DO UPDATE "
        "SET embedding=EXCLUDED.embedding,generation_config=EXCLUDED.generation_config",
        (memory_id, user_id, content_version, "siliconflow", settings.embedding_model, "",
         settings.embedding_dimensions, literal, Jsonb({"source": "explicit"})),
    )
    result = {"memory_id": str(memory_id), "content_version": content_version,
              "provider": "siliconflow", "model": settings.embedding_model,
              "dimensions": settings.embedding_dimensions, "status": "embedded"}
    return _finish(db, user_id, operation_id, result)


def fail_embedding(db, user_id: str, operation_id: UUID, code: str) -> None:
    db.execute("UPDATE operations SET status='failed',result=%s,completed_at=clock_timestamp() "
               "WHERE user_id=%s AND operation_id=%s AND status='running'",
               (Jsonb({"code": code, "retryable": True}), user_id, operation_id))


def search_memories(db, user_id: str, query: str, *, status: str = "active",
                    space_id: str | None = None, entity_key: str | None = None,
                    vector: list[float] | None = None, limit: int = 20) -> dict[str, Any]:
    if status not in {"active", "inactive", "deleted", "all"}:
        raise ApiError(422, "invalid_memory_status", "记忆状态无效")
    limit = max(1, min(limit, 50))
    conditions = ["m.user_id=%s"]
    params: list[Any] = [user_id]
    if status != "all":
        conditions.append("m.status=%s")
        params.append(status)
    if space_id is not None:
        conditions.append("m.space_id=%s")
        params.append(space_id)
    if entity_key is not None:
        conditions.append("m.entity_key=%s")
        params.append(entity_key)
    if query.strip():
        conditions.append("lower(m.entity_key || ' ' || m.memory_type || ' ' || m.scope::text || ' ' || m.value::text) LIKE %s")
        params.append("%" + query.strip().casefold() + "%")
    if vector is None:
        rows = db.execute(
            "SELECT m.memory_id,m.space_id,m.entity_key,m.memory_type,m.scope,m.value,m.content_version,"
            "m.status,m.applicable_from,m.applicable_to,m.created_at,m.updated_at,NULL::double precision "
            "FROM memories m WHERE " + " AND ".join(conditions) +
            " ORDER BY m.updated_at DESC,m.memory_id LIMIT %s", (*params, limit)).fetchall()
        return {"items": [{**_memory(row[:12]), "similarity": None} for row in rows], "vector_search": "disabled"}
    literal = _vector_literal(vector)
    rows = db.execute(
        "SELECT m.memory_id,m.space_id,m.entity_key,m.memory_type,m.scope,m.value,m.content_version,"
        "m.status,m.applicable_from,m.applicable_to,m.created_at,m.updated_at,"
        "COALESCE(1-(e.embedding <=> %s::vector),0)::double precision AS similarity "
        "FROM memories m LEFT JOIN LATERAL (SELECT embedding FROM memory_embeddings "
        "WHERE user_id=m.user_id AND memory_id=m.memory_id AND content_version=m.content_version "
        "ORDER BY created_at DESC LIMIT 1) e ON true WHERE " + " AND ".join(conditions) +
        " ORDER BY similarity DESC,m.updated_at DESC,m.memory_id LIMIT %s",
        (literal, *params, limit)).fetchall()
    return {"items": [{**_memory(row[:12]), "similarity": row[12]} for row in rows], "vector_search": "available"}


def list_candidates(db, user_id: str, status: str = "pending") -> dict[str, Any]:
    if status not in {"pending", "accepted", "rejected", "all"}:
        raise ApiError(422, "invalid_candidate_status", "候选状态无效")
    where = "" if status == "all" else " AND status=%s"
    params: tuple[Any, ...] = (user_id,) if status == "all" else (user_id, status)
    rows = db.execute(
        "SELECT candidate_id,space_id,entity_key,memory_type,scope,value,source,content_sha256,"
        "status,memory_id,created_at,updated_at FROM memory_candidates WHERE user_id=%s" + where +
        " ORDER BY created_at DESC, candidate_id", params).fetchall()
    return {"items": [_candidate(row) for row in rows]}


def _claim(db, user_id: str, operation_id: UUID, action: str, target_id: UUID | None, digest: str):
    inserted = db.execute(
        "INSERT INTO operations(operation_id,user_id,action,target_type,target_id,request_digest,status,started_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,'running',clock_timestamp()) ON CONFLICT DO NOTHING RETURNING operation_id",
        (operation_id, user_id, action, action.split(".")[0], target_id, digest)).fetchone()
    if inserted:
        return None
    row = db.execute(
        "SELECT action,target_type,target_id,request_digest,status,result FROM operations "
        "WHERE user_id=%s AND operation_id=%s FOR UPDATE", (user_id, operation_id)).fetchone()
    if not row:
        raise ApiError(409, "idempotency_conflict", "操作不可用")
    if row[0] != action or row[1] != action.split(".")[0] or row[2] != target_id or row[3] != digest:
        raise ApiError(409, "idempotency_conflict", "操作 ID 已用于其他请求")
    if row[4] == "succeeded":
        return row[5]
    if row[4] in {"running", "pending"}:
        raise ApiError(409, "operation_in_progress", "操作正在处理中")
    raise ApiError(409, "operation_terminal", "操作已结束，请使用新的操作 ID")


def _finish(db, user_id: str, operation_id: UUID, result: dict[str, Any]) -> dict[str, Any]:
    db.execute("UPDATE operations SET status='succeeded', result=%s, completed_at=clock_timestamp() "
               "WHERE user_id=%s AND operation_id=%s", (Jsonb(result), user_id, operation_id))
    return result


def create_candidate(db, user_id: str, payload: MemoryInput) -> dict[str, Any]:
    body = payload.model_dump(mode="json", exclude={"operation_id"})
    digest = hashlib.sha256(_json(["memory.candidate.create", body]).encode()).hexdigest()
    replay = _claim(db, user_id, payload.operation_id, "memory.candidate.create", None, digest)
    if replay is not None:
        return replay
    candidate_id = uuid4()
    content_sha = content_digest(**body)
    db.execute(
        "INSERT INTO memory_candidates(candidate_id,user_id,space_id,entity_key,memory_type,scope,value,source,content_sha256) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (candidate_id, user_id, body["space_id"], body["entity_key"], body["memory_type"],
         Jsonb(body["scope"]), Jsonb(body["value"]), Jsonb(body["source"]), content_sha))
    result = {"candidate": _candidate(db.execute(
        "SELECT candidate_id,space_id,entity_key,memory_type,scope,value,source,content_sha256,status,memory_id,created_at,updated_at "
        "FROM memory_candidates WHERE user_id=%s AND candidate_id=%s", (user_id, candidate_id)).fetchone())}
    return _finish(db, user_id, payload.operation_id, result)


def decide_candidate(db, user_id: str, candidate_id: UUID, payload: CandidateDecision,
                     decision: Literal["accepted", "rejected"]) -> dict[str, Any]:
    digest = hashlib.sha256(_json([f"memory.candidate.{decision}", str(candidate_id)]).encode()).hexdigest()
    action = f"memory.candidate.{decision}"
    replay = _claim(db, user_id, payload.operation_id, action, candidate_id, digest)
    if replay is not None:
        return replay
    row = db.execute(
        "SELECT candidate_id,space_id,entity_key,memory_type,scope,value,source,content_sha256,status,memory_id,created_at,updated_at "
        "FROM memory_candidates WHERE user_id=%s AND candidate_id=%s FOR UPDATE", (user_id, candidate_id)).fetchone()
    if not row:
        raise ApiError(404, "candidate_not_found", "记忆候选不存在")
    if row[8] != "pending":
        raise ApiError(409, "candidate_already_decided", "记忆候选已经处理")
    memory = None
    if decision == "accepted":
        memory_id = uuid4()
        db.execute(
            "INSERT INTO memories(memory_id,user_id,space_id,entity_key,memory_type,scope,value) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (memory_id, user_id, row[1], row[2], row[3], Jsonb(row[4]), Jsonb(row[5])))
        db.execute("UPDATE memory_candidates SET status='accepted',memory_id=%s,updated_at=clock_timestamp() "
                   "WHERE user_id=%s AND candidate_id=%s", (memory_id, user_id, candidate_id))
        db.execute("INSERT INTO memory_confirmations(memory_id,user_id,decision,content_sha256) VALUES (%s,%s,'accepted',%s)",
                   (memory_id, user_id, row[7]))
        memory = _memory(db.execute(
            "SELECT memory_id,space_id,entity_key,memory_type,scope,value,content_version,status,applicable_from,applicable_to,created_at,updated_at "
            "FROM memories WHERE user_id=%s AND memory_id=%s", (user_id, memory_id)).fetchone())
    else:
        db.execute("UPDATE memory_candidates SET status='rejected',updated_at=clock_timestamp() "
                   "WHERE user_id=%s AND candidate_id=%s", (user_id, candidate_id))
        db.execute("INSERT INTO memory_confirmations(memory_id,user_id,decision,content_sha256) VALUES "
                   "((SELECT memory_id FROM memories WHERE user_id=%s AND memory_id=%s),%s,'rejected',%s)",
                   (user_id, row[9], user_id, row[7])) if row[9] else None
    result = {"candidate": _candidate(db.execute(
        "SELECT candidate_id,space_id,entity_key,memory_type,scope,value,source,content_sha256,status,memory_id,created_at,updated_at "
        "FROM memory_candidates WHERE user_id=%s AND candidate_id=%s", (user_id, candidate_id)).fetchone()),
              "memory": memory}
    return _finish(db, user_id, payload.operation_id, result)


def _memory_action(db, user_id: str, memory_id: UUID, payload: CandidateDecision,
                   action: Literal["disable", "delete"]) -> dict[str, Any]:
    digest = hashlib.sha256(_json([f"memory.{action}", str(memory_id)]).encode()).hexdigest()
    op = f"memory.{action}"
    replay = _claim(db, user_id, payload.operation_id, op, memory_id, digest)
    if replay is not None:
        return replay
    row = db.execute(
        "SELECT memory_id,space_id,entity_key,memory_type,scope,value,content_version,status,applicable_from,applicable_to,created_at,updated_at "
        "FROM memories WHERE user_id=%s AND memory_id=%s FOR UPDATE", (user_id, memory_id)).fetchone()
    if not row:
        raise ApiError(404, "memory_not_found", "记忆不存在")
    if action == "disable":
        if row[7] == "active":
            db.execute("UPDATE memories SET status='inactive',updated_at=clock_timestamp() WHERE user_id=%s AND memory_id=%s",
                       (user_id, memory_id))
    else:
        if row[7] != "deleted":
            db.execute("UPDATE memories SET status='deleted',value='{}'::jsonb,updated_at=clock_timestamp() WHERE user_id=%s AND memory_id=%s",
                       (user_id, memory_id))
    result = {"memory": _memory(db.execute(
        "SELECT memory_id,space_id,entity_key,memory_type,scope,value,content_version,status,applicable_from,applicable_to,created_at,updated_at "
        "FROM memories WHERE user_id=%s AND memory_id=%s", (user_id, memory_id)).fetchone())}
    return _finish(db, user_id, payload.operation_id, result)
