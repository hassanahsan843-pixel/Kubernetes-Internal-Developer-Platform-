from fastapi import APIRouter, FastAPI
from sqlalchemy import text

from app.applications.router import router as applications
from app.audit.router import router as audit
from app.auth.router import router as auth
from app.core import errors
from app.core.context import RequestContext, configure_logging
from app.core.db import DbSession
from app.creations.router import router as creations
from app.deployments.router import router as deployments
from app.environments.router import router as environments
from app.infrastructure.router import router as infrastructure
from app.pipelines.router import router as pipelines
from app.pipelines.webhooks import router as webhooks
from app.teams.router import router as teams
from app.templates.router import router as templates
from app.upgrades.router import router as upgrades
from app.users.router import router as users
from app.workers.router import router as jobs

configure_logging()
app = FastAPI(title="Internal Developer Platform", version="0.1.0", docs_url="/api/docs",
              redoc_url=None, openapi_url="/api/openapi.json")  # fmt: skip
errors.install(app)
app.add_middleware(RequestContext)

api = APIRouter(prefix="/api/v1")
for router in (
    auth, users, teams, applications, templates, creations, upgrades, pipelines, webhooks,
    environments, deployments, infrastructure, audit,
    jobs,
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
