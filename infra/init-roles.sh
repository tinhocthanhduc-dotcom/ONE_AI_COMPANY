#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=owner_password="$ONE_OWNER_PASSWORD" --set=app_password="$ONE_APP_PASSWORD" \
  --set=sync_password="${ONE_SYNC_PASSWORD:-}" --set=auth_password="${ONE_AUTH_PASSWORD:-}" \
  --set=platform_password="${ONE_PLATFORM_PASSWORD:-}" <<'SQL'
CREATE ROLE one_owner LOGIN PASSWORD :'owner_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
CREATE ROLE one_app LOGIN PASSWORD :'app_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO one_owner;
GRANT USAGE ON SCHEMA public TO one_app;
-- ONE-034: sync service role, only when a password is configured; grants come from migration 019.
SELECT :'sync_password' <> '' AS make_sync \gset
\if :make_sync
CREATE ROLE one_sync LOGIN PASSWORD :'sync_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
GRANT USAGE ON SCHEMA public TO one_sync;
\endif
-- ONE-108: login role (password hashes, issuing sessions), only when a password is configured; grants from migration 090.
SELECT :'auth_password' <> '' AS make_auth \gset
\if :make_auth
CREATE ROLE one_auth LOGIN PASSWORD :'auth_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
GRANT USAGE ON SCHEMA public TO one_auth;
\endif
-- ONE-168: login role of the platform admin service (no table privilege; platform_* functions from migration 091).
SELECT :'platform_password' <> '' AS make_platform \gset
\if :make_platform
CREATE ROLE one_platform LOGIN PASSWORD :'platform_password' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
GRANT USAGE ON SCHEMA public TO one_platform;
\endif
SQL
