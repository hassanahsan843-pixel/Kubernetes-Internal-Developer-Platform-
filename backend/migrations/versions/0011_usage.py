"""What services use, what that would cost, and suggestions that follow from it.

Revision ID: 0011
"""

from alembic import op

revision = "0011"
down_revision = "0010"

TABLES = """
-- One row for each hour that is over. Without it, an hour without use and an hour
-- without measurements would look the same.
CREATE TABLE usage_hours (
    hour timestamptz PRIMARY KEY,
    measured double precision NOT NULL CHECK (measured BETWEEN 0 AND 1));

-- Core-hours, GiB-hours and GiB of one hour.
CREATE TABLE resource_usage (
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    hour timestamptz NOT NULL REFERENCES usage_hours,
    cpu_used double precision NOT NULL DEFAULT 0 CHECK (cpu_used >= 0),
    cpu_requested double precision NOT NULL DEFAULT 0 CHECK (cpu_requested >= 0),
    memory_used double precision NOT NULL DEFAULT 0 CHECK (memory_used >= 0),
    memory_requested double precision NOT NULL DEFAULT 0 CHECK (memory_requested >= 0),
    storage double precision NOT NULL DEFAULT 0 CHECK (storage >= 0),
    received double precision NOT NULL DEFAULT 0 CHECK (received >= 0),
    sent double precision NOT NULL DEFAULT 0 CHECK (sent >= 0),
    PRIMARY KEY (service_environment_id, hour));
CREATE INDEX usage_by_hour ON resource_usage (hour);

-- Never changed. A new card applies from its first hour on, so past months keep their cost.
CREATE TABLE rate_cards (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    valid_from timestamptz NOT NULL UNIQUE,
    currency char(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    cpu_core_hour numeric(12, 6) NOT NULL CHECK (cpu_core_hour >= 0),
    memory_gib_hour numeric(12, 6) NOT NULL CHECK (memory_gib_hour >= 0),
    storage_gib_month numeric(12, 6) NOT NULL CHECK (storage_gib_month >= 0),
    sent_gib numeric(12, 6) NOT NULL CHECK (sent_gib >= 0),
    created_by uuid REFERENCES users);
-- Made-up numbers of a usual size, until somebody sets the real ones.
INSERT INTO rate_cards (id, valid_from, currency, cpu_core_hour, memory_gib_hour,
                        storage_gib_month, sent_gib)
    VALUES (gen_random_uuid(), '2000-01-01T00:00:00Z', 'USD', 0.03, 0.004, 0.1, 0.09);

CREATE TABLE recommendations (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    service_environment_id uuid NOT NULL REFERENCES service_environments,
    rule_id varchar(30) NOT NULL,
    evidence varchar(500) NOT NULL,
    suggestion varchar(300) NOT NULL,
    -- The settings that would change. Empty if there is nothing to change by itself.
    changes jsonb NOT NULL,
    status varchar(10) NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'accepted', 'dismissed', 'outdated')),
    decided_by uuid REFERENCES users,
    decided_at timestamptz,
    comment varchar(500) NOT NULL DEFAULT '',
    config_version_id uuid REFERENCES config_versions,
    CHECK ((status IN ('accepted', 'dismissed')) = (decided_by IS NOT NULL)));
CREATE UNIQUE INDEX one_open_recommendation ON recommendations (service_environment_id, rule_id)
    WHERE status = 'open';

GRANT SELECT, INSERT, UPDATE ON usage_hours, resource_usage, recommendations TO idp_app;
GRANT SELECT, INSERT ON rate_cards TO idp_app;
"""


def upgrade() -> None:
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(TABLES)


def downgrade() -> None:
    raise NotImplementedError("Restore a backup instead.")
