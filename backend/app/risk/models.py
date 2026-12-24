import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Record


class Prediction(Record):
    __tablename__ = "model_predictions"
    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id"))
    model_version: Mapped[str] = mapped_column(String(20))
    features: Mapped[dict] = mapped_column(JSONB)
    probabilities: Mapped[dict | None] = mapped_column(JSONB)
    actual_outcome: Mapped[str | None] = mapped_column(String(10))
