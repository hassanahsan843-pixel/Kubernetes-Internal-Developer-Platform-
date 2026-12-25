"""Writes the desired state of one service in one environment to the GitOps repository.

One file per service and environment, one commit per change. The file names the
deployment that wrote it, so a retry after a crash recognises its own commit.
"""

import json
from base64 import b64decode, b64encode
from uuid import UUID

from app.creations.github import GitHub

REPOSITORY = "idp-gitops"
README = """# Desired state

What should be running, one file per service and environment: `services/NAME/ENVIRONMENT.json`.
The alerts that follow from the objectives of a service are in `rules/`.
Approved exceptions from policies are in `exceptions/`.
The platform writes these files and Argo CD applies them. To change something, use the platform,
because a change made here by hand is replaced by the next deployment.
"""


def _path(service: str, environment: str) -> str:
    return f"services/{service}/{environment}.json"


def write(github: GitHub, *, deployment: UUID, service: str, environment: str, release: dict,
          rollback: bool, reason: str = "") -> str:  # fmt: skip
    """Commit a release unless this deployment already did. Returns the commit."""
    path, action = _path(service, environment), "rollback" if rollback else "deploy"
    mark = {"deployment": str(deployment), "action": action}
    url = f"/repos/{github.owner}/{REPOSITORY}/contents/{path}"
    found = github._call("GET", url, missing_ok=True, params={"ref": "main"})
    if found:
        content = json.loads(b64decode(found["content"]))
        if {k: content.get(k) for k in mark} == mark:
            return _commit_of(github, path, deployment, action)
    content = {"service": service, "environment": environment, **mark,
               "chart": release["chart"], "values": release["values"]}  # fmt: skip
    verb = "Roll back" if rollback else "Deploy"
    trailers = {"Deployment-Id": deployment, "Action": action,
                "Source-Commit": release["values"]["version"],
                "Image": release["values"]["image"]}  # fmt: skip
    if reason:
        trailers["Reason"] = " ".join(reason.split())
    body = {
        "message": f"{verb} {service} in {environment}\n\n"
        + "\n".join(f"{name}: {value}" for name, value in trailers.items()),
        "content": b64encode((json.dumps(content, indent=2) + "\n").encode()).decode(),
        "branch": "main",
    }
    if found:
        body["sha"] = found["sha"]  # refused if anything changed the file in between
    return github._call("PUT", url, json=body)["commit"]["sha"]


def _commit_of(github: GitHub, path: str, deployment: UUID, action: str) -> str:
    commits = github._call("GET", f"/repos/{github.owner}/{REPOSITORY}/commits",
                           params={"path": path, "per_page": 20})  # fmt: skip
    for commit in commits:
        message = commit["commit"]["message"]
        if f"Deployment-Id: {deployment}" in message and f"Action: {action}" in message:
            return commit["sha"]
    return commits[0]["sha"]


def prepare() -> str:
    """Create and protect the repository, unless that is done already."""
    marker = "Desired state of all services. Written by the developer platform."
    with GitHub() as github:
        url = github.ensure_repository(REPOSITORY, marker)
        base = f"/repos/{github.owner}/{REPOSITORY}"
        found = github._call("GET", f"{base}/contents/README.md")
        if b64decode(found["content"]).decode() != README:
            body = {"message": "Explain this repository", "sha": found["sha"], "branch": "main",
                    "content": b64encode(README.encode()).decode()}  # fmt: skip
            github._call("PUT", f"{base}/contents/README.md", json=body)
        # Argo CD reads this folder, so it must exist before the first objective.
        if not github._call("GET", f"{base}/contents/rules/README.md", missing_ok=True):
            text = b"Alert rules, written by the platform from the objectives of each service.\n"
            github._call("PUT", f"{base}/contents/rules/README.md", json={
                "message": "Make a place for alert rules", "branch": "main",
                "content": b64encode(text).decode()})  # fmt: skip
        if not github._call("GET", f"{base}/contents/exceptions/README.md", missing_ok=True):
            text = b"Approved exceptions from policies, written by the platform. Each one ends.\n"
            github._call("PUT", f"{base}/contents/exceptions/README.md", json={
                "message": "Make a place for exceptions", "branch": "main",
                "content": b64encode(text).decode()})  # fmt: skip
        rules = github._call("GET", f"{base}/rulesets")
        if not rules:
            github._call("POST", f"{base}/rulesets", json={
                "name": "platform: keep history", "target": "branch", "enforcement": "active",
                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}],
            })  # fmt: skip
    return url


if __name__ == "__main__":
    print(prepare())
