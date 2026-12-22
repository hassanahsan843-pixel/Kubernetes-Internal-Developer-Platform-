#!/bin/sh
# Creates one login per purpose. The API runs as idp_app, which cannot change the schema.
set -eu
psql -v ON_ERROR_STOP=1 -U postgres \
  -v owner="$IDP_DB_OWNER_PASSWORD" -v app="$IDP_DB_APP_PASSWORD" -v kc="$KEYCLOAK_DB_PASSWORD" <<'SQL'
CREATE ROLE idp_owner LOGIN PASSWORD :'owner';
CREATE ROLE idp_app LOGIN PASSWORD :'app';
CREATE ROLE keycloak LOGIN PASSWORD :'kc';
CREATE DATABASE idp OWNER idp_owner;
CREATE DATABASE keycloak OWNER keycloak;
REVOKE CONNECT ON DATABASE idp, keycloak FROM PUBLIC;
GRANT CONNECT ON DATABASE idp TO idp_app;
SQL
