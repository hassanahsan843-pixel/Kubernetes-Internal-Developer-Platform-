"""Upgrade a real service to a newer template version through the platform.

Usage: python tests/e2e/upgrade.py SERVICE --version 1.1.0
Opens one pull request in the service's repository. It does not merge it.
"""

import argparse
import subprocess
import sys
import time

from control_plane import ROOT, Person, check


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("service")
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    tag = ["git", "rev-parse", f"v{args.version}^{{commit}}"]
    commit = subprocess.run(
        tag, cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()
    engineer, developer = Person("platform"), Person("developer")
    for template in engineer.call("GET", "/templates")[1]:
        body = {"version": args.version, "commit_sha": commit}
        status, reply = engineer.call("POST", f"/templates/{template['id']}/versions", body)
        published = status == 201 or reply["code"] == "version_exists"
        check(f"{template['slug']} {args.version} is published", published, reply)

    apps = developer.call("GET", "/applications?q=golden&limit=100")[1]["items"]

    def find():
        for app in apps:
            for service in developer.call("GET", f"/applications/{app['id']}")[1]["services"]:
                if service["slug"] == args.service:
                    return service
        sys.exit(f"{args.service} was not found")

    service = find()
    check("the catalog offers the upgrade", service["template"]["newest_version"] == args.version)
    print(f"     now on {service['template']['version']}")
    body = {"template_version_id": service["template"]["newest_version_id"]}
    status, reply = developer.call("POST", f"/services/{service['id']}/template-upgrade", body)
    check("the upgrade starts", status == 202, reply)
    started = time.monotonic()
    while (upgrade := find()["upgrade"])[
        "status"
    ] == "running" and time.monotonic() - started < 180:
        time.sleep(2)
    check("a pull request is open", upgrade["status"] == "opened", upgrade)
    print(f"     {upgrade['pull_request_url']}  conflicts: {upgrade['conflicts'] or 'none'}")
    print(f"PASS in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
