"""Every database model. Import this wherever a process touches the database.

SQLAlchemy resolves foreign keys by table name, so a process that loads only some
of the models fails when it first writes.
"""

from app.applications import models as applications
from app.audit import service as audit
from app.auth import models as auth
from app.core import idempotency
from app.creations import models as creations
from app.deployments import models as deployments
from app.environments import models as environments
from app.infrastructure import models as infrastructure
from app.pipelines import models as pipelines
from app.reliability import models as reliability
from app.risk import models as risk
from app.secrets import models as secrets
from app.security import models as security
from app.teams import models as teams
from app.templates import models as templates
from app.upgrades import models as upgrades
from app.usage import models as usage
from app.users import models as users

__all__ = [
    "applications",
    "audit",
    "auth",
    "creations",
    "idempotency",
    "deployments",
    "environments",
    "infrastructure",
    "pipelines",
    "reliability",
    "risk",
    "secrets",
    "security",
    "teams",
    "templates",
    "upgrades",
    "usage",
    "users",
]
