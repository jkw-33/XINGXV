-- Compose runs this script with psql after PostgreSQL is ready.
\set ON_ERROR_STOP on
SELECT pg_advisory_lock(76041410);
\set client_password `cat /client/password`

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xingxv_api') THEN
        CREATE ROLE xingxv_api LOGIN;
    END IF;
END
$$;
ALTER ROLE xingxv_api PASSWORD :'client_password';

\set publisher_password `cat /publisher/password`
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xingxv_publisher') THEN
        CREATE ROLE xingxv_publisher LOGIN;
    END IF;
END
$$;
ALTER ROLE xingxv_publisher PASSWORD :'publisher_password';

\ir migrations/001_initial.sql
\ir migrations/002_snapshots.sql

BEGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM xingxv_api;
GRANT USAGE ON SCHEMA public TO xingxv_api;
GRANT SELECT ON spaces, schema_migrations, space_snapshots TO xingxv_api;
GRANT USAGE ON SCHEMA public TO xingxv_publisher;
GRANT SELECT, UPDATE (default_snapshot_id, updated_at) ON spaces TO xingxv_publisher;
GRANT SELECT, INSERT ON space_snapshots TO xingxv_publisher;
GRANT SELECT, INSERT, UPDATE ON users, sessions TO xingxv_api;
COMMIT;
\ir migrations/003_m4_versions.sql
\ir migrations/004_m6_memory_candidates.sql
\ir migrations/005_memory_privacy.sql
SELECT pg_advisory_unlock(76041410);
