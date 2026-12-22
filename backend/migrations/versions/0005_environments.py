"""Environments.

Revision ID: 0005
"""

from alembic import op

revision = "0005"
down_revision = "0004"

TABLES = """
CREATE TABLE environments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    slug varchar(20) NOT NULL UNIQUE,
    name varchar(40) NOT NULL,
    description varchar(200) NOT NULL,
    rank integer NOT NULL UNIQUE,
    requires_approval boolean NOT NULL);

INSERT INTO environments (slug, name, description, rank, requires_approval) VALUES
    ('dev', 'Development', 'For trying changes. Breaking it affects nobody else.', 1, false),
    ('staging', 'Staging', 'For proving a release before production.', 2, false),
    ('production', 'Production', 'For real users. Someone else approves each release.', 3, true);

GRANT SELECT ON environments TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
