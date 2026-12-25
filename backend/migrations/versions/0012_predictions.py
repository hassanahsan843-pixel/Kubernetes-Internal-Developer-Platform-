"""What the risk model said about a release, next to what really happened. Advice only.

Revision ID: 0012
"""

from alembic import op

revision = "0012"
down_revision = "0011"

TABLES = """
CREATE TABLE model_predictions (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    deployment_id uuid NOT NULL UNIQUE REFERENCES deployments,
    model_version varchar(20) NOT NULL,
    features jsonb NOT NULL,
    -- Empty if something that the model needs was not known.
    probabilities jsonb,
    actual_outcome varchar(10) CHECK (actual_outcome IN ('low', 'medium', 'high')));
GRANT SELECT, INSERT, UPDATE ON model_predictions TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
