"""Account-scoped M4 transactions. No connection is held while solving."""
from contextlib import contextmanager
from datetime import date
import logging
from time import time
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.campus import digest
from app.manual import ApiError, advance, check_places, draft_input, snapshot
from app.plan_runner import run_plan


def require(row):
    if row is None:
        raise ApiError(404, "not_found", "资源不存在")
    return row


def check_version(expected, version):
    if expected != version:
        raise ApiError(409, "version_conflict", "版本已变化", current_version=version)


def operation(db, uid, oid, request_digest=None):
    row = db.execute(
        """SELECT action, request_digest, status, result, target_id FROM operations
           WHERE user_id=%s AND operation_id=%s""", (uid, oid)).fetchone()
    if not row:
        return None
    action, stored, status, result, target = row
    if request_digest and request_digest != stored:
        raise ApiError(409, "idempotency_conflict", "操作 ID 已用于其他请求")
    if action == "confirm.alias":
        return require(operation(db, uid, target))
    if status == "running":
        # A worker may have stopped after committing its claim. Never publish late output.
        expired = db.execute(
            """UPDATE operations SET status='failed', completed_at=clock_timestamp(),
                   result='{"code":"timed_out","retryable":true}'
               WHERE user_id=%s AND operation_id=%s AND status='running'
                 AND started_at <= clock_timestamp() - interval '60 seconds'
               RETURNING result""", (uid, oid)).fetchone()
        if expired:
            status, result = "failed", expired[0]
    if status == "failed" and result and result.get("code") == "timed_out":
        status = "timed_out"
    return {"operation_id": str(oid), "status": "completed" if status == "succeeded" else status,
            "result": result}


def finish(db, uid, oid, status, result):
    row = db.execute(
        """UPDATE operations SET status=%s,result=%s,completed_at=clock_timestamp()
             WHERE user_id=%s AND operation_id=%s AND status='running' RETURNING operation_id""",
        (status, None if result is None else Jsonb(result), uid, oid),
    ).fetchone()
    if row is None:
        raise ApiError(404, "operation_not_found", "操作不存在")
    return require(operation(db, uid, oid))


def claim(db, uid, oid, action, target, fingerprint, result=None):
    running = action == "draft.confirm"
    db.execute(
        """INSERT INTO operations
           (user_id,operation_id,action,target_id,request_digest,status,result,started_at,completed_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp(),CASE WHEN %s THEN NULL ELSE clock_timestamp() END)""",
        (uid, oid, action, target, fingerprint, "running" if running else "succeeded",
         None if result is None else Jsonb(result), running))


def latest(db, uid, did):
    row = require(db.execute(
        """SELECT d.status, v.draft_version_id, v.version_number, v.content, v.content_sha256
             FROM drafts d JOIN draft_versions v USING (user_id,draft_id)
            WHERE d.user_id=%s AND d.draft_id=%s ORDER BY v.version_number DESC LIMIT 1""",
        (uid, did)).fetchone())
    return {**row[3], "draft_id": str(did), "status": row[0], "draft_version_id": str(row[1]),
            "version": row[2], "input_digest": row[4]}


def append_draft(db, uid, did, version, document):
    db.execute(
        """INSERT INTO draft_versions (user_id,draft_id,version_number,content,content_sha256)
           VALUES (%s,%s,%s,%s,%s)""", (uid, did, version, Jsonb(document), digest(document)))
    db.execute(
        """UPDATE drafts SET title=%s,status='editing',updated_at=clock_timestamp()
           WHERE user_id=%s AND draft_id=%s""", (document["title"], uid, did))
    return {"draft": latest(db, uid, did)}


def plan_head(db, uid, pid):
    return require(db.execute(
        """SELECT p.draft_id, p.status, v.plan_version_id, v.version_number, v.status, v.draft_version_id
             FROM plans p JOIN plan_versions v USING (user_id,plan_id)
            WHERE p.user_id=%s AND p.plan_id=%s ORDER BY v.version_number DESC LIMIT 1""",
        (uid, pid)).fetchone())


def last_feedback(db, uid, version_id):
    return db.execute(
        """SELECT progress_id,feedback FROM plan_progress WHERE user_id=%s AND plan_version_id=%s
           ORDER BY created_at DESC,progress_id DESC LIMIT 1""", (uid, version_id)).fetchone()


def pinned(db, draft):
    data = snapshot(db, draft["space_id"], draft["snapshot_id"])
    if data["package_sha256"] != draft["package_sha256"]:
        raise ApiError(409, "confirmation_expired", "快照摘要已变化")
    return data


def lunch_impact(db, uid, data, content, memory_id):
    """Resolve only a reviewed campus lunch location, never copy free-form memory data."""
    lunch = next((t for t in content["tasks"] if t["task_id"] == "lunch"), None)
    if (data["space_id"] != "campus" or content.get("template") != "campus-day"
            or not content["day"] or not lunch or lunch["kind"] != "required"):
        raise ApiError(422, "memory_not_applicable", "请先设置校园行程日期和必做午饭事项")
    day = date.fromisoformat(content["day"])
    day_type = "weekday" if day.weekday() < 5 else "weekend"
    # A date-limited preference must cover the lunch window in the campus time zone.
    start = max(content["earliest_start"] or 0, lunch["window_start"] or 0)
    end = min(content["latest_end"], lunch["window_end"] if lunch["window_end"] is not None else 86400)
    row = require(db.execute(
        """SELECT content_version, value->>'place_id',
                  status='active' AND (space_id IS NULL OR space_id=%s)
                  AND entity_key='lunch' AND memory_type='place_preference'
                  AND (scope='{}'::jsonb OR scope=%s)
                  AND (applicable_from IS NULL OR applicable_from <=
                       ((%s::date + %s * interval '1 second') AT TIME ZONE %s))
                  AND (applicable_to IS NULL OR applicable_to >=
                       ((%s::date + %s * interval '1 second') AT TIME ZONE %s))
             FROM memories WHERE user_id=%s AND memory_id=%s""",
        (data["space_id"], Jsonb({"day_type": day_type}), day, start, data["timezone"],
         day, end, data["timezone"], uid, memory_id)).fetchone())
    version, place_id, valid = row
    if not valid or not any(p["category"] == "canteen" and p["location_id"] == place_id
                            for p in data["locations"]):
        raise ApiError(409, "memory_changed", "午饭偏好已失效或不适用于此行程，请重新选择")
    return {"memory_id": str(memory_id), "content_version": version,
            "task_id": "lunch", "location_id": place_id}


def prepare_draft(db, uid, data, content, title, payload, previous=None):
    # Omitting the binding preserves it on an unrelated edit. An explicit null
    # detaches it, as does manually changing or removing the lunch location.
    impact = None
    prior = previous.get("memory_impact", []) if previous else []
    if payload.memory_id:
        impact = lunch_impact(db, uid, data, content, payload.memory_id)
        content = {**content, "tasks": [
            {**t, "location_id": impact["location_id"]} if t["task_id"] == "lunch" else t
            for t in content["tasks"]]}
    elif prior and "memory_id" not in payload.model_fields_set and any(
        t["task_id"] == "lunch" and t["location_id"] == prior[0]["location_id"]
        for t in content["tasks"]
    ):
        impact = prior[0]
        if lunch_impact(db, uid, data, content, impact["memory_id"]) != impact:
            raise ApiError(409, "memory_changed", "午饭偏好已更新，请重新选择")
    document = draft_input(data, title, content, previous["progress"] if previous else None)
    if impact:
        document["memory_impact"] = [impact]
    return document


class Workflow:
    def __init__(self, store, session):
        self.store = store
        self.session = session
        self.uid = session.user.user_id

    def workspace(self):
        """Restore the latest desktop draft, including a partially completed replan."""
        with self.store.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            row = db.execute(
                """SELECT d.draft_id, p.plan_id
                   FROM drafts d JOIN LATERAL (
                       SELECT content FROM draft_versions v
                       WHERE v.user_id=d.user_id AND v.draft_id=d.draft_id
                       ORDER BY version_number DESC LIMIT 1
                   ) v ON true
                   LEFT JOIN plans p USING (user_id,draft_id)
                   WHERE d.user_id=%s AND d.space_id='campus' AND d.status <> 'archived'
                     AND v.content->'content'->>'template'='campus-day'
                   ORDER BY d.updated_at DESC, d.draft_id LIMIT 1""", (self.uid,)).fetchone()
            if not row:
                return {"draft": None, "plan": None, "feedback": None}
            did, pid = row
            plan = feedback = None
            if pid:
                plan = versions(db, self.uid, pid)
                last = last_feedback(db, self.uid, plan_head(db, self.uid, pid)[2])
                if last:
                    feedback = {**last[1], "progress_id": last[0]}
            return {"draft": latest(db, self.uid, did), "plan": plan, "feedback": feedback}

    @contextmanager
    def write(self):
        with self.store.connect() as db:
            # Auth uses the same account-first lock order. Serializes short writes
            # even for two different resources sharing an operation ID.
            self.store._lock_session(db, self.session)
            yield db

    def mutate(self, action, target, payload):
        uid, oid = self.uid, payload.operation_id
        body = payload.model_dump(mode="json", exclude_unset=True)
        body.pop("operation_id", None)
        fingerprint = digest([action, str(target), body])
        with self.write() as db:
            if action == "draft.edit":
                draft = latest(db, uid, target)
            elif action.startswith("plan."):
                head = plan_head(db, uid, target)
            elif action == "operation.cancel":
                op = require(operation(db, uid, target))

            existing = operation(db, uid, oid, fingerprint)
            if existing:
                return existing["result"]

            if action == "draft.create":
                data = snapshot(db, payload.space_id, payload.snapshot_id)
                document = prepare_draft(db, uid, data, payload.content.model_dump(mode="json"),
                                         payload.title, payload)
                target = uuid4()
                db.execute("INSERT INTO drafts (user_id,draft_id,space_id) VALUES (%s,%s,%s)",
                           (uid, target, payload.space_id))
                result = append_draft(db, uid, target, 1, document)
            elif action == "draft.edit":
                check_version(payload.expected_version, draft["version"])
                if draft["status"] == "archived":
                    raise ApiError(409, "plan_cancelled", "该计划已取消")
                if draft["status"] == "confirmed":
                    version = db.execute(
                        "SELECT plan_version_id FROM plan_versions WHERE user_id=%s AND draft_version_id=%s",
                        (uid, draft["draft_version_id"])).fetchone()
                    if version and last_feedback(db, uid, version[0]):
                        raise ApiError(409, "progress_conflict", "请先根据当前进度重排")
                content = payload.content.model_dump(mode="json") if payload.content else draft["content"]
                document = prepare_draft(db, uid, pinned(db, draft), content,
                                         body.get("title", draft["title"]), payload, draft)
                result = append_draft(db, uid, target, draft["version"] + 1, document)
            elif action == "operation.cancel":
                if op["status"] == "running":
                    finish(db, uid, op["operation_id"], "cancelled", None)
                result = operation(db, uid, op["operation_id"])
            else:
                result = self.plan_change(db, action, target, head, payload)
            claim(db, uid, oid, action, target, fingerprint, result)
            return result

    def archive_draft(self, did, payload):
        uid, oid = self.uid, payload.operation_id
        fingerprint = digest(["draft.archive", str(did)])
        with self.write() as db:
            draft = latest(db, uid, did)
            replay = operation(db, uid, oid, fingerprint)
            if replay:
                return replay["result"]
            if draft["status"] == "archived":
                raise ApiError(409, "draft_archived", "草稿已归档")
            previous = draft["status"]
            db.execute(
                "UPDATE drafts SET status='archived',updated_at=clock_timestamp() "
                "WHERE user_id=%s AND draft_id=%s", (uid, did)
            )
            result = {"draft_id": str(did), "status": "archived", "previous_status": previous}
            claim(db, uid, oid, "draft.archive", did, fingerprint, result)
            return result

    def restore_draft(self, did, payload):
        uid, oid = self.uid, payload.operation_id
        fingerprint = digest(["draft.restore", str(did), str(payload.archive_operation_id)])
        with self.write() as db:
            draft = latest(db, uid, did)
            replay = operation(db, uid, oid, fingerprint)
            if replay:
                return replay["result"]
            archive = db.execute(
                """SELECT completed_at,result FROM operations
                   WHERE user_id=%s AND operation_id=%s AND action='draft.archive'
                     AND target_id=%s""", (uid, payload.archive_operation_id, did)
            ).fetchone()
            if not archive:
                raise ApiError(404, "archive_not_found", "归档操作不存在")
            completed_at, archive_result = archive
            if not completed_at or (completed_at.timestamp() < time() - 30):
                raise ApiError(409, "restore_window_expired", "草稿恢复窗口已过期")
            if draft["status"] != "archived":
                raise ApiError(409, "draft_not_archived", "草稿当前未归档")
            previous = archive_result.get("previous_status", "editing") if archive_result else "editing"
            if previous not in {"editing", "confirmed"}:
                previous = "editing"
            db.execute(
                "UPDATE drafts SET status=%s,updated_at=clock_timestamp() "
                "WHERE user_id=%s AND draft_id=%s", (previous, uid, did)
            )
            result = {"draft_id": str(did), "status": previous, "restored": True}
            claim(db, uid, oid, "draft.restore", did, fingerprint, result)
            return result

    def plan_change(self, db, action, pid, head, payload):
        uid = self.uid
        did, state, vid, number, outcome, source = head
        check_version(payload.expected_version, number)
        if state == "cancelled":
            raise ApiError(409, "plan_cancelled", "计划已取消")
        if action == "plan.cancel":
            db.execute("UPDATE plans SET status='cancelled',updated_at=now() WHERE user_id=%s AND plan_id=%s",
                       (uid, pid))
            db.execute("UPDATE drafts SET status='archived',updated_at=now() WHERE user_id=%s AND draft_id=%s",
                       (uid, did))
            return {"plan_id": str(pid), "status": "cancelled"}

        draft = latest(db, uid, did)
        if outcome != "feasible" or str(source) != draft["draft_version_id"]:
            raise ApiError(409, "progress_conflict", "需要当前已确认的可行计划")
        data = pinned(db, draft)
        previous = last_feedback(db, uid, vid)
        content = draft["content"]
        if action == "plan.progress":
            check_places(data, [payload.location_id])
            baseline = previous[1] if previous else draft["progress"] or {
                "current_time": content["earliest_start"], "completed": [], "skipped": []}
            feedback = advance(draft, baseline, payload)
            key, = db.execute(
                """INSERT INTO plan_progress (user_id,plan_id,plan_version_id,feedback)
                   VALUES (%s,%s,%s,%s) RETURNING progress_id""", (uid, pid, vid, Jsonb(feedback))).fetchone()
            return {"progress_id": str(key), "plan_id": str(pid), "plan_version": number, "feedback": feedback}

        if not previous or previous[0] != payload.progress_id:
            raise ApiError(409, "progress_conflict", "请确认最新进度")
        feedback = {**previous[1], "progress_id": str(previous[0])}
        frozen = set(feedback["completed"] + feedback["skipped"])
        remaining = [task for task in content["tasks"] if task["task_id"] not in frozen]
        updated = {**content, "tasks": remaining, "earliest_start": feedback["current_time"],
                   "start": feedback["location_id"]}
        document = draft_input(data, draft["title"], updated, feedback)
        if draft.get("memory_impact") and "lunch" not in frozen:
            # Keep the original binding until the user replaces or explicitly
            # clears it. Confirmation below rejects stale or deleted sources.
            document["memory_impact"] = draft["memory_impact"]
        return append_draft(db, uid, did, draft["version"] + 1, document)

    def confirm(self, did, payload):
        uid, oid = self.uid, payload.operation_id
        fingerprint = digest(["draft.confirm", str(did), payload.model_dump(mode="json", exclude={"operation_id"})])
        with self.write() as db:
            draft = latest(db, uid, did)
            replay = operation(db, uid, oid, fingerprint)
            if replay:
                return replay
            check_version(payload.expected_version, draft["version"])
            if draft["status"] == "archived":
                raise ApiError(409, "plan_cancelled", "计划已取消")
            if not payload.confirmed:
                raise ApiError(422, "confirmation_required", "必须明确确认草稿")
            if (payload.input_digest != draft["input_digest"]
                    or str(payload.snapshot_id) != draft["snapshot_id"]):
                raise ApiError(409, "confirmation_expired", "确认摘要或快照已过期")
            if draft["missing_fields"]:
                raise ApiError(422, "missing_fields", "请补全草稿", missing_fields=draft["missing_fields"])
            vid = draft["draft_version_id"]
            canonical = db.execute(
                """SELECT operation_id FROM operations WHERE user_id=%s AND action='draft.confirm'
                   AND target_id=%s AND status IN ('running','succeeded')""", (uid, vid)).fetchone()
            if canonical:
                current = require(operation(db, uid, canonical[0], fingerprint))
                if current["status"] != "timed_out":
                    claim(db, uid, oid, "confirm.alias", canonical[0], fingerprint)
                    return current
            data = pinned(db, draft)
            for impact in draft.get("memory_impact", []):
                if lunch_impact(db, uid, data, draft["content"], impact["memory_id"]) != impact:
                    raise ApiError(409, "memory_changed", "午饭偏好已更新，请重新选择")
            claim(db, uid, oid, "draft.confirm", vid, fingerprint)

        # Keep planner failures out of the commit transaction. An unavailable
        # database leaves a bounded claim, never a partially committed plan.
        def stopped():
            with self.store.connect() as db:
                return not db.execute(
                    """SELECT 1 FROM operations WHERE user_id=%s AND operation_id=%s
                       AND target_id=%s AND status='running'""", (uid, oid, vid)).fetchone()

        try:
            document = run_plan(data, draft, cancel_check=stopped)
        except Exception as exc:
            logging.getLogger(__name__).error("planner exception=%s", type(exc).__name__)
            document = {"status": "planner_failed"}
        with self.write() as db:
            current = require(operation(db, uid, oid))
            if current["status"] != "running":
                return current
            head = latest(db, uid, did)
            if head["draft_version_id"] != vid or head["status"] == "archived":
                return finish(db, uid, oid, "cancelled", {"code": "draft_superseded"})
            if document["status"] == "cancelled":
                return finish(db, uid, oid, "cancelled", None)
            if document["status"] not in {"feasible", "infeasible"}:
                return finish(db, uid, oid, "failed", {
                    "code": document["status"], "retryable": True, "reasons": document.get("reasons", [])})
            # The solver releases the account lock. A preference may have been
            # disabled, replaced or erased before the result is ready.
            for impact in draft.get("memory_impact", []):
                try:
                    live = lunch_impact(db, uid, data, draft["content"], impact["memory_id"])
                except ApiError:
                    live = None
                if live != impact:
                    return finish(db, uid, oid, "cancelled", {"code": "memory_changed"})
            try:
                # A failed version insert must roll back the plan and leave
                # the outer transaction usable for recording the failure.
                with db.transaction():
                    result = publish(db, uid, draft, document)
            except psycopg.Error as exc:
                logging.getLogger(__name__).error("plan storage sqlstate=%s", exc.sqlstate)
                return finish(db, uid, oid, "failed", {"code": "plan_write_failed", "retryable": True})
            return finish(db, uid, oid, "succeeded", result)


def publish(db, uid, draft, document):
    did = draft["draft_id"]
    pid, = db.execute(
        """INSERT INTO plans (user_id,draft_id,space_id,status) VALUES (%s,%s,%s,'generated')
           ON CONFLICT (user_id,draft_id) DO UPDATE SET updated_at=clock_timestamp()
           RETURNING plan_id""", (uid, did, draft["space_id"])).fetchone()
    number, = db.execute(
        "SELECT COALESCE(MAX(version_number),0)+1 FROM plan_versions WHERE user_id=%s AND plan_id=%s",
        (uid, pid)).fetchone()
    feasible = document["status"] == "feasible"
    config = {k: document[k] for k in ("selected_task_ids", "dropped_optional", "total_distance_mm",
                                       "total_travel_seconds", "total_wait_seconds")}
    config.update(snapshot_sha256=draft["package_sha256"], speed_m_per_minute=100)
    vid, = db.execute(
        """INSERT INTO plan_versions
           (user_id,plan_id,draft_version_id,snapshot_id,version_number,status,
            algorithm_version,configuration,timeline,route,risks,unsat_reason,memory_impact)
           VALUES (%s,%s,%s,%s,%s,%s,'m3-deterministic-1',%s,%s,%s,%s,%s,%s) RETURNING plan_version_id""",
        (uid, pid, draft["draft_version_id"], draft["snapshot_id"], number,
         "feasible" if feasible else "unsat", Jsonb(config), Jsonb(document["steps"]),
         Jsonb(document["route"]), Jsonb(["estimated_walking_time"] if document["route"] else []),
         None if feasible else Jsonb({"reasons": document["reasons"]}),
         Jsonb(draft.get("memory_impact", [])))).fetchone()
    db.execute("UPDATE drafts SET status='confirmed',updated_at=now() WHERE user_id=%s AND draft_id=%s",
               (uid, did))
    return {"plan_id": str(pid), "plan_version": number, "plan_version_id": str(vid), "status": document["status"]}


def versions(db, uid, pid, number=None):
    if number is None:
        rows = db.execute(
            """SELECT version_number,status,snapshot_id,created_at FROM plan_versions
               WHERE user_id=%s AND plan_id=%s ORDER BY version_number""", (uid, pid)).fetchall()
        if not rows:
            raise ApiError(404, "not_found", "资源不存在")
        return {"plan_id": pid, "items": [
            {"version": n, "status": "infeasible" if status == "unsat" else status,
             "snapshot_id": sid, "created_at": created} for n, status, sid, created in rows]}
    row, = require(db.execute(
        """SELECT (to_jsonb(v) - 'user_id' - 'version_number') ||
                  jsonb_build_object('version', v.version_number, 'draft', d.content,
                                     'draft_version', d.version_number)
           FROM plan_versions v JOIN draft_versions d USING (user_id,draft_version_id)
           WHERE v.user_id=%s AND v.plan_id=%s AND v.version_number=%s""", (uid, pid, number)).fetchone())
    if row["status"] == "unsat":
        row["status"] = "infeasible"
    for impact in row["memory_impact"]:
        source = db.execute("SELECT status FROM memories WHERE user_id=%s AND memory_id=%s",
                            (uid, impact["memory_id"])).fetchone()
        impact["source_status"] = source[0] if source else "deleted"
    return row
