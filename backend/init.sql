-- Empty-database bootstrap used by docker compose. The body mirrors
-- backend/migrations/001_initial.sql so this file remains self-contained
-- when PostgreSQL only mounts docker-entrypoint-initdb.d/01-init.sql.
\set client_password `cat /client/password`

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xingxv_api') THEN
        CREATE ROLE xingxv_api LOGIN;
    END IF;
END
$$;
ALTER ROLE xingxv_api PASSWORD :'client_password';
-- XINGXV database foundation, M1/M4
-- Safe to run repeatedly against the same database.
BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS users (
    user_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username text NOT NULL,
    password_hash text NOT NULL,
    display_name text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT users_username_normalized_ck CHECK (username = lower(btrim(username)) AND username <> ''),
    CONSTRAINT users_password_argon2id_ck CHECK (password_hash ~ '^\$argon2id\$')
);
CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower_uq ON users (lower(username));

CREATE TABLE IF NOT EXISTS spaces (
    space_id text PRIMARY KEY,
    name text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS space_snapshots (
    snapshot_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    space_id text NOT NULL,
    snapshot_version integer NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    package_sha256 text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    CONSTRAINT space_snapshots_status_ck CHECK (status IN ('draft', 'published', 'retired')),
    CONSTRAINT space_snapshots_version_ck CHECK (snapshot_version > 0),
    CONSTRAINT space_snapshots_space_fk FOREIGN KEY (space_id) REFERENCES spaces(space_id) ON DELETE RESTRICT,
    CONSTRAINT space_snapshots_unique_version UNIQUE (space_id, snapshot_version),
    CONSTRAINT space_snapshots_unique_digest UNIQUE (space_id, package_sha256)
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    token_digest bytea NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT sessions_user_fk FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    CONSTRAINT sessions_token_digest_uq UNIQUE (token_digest),
    CONSTRAINT sessions_expiry_ck CHECK (expires_at > created_at)
);
CREATE INDEX IF NOT EXISTS sessions_user_active_idx ON sessions (user_id, expires_at) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS drafts (
    draft_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    space_id text NOT NULL,
    status text NOT NULL DEFAULT 'editing',
    title text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT drafts_user_fk FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    CONSTRAINT drafts_space_fk FOREIGN KEY (space_id) REFERENCES spaces(space_id) ON DELETE RESTRICT,
    CONSTRAINT drafts_status_ck CHECK (status IN ('editing', 'confirmed', 'archived')),
    CONSTRAINT drafts_owner_uq UNIQUE (user_id, draft_id)
);
CREATE INDEX IF NOT EXISTS drafts_user_updated_idx ON drafts (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS draft_versions (
    draft_version_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    draft_id uuid NOT NULL,
    user_id uuid NOT NULL,
    version_number integer NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    content jsonb NOT NULL DEFAULT '{}'::jsonb,
    content_sha256 text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT draft_versions_draft_fk FOREIGN KEY (user_id, draft_id) REFERENCES drafts(user_id, draft_id) ON DELETE CASCADE,
    CONSTRAINT draft_versions_status_ck CHECK (status IN ('draft', 'confirmed', 'superseded')),
    CONSTRAINT draft_versions_number_ck CHECK (version_number > 0),
    CONSTRAINT draft_versions_unique_number UNIQUE (draft_id, version_number),
    CONSTRAINT draft_versions_owner_uq UNIQUE (user_id, draft_version_id)
);
CREATE INDEX IF NOT EXISTS draft_versions_user_draft_idx ON draft_versions (user_id, draft_id, version_number DESC);

CREATE TABLE IF NOT EXISTS draft_items (
    draft_item_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    draft_version_id uuid NOT NULL,
    draft_id uuid NOT NULL,
    user_id uuid NOT NULL,
    stable_item_id text NOT NULL,
    position integer NOT NULL,
    raw_text text,
    source jsonb NOT NULL DEFAULT '{}'::jsonb,
    missing_fields jsonb NOT NULL DEFAULT '[]'::jsonb,
    proposal_diff jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT draft_items_version_fk FOREIGN KEY (user_id, draft_version_id) REFERENCES draft_versions(user_id, draft_version_id) ON DELETE CASCADE,
    CONSTRAINT draft_items_draft_fk FOREIGN KEY (user_id, draft_id) REFERENCES drafts(user_id, draft_id) ON DELETE CASCADE,
    CONSTRAINT draft_items_position_ck CHECK (position >= 0),
    CONSTRAINT draft_items_owner_stable_uq UNIQUE (user_id, draft_version_id, stable_item_id),
    CONSTRAINT draft_items_owner_id_uq UNIQUE (user_id, draft_item_id)
);

CREATE TABLE IF NOT EXISTS plans (
    plan_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    draft_id uuid NOT NULL,
    space_id text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT plans_draft_fk FOREIGN KEY (user_id, draft_id) REFERENCES drafts(user_id, draft_id) ON DELETE CASCADE,
    CONSTRAINT plans_space_fk FOREIGN KEY (space_id) REFERENCES spaces(space_id) ON DELETE RESTRICT,
    CONSTRAINT plans_status_ck CHECK (status IN ('pending', 'generated', 'failed', 'cancelled')),
    CONSTRAINT plans_owner_uq UNIQUE (user_id, plan_id)
);
CREATE INDEX IF NOT EXISTS plans_user_updated_idx ON plans (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS plan_versions (
    plan_version_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    plan_id uuid NOT NULL,
    user_id uuid NOT NULL,
    draft_version_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    version_number integer NOT NULL,
    status text NOT NULL,
    algorithm_version text NOT NULL,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    memory_impact jsonb NOT NULL DEFAULT '[]'::jsonb,
    timeline jsonb NOT NULL DEFAULT '[]'::jsonb,
    route jsonb NOT NULL DEFAULT '[]'::jsonb,
    risks jsonb NOT NULL DEFAULT '[]'::jsonb,
    unsat_reason jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT plan_versions_plan_fk FOREIGN KEY (user_id, plan_id) REFERENCES plans(user_id, plan_id) ON DELETE CASCADE,
    CONSTRAINT plan_versions_draft_version_fk FOREIGN KEY (user_id, draft_version_id) REFERENCES draft_versions(user_id, draft_version_id) ON DELETE RESTRICT,
    CONSTRAINT plan_versions_snapshot_fk FOREIGN KEY (snapshot_id) REFERENCES space_snapshots(snapshot_id) ON DELETE RESTRICT,
    CONSTRAINT plan_versions_status_ck CHECK (status IN ('feasible', 'unsat', 'failed')),
    CONSTRAINT plan_versions_number_ck CHECK (version_number > 0),
    CONSTRAINT plan_versions_unique_number UNIQUE (plan_id, version_number),
    CONSTRAINT plan_versions_owner_uq UNIQUE (user_id, plan_version_id)
);

CREATE TABLE IF NOT EXISTS memories (
    memory_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    space_id text,
    entity_key text NOT NULL,
    memory_type text NOT NULL,
    scope jsonb NOT NULL DEFAULT '{}'::jsonb,
    value jsonb NOT NULL,
    content_version integer NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'active',
    applicable_from timestamptz,
    applicable_to timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT memories_user_fk FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    CONSTRAINT memories_space_fk FOREIGN KEY (space_id) REFERENCES spaces(space_id) ON DELETE RESTRICT,
    CONSTRAINT memories_status_ck CHECK (status IN ('active', 'inactive', 'deleted')),
    CONSTRAINT memories_content_version_ck CHECK (content_version > 0),
    CONSTRAINT memories_applicable_range_ck CHECK (applicable_to IS NULL OR applicable_from IS NULL OR applicable_to > applicable_from),
    CONSTRAINT memories_owner_uq UNIQUE (user_id, memory_id)
);
CREATE INDEX IF NOT EXISTS memories_lookup_idx ON memories (user_id, space_id, entity_key, memory_type, status);

CREATE TABLE IF NOT EXISTS memory_confirmations (
    confirmation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    memory_id uuid NOT NULL,
    user_id uuid NOT NULL,
    decision text NOT NULL,
    content_sha256 text NOT NULL,
    confirmed_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT memory_confirmations_memory_fk FOREIGN KEY (user_id, memory_id) REFERENCES memories(user_id, memory_id) ON DELETE CASCADE,
    CONSTRAINT memory_confirmations_decision_ck CHECK (decision IN ('accepted', 'rejected')),
    CONSTRAINT memory_confirmations_owner_uq UNIQUE (user_id, confirmation_id)
);

CREATE TABLE IF NOT EXISTS vector_configs (
    vector_config_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    provider text NOT NULL,
    model text NOT NULL,
    model_version text NOT NULL DEFAULT '',
    dimensions integer NOT NULL,
    generation_config jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT vector_configs_dimensions_ck CHECK (dimensions > 0),
    CONSTRAINT vector_configs_identity_uq UNIQUE (provider, model, model_version, dimensions)
);
INSERT INTO vector_configs (provider, model, model_version, dimensions)
VALUES ('siliconflow', 'Qwen/Qwen3-Embedding-8B', '', 4096)
ON CONFLICT (provider, model, model_version, dimensions) DO NOTHING;

CREATE TABLE IF NOT EXISTS memory_embeddings (
    embedding_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    memory_id uuid NOT NULL,
    user_id uuid NOT NULL,
    content_version integer NOT NULL,
    provider text NOT NULL,
    model text NOT NULL,
    model_version text NOT NULL DEFAULT '',
    dimensions integer NOT NULL,
    embedding vector(4096) NOT NULL,
    generation_config jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT memory_embeddings_memory_fk FOREIGN KEY (user_id, memory_id) REFERENCES memories(user_id, memory_id) ON DELETE CASCADE,
    CONSTRAINT memory_embeddings_content_version_ck CHECK (content_version > 0),
    CONSTRAINT memory_embeddings_dimensions_ck CHECK (dimensions = 4096 AND vector_dims(embedding) = dimensions),
    CONSTRAINT memory_embeddings_owner_uq UNIQUE (user_id, embedding_id),
    CONSTRAINT memory_embeddings_version_config_uq UNIQUE (memory_id, content_version, provider, model, model_version, dimensions)
);

CREATE TABLE IF NOT EXISTS operations (
    operation_id uuid NOT NULL,
    user_id uuid NOT NULL,
    action text NOT NULL,
    target_type text,
    target_id uuid,
    request_digest text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    completed_at timestamptz,
    CONSTRAINT operations_pk PRIMARY KEY (user_id, operation_id),
    CONSTRAINT operations_user_fk FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    CONSTRAINT operations_status_ck CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled', 'conflict')),
    CONSTRAINT operations_completed_ck CHECK (completed_at IS NULL OR started_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS operations_user_created_idx ON operations (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
    audit_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    action text NOT NULL,
    target_type text,
    target_id uuid,
    outcome text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT audit_logs_user_fk FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS audit_logs_user_created_idx ON audit_logs (user_id, created_at DESC);

INSERT INTO schema_migrations (version) VALUES ('001_initial')
ON CONFLICT (version) DO NOTHING;
INSERT INTO spaces (space_id, name)
VALUES ('campus', 'Campus')
ON CONFLICT (space_id) DO NOTHING;

COMMIT;


GRANT USAGE ON SCHEMA public TO xingxv_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO xingxv_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO xingxv_api;
