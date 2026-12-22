"""Users, teams, catalog, sessions, audit log and job queue.

Revision ID: 0001
"""

from alembic import op
from procrastinate.schema import SchemaManager

revision = "0001"
down_revision = None

RECORD = """
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()"""

TABLES = f"""
CREATE TABLE users ({RECORD},
    oidc_subject varchar(255) UNIQUE,
    email varchar(320) NOT NULL UNIQUE CHECK (email = lower(email)),
    name varchar(200) NOT NULL,
    active boolean NOT NULL DEFAULT true);

CREATE TABLE user_roles ({RECORD},
    user_id uuid NOT NULL REFERENCES users,
    role varchar(40) NOT NULL CHECK (role IN ('developer', 'platform_engineer',
        'devops_engineer', 'sre', 'security_engineer', 'administrator')),
    UNIQUE (user_id, role));

CREATE TABLE teams ({RECORD},
    slug varchar(40) NOT NULL UNIQUE,
    name varchar(100) NOT NULL,
    cost_center varchar(40));

CREATE TABLE team_members ({RECORD},
    team_id uuid NOT NULL REFERENCES teams,
    user_id uuid NOT NULL REFERENCES users,
    UNIQUE (team_id, user_id));
CREATE INDEX ON team_members (user_id);

CREATE TABLE sessions ({RECORD},
    token_hash varchar(64) NOT NULL UNIQUE,
    csrf_token varchar(64) NOT NULL,
    user_id uuid NOT NULL REFERENCES users,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz);
CREATE INDEX ON sessions (user_id);
CREATE INDEX ON sessions (expires_at);

CREATE TABLE applications ({RECORD},
    slug varchar(40) NOT NULL UNIQUE,
    name varchar(100) NOT NULL,
    description varchar(1000) NOT NULL DEFAULT '',
    owner_team_id uuid NOT NULL REFERENCES teams,
    status varchar(20) NOT NULL CHECK (status IN ('registering', 'active', 'retired')),
    version integer NOT NULL);
CREATE INDEX ON applications (owner_team_id);

CREATE TABLE services ({RECORD},
    application_id uuid NOT NULL REFERENCES applications,
    slug varchar(40) NOT NULL UNIQUE,
    runtime varchar(20) NOT NULL CHECK (runtime IN ('python', 'nodejs', 'java', 'static')),
    tier integer NOT NULL CHECK (tier BETWEEN 1 AND 3));
CREATE INDEX ON services (application_id);

CREATE TABLE idempotency_keys ({RECORD},
    user_id uuid NOT NULL REFERENCES users,
    key varchar(100) NOT NULL,
    request_hash varchar(64) NOT NULL,
    response jsonb,
    UNIQUE (user_id, key));

CREATE TABLE audit_logs (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL,
    actor_id uuid,
    actor varchar(320) NOT NULL,
    action varchar(80) NOT NULL,
    target_type varchar(40) NOT NULL,
    target_id varchar(80) NOT NULL,
    before jsonb,
    after jsonb,
    correlation_id varchar(64) NOT NULL,
    prev_hash varchar(64) NOT NULL UNIQUE,
    hash varchar(64) NOT NULL UNIQUE);
CREATE INDEX ON audit_logs (target_type, target_id);

CREATE FUNCTION reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END $$;
CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_logs
    FOR EACH STATEMENT EXECUTE FUNCTION reject_change();

GRANT USAGE ON SCHEMA public TO idp_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO idp_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO idp_app;
REVOKE UPDATE, DELETE ON audit_logs FROM idp_app;
REVOKE ALL ON alembic_version FROM idp_app;
"""


def _run(sql: str) -> None:
    # The driver's own cursor sends the text unchanged, including any % signs.
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(sql)


def upgrade() -> None:
    _run(SchemaManager.get_schema())
    _run(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead. The audit log must not be dropped.")
