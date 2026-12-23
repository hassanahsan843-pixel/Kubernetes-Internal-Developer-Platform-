"""Requested infrastructure and its Terraform runs.

Revision ID: 0007
"""

from alembic import op

revision = "0007"
down_revision = "0006"

TABLES = """
CREATE TABLE infrastructure_resources (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_id uuid NOT NULL REFERENCES services,
    environment_id uuid NOT NULL REFERENCES environments,
    module varchar(40) NOT NULL,
    name varchar(30) NOT NULL,
    inputs jsonb NOT NULL,
    status varchar(20) NOT NULL CHECK (status IN (
        'requested', 'changing', 'ready', 'failed', 'deleted', 'cancelled')),
    connection jsonb,
    drift jsonb,
    checked_at timestamptz);
CREATE INDEX ON infrastructure_resources (service_id);
CREATE UNIQUE INDEX one_name_per_environment ON infrastructure_resources (environment_id, name)
    WHERE status NOT IN ('deleted', 'cancelled');

CREATE TABLE terraform_runs (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    resource_id uuid NOT NULL REFERENCES infrastructure_resources,
    action varchar(10) NOT NULL CHECK (action IN ('create', 'change', 'repair', 'delete')),
    inputs jsonb NOT NULL,
    status varchar(20) NOT NULL CHECK (status IN (
        'planning', 'awaiting_approval', 'approved', 'applying', 'applied', 'failed', 'rejected',
        'cancelled', 'stale')),
    plan_digest varchar(64),
    plan_summary jsonb,
    destructive boolean NOT NULL DEFAULT false,
    state_serial varchar(80),
    message varchar(500),
    requested_by uuid NOT NULL REFERENCES users,
    note varchar(500) NOT NULL DEFAULT '',
    decided_by uuid REFERENCES users,
    decided_at timestamptz,
    comment varchar(500) NOT NULL DEFAULT '',
    finished_at timestamptz,
    replaces_id uuid REFERENCES terraform_runs,
    -- Nobody approves their own request, not even through a bug or a direct update.
    CHECK (decided_by IS NULL OR decided_by <> requested_by),
    -- Nothing is applied without a plan and a decision about that plan.
    CHECK (status NOT IN ('approved', 'applying')
           OR (plan_digest IS NOT NULL AND state_serial IS NOT NULL AND decided_by IS NOT NULL)));
CREATE INDEX ON terraform_runs (resource_id, id DESC);
CREATE UNIQUE INDEX one_active_run ON terraform_runs (resource_id)
    WHERE status IN ('planning', 'awaiting_approval', 'approved', 'applying');

GRANT SELECT, INSERT, UPDATE ON infrastructure_resources, terraform_runs TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
