"""Migrations run as the database owner, never as the runtime role."""

import os

from alembic import context
from sqlalchemy import create_engine

url = os.environ["IDP_MIGRATION_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
with create_engine(url).connect() as connection:
    context.configure(connection=connection, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()
