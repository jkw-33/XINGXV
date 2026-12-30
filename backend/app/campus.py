"""Published campus packages. Writes are available only to the local seed job."""

import argparse
import hashlib
import json
from pathlib import Path
from uuid import UUID

import psycopg

from planner.loader import load_snapshot


def digest(raw: dict) -> str:
    data = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def read_snapshot(db, space_id: str, snapshot_id: UUID | None = None) -> dict | None:
    row = db.execute(
        """SELECT p.payload, p.package_sha256, p.published_at, p.snapshot_version, p.snapshot_id
             FROM spaces s JOIN space_snapshots p ON s.space_id = p.space_id
            WHERE s.space_id = %s AND p.snapshot_id = COALESCE(%s::uuid, s.default_snapshot_id)
              AND p.status = 'published'""",
        (space_id, snapshot_id),
    ).fetchone()
    if not row:
        return None
    payload, expected, published, version, identifier = row
    if (not isinstance(payload, dict) or digest(payload) != expected
            or payload.get("snapshot_id") != str(identifier) or payload.get("space_id") != space_id):
        raise ValueError("snapshot integrity check failed")
    return {**payload, "package_sha256": expected, "published_at": published, "snapshot_version": version}


def activate(db, snapshot_id: UUID) -> None:
    with db.transaction():
        candidate = read_snapshot(db, "campus", snapshot_id)
        if candidate is None:
            raise ValueError("unknown published campus snapshot")
        db.execute("UPDATE spaces SET default_snapshot_id = %s, updated_at = now() WHERE space_id = 'campus'",
                   (snapshot_id,))


def publish(db, raw: dict, expected: str, *, initial: bool = False) -> None:
    if digest(raw) != expected:
        raise ValueError("campus package checksum mismatch")
    graph = load_snapshot(raw)
    identifier = UUID(graph.snapshot_id)
    with db.transaction():
        current, = db.execute(
            "SELECT default_snapshot_id FROM spaces WHERE space_id = 'campus' FOR UPDATE"
        ).fetchone()
        # Existing IDs must keep identifying the same kind of place.
        previous = db.execute(
            """SELECT DISTINCT item->>'location_id', item->>'category'
                 FROM space_snapshots CROSS JOIN LATERAL jsonb_array_elements(payload->'locations') item
                WHERE space_id = 'campus' AND status = 'published'"""
        )
        for key, category in previous:
            if key in graph.locations and graph.locations[key].category != category:
                raise ValueError(f"place ID reassigned: {key}")
        db.execute(
            """INSERT INTO space_snapshots
                   (snapshot_id, space_id, snapshot_version, status, package_sha256, payload, published_at)
               SELECT %s, 'campus', COALESCE(MAX(snapshot_version), 0) + 1,
                      'published', %s, %s::jsonb, now()
                 FROM space_snapshots WHERE space_id = 'campus'
               ON CONFLICT (snapshot_id) DO NOTHING""",
            (identifier, expected, json.dumps(raw)),
        )
        stored = read_snapshot(db, "campus", identifier)
        if stored is None or stored["package_sha256"] != expected:
            raise ValueError("snapshot ID already bound to different data")
        if not initial or current is None:
            activate(db, identifier)
        elif read_snapshot(db, "campus") is None:
            raise ValueError("missing default snapshot")


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--seed", action="store_true", help="initialize without overwriting a selected version")
    actions.add_argument("--publish", type=Path, help="validate and select a new package")
    actions.add_argument("--activate", type=UUID, help="select an existing published version")
    args = parser.parse_args()
    with psycopg.connect(host="db", dbname="xingxv", user="xingxv_publisher",
                         password=Path("/publisher/password").read_text().strip(), connect_timeout=5) as db:
        if args.activate:
            activate(db, args.activate)
        else:
            path = args.publish or Path("/campus/m2_snapshot.json")
            raw = json.loads(path.read_text(encoding="utf-8"))
            publish(db, raw, path.with_suffix(".sha256").read_text().strip(), initial=args.seed)
        print("campus", read_snapshot(db, "campus")["snapshot_id"])


if __name__ == "__main__":
    main()
