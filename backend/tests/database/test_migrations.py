"""PostgreSQL acceptance checks for the database foundation.

Run against a disposable PostgreSQL/pgvector database, for example:

    $env:DATABASE_URL = "postgresql://postgres:test@127.0.0.1:55432/xingxv"
    python -m pytest backend/tests/database -q

The suite skips when DATABASE_URL is unset so normal unit-test runs do not need
an external service.
"""
from pathlib import Path
import os

import pytest

psycopg = pytest.importorskip("psycopg")

DATABASE_URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is required")
MIGRATION = Path(__file__).parents[2] / "migrations" / "001_initial.sql"


@pytest.fixture
def db():
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        with connection.transaction(force_rollback=True):
            yield connection
        # The fixture transaction rolls back test rows. The migration itself is
        # intentionally committed and therefore remains available to following tests.


def _user(connection, username):
    return connection.execute(
        """
        INSERT INTO users (username, password_hash)
        VALUES (%s, '$argon2id$v=19$m=65536,t=3,p=1$test$test')
        RETURNING user_id
        """,
        (username,),
    ).fetchone()[0]


def test_migration_can_be_applied_twice_and_campus_is_singleton(db):
    assert db.execute("SELECT count(*) FROM spaces WHERE space_id = 'campus'").fetchone()[0] == 1
    assert db.execute(
        "SELECT count(*) FROM schema_migrations WHERE version = '001_initial'"
    ).fetchone()[0] == 1


def test_composite_owner_foreign_key_rejects_cross_account_plan(db):
    owner = _user(db, "owner")
    other = _user(db, "other")
    draft_id = db.execute(
        """
        INSERT INTO drafts (user_id, space_id, title)
        VALUES (%s, 'campus', 'owner draft')
        RETURNING draft_id
        """,
        (owner,),
    ).fetchone()[0]

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with db.transaction():
            db.execute(
                """
                INSERT INTO plans (user_id, draft_id, space_id)
                VALUES (%s, %s, 'campus')
                """,
                (other, draft_id),
            )


def test_operation_id_is_idempotent_per_account(db):
    user_id = _user(db, "operations")
    operation_id = "00000000-0000-0000-0000-000000000001"
    db.execute(
        """
        INSERT INTO operations (operation_id, user_id, action, request_digest)
        VALUES (%s, %s, 'draft.confirm', 'digest-a')
        """,
        (operation_id, user_id),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        with db.transaction():
            db.execute(
                """
                INSERT INTO operations (operation_id, user_id, action, request_digest)
                VALUES (%s, %s, 'draft.confirm', 'digest-a')
                """,
                (operation_id, user_id),
            )


def test_vector_dimension_is_stored_and_checked(db):
    user_id = _user(db, "vectors")
    memory_id = db.execute(
        """
        INSERT INTO memories (user_id, entity_key, memory_type, value)
        VALUES (%s, 'walking-speed', 'preference', '{"meters_per_minute": 80}')
        RETURNING memory_id
        """,
        (user_id,),
    ).fetchone()[0]
    vector = "[" + ",".join(["0"] * 4096) + "]"
    db.execute(
        """
        INSERT INTO memory_embeddings
            (memory_id, user_id, content_version, provider, model, dimensions, embedding)
        VALUES (%s, %s, 1, 'siliconflow', 'Qwen/Qwen3-Embedding-8B', 4096, %s::vector)
        """,
        (memory_id, user_id, vector),
    )
    assert db.execute(
        "SELECT dimensions, vector_dims(embedding) FROM memory_embeddings WHERE memory_id = %s",
        (memory_id,),
    ).fetchone() == (4096, 4096)

    with pytest.raises(psycopg.errors.CheckViolation):
        with db.transaction():
            db.execute(
                """
                INSERT INTO memory_embeddings
                    (memory_id, user_id, content_version, provider, model, dimensions, embedding)
                VALUES (%s, %s, 2, 'siliconflow', 'Qwen/Qwen3-Embedding-8B', 1536, %s::vector)
                """,
                (memory_id, user_id, vector),
            )
