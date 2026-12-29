-- M6 memory candidates and least-privilege API access.
BEGIN;

CREATE TABLE IF NOT EXISTS memory_candidates (
    candidate_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    space_id text,
    entity_key text NOT NULL,
    memory_type text NOT NULL,
    scope jsonb NOT NULL DEFAULT '{}'::jsonb,
    value jsonb NOT NULL,
    source jsonb NOT NULL DEFAULT '{}'::jsonb,
    content_sha256 text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    memory_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT memory_candidates_user_fk FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    CONSTRAINT memory_candidates_space_fk FOREIGN KEY (space_id) REFERENCES spaces(space_id) ON DELETE RESTRICT,
    CONSTRAINT memory_candidates_memory_fk FOREIGN KEY (user_id, memory_id)
        REFERENCES memories(user_id, memory_id) ON DELETE RESTRICT,
    CONSTRAINT memory_candidates_status_ck CHECK (status IN ('pending', 'accepted', 'rejected')),
    CONSTRAINT memory_candidates_owner_uq UNIQUE (user_id, candidate_id)
);
CREATE INDEX IF NOT EXISTS memory_candidates_lookup_idx
    ON memory_candidates(user_id, status, created_at DESC);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xingxv_api') THEN
        GRANT SELECT, INSERT ON memories, memory_candidates, memory_confirmations, operations TO xingxv_api;
        GRANT SELECT, INSERT, UPDATE (embedding, generation_config) ON memory_embeddings TO xingxv_api;
        GRANT UPDATE (status, updated_at, content_version, value) ON memories TO xingxv_api;
        GRANT UPDATE (status, updated_at, memory_id) ON memory_candidates TO xingxv_api;
        GRANT UPDATE (status, result, completed_at) ON operations TO xingxv_api;
    END IF;
END
$$;

INSERT INTO schema_migrations (version) VALUES ('004_m6_memory_candidates') ON CONFLICT DO NOTHING;
COMMIT;
