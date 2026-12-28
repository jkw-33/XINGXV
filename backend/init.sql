-- Executed only when PostgreSQL creates an empty data directory.
\set client_password `cat /client/password`
BEGIN;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE ROLE xingxv_api LOGIN PASSWORD :'client_password';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE TABLE spaces (
    space_id text PRIMARY KEY
);
INSERT INTO spaces (space_id) VALUES ('campus');
GRANT SELECT ON spaces TO xingxv_api;
COMMIT;
