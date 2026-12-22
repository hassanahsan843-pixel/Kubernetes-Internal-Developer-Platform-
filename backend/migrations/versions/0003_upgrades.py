"""Template upgrades.

Revision ID: 0003
"""

from alembic import op

revision = "0003"
down_revision = "0002"

TABLES = """
ALTER TABLE services ADD COLUMN template_version_id uuid REFERENCES template_versions;
UPDATE services s SET template_version_id = c.template_version_id
    FROM creations c WHERE c.service_id = s.id;
CREATE INDEX ON services (template_version_id);

CREATE TABLE upgrades (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_id uuid NOT NULL REFERENCES services,
    to_version_id uuid NOT NULL REFERENCES template_versions,
    requested_by uuid NOT NULL REFERENCES users,
    status varchar(20) NOT NULL CHECK (status IN ('running', 'failed', 'opened')),
    error varchar(500),
    pull_request_url varchar(300),
    conflicts jsonb NOT NULL DEFAULT '[]');
CREATE INDEX ON upgrades (service_id, id);
CREATE UNIQUE INDEX one_running_upgrade ON upgrades (service_id) WHERE status = 'running';

GRANT SELECT, INSERT, UPDATE ON upgrades TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
