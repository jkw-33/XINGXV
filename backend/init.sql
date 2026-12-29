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

\ir migrations/001_initial.sql

BEGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM xingxv_api;
GRANT USAGE ON SCHEMA public TO xingxv_api;
GRANT SELECT ON spaces, schema_migrations TO xingxv_api;
GRANT SELECT, INSERT, UPDATE ON users, sessions TO xingxv_api;
COMMIT;
SELECT pg_advisory_unlock(76041410);
