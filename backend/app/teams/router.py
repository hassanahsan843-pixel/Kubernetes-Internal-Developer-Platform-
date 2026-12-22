import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.pages import Cursor, Limit, Page, page
from app.core.permissions import Permission
from app.teams.models import Team, TeamMember
from app.users.models import User

SLUG = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
router = APIRouter(prefix="/teams", tags=["teams"])
Manager = Annotated[Principal, Depends(Require(Permission.ACCESS_MANAGE))]
Reader = Annotated[Principal, Depends(Require(Permission.CATALOG_READ))]


class TeamIn(BaseModel):
    slug: str = Field(min_length=2, max_length=40, pattern=SLUG)
    name: str = Field(min_length=1, max_length=100)
    cost_center: str | None = Field(None, max_length=40)


class TeamOut(TeamIn):
    id: str


class MemberOut(BaseModel):
    id: str
    name: str
    email: str


def _out(team: Team) -> TeamOut:
    return TeamOut(id=str(team.id), slug=team.slug, name=team.name, cost_center=team.cost_center)


@router.get("")
def list_teams(
    session: DbSession, principal: Reader, limit: Limit = 50, cursor: Cursor = None
) -> Page[TeamOut]:
    query = select(Team).order_by(Team.id.desc()).limit(limit + 1)
    visible = principal.visible_teams(Permission.CATALOG_READ)
    if visible is not None:
        query = query.where(Team.id.in_(visible))
    if cursor:
        query = query.where(Team.id < cursor)
    return page(list(session.scalars(query)), limit, _out)


@router.post("", status_code=201)
def create_team(body: TeamIn, key: IdempotencyKey, session: DbSession, actor: Manager) -> TeamOut:
    def create() -> TeamOut:
        added = session.scalar(
            insert(Team).values(id=uuid.uuid7(), **body.model_dump())
            .on_conflict_do_nothing(index_elements=[Team.slug]).returning(Team.id)
        )  # fmt: skip
        if not added:
            raise Problem(409, "slug_taken", "A team with this slug already exists.")
        record(session, actor.user, "team.created", "team", added, after=body.model_dump())
        return TeamOut(id=str(added), **body.model_dump())

    return run_once(session, actor.user.id, key, "team.create", body, TeamOut, create)


@router.get("/{team_id}/members")
def list_members(team_id: uuid.UUID, session: DbSession, principal: Reader) -> list[MemberOut]:
    if not principal.can(Permission.CATALOG_READ, team_id) or not session.get(Team, team_id):
        raise not_found("team")
    rows = session.scalars(
        select(User).join(TeamMember, TeamMember.user_id == User.id)
        .where(TeamMember.team_id == team_id).order_by(User.name, User.id)
    )  # fmt: skip
    return [MemberOut(id=str(user.id), name=user.name, email=user.email) for user in rows]


@router.put("/{team_id}/members/{user_id}", status_code=204)
def add_member(team_id: uuid.UUID, user_id: uuid.UUID, session: DbSession, actor: Manager) -> None:
    if not session.get(Team, team_id):
        raise not_found("team")
    if not session.get(User, user_id):
        raise not_found("user")
    row = {"id": uuid.uuid7(), "team_id": team_id, "user_id": user_id}
    if session.scalar(
        insert(TeamMember).values(row).on_conflict_do_nothing().returning(TeamMember.id)
    ):
        record(session, actor.user, "team.member_added", "team", team_id,
               after={"user_id": str(user_id)})  # fmt: skip


@router.delete("/{team_id}/members/{user_id}", status_code=204)
def remove_member(
    team_id: uuid.UUID, user_id: uuid.UUID, session: DbSession, actor: Manager
) -> None:
    match = (TeamMember.team_id == team_id, TeamMember.user_id == user_id)
    if not session.scalar(delete(TeamMember).where(*match).returning(TeamMember.id)):
        raise not_found("member")
    record(session, actor.user, "team.member_removed", "team", team_id,
           before={"user_id": str(user_id)})  # fmt: skip
