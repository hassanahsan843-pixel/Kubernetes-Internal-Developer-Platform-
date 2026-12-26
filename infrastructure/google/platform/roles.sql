-- Google gives every login the rights of an administrator. This takes them away again, so that a
-- stolen password of the API cannot touch the schema, the audit log or another database.
-- It may run as often as it likes.
\set ON_ERROR_STOP on
GRANT idp_owner, keycloak TO CURRENT_USER;
ALTER DATABASE idp OWNER TO idp_owner;
ALTER DATABASE keycloak OWNER TO keycloak;
REVOKE cloudsqlsuperuser FROM idp_owner, idp_app, keycloak;
ALTER ROLE idp_owner NOCREATEDB NOCREATEROLE;
ALTER ROLE idp_app NOCREATEDB NOCREATEROLE;
ALTER ROLE keycloak NOCREATEDB NOCREATEROLE;
REVOKE CONNECT ON DATABASE idp, keycloak FROM PUBLIC;
GRANT CONNECT ON DATABASE idp TO idp_app;
