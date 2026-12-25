"""Which secrets a service has. Their values are only in Vault.

Revision ID: 0010
"""

from alembic import op

revision = "0010"
down_revision = "0009"

TABLES = """
CREATE TABLE secret_references (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    name varchar(64) NOT NULL CHECK (name ~ '^[A-Z][A-Z0-9_]*$'),
    -- The version in Vault that the next release gets.
    version int NOT NULL CHECK (version > 0),
    changed_by uuid NOT NULL REFERENCES users,
    changed_at timestamptz NOT NULL,
    removed_at timestamptz);
CREATE UNIQUE INDEX one_secret_per_name ON secret_references (service_environment_id, name)
    WHERE removed_at IS NULL;
GRANT SELECT, INSERT, UPDATE ON secret_references TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
