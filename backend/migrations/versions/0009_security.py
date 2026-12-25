"""Vulnerabilities found after a build, and approved exceptions from policies.

Revision ID: 0009
"""

from alembic import op

revision = "0009"
down_revision = "0008"

TABLES = """
CREATE TABLE scans (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    artifact_id uuid NOT NULL REFERENCES artifacts,
    -- How old the list of known vulnerabilities was. A scan with an old list proves little.
    known_until timestamptz NOT NULL,
    counts jsonb NOT NULL);
CREATE INDEX ON scans (artifact_id, id DESC);

CREATE TABLE findings (
    id uuid PRIMARY KEY,
    artifact_id uuid NOT NULL REFERENCES artifacts,
    vulnerability varchar(60) NOT NULL,
    package varchar(300) NOT NULL,
    installed varchar(200) NOT NULL,
    fixed varchar(300) NOT NULL DEFAULT '',
    severity varchar(10) NOT NULL CHECK (severity IN (
        'critical', 'high', 'medium', 'low', 'unknown')),
    title varchar(300) NOT NULL DEFAULT '',
    url varchar(300) NOT NULL DEFAULT '',
    first_seen_at timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL,
    gone_at timestamptz,
    UNIQUE (artifact_id, vulnerability, package, installed));
CREATE INDEX ON findings (severity) WHERE gone_at IS NULL;

CREATE TABLE policy_exceptions (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    policy varchar(60) NOT NULL,
    reason varchar(500) NOT NULL,
    requested_by uuid NOT NULL REFERENCES users,
    expires_at timestamptz NOT NULL,
    decision varchar(20) CHECK (decision IN ('approved', 'rejected')),
    decided_by uuid REFERENCES users,
    decided_at timestamptz,
    comment varchar(500) NOT NULL DEFAULT '',
    ended_at timestamptz,
    -- What Git holds: empty means that a change is on its way.
    published_at timestamptz,
    CHECK (decided_by <> requested_by),
    CHECK ((decision IS NULL) = (decided_by IS NULL)),
    CHECK (expires_at <= created_at + interval '91 days'));
CREATE UNIQUE INDEX one_open_exception ON policy_exceptions (service_environment_id, policy)
    WHERE ended_at IS NULL AND decision IS DISTINCT FROM 'rejected';

GRANT SELECT, INSERT ON scans TO idp_app;
GRANT SELECT, INSERT, UPDATE ON findings, policy_exceptions TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
