import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Record

ACTIVE = ("planning", "awaiting_approval", "approved", "applying")


class InfrastructureResource(Record):
    __tablename__ = "infrastructure_resources"
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"))
    environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("environments.id"))
    module: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(30))
    # What is really there, which can differ from what the latest request asks for.
    inputs: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="requested")
    # Address, port and the name of the secret. Never a password.
    connection: Mapped[dict | None] = mapped_column(JSONB)
    drift: Mapped[list | None] = mapped_column(JSONB)
    checked_at: Mapped[datetime | None]

    @property
    def state_key(self) -> str:
        return f"request_{self.id.hex}"


class TerraformRun(Record):
    __tablename__ = "terraform_runs"
    resource_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("infrastructure_resources.id"))
    action: Mapped[str] = mapped_column(String(10))
    inputs: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="planning")
    plan_digest: Mapped[str | None] = mapped_column(String(64))
    plan_summary: Mapped[list | None] = mapped_column(JSONB)
    destructive: Mapped[bool] = mapped_column(default=False)
    # The state this plan was made from. Any other state makes the plan worthless.
    state_serial: Mapped[str | None] = mapped_column(String(80))
    message: Mapped[str | None] = mapped_column(String(500))
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str] = mapped_column(String(500), default="")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]
    comment: Mapped[str] = mapped_column(String(500), default="")
    finished_at: Mapped[datetime | None]
    replaces_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("terraform_runs.id"))
