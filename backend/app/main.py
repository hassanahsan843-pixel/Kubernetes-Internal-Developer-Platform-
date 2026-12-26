import os

from fastapi import APIRouter, FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, generate_latest
from prometheus_client.multiprocess import MultiProcessCollector
from sqlalchemy import text

from app.applications.router import router as applications
from app.audit.router import router as audit
from app.auth.router import router as auth
from app.core import errors, telemetry
from app.core.context import RequestContext, configure_logging
from app.core.db import DbSession
from app.creations.router import router as creations
from app.deployments.router import router as deployments
from app.environments.router import router as environments
from app.infrastructure.router import router as infrastructure
from app.monitoring.health import Numbers
from app.monitoring.router import router as monitoring
from app.pipelines.router import router as pipelines
from app.pipelines.webhooks import router as webhooks
from app.reliability.router import router as reliability
from app.risk.router import router as risk
from app.secrets.router import router as secrets
from app.security.router import router as security
from app.teams.router import router as teams
from app.templates.router import router as templates
from app.upgrades.router import router as upgrades
from app.usage.path import router as path
from app.usage.router import router as usage
from app.users.router import router as users
from app.workers.router import router as jobs

configure_logging()
telemetry.start("idp-api")
# FastAPI's own traces include the query string, which can hold a login code. Ours do not.
OWN = {"tracing": False, "metrics": False, "logs": False}
app = FastAPI(telemetry=OWN, title="Internal Developer Platform", version="0.1.0",
              docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")  # fmt: skip
errors.install(app)
app.add_middleware(RequestContext)

api = APIRouter(prefix="/api/v1")
for router in (
    auth, users, teams, applications, templates, creations, upgrades, pipelines, webhooks,
    environments, deployments, infrastructure, monitoring, reliability, security, secrets, usage,
    path, risk, audit, jobs,
):  # fmt: skip
    api.include_router(router)
app.include_router(api)


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", tags=["health"])
def readyz(session: DbSession) -> dict[str, str]:
    session.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.get("/metrics", tags=["health"], include_in_schema=False)
def metrics(session: DbSession) -> Response:
    """For Prometheus. The portal does not forward this address."""
    counted, numbers = REGISTRY, CollectorRegistry()
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:  # adds up all processes
        MultiProcessCollector(counted := CollectorRegistry())
    numbers.register(Numbers(session))
    lines = generate_latest(counted) + generate_latest(numbers)
    return Response(lines, headers={"Content-Type": CONTENT_TYPE_LATEST})
