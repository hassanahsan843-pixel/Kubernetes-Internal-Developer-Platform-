"""Deployments, approvals, configuration versions and drift.

Revision ID: 0006
"""

from alembic import op

revision = "0006"
down_revision = "0005"

TABLES = """
CREATE TABLE service_environments (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_id uuid NOT NULL REFERENCES services,
    environment_id uuid NOT NULL REFERENCES environments,
    namespace varchar(63) NOT NULL UNIQUE,
    known_good_id uuid,
    halted_reason varchar(500),
    UNIQUE (service_id, environment_id));

CREATE TABLE config_versions (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    version integer NOT NULL,
    values jsonb NOT NULL,
    note varchar(200) NOT NULL DEFAULT '',
    created_by uuid REFERENCES users,
    UNIQUE (service_environment_id, version));

CREATE TABLE deployments (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    artifact_id uuid NOT NULL REFERENCES artifacts,
    config_version_id uuid REFERENCES config_versions,
    strategy varchar(20) NOT NULL
        CHECK (strategy IN ('canary', 'bluegreen', 'rolling', 'recreate')),
    release jsonb NOT NULL,
    state varchar(20) NOT NULL CHECK (state IN (
        'validating', 'awaiting_approval', 'committing', 'syncing', 'progressing', 'verifying',
        'rolling_back', 'succeeded', 'failed', 'rolled_back', 'rollback_failed', 'rejected',
        'cancelled')),
    state_since timestamptz NOT NULL DEFAULT now(),
    waited_seconds real NOT NULL DEFAULT 0,
    observed_at timestamptz,
    observation varchar(500),
    reason varchar(500),
    proven_bad boolean NOT NULL DEFAULT false,
    gates jsonb NOT NULL DEFAULT '[]',
    requested_by uuid NOT NULL REFERENCES users,
    note varchar(500) NOT NULL DEFAULT '',
    override_reason varchar(500),
    rollback_of_id uuid REFERENCES deployments,
    commit_sha varchar(40),
    rollback_commit_sha varchar(40),
    finished_at timestamptz);
CREATE INDEX ON deployments (service_environment_id, id DESC);
CREATE INDEX ON deployments (artifact_id);
-- One at a time per service and environment, whatever the code does.
CREATE UNIQUE INDEX one_active_deployment ON deployments (service_environment_id)
    WHERE state IN ('validating', 'awaiting_approval', 'committing', 'syncing', 'progressing',
                    'verifying', 'rolling_back');
ALTER TABLE service_environments
    ADD FOREIGN KEY (known_good_id) REFERENCES deployments;

CREATE TABLE deployment_events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES deployments,
    at timestamptz NOT NULL DEFAULT now(),
    state varchar(20) NOT NULL,
    message varchar(500) NOT NULL);
CREATE INDEX ON deployment_events (deployment_id, seq);

CREATE TABLE approvals (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    deployment_id uuid NOT NULL UNIQUE REFERENCES deployments,
    requested_by uuid NOT NULL REFERENCES users,
    decided_by uuid REFERENCES users,
    decision varchar(20) CHECK (decision IN ('approved', 'rejected')),
    comment varchar(500) NOT NULL DEFAULT '',
    decided_at timestamptz,
    -- Nobody approves their own request, not even through a bug or a direct update.
    CHECK (decided_by IS NULL OR decided_by <> requested_by),
    CHECK ((decision IS NULL) = (decided_by IS NULL)));

CREATE TABLE drift_events (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    source varchar(253) NOT NULL UNIQUE,
    detected_at timestamptz NOT NULL,
    message varchar(500) NOT NULL);
CREATE INDEX ON drift_events (service_environment_id, detected_at DESC);

CREATE TRIGGER deployment_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
    ON deployment_events FOR EACH STATEMENT EXECUTE FUNCTION reject_change();
CREATE TRIGGER config_versions_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
    ON config_versions FOR EACH STATEMENT EXECUTE FUNCTION reject_change();

GRANT SELECT, INSERT, UPDATE ON service_environments, deployments, approvals TO idp_app;
GRANT SELECT, INSERT ON deployment_events, config_versions, drift_events TO idp_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
