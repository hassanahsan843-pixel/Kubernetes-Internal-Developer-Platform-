"""What developers can ask for. Each entry matches one reviewed Terraform module.

People fill in these fields and nothing else. They never send Terraform code.
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Size = Literal["small", "medium", "large"]
MAX_PER_SERVICE = 3  # in one environment
MAX_STORAGE_GB = 20  # for one service in one environment


class Inputs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    size: Size = Field("small", title="Size", description="Memory and CPU")


class Stored(Inputs):
    storage_gb: int = Field(
        1, ge=1, le=20, title="Disk in GB", description="It can grow later but never shrink"
    )


class Database(Stored):
    copies: Literal[1, 2] = Field(
        1, title="Copies", description="2 keeps a standby that takes over when the first fails"
    )


@dataclass(frozen=True)
class Module:
    name: str
    description: str
    inputs: type[Inputs]


MODULES = {
    "postgres-database": Module(
        "PostgreSQL database", "A PostgreSQL 18 database that only your service can reach.",
        Database),
    "redis-cache": Module(
        "Redis cache", "A fast cache. Its content is lost when it restarts.", Inputs),
    "object-storage": Module(
        "Object storage", "One S3-compatible bucket for files.", Stored),
}  # fmt: skip


def shrinks(old: dict, new: dict) -> bool:
    return new.get("storage_gb", 0) < old.get("storage_gb", 0)
