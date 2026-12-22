"""Templates and service creation.

Revision ID: 0002
"""

from alembic import op

revision = "0002"
down_revision = "0001"

RECORD = """
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()"""

TABLES = f"""
CREATE TABLE templates ({RECORD},
    slug varchar(40) NOT NULL UNIQUE,
    name varchar(100) NOT NULL,
    description varchar(500) NOT NULL,
    runtime varchar(20) NOT NULL);

CREATE TABLE template_versions ({RECORD},
    template_id uuid NOT NULL REFERENCES templates,
    version varchar(20) NOT NULL,
    commit_sha varchar(40) NOT NULL CHECK (commit_sha ~ '^[0-9a-f]{{40}}$'),
    UNIQUE (template_id, version));

INSERT INTO templates (id, slug, name, description, runtime) VALUES
    ('01a29e00-0000-7000-8000-000000000001', 'fastapi', 'FastAPI service',
     'An HTTP API with health probes, metrics and JSON logs.', 'python'),
    ('01a29e00-0000-7000-8000-000000000002', 'worker', 'Background worker',
     'A process that works on its own schedule, with health probes and metrics.', 'python');

ALTER TABLE services ADD COLUMN repository_url varchar(300);

CREATE TABLE creations ({RECORD},
    service_id uuid NOT NULL UNIQUE REFERENCES services,
    template_version_id uuid NOT NULL REFERENCES template_versions,
    requested_by uuid NOT NULL REFERENCES users,
    description varchar(300) NOT NULL,
    status varchar(20) NOT NULL CHECK (status IN ('running', 'failed', 'succeeded')),
    step varchar(20) NOT NULL
        CHECK (step IN ('generate', 'repository', 'push', 'protect', 'build', 'done')),
    error varchar(500),
    commit_sha varchar(40),
    build_deadline timestamptz);
CREATE INDEX ON creations (template_version_id);

GRANT SELECT, INSERT, UPDATE ON templates, template_versions, creations TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
