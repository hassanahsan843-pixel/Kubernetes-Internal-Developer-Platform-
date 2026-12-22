"""Pipeline runs, artifacts and webhook deliveries.

Revision ID: 0004
"""

from alembic import op

revision = "0004"
down_revision = "0003"

TABLES = """
CREATE TABLE pipeline_runs (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_id uuid NOT NULL REFERENCES services,
    github_run_id bigint NOT NULL,
    attempt integer NOT NULL,
    event varchar(40) NOT NULL,
    branch varchar(255) NOT NULL,
    commit_sha varchar(40) NOT NULL,
    title varchar(200) NOT NULL,
    url varchar(300) NOT NULL,
    status varchar(20) NOT NULL,
    conclusion varchar(20),
    started_at timestamptz NOT NULL,
    finished_at timestamptz,
    jobs jsonb NOT NULL DEFAULT '[]',
    UNIQUE (github_run_id, attempt));
CREATE INDEX ON pipeline_runs (service_id, started_at DESC);
CREATE INDEX ON pipeline_runs (started_at DESC, id DESC);
CREATE INDEX ON pipeline_runs (service_id) WHERE status <> 'completed';

CREATE TABLE artifacts (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_id uuid NOT NULL REFERENCES services,
    run_id uuid NOT NULL REFERENCES pipeline_runs,
    commit_sha varchar(40) NOT NULL,
    status varchar(20) NOT NULL CHECK (status IN ('pending', 'verified', 'rejected')),
    reason varchar(500),
    image varchar(300),
    digest varchar(71) CHECK (digest ~ '^sha256:[0-9a-f]{64}$'),
    signer varchar(300),
    components integer,
    vulnerabilities jsonb,
    scanned_at timestamptz,
    verified_at timestamptz,
    UNIQUE (service_id, commit_sha),
    -- Nothing can be marked as verified without the facts that prove it.
    CHECK (status <> 'verified' OR (image IS NOT NULL AND digest IS NOT NULL AND signer IS NOT NULL
        AND components IS NOT NULL AND vulnerabilities IS NOT NULL AND scanned_at IS NOT NULL
        AND verified_at IS NOT NULL)));

CREATE UNIQUE INDEX ON artifacts (service_id, digest) WHERE status = 'verified';

CREATE TABLE webhook_deliveries (
    delivery_id varchar(100) PRIMARY KEY,
    event varchar(60) NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now());

GRANT SELECT, INSERT, UPDATE ON pipeline_runs, artifacts TO idp_app;
GRANT SELECT, INSERT, DELETE ON webhook_deliveries TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
