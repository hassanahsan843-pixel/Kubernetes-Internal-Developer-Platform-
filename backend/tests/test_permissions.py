"""The matrix here is copied from section 7.3 of the plan, not derived from the code."""

import uuid

import pytest
from fastapi.routing import APIRoute

from app.auth.access import Require
from app.core.permissions import Permission, Role, Scope, scope_for
from app.main import app
from tests.conftest import key, unique

ROLES = ["developer", "platform_engineer", "devops_engineer", "sre", "security_engineer",
         "administrator"]  # fmt: skip
# T = own team, A = any team, - = not allowed
MATRIX = {
    "catalog.read": "T A A A A A",
    "catalog.write": "T T T - - T",
    "deploy.nonprod": "T A A A - -",
    "deploy.prod.request": "T A A A - -",
    "deploy.prod.approve": "- - A A - -",
    "deploy.rollback": "T - A A - -",
    "infrastructure.approve": "- A A - - -",
    "template.manage": "- A - - - -",
    "reliability.manage": "T - - A - -",
    "policy.manage": "- - - - A -",
    "audit.read": "- - - - A A",
    "access.manage": "- - - - - A",
    "jobs.manage": "- A A - - -",
}
SCOPES = {"T": Scope.TEAM, "A": Scope.ANY, "-": None}
CASES = [(role, permission, SCOPES[cell]) for permission, row in MATRIX.items()
         for role, cell in zip(ROLES, row.split(), strict=True)]  # fmt: skip
PUBLIC = {
    "/api/v1/auth/login",
    "/api/v1/auth/callback",
    "/healthz",
    "/readyz",
    "/metrics",  # numbers only, and not reachable through the portal
    "/api/v1/webhooks/github",
}  # checked by signature instead


def test_the_matrix_covers_every_role_and_permission():
    assert set(ROLES) == {role.value for role in Role}
    assert set(MATRIX) == {p.value for p in Permission} - {"profile.read"}


@pytest.mark.parametrize(("role", "permission", "expected"), CASES)
def test_grant(role, permission, expected):
    assert scope_for({Role(role)}, Permission(permission)) is expected


def _routes(routes, prefix=""):
    """Yield every API route, including those nested in included routers."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route
        elif hasattr(route, "original_router"):
            nested = prefix + route.include_context.prefix
            yield from _routes(route.original_router.routes, nested)


def test_every_route_declares_a_permission():
    routes = list(_routes(app.routes))
    # Guard against the walk silently finding nothing.
    documented = {(p, m.upper()) for p, ops in app.openapi()["paths"].items() for m in ops}
    documented.add(("/metrics", "GET"))  # deliberately left out of the API description
    assert {(p, m) for p, r in routes for m in r.methods} == documented
    for path, route in routes:
        declared = [d for d in route.dependant.dependencies if isinstance(d.call, Require)]
        assert len(declared) == (0 if path in PUBLIC else 1), path


NOBODY = str(uuid.UUID(int=0))
REQUESTS = {
    "catalog.read": [("GET", "/applications"), ("GET", f"/applications/{NOBODY}"),
                     ("GET", "/teams"), ("GET", f"/teams/{NOBODY}/members"), ("GET", "/dashboard"),
                     ("GET", "/templates"), ("GET", "/creations/availability"),
                     ("GET", f"/creations/{NOBODY}"), ("GET", "/pipelines"),
                     ("GET", f"/pipelines/{NOBODY}"), ("GET", f"/pipelines/{NOBODY}/logs?job=1"),
                     ("GET", f"/artifacts/{NOBODY}"), ("GET", "/environments"),
                     ("GET", "/deployments"), ("GET", f"/deployments/{NOBODY}"),
                     ("GET", "/approvals"),
                     ("GET", f"/services/{NOBODY}/environments/dev/deployment"),
                     ("GET", f"/services/{NOBODY}/environments/dev/config"),
                     ("GET", f"/services/{NOBODY}/environments/dev/resources"),
                     ("GET", "/monitoring?environment=qa"), ("GET", "/monitoring/missing"),
                     ("GET", "/monitoring/alerts"), ("GET", "/analytics/golden-path"),
                     ("GET", "/analytics/api-usage"), ("GET", "/analytics/risk-model"),
                     ("GET", f"/services/{NOBODY}/environments/dev/metrics"),
                     ("GET", f"/services/{NOBODY}/environments/dev/traces"),
                     ("GET", f"/services/{NOBODY}/environments/dev/traces/{'a' * 32}"),
                     ("GET", f"/services/{NOBODY}/environments/dev/logs")],
    "template.manage": [("POST", f"/templates/{NOBODY}/versions")],
    "catalog.write": [("POST", "/applications"), ("PATCH", f"/applications/{NOBODY}"),
                      ("POST", f"/applications/{NOBODY}/services"),
                      ("POST", f"/applications/{NOBODY}/creations"),
                      ("POST", f"/creations/{NOBODY}/retry"),
                      ("POST", f"/services/{NOBODY}/template-upgrade"),
                      ("POST", f"/pipelines/{NOBODY}/rerun")],
    "audit.read": [("GET", "/audit-logs"), ("GET", "/audit-logs/verification")],
    "access.manage": [("GET", "/users"), ("PUT", f"/users/{NOBODY}/roles"), ("POST", "/teams"),
                      ("PUT", f"/users/{NOBODY}/active"), ("DELETE", f"/users/{NOBODY}/sessions"),
                      ("PUT", f"/teams/{NOBODY}/members/{NOBODY}"),
                      ("DELETE", f"/teams/{NOBODY}/members/{NOBODY}")],
    "jobs.manage": [("GET", "/jobs/failed"), ("POST", "/jobs/0/retry")],
}  # fmt: skip


@pytest.mark.parametrize("role", [*ROLES, None])
def test_every_endpoint_enforces_the_matrix(role, signed_in):
    client = signed_in(*([role] if role else [])).http
    for permission, requests in REQUESTS.items():
        allowed = role and MATRIX[permission].split()[ROLES.index(role)] != "-"
        for method, path in requests:
            reply = client.request(method, f"/api/v1{path}", headers=key())
            # An allowed caller gets past authorization: found, missing or invalid input.
            wanted = {200, 404, 422} if allowed else {403}
            if allowed and reply.status_code == 503:  # there is no cluster here to ask
                assert reply.json()["code"] == "monitoring_unavailable"
                continue
            assert reply.status_code in wanted, (role, method, path, reply.text)
            if not allowed:
                assert reply.json()["code"] == "forbidden"


def test_other_teams_applications_look_missing(register, signed_in, make_team):
    mine = register()
    url = f"/api/v1/applications/{mine.app['id']}"
    outsider = signed_in("developer", teams=[make_team()]).http
    assert outsider.get(url).status_code == 404
    patch = {"json": {"name": "Taken"}, "headers": {"If-Match": '"1"'}}
    assert outsider.patch(url, **patch).status_code == 404
    service = {"slug": unique("svc"), "runtime": "python"}
    assert outsider.post(f"{url}/services", json=service, headers=key()).status_code == 404
    listed = outsider.get("/api/v1/applications?limit=100").json()["items"]
    assert listed == []
    assert outsider.get(f"/api/v1/teams/{mine.team}/members").status_code == 404
    assert outsider.get("/api/v1/dashboard").json() == {"applications": {}}
    assert mine.owner.http.get("/api/v1/dashboard").json()["applications"] == {"registering": 1}
    other = mine.body | {"slug": unique("app")}
    assert outsider.post("/api/v1/applications", json=other, headers=key()).status_code == 404
    # A platform engineer may read every team but edit only their own.
    platform = signed_in("platform_engineer").http
    assert platform.get(url).status_code == 200
    assert platform.patch(url, **patch).status_code == 404
    assert mine.owner.http.get(url).json()["name"] == "Shop"
