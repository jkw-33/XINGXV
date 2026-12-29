import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).parents[2]))
from app.campus import activate, digest, publish, read_snapshot


ROOT = Path(__file__).parents[3]
PACKAGE = ROOT / "spaces/campus/m2_snapshot.json"


def test_package_digest():
    raw = json.loads(PACKAGE.read_text(encoding="utf-8"))
    assert digest(raw) == PACKAGE.with_suffix(".sha256").read_text().strip()


@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="requires disposable pgvector database")
def test_publish_pin_rollback_and_reject_corruption():
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        for name in ("001_initial", "002_snapshots"):
            db.execute((ROOT / f"backend/migrations/{name}.sql").read_text(encoding="utf-8"))
        with db.transaction(force_rollback=True):
            first = json.loads(PACKAGE.read_text(encoding="utf-8"))
            publish(db, first, digest(first), initial=True)
            second = deepcopy(first)
            second["snapshot_id"] = str(uuid4())
            for edge in second["edges"]:
                edge["snapshot_id"] = second["snapshot_id"]
            publish(db, second, digest(second))
            publish(db, first, digest(first), initial=True)
            assert read_snapshot(db, "campus")["snapshot_id"] == second["snapshot_id"]
            assert read_snapshot(db, "campus", UUID(first["snapshot_id"]))["locations"] == first["locations"]
            assert read_snapshot(db, "other", UUID(first["snapshot_id"])) is None
            activate(db, UUID(first["snapshot_id"]))
            assert read_snapshot(db, "campus", UUID(second["snapshot_id"])) is not None
            with pytest.raises(ValueError):
                activate(db, uuid4())
            damaged = deepcopy(second)
            damaged["source"]["version"] = "altered"
            with pytest.raises(ValueError, match="checksum"):
                publish(db, damaged, digest(second))
            with pytest.raises(ValueError, match="already bound"):
                publish(db, damaged, digest(damaged))
            damaged["locations"][0]["category"] = "different"
            with pytest.raises(ValueError, match="reassigned"):
                publish(db, damaged, digest(damaged))
            damaged["locations"][0]["arrival_node"] = "missing"
            with pytest.raises(ValueError):
                publish(db, damaged, digest(damaged))
            assert read_snapshot(db, "campus")["snapshot_id"] == first["snapshot_id"]
