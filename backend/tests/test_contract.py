"""Every address of the API, asked with generated values. What it promises in its description must
be true, and nothing that anybody sends may break it."""

import json
import re

import pytest
import schemathesis
from hypothesis import HealthCheck, settings
from schemathesis.specs.openapi.checks import response_schema_conformance

from app.main import app

schema = schemathesis.openapi.from_asgi("/api/openapi.json", app)
# These end the session that all requests share, or start one.
OWN = schema.exclude(path_regex=r"/auth/(logout|login|callback)")
# Everybody may ask these.
OPEN = re.compile(r"^(/healthz|/readyz|/api/v1/auth/(login|callback|logout)|/api/v1/webhooks/.*)$")


@pytest.fixture(params=["administrator", "developer"])
def person(request, signed_in):
    return signed_in(request.param).http


@OWN.parametrize()
@settings(max_examples=12, deadline=None, derandomize=True, database=None,
          suppress_health_check=list(HealthCheck))  # fmt: skip
def test_no_request_breaks_the_api(case, person):
    headers = {"x-csrf-token": person.headers["x-csrf-token"]}
    cookies = {"idp_session": person.cookies["idp_session"]}
    reply = case.call(headers=headers, cookies=cookies)
    assert reply.status_code != 500, case.as_curl_command()
    assert b"database_unavailable" not in reply.content, case.as_curl_command()
    if reply.status_code < 300:
        case.validate_response(reply, checks=[response_schema_conformance])
    elif reply.status_code >= 400:
        problem = json.loads(reply.content)
        assert problem["status"] == reply.status_code and problem["code"], problem


@schema.parametrize()
@settings(max_examples=2, deadline=None, derandomize=True, database=None,
          suppress_health_check=list(HealthCheck))  # fmt: skip
def test_strangers_get_nothing(case):
    if OPEN.match(case.path):
        return
    reply = case.call()
    if reply.status_code == 422:
        # Text that is no JSON is refused before anybody asks who sent it. That reveals nothing.
        assert [e["message"] for e in reply.json()["errors"]] == ["JSON decode error"]
        return
    # 405 is the answer to a method that does not exist.
    assert reply.status_code in (401, 403, 405), case.as_curl_command()
