"""Protect the branches that the cluster follows, on GitHub.

Usage: python scripts/protect_repository.py [--reviews N] [--show]

  main     changes only through a pull request whose checks have passed, never by force
  gitops   can be extended, but not deleted or rewritten. scripts/release.py commits to it

Also switches on GitHub's warnings about dependencies with known holes, and the pull requests
that repair them. It can be run again at any time. Needs the gh command, signed in as the owner.

GitHub never lets people approve their own pull request, so asking for a review would lock a
repository with one maintainer. With a second one, use --reviews 1: then somebody from
.github/CODEOWNERS must agree, and a new commit needs a new approval.
"""

import argparse
import json
import subprocess
import sys

REPOSITORY = "hassanahsan843-pixel/Kubernetes-Internal-Developer-Platform-"
ACTIONS = 15368  # GitHub Actions. Nothing else may report these checks


def api(method, path, body=None):
    command = ["gh", "api", "-X", method, f"repos/{REPOSITORY}/{path}"]
    text = json.dumps(body) if body else None
    command += ["--input", "-"] if body else []
    done = subprocess.run(command, input=text, text=True, capture_output=True, check=False)
    if done.returncode:
        sys.exit(f"{method} {path}: {done.stdout}{done.stderr}")
    return json.loads(done.stdout) if done.stdout.strip() else None


def rulesets(reviews):
    keep = [{"type": "deletion"}, {"type": "non_fast_forward"}]
    pull_request = {
        "required_approving_review_count": reviews,
        "require_code_owner_review": reviews > 0,
        "dismiss_stale_reviews_on_push": True,
        "require_last_push_approval": reviews > 0,
        "required_review_thread_resolution": True,
        "allowed_merge_methods": ["merge", "squash"],
    }
    checks = {
        "strict_required_status_checks_policy": True,  # tested together with what is there now
        "required_status_checks": [{"context": "all-checks", "integration_id": ACTIONS}],
    }
    return {
        "main": [*keep, {"type": "pull_request", "parameters": pull_request},
                 {"type": "required_status_checks", "parameters": checks}],
        "gitops": keep,
    }  # fmt: skip


def protect(reviews):
    held = {item["name"]: item["id"] for item in api("GET", "rulesets")}
    for branch, rules in rulesets(reviews).items():
        name = f"protect-{branch}"
        # Nobody is exempt, not even the owner.
        body = {"name": name, "target": "branch", "enforcement": "active", "bypass_actors": [],
                "conditions": {"ref_name": {"include": [f"refs/heads/{branch}"], "exclude": []}},
                "rules": rules}  # fmt: skip
        if name in held:
            api("PUT", f"rulesets/{held[name]}", body)
        else:
            api("POST", "rulesets", body)
    api("PUT", "vulnerability-alerts")
    api("PUT", "automated-security-fixes")


def show():
    for branch in rulesets(0):
        rules = sorted(rule["type"] for rule in api("GET", f"rules/branches/{branch}"))
        print(f"{branch}: {', '.join(rules) or 'NOT PROTECTED'}")


if __name__ == "__main__":
    plain = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=plain)
    parser.add_argument("--reviews", type=int, choices=range(3), default=0)
    parser.add_argument("--show", action="store_true", help="only say what is protected")
    given = parser.parse_args()
    if not given.show:
        protect(given.reviews)
    show()
