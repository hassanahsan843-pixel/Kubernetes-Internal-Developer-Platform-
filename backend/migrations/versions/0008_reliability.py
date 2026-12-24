"""Service level objectives, incidents, and a mark for test deployments.

Revision ID: 0008
"""

from alembic import op

revision = "0008"
down_revision = "0007"

TABLES = """
CREATE TABLE slo_definitions (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    kind varchar(20) NOT NULL CHECK (kind IN ('availability', 'latency')),
    objective double precision NOT NULL CHECK (objective >= 50 AND objective < 100),
    threshold_ms integer,
    window_days integer NOT NULL CHECK (window_days IN (7, 30)),
    created_by uuid NOT NULL REFERENCES users,
    -- When its alerts reached Git. Empty after a change, until they did again.
    published_at timestamptz,
    measured_at timestamptz,
    archived_at timestamptz,
    CHECK ((kind = 'latency') = (threshold_ms IS NOT NULL)));
CREATE UNIQUE INDEX one_objective_per_kind ON slo_definitions (service_environment_id, kind)
    WHERE archived_at IS NULL;

-- By the hour, so that losing the metrics loses at most the hour in progress.
CREATE TABLE slo_measurements (
    slo_id uuid NOT NULL REFERENCES slo_definitions,
    hour timestamptz NOT NULL,
    bad double precision NOT NULL CHECK (bad >= 0),
    total double precision NOT NULL CHECK (total >= bad),
    PRIMARY KEY (slo_id, hour));

CREATE TABLE incidents (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    number bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    title varchar(200) NOT NULL,
    severity integer NOT NULL CHECK (severity BETWEEN 1 AND 4),
    state varchar(20) NOT NULL CHECK (state IN (
        'detected', 'acknowledged', 'investigating', 'mitigating', 'resolved', 'closed')),
    source varchar(20) NOT NULL CHECK (source IN ('alert', 'release', 'person')),
    alerts jsonb NOT NULL DEFAULT '[]',
    quiet_since timestamptz,
    deployment_id uuid REFERENCES deployments,
    started_at timestamptz NOT NULL,
    detected_at timestamptz NOT NULL,
    acknowledged_at timestamptz,
    recovered_at timestamptz,
    resolved_at timestamptz,
    closed_at timestamptz,
    lead_id uuid REFERENCES users,
    report text,
    CHECK (started_at <= detected_at),
    -- A serious incident is not over until someone wrote down what was learned.
    CHECK (state <> 'closed' OR severity > 2 OR report IS NOT NULL));
CREATE INDEX ON incidents (service_environment_id, id DESC);
CREATE INDEX ON incidents (deployment_id);
-- One problem in one place is one incident, however many alerts it sets off.
CREATE UNIQUE INDEX one_open_incident ON incidents (service_environment_id)
    WHERE state NOT IN ('resolved', 'closed');

CREATE TABLE incident_events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id uuid NOT NULL REFERENCES incidents,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    at timestamptz NOT NULL,
    kind varchar(20) NOT NULL CHECK (kind IN (
        'alert', 'deployment', 'configuration', 'state', 'note')),
    message varchar(2000) NOT NULL,
    actor varchar(320) NOT NULL,
    deployment_id uuid REFERENCES deployments);
CREATE INDEX ON incident_events (incident_id, at);
CREATE TRIGGER incident_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
    ON incident_events FOR EACH STATEMENT EXECUTE FUNCTION reject_change();

ALTER TABLE deployments ADD COLUMN test boolean NOT NULL DEFAULT false;
-- The domain .test is reserved for testing, so these people do not exist.
UPDATE deployments SET test = true
    FROM users WHERE users.id = deployments.requested_by AND users.email LIKE '%.test';

GRANT SELECT, INSERT, UPDATE ON slo_definitions, slo_measurements, incidents TO idp_app;
GRANT SELECT, INSERT ON incident_events TO idp_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
