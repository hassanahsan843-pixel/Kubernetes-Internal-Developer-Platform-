"""Who may do what. This table is the single source for authorization.

TEAM limits a permission to the teams a user belongs to. A missing entry means no.
"""

from enum import StrEnum


class Role(StrEnum):
    DEVELOPER = "developer"
    PLATFORM = "platform_engineer"
    DEVOPS = "devops_engineer"
    SRE = "sre"
    SECURITY = "security_engineer"
    ADMIN = "administrator"


class Scope(StrEnum):
    TEAM = "team"
    ANY = "any"


class Permission(StrEnum):
    PROFILE_READ = "profile.read"
    CATALOG_READ = "catalog.read"
    CATALOG_WRITE = "catalog.write"
    DEPLOY_NONPROD = "deploy.nonprod"
    DEPLOY_PROD_REQUEST = "deploy.prod.request"
    DEPLOY_PROD_APPROVE = "deploy.prod.approve"
    ROLLBACK = "deploy.rollback"
    INFRA_APPROVE = "infrastructure.approve"
    TEMPLATE_MANAGE = "template.manage"
    RELIABILITY_MANAGE = "reliability.manage"
    POLICY_MANAGE = "policy.manage"
    AUDIT_READ = "audit.read"
    ACCESS_MANAGE = "access.manage"
    JOBS_MANAGE = "jobs.manage"


T, A, P = Scope.TEAM, Scope.ANY, Permission

GRANTS: dict[Role, dict[Permission, Scope]] = {
    Role.DEVELOPER: {
        P.CATALOG_READ: T, P.CATALOG_WRITE: T, P.DEPLOY_NONPROD: T,
        P.DEPLOY_PROD_REQUEST: T, P.ROLLBACK: T, P.RELIABILITY_MANAGE: T,
    },
    Role.PLATFORM: {
        P.CATALOG_READ: A, P.CATALOG_WRITE: T, P.DEPLOY_NONPROD: A, P.DEPLOY_PROD_REQUEST: A,
        P.INFRA_APPROVE: A, P.TEMPLATE_MANAGE: A, P.JOBS_MANAGE: A,
    },
    Role.DEVOPS: {
        P.CATALOG_READ: A, P.CATALOG_WRITE: T, P.DEPLOY_NONPROD: A, P.DEPLOY_PROD_REQUEST: A,
        P.DEPLOY_PROD_APPROVE: A, P.ROLLBACK: A, P.INFRA_APPROVE: A, P.JOBS_MANAGE: A,
    },
    Role.SRE: {
        P.CATALOG_READ: A, P.DEPLOY_NONPROD: A, P.DEPLOY_PROD_REQUEST: A,
        P.DEPLOY_PROD_APPROVE: A, P.ROLLBACK: A, P.RELIABILITY_MANAGE: A,
    },
    Role.SECURITY: {P.CATALOG_READ: A, P.POLICY_MANAGE: A, P.AUDIT_READ: A},
    # Administrators manage access. They deliberately cannot deploy or approve.
    Role.ADMIN: {P.CATALOG_READ: A, P.CATALOG_WRITE: T, P.AUDIT_READ: A, P.ACCESS_MANAGE: A},
}  # fmt: skip


def scope_for(roles: set[Role], permission: Permission) -> Scope | None:
    if permission is Permission.PROFILE_READ:
        return Scope.TEAM  # everyone who is signed in
    held = {GRANTS[role].get(permission) for role in roles}
    return Scope.ANY if Scope.ANY in held else Scope.TEAM if Scope.TEAM in held else None
