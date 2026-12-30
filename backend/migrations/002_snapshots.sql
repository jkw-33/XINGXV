BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS space_snapshots_pair ON space_snapshots(space_id, snapshot_id);
ALTER TABLE spaces ADD COLUMN IF NOT EXISTS default_snapshot_id uuid;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='spaces'::regclass
                   AND conname='spaces_same_space_snapshot') THEN
        ALTER TABLE spaces ADD CONSTRAINT spaces_same_space_snapshot
            FOREIGN KEY (space_id, default_snapshot_id)
            REFERENCES space_snapshots(space_id, snapshot_id);
    END IF;
END
$$;

INSERT INTO schema_migrations (version) VALUES ('002_snapshots') ON CONFLICT DO NOTHING;
COMMIT;
