"""Sign in through the real Keycloak, exercise the platform API, and measure its latency.

Usage: python tests/e2e/control_plane.py [--seconds 20]
Requires `docker compose up -d --wait`. Creates a few records in the local database.
"""

import argparse
import html
import http.cookiejar
import json
import re
import socket
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API = "http://localhost:28173/api/v1"
ROLES = {
    "developer": "developer",
    "platform": "platform_engineer",
    "devops": "devops_engineer",
    "sre": "sre",
    "security": "security_engineer",
}

# Docker publishes the ports on 127.0.0.1 only. Windows tries IPv6 first and adds
# about 2 s to every new connection, which says nothing about the API.
_resolve = socket.getaddrinfo
socket.getaddrinfo = lambda host, port, family=0, *rest: _resolve(host, port, socket.AF_INET, *rest)


def password():
    env = (ROOT / ".env").read_text(encoding="ascii")
    return re.search(r"^IDP_TEST_USER_PASSWORD=(.+)$", env, re.MULTILINE)[1]


class Person:
    def __init__(self, name):
        # Browsers send Secure cookies to http://localhost. Python needs to be told to.
        policy = http.cookiejar.DefaultCookiePolicy(secure_protocols=("http", "https"))
        self.jar = http.cookiejar.CookieJar(policy)
        cookies = urllib.request.HTTPCookieProcessor(self.jar)
        self.opener = urllib.request.build_opener(cookies)
        with self.opener.open(f"{API}/auth/login", timeout=30) as page:
            form = re.search(r'<form[^>]+action="([^"]+)"', page.read().decode())
        fields = urllib.parse.urlencode({"username": name, "password": password()}).encode()
        with self.opener.open(html.unescape(form[1]), fields, timeout=30):
            pass  # ends on the portal's start page
        with self.opener.open(f"{API}/me", timeout=30) as reply:
            self.me = json.load(reply)

    def call(self, method, path, body=None, **headers):
        headers |= {"X-CSRF-Token": self.me["csrf_token"], "Content-Type": "application/json"}
        if method == "POST":
            headers["Idempotency-Key"] = uuid.uuid4().hex
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(API + path, data, headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as reply:
                return reply.status, json.loads(reply.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")


def check(label, condition, detail=""):
    print(f"{'ok  ' if condition else 'FAIL'} {label} {'' if condition else detail}")
    if not condition:
        sys.exit(1)


def measure(developer, team, app_id, seconds):
    """Eight clients at once, one write for every nine reads."""
    timings, errors, end = {}, [], time.monotonic() + seconds
    reads = [("GET", "/me"), ("GET", "/applications"), ("GET", f"/applications/{app_id}")]

    def client():
        number = 0
        while time.monotonic() < end:
            number += 1
            method, path = reads[number % 3]
            body = None
            if number % 10 == 0:
                method, path = "POST", "/applications"
                body = {"slug": f"load-{uuid.uuid4().hex[:12]}", "name": "L", "owner_team_id": team}
            sent = time.perf_counter()
            status, _ = developer.call(method, path, body)
            name = f"{method} {path.replace(app_id, 'ID')}"
            timings.setdefault(name, []).append((time.perf_counter() - sent) * 1000)
            if status >= 400:
                errors.append((name, status))

    threads = [threading.Thread(target=client) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    timings["all"] = [ms for values in timings.values() for ms in values]
    worst = 0
    for name, values in sorted(timings.items()):
        p95 = statistics.quantiles(values, n=100)[94]
        worst = max(worst, p95)
        median = statistics.median(values)
        print(f"  {name:24} n={len(values):5} median={median:6.1f} ms  p95={p95:6.1f} ms")
    check("no request failed", not errors, errors[:3])
    check("p95 is under 300 ms for every endpoint", worst < 300, f"{worst:.0f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=int, default=20)
    args = parser.parse_args()

    admin = Person("admin")
    check("the configured administrator signs in", admin.me["roles"] == ["administrator"], admin.me)
    people = {name: Person(name) for name in ROLES}
    slug = f"team-{uuid.uuid4().hex[:8]}"
    status, team = admin.call("POST", "/teams", {"slug": slug, "name": "Payments"})
    check("the administrator creates a team", status == 201, team)
    for name, role in ROLES.items():
        user = people[name].me["id"]
        status, reply = admin.call("PUT", f"/users/{user}/roles", {"roles": [role]})
        check(f"{name} gets the role {role}", (status, reply["roles"]) == (200, [role]), reply)
    developer = people["developer"]
    member = f"/teams/{team['id']}/members/{developer.me['id']}"
    check("the developer joins the team", admin.call("PUT", member)[0] == 204)

    body = {"slug": f"shop-{uuid.uuid4().hex[:8]}", "name": "Shop", "owner_team_id": team["id"]}
    status, app = developer.call("POST", "/applications", body)
    check("the developer registers an application", status == 202, app)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        found = developer.call("GET", f"/applications/{app['id']}")[1]
        if found["status"] == "active":
            break
        time.sleep(0.3)
    check("the worker activates it", found["status"] == "active", found)
    check("SRE cannot edit it", people["sre"].call("PATCH", f"/applications/{app['id']}",
          {"name": "X"}, **{"If-Match": '"1"'})[0] == 403)  # fmt: skip
    check("the developer cannot read the audit log", developer.call("GET", "/audit-logs")[0] == 403)

    measure(developer, team["id"], app["id"], args.seconds)
    status, chain = people["security"].call("GET", "/audit-logs/verification")
    check("the audit chain is intact", status == 200 and chain["valid"], chain)
    print(f"  {chain['entries']} entries")
    check("signing out works", developer.call("POST", "/auth/logout")[0] == 200)
    check("the session is gone", developer.call("GET", "/me")[0] == 401)
    print("PASS")


if __name__ == "__main__":
    main()
