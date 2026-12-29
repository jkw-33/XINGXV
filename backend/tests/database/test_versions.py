"""Apply the M4 migration twice and test its guardrails independently of HTTP."""
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="requires disposable DATABASE_URL")


@pytest.fixture
def db():
    with psycopg.connect(URL) as connection:
        migrations = sorted((Path(__file__).parents[2] / "migrations").glob("*.sql"))
        for migration in migrations + [migrations[-1]]:
            connection.execute(migration.read_text(encoding="utf8"))
        with connection.transaction(force_rollback=True):
            yield connection


def test_version_and_progress_constraints(db):
    uid, other, draft, vid, pid, pv, sid = [uuid4() for _ in range(7)]
    for owner in (uid, other):
        db.execute("INSERT INTO users(user_id,username,password_hash) VALUES (%s,%s,'$argon2id$test')",
                   (owner, str(owner)))
    space = str(uuid4())
    db.execute("INSERT INTO spaces(space_id) VALUES (%s)", (space,))
    db.execute("""INSERT INTO space_snapshots(snapshot_id,space_id,snapshot_version,package_sha256)
                  VALUES (%s,%s,1,'demo')""", (sid, space))
    db.execute("INSERT INTO drafts(user_id,draft_id,space_id) VALUES (%s,%s,%s)", (uid, draft, space))
    db.execute("""INSERT INTO draft_versions(user_id,draft_id,draft_version_id,version_number,content_sha256)
                  VALUES (%s,%s,%s,1,'demo')""", (uid, draft, vid))
    db.execute("INSERT INTO plans(user_id,draft_id,plan_id,space_id) VALUES (%s,%s,%s,%s)",
               (uid, draft, pid, space))
    insert = """INSERT INTO plan_versions(user_id,plan_id,plan_version_id,draft_version_id,snapshot_id,
                version_number,status,algorithm_version) VALUES (%s,%s,%s,%s,%s,%s,'feasible','demo')"""
    db.execute(insert, (uid, pid, pv, vid, sid, 1))
    with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
        db.execute(insert, (uid, pid, uuid4(), vid, sid, 2))
    with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
        db.execute("""INSERT INTO plan_progress(user_id,plan_id,plan_version_id,feedback)
                      VALUES (%s,%s,%s,'{}')""", (other, pid, pv))
    claim = """INSERT INTO operations(user_id,operation_id,action,target_id,request_digest,status)
               VALUES (%s,%s,'draft.confirm',%s,'demo',%s)"""
    db.execute(claim, (uid, uuid4(), vid, "failed"))
    db.execute(claim, (uid, uuid4(), vid, "running"))
    with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
        db.execute(claim, (uid, uuid4(), vid, "running"))


def test_role_has_append_only_access(db):
    if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='xingxv_api'").fetchone():
        pytest.skip("Compose API role absent")
    for table in ("plan_versions", "draft_versions", "plan_progress"):
        assert db.execute(
            """SELECT has_table_privilege('xingxv_api',%s,'INSERT'),
                      has_any_column_privilege('xingxv_api',%s,'UPDATE'),
                      has_table_privilege('xingxv_api',%s,'DELETE')""",
            (table, table, table)).fetchone() == (True, False, False)
    assert db.execute(
        """SELECT has_table_privilege('xingxv_api','memory_embeddings','INSERT'),
                         has_column_privilege('xingxv_api','memory_embeddings','embedding','UPDATE'),
                         has_table_privilege('xingxv_api','memory_embeddings','DELETE')"""
    ).fetchone() == (True, True, False)
