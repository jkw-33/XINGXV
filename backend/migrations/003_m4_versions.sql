-- Apply after the bootstrap role reset. No changes to archived rows.
BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS plans_one_per_draft ON plans(user_id, draft_id);
CREATE UNIQUE INDEX IF NOT EXISTS plan_versions_one_per_input
    ON plan_versions(user_id, draft_version_id);
CREATE UNIQUE INDEX IF NOT EXISTS plan_versions_progress_key
    ON plan_versions(user_id, plan_id, plan_version_id);

-- target_id of a canonical confirmation is its immutable draft_version_id.
-- Aliases reserve their operation IDs without competing for this slot.
CREATE UNIQUE INDEX IF NOT EXISTS operations_live_confirmation
    ON operations(user_id, target_id)
    WHERE action = 'draft.confirm' AND status IN ('running', 'succeeded');

CREATE TABLE IF NOT EXISTS plan_progress (
    progress_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    plan_id uuid NOT NULL,
    plan_version_id uuid NOT NULL,
    feedback jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (user_id, plan_id, plan_version_id)
        REFERENCES plan_versions(user_id, plan_id, plan_version_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS plan_progress_lookup
    ON plan_progress(user_id, plan_id, created_at DESC);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xingxv_api') THEN
        GRANT SELECT, INSERT ON drafts, draft_versions, plans, plan_versions,
            plan_progress, operations TO xingxv_api;
        GRANT UPDATE (title, status, updated_at) ON drafts TO xingxv_api;
        GRANT UPDATE (status, updated_at) ON plans TO xingxv_api;
        GRANT UPDATE (status, result, completed_at) ON operations TO xingxv_api;
    END IF;
END
$$;

INSERT INTO schema_migrations (version) VALUES ('003_m4_versions') ON CONFLICT DO NOTHING;
COMMIT;
