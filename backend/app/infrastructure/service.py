"""The life of an infrastructure request.

planning -> awaiting_approval -> approved -> applying -> applied
                                                      -> stale (planned again)
A plan is applied exactly as approved or not at all.
"""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.models import Service
from app.audit.service import record
from app.core.db import get_engine
from app.environments.models import Environment
from app.infrastructure import terraform
from app.infrastructure.models import ACTIVE, InfrastructureResource, TerraformRun

log = logging.getLogger(__name__)


def move(session: Session, run: TerraformRun, status: str, message: str = "", actor="system",
         **fields) -> None:  # fmt: skip
    before, run.status = run.status, status
    run.message = message[:500] or None
    for name, value in fields.items():
        setattr(run, name, value)
    if status not in ACTIVE:
        run.finished_at = datetime.now(UTC)
    record(session, actor, f"infrastructure.{status}", "terraform_run", run.id,
           before={"status": before}, after={"status": status, "message": run.message})  # fmt: skip


def settle(session: Session, run: TerraformRun) -> None:
    """After a request ends without a change: free the name, or show that work is unfinished."""
    resource = session.get(InfrastructureResource, run.resource_id, with_for_update=True)
    ends = {"requested": "cancelled", "changing": "failed"}
    resource.status = ends.get(resource.status, resource.status)


def execute(run_id: uuid.UUID, workspace=terraform.Workspace) -> uuid.UUID | None:
    """Do whatever this run needs next. Returns a new run to plan when this one went stale."""
    with Session(get_engine(), expire_on_commit=False) as session, session.begin():
        run = session.get(TerraformRun, run_id, with_for_update=True)
        if run is None or run.status not in ("planning", "approved", "applying"):
            return None
        resource = session.get(InfrastructureResource, run.resource_id)
        service = session.get(Service, resource.service_id)
        environment = session.get(Environment, resource.environment_id)
        if run.status == "applying":
            # The runner stopped in the middle. Only a new plan shows what is left to do.
            return _again(session, run, "The runner stopped during the change")
        before = resource.status
        if run.status == "approved":
            move(session, run, "applying")
            resource.status = "changing"  # from here on, part of it may exist
    inputs = run.inputs | {"name": resource.name, "service": service.slug,
                           "environment": environment.slug}  # fmt: skip
    file = terraform.plan_file(run_id)
    try:
        with workspace(resource.module, resource.state_key, inputs) as work:
            if run.status == "planning":
                if before in ("changing", "failed"):  # an earlier change was cut off
                    work.adopt()
                _plan(run, work, file)
            else:
                work.apply(file, run.plan_digest, run.state_serial)
                _applied(run, None if run.action == "delete" else work.connection())
                file.unlink(missing_ok=True)
    except terraform.Stale:
        file.unlink(missing_ok=True)
        with Session(get_engine()) as session, session.begin():
            run = session.get(TerraformRun, run_id, with_for_update=True)
            session.get(InfrastructureResource, run.resource_id).status = before  # nothing was done
            return _again(session, run, "Something changed after this was planned")
    except terraform.TerraformError as error:
        log.warning("terraform failed: %s", error)
        _failed(run_id, str(error))
    return None


def _plan(run: TerraformRun, work, file) -> None:
    serial = work.serial()
    changes, digest = work.plan(destroy=run.action == "delete", file=file)
    with Session(get_engine()) as session, session.begin():
        current = session.get(TerraformRun, run.id, with_for_update=True)
        if current.status != "planning":  # cancelled in the meantime
            file.unlink(missing_ok=True)
            return
        if changes:
            destructive = any(c["action"] in ("delete", "replace") for c in changes)
            move(session, current, "awaiting_approval", plan_digest=digest, plan_summary=changes,
                 destructive=destructive, state_serial=serial)  # fmt: skip
            return
        # Nothing to do: everything already is the way this request wants it.
        move(session, current, "applied", "Nothing needed to change", plan_summary=[])
        _record_result(session, current, work.connection() if run.action != "delete" else None)


def _applied(run: TerraformRun, connection: dict | None) -> None:
    with Session(get_engine()) as session, session.begin():
        current = session.get(TerraformRun, run.id, with_for_update=True)
        move(session, current, "applied")
        _record_result(session, current, connection)


def _record_result(session: Session, run: TerraformRun, connection: dict | None) -> None:
    resource = session.get(InfrastructureResource, run.resource_id, with_for_update=True)
    resource.status = "deleted" if run.action == "delete" else "ready"
    resource.inputs, resource.connection = run.inputs, connection
    resource.drift, resource.checked_at = None, datetime.now(UTC)


def _failed(run_id: uuid.UUID, message: str) -> None:
    with Session(get_engine()) as session, session.begin():
        run = session.get(TerraformRun, run_id, with_for_update=True)
        move(session, run, "failed", message)
        settle(session, run)


def _again(session: Session, run: TerraformRun, why: str) -> uuid.UUID:
    """Throw the plan away and make a new one, which needs its own approval."""
    move(session, run, "stale", f"{why}, so the plan was discarded and made again")
    session.flush()  # the index allows one active run per resource
    new = TerraformRun(
        resource_id=run.resource_id,
        action=run.action,
        inputs=run.inputs,
        requested_by=run.requested_by,
        note=run.note,
        replaces_id=run.id,
    )
    session.add(new)
    session.flush()
    return new.id


def check(resource_id: uuid.UUID, workspace=terraform.Workspace) -> None:
    """Compare what exists with what was approved, and change nothing."""
    with Session(get_engine(), expire_on_commit=False) as session:
        resource = session.get(InfrastructureResource, resource_id)
        busy = session.scalar(select(TerraformRun.id).where(
            TerraformRun.resource_id == resource_id, TerraformRun.status.in_(ACTIVE)))  # fmt: skip
        if resource is None or resource.status != "ready" or busy:
            return
        service = session.get(Service, resource.service_id)
        environment = session.get(Environment, resource.environment_id)
    inputs = resource.inputs | {"name": resource.name, "service": service.slug,
                                "environment": environment.slug}  # fmt: skip
    try:
        with workspace(resource.module, resource.state_key, inputs) as work:
            changes, _ = work.plan(destroy=False)
    except (terraform.TerraformError, terraform.Stale) as error:
        log.warning("infrastructure was not checked: %s", error)  # the age of the last check shows
        return
    with Session(get_engine()) as session, session.begin():
        current = session.get(InfrastructureResource, resource_id, with_for_update=True)
        if current.updated_at != resource.updated_at:
            return
        if changes and not current.drift:
            record(session, "system", "infrastructure.drift", "infrastructure_resource",
                   current.id, after={"changes": changes})  # fmt: skip
        current.drift, current.checked_at = changes or None, datetime.now(UTC)


def waiting(session: Session) -> list[uuid.UUID]:
    return list(session.scalars(
        select(TerraformRun.id).where(TerraformRun.status.in_(("planning", "approved", "applying")))
    ))  # fmt: skip


def ready(session: Session) -> list[uuid.UUID]:
    return list(session.scalars(
        select(InfrastructureResource.id).where(InfrastructureResource.status == "ready")
    ))  # fmt: skip
