"""Create a real service on GitHub through the platform and wait for its first pipeline.

Usage: python tests/e2e/golden_path.py [--template fastapi] [--version 1.0.0]
Requires `task control-up` with the GitHub App configured. It creates one public
repository in the organization, which is left there for you to inspect.
"""

import argparse
import subprocess
import sys
import time
import uuid

from control_plane import ROOT, Person, check


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--template", default="fastapi")
    parser.add_argument("--version", default="1.0.0")
    args = parser.parse_args()
    tag = ["git", "rev-parse", f"v{args.version}^{{commit}}"]
    commit = subprocess.run(
        tag, cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()

    admin, engineer, developer = Person("admin"), Person("platform"), Person("developer")
    available = developer.call("GET", "/creations/availability")[1]["available"]
    check("the GitHub App is configured", available)
    template = next(t for t in engineer.call("GET", "/templates")[1] if t["slug"] == args.template)
    body = {"version": args.version, "commit_sha": commit}
    status, reply = engineer.call("POST", f"/templates/{template['id']}/versions", body)
    check(
        f"version {args.version} is published", status == 201 or reply["code"] == "version_exists"
    )
    template = next(t for t in engineer.call("GET", "/templates")[1] if t["slug"] == args.template)
    version = next(v for v in template["versions"] if v["version"] == args.version)
    check("it points to the tagged commit", version["commit_sha"] == commit, version)

    mark = uuid.uuid4().hex[:6]
    team = admin.call("POST", "/teams", {"slug": f"golden-{mark}", "name": "Golden path"})[1]
    admin.call("PUT", f"/teams/{team['id']}/members/{developer.me['id']}")
    body = {"slug": f"golden-{mark}", "name": "Golden path", "owner_team_id": team["id"]}
    app = developer.call("POST", "/applications", body)[1]
    body = {
        "slug": f"demo-{args.template}-{mark}",
        "description": "Created by the platform's end-to-end test",
        "tier": 3,
        "template_version_id": version["id"],
    }
    status, made = developer.call("POST", f"/applications/{app['id']}/creations", body)
    check("the creation starts", status == 202, made)
    started, step = time.monotonic(), ""
    while made["status"] == "running" and time.monotonic() - started < 900:
        if made["step"] != step:
            step = made["step"]
            print(f"     {time.monotonic() - started:4.0f} s  {step}", flush=True)
        time.sleep(3)
        made = developer.call("GET", f"/creations/{made['id']}")[1]
    print(f"     {made['repository_url']}")
    check("the first pipeline is green", made["status"] == "succeeded", made)
    print(f"PASS in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    sys.exit(main())
