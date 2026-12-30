"""Account-scoped memory candidates, decisions and optional semantic search."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.manual import ApiError
from app.workflow import operation
from model_gateway import ModelGatewayError


class MemoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID
    space_id: str | None = Field(default="campus", min_length=1, max_length=100)
    entity_key: str = Field(min_length=1, max_length=200)
    memory_type: str = Field(min_length=1, max_length=100)
    scope: dict[str, Any] = Field(default_factory=dict)
    value: dict[str, Any]
    source: dict[str, Any] = Field(default_factory=dict)


class CandidateDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID
    expected_version: int | None = Field(default=None, strict=True, ge=1)
    content_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    replace_memory_id: UUID | None = None


class MemorySearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(default="", max_length=500, pattern=r"^[^\x00]*$")
    semantic: StrictBool = False
    space_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\x00]+$")
    entity_key: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[^\x00]+$")
    limit: int = Field(default=20, ge=1, le=50)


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
    return {"items": [_memory(row) for row in rows], "vector_search": "disabled"}


def generation_config(settings):
    endpoint = getattr(settings, "base_url", "").rstrip("/")
    return {"endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
            "format": "structured-v1"}


def _vector_literal(vector: list[float]) -> str:
    # pgvector stores float32 and cosine is undefined for a zero vector.
    if (not isinstance(vector, list) or len(vector) != 4096
            or any(type(v) not in (int, float) or not -1e15 <= v <= 1e15 for v in vector)
            or max(map(abs, vector)) < 1e-15):
        raise ModelGatewayError("invalid or zero embedding")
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
        raise ModelGatewayError("embedding dimensions must be 4096")
    literal = _vector_literal(vector)
    op = operation(db, user_id, operation_id)
    if not op or op["status"] != "running":
        raise ApiError(409, "operation_terminal", "向量任务已终止")
    current = _memory_row(db, user_id, memory_id)
    if not current or current[6] != content_version or current[7] != "active":
        raise ApiError(409, "memory_changed", "记忆已变化，请重新生成向量")
    db.execute(
        "INSERT INTO memory_embeddings(memory_id,user_id,content_version,provider,model,model_version,"
        "dimensions,embedding,generation_config) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector,%s) "
        "ON CONFLICT (memory_id,content_version,provider,model,model_version,dimensions) DO UPDATE "
        "SET embedding=EXCLUDED.embedding,generation_config=EXCLUDED.generation_config",
        (memory_id, user_id, content_version, "siliconflow", settings.embedding_model, getattr(settings, "embedding_version", ""),
         settings.embedding_dimensions, literal, Jsonb(generation_config(settings))),
    )
    result = {"memory_id": str(memory_id), "content_version": content_version,
              "provider": "siliconflow", "model": settings.embedding_model,
              "dimensions": settings.embedding_dimensions, "status": "embedded"}
    return _finish(db, user_id, operation_id, result)


def fail_embedding(db, user_id: str, operation_id: UUID, code: str) -> None:
    # A late response rolls back finish_embedding's transaction, including any
    # timeout it observed. Persist that deadline in this fresh transaction.
    op = operation(db, user_id, operation_id)
    if not op or op["status"] != "running":
        return
    db.execute("UPDATE operations SET status='failed',result=%s,completed_at=clock_timestamp() "
               "WHERE user_id=%s AND operation_id=%s AND status='running'",
               (Jsonb({"code": code, "retryable": True}), user_id, operation_id))


def search_memories(db, user_id: str, request: MemorySearch, literal=None, settings=None):
    # Include semantic-only matches. The unique version/config key prevents duplicates.
    rows = db.execute(
        """WITH hits AS (
            SELECT m.memory_id,m.space_id,m.entity_key,m.memory_type,m.scope,m.value,
                   m.content_version,m.status,m.applicable_from,m.applicable_to,m.created_at,m.updated_at,
                   1 - (e.embedding <=> %s::vector) AS similarity,
                   strpos(lower(concat_ws(' ',m.entity_key,m.memory_type,m.scope::text,m.value::text)),
                          lower(%s)) > 0 AS lexical
              FROM memories m
              LEFT JOIN memory_embeddings e ON e.user_id=m.user_id AND e.memory_id=m.memory_id
               AND e.content_version=m.content_version AND e.provider='siliconflow'
               AND e.model=%s AND e.model_version=%s AND e.dimensions=4096 AND e.generation_config=%s
             WHERE m.user_id=%s AND m.status='active'
               AND (m.applicable_from IS NULL OR m.applicable_from <= now())
               AND (m.applicable_to IS NULL OR m.applicable_to > now())
               AND (%s::text IS NULL OR m.space_id=%s)
               AND (%s::text IS NULL OR m.entity_key=%s)
        ) SELECT * FROM hits WHERE lexical OR similarity BETWEEN 0.3 AND 1.00001
          ORDER BY lexical DESC, similarity DESC NULLS LAST, updated_at DESC, memory_id LIMIT %s""",
        (literal, request.query.strip(), settings.embedding_model if settings else None,
         getattr(settings, "embedding_version", ""), Jsonb(generation_config(settings)),
         user_id, request.space_id, request.space_id, request.entity_key, request.entity_key, request.limit)
    ).fetchall()
    return [{**_memory(row), "similarity": row[12], "lexical_match": row[13]} for row in rows]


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
    if not payload.entity_key.strip() or not payload.memory_type.strip() or not payload.value:
        raise ApiError(422, "invalid_memory", "请补全记忆内容")
    try:
        encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf8")
    except (ValueError, UnicodeError) as exc:
        raise ApiError(422, "invalid_memory", "记忆内容无效") from exc
    if len(encoded) > 16384 or b"\\u0000" in encoded:
        raise ApiError(422, "invalid_memory", "记忆内容过长或包含无效字符")
    digest = hashlib.sha256(_json(["memory.candidate.create", body]).encode()).hexdigest()
    replay = _claim(db, user_id, payload.operation_id, "memory.candidate.create", None, digest)
    if replay is not None:
        return replay
    if payload.space_id is not None and not db.execute(
            "SELECT 1 FROM spaces WHERE space_id=%s", (payload.space_id,)).fetchone():
        raise ApiError(422, "invalid_memory_space", "记忆空间不存在")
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


def _decision_digest(action: str, target: UUID, payload: CandidateDecision) -> str:
    # Preserve old request fingerprints when no optional guard was provided.
    guards = payload.model_dump(mode="json", exclude={"operation_id"}, exclude_none=True)
    key = [action, str(target)]
    return hashlib.sha256(_json([*key, guards] if guards else key).encode()).hexdigest()


def _check_decision(payload: CandidateDecision, version: int, digest: str | None) -> None:
    if payload.expected_version is not None and payload.expected_version != version:
        raise ApiError(409, "version_conflict", "记忆版本已变化", current_version=version)
    if payload.content_sha256 is not None and payload.content_sha256 != digest:
        raise ApiError(409, "confirmation_expired", "记忆内容已变化，请重新核对")


def _check_replacement(db, user_id, row, payload: CandidateDecision) -> None:
    # Workflow.write locks the account before this lookup, including the empty case.
    matches = db.execute(
        """SELECT memory_id, content_version FROM memories
           WHERE user_id=%s AND status='active' AND space_id IS NOT DISTINCT FROM %s::text
             AND entity_key=%s AND memory_type=%s AND scope=%s
           ORDER BY updated_at DESC, memory_id LIMIT 2 FOR UPDATE""",
        (user_id, row[1], row[2], row[3], Jsonb(row[4]))).fetchall()
    if not matches:
        if payload.replace_memory_id is not None:
            raise ApiError(409, "memory_changed", "待替换的记忆已变化")
        _check_decision(payload, 1, row[7])
        return
    memory_id, version = matches[0]
    if len(matches) > 1 or payload.replace_memory_id != memory_id:
        raise ApiError(409, "memory_conflict", "请核对同一范围内的记忆并明确是否替换",
                       existing=_memory(_memory_row(db, user_id, memory_id)))
    _check_decision(payload, version, row[7])
    db.execute("UPDATE memories SET status='inactive',updated_at=clock_timestamp() "
               "WHERE user_id=%s AND memory_id=%s", (user_id, memory_id))


def decide_candidate(db, user_id: str, candidate_id: UUID, payload: CandidateDecision,
                     decision: Literal["accepted", "rejected"]) -> dict[str, Any]:
    action = f"memory.candidate.{decision}"
    digest = _decision_digest(action, candidate_id, payload)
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
        _check_replacement(db, user_id, row, payload)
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
        if payload.replace_memory_id is not None:
            raise ApiError(422, "invalid_request", "拒绝候选时不能替换记忆")
        _check_decision(payload, 1, row[7])
        db.execute("UPDATE memory_candidates SET status='rejected',updated_at=clock_timestamp() "
                   "WHERE user_id=%s AND candidate_id=%s", (user_id, candidate_id))
    result = {"candidate": _candidate(db.execute(
        "SELECT candidate_id,space_id,entity_key,memory_type,scope,value,source,content_sha256,status,memory_id,created_at,updated_at "
        "FROM memory_candidates WHERE user_id=%s AND candidate_id=%s", (user_id, candidate_id)).fetchone()),
              "memory": memory}
    return _finish(db, user_id, payload.operation_id, result)


def _memory_action(db, user_id: str, memory_id: UUID, payload: CandidateDecision,
                   action: Literal["disable", "delete"]) -> dict[str, Any]:
    op = f"memory.{action}"
    if payload.replace_memory_id is not None:
        raise ApiError(422, "invalid_request", "仅确认候选时可以替换记忆")
    digest = _decision_digest(op, memory_id, payload)
    replay = _claim(db, user_id, payload.operation_id, op, memory_id, digest)
    if replay is not None:
        return replay
    row = db.execute(
        "SELECT memory_id,space_id,entity_key,memory_type,scope,value,content_version,status,applicable_from,applicable_to,created_at,updated_at "
        "FROM memories WHERE user_id=%s AND memory_id=%s FOR UPDATE", (user_id, memory_id)).fetchone()
    if not row:
        raise ApiError(404, "memory_not_found", "记忆不存在")
    if row[7] == "deleted":
        raise ApiError(404, "memory_not_found", "记忆不存在")
    accepted = db.execute("SELECT content_sha256 FROM memory_confirmations "
                          "WHERE user_id=%s AND memory_id=%s AND decision='accepted' "
                          "ORDER BY confirmed_at DESC LIMIT 1", (user_id, memory_id)).fetchone()
    _check_decision(payload, row[6], accepted[0] if accepted else None)
    if action == "disable":
        if row[7] == "active":
            db.execute("UPDATE memories SET status='inactive',updated_at=clock_timestamp() WHERE user_id=%s AND memory_id=%s",
                       (user_id, memory_id))
    else:
        # The privacy trigger also scrubs candidate, vector and operation data.
        db.execute("UPDATE memories SET status='deleted',updated_at=clock_timestamp() "
                   "WHERE user_id=%s AND memory_id=%s", (user_id, memory_id))
    result = {"memory": _memory(_memory_row(db, user_id, memory_id))}
    return _finish(db, user_id, payload.operation_id, result)
