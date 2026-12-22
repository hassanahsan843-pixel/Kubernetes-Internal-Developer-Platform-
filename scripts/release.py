"""M1 release controller: verify a build, deploy it through Git, and roll back a bad one.

It never writes to the cluster. Every change is a commit on the `gitops` branch,
which Argo CD applies. Running it again after an interruption continues from the
state in Git and the cluster. The platform API replaces this script in G5.

Usage: python scripts/release.py --service sample-api [--sha COMMIT]
"""

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "hassanahsan843-pixel/Kubernetes-Internal-Developer-Platform-"
OWNER = REPO.split("/")[0]
REMOTE = f"https://github.com/{REPO}.git"
KUBECONFIG = ROOT / ".kube" / "idp.yaml"
GITOPS = ROOT / ".tmp" / "gitops"
GATEWAY = "http://127.0.0.1:28080"
# Images must be signed by this workflow, on this branch.
SIGNER = f"https://github.com/{REPO}/.github/workflows/service-ci.yml@refs/heads/main"
ISSUER = "https://token.actions.githubusercontent.com"


class ReleaseError(Exception):
    """The release cannot continue. Nothing further was changed."""


def run(*cmd, cwd=ROOT, check=True, timeout=120):
    result = subprocess.run(
        [str(c) for c in cmd],
        check=False,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if check and result.returncode:
        raise ReleaseError(f"{cmd[0]} {cmd[1]} failed: {result.stderr.strip()[-600:]}")
    return result


def log(message):
    print(f"{datetime.now(UTC):%H:%M:%S} {message}", flush=True)


# --- Pure logic, covered by tests/unit/test_release.py ---


def application(service, env, release):
    """The Argo CD Application for one release: image, settings and chart together."""
    values = (
        release["values"].rstrip() + f"\nimage: {release['image']}\nversion: {release['commit']}\n"
    )
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": f"{service}-{env}", "namespace": "argocd"},
        "spec": {
            "project": "default",
            "source": {
                "repoURL": REMOTE,
                "targetRevision": release["chart_commit"],
                "path": "charts/idp-service",
                "helm": {"releaseName": service, "values": values},
            },
            "destination": {
                "server": "https://kubernetes.default.svc",
                "namespace": f"{service}-{env}",
            },
            "ignoreDifferences": [
                {
                    "group": "gateway.networking.k8s.io",
                    "kind": "HTTPRoute",
                    "jqPathExpressions": [".spec.rules[].backendRefs[].weight"],
                }
            ],
            "syncPolicy": {
                "automated": {"selfHeal": True, "prune": True},
                "syncOptions": ["CreateNamespace=true", "RespectIgnoreDifferences=true"],
                "managedNamespaceMetadata": {
                    "labels": {"pod-security.kubernetes.io/enforce": "restricted"}
                },
            },
        },
    }


def environment(service, env, chart_commit):
    """The Argo CD Application for the limits and isolation around a service."""
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": f"environment-{service}-{env}", "namespace": "argocd"},
        "spec": {
            "project": "default",
            "source": {
                "repoURL": REMOTE,
                "targetRevision": chart_commit,
                "path": "charts/idp-environment",
                "helm": {"values": f"service: {service}\nenvironment: {env}\n"},
            },
            "destination": {
                "server": "https://kubernetes.default.svc",
                "namespace": f"{service}-{env}",
            },
            "syncPolicy": {"automated": {"selfHeal": True, "prune": True}},
        },
    }


def outcome(app, rollout, image):
    """Judge a release from cluster state: 'pending', 'healthy' or 'failed'.

    Only state that belongs to `image` counts, so a status left over from the
    previous release is never mistaken for a result.
    """
    if image not in app.get("spec", {}).get("source", {}).get("helm", {}).get("values", ""):
        return "pending", "waiting for Argo CD to read the new commit"
    containers = rollout.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    if not containers or containers[0].get("image") != image:
        return "pending", "waiting for Argo CD to apply the new version"
    status = rollout.get("status", {})
    if str(rollout["metadata"].get("generation")) != str(status.get("observedGeneration")):
        return "pending", "waiting for the rollout controller"
    phase, message = status.get("phase", "Unknown"), status.get("message", "")
    if status.get("abort") or phase == "Degraded":
        return "failed", message or phase
    stable = status.get("stableRS")
    synced = app.get("status", {}).get("sync", {}).get("status") == "Synced"
    healthy = app.get("status", {}).get("health", {}).get("status") == "Healthy"
    if (
        phase == "Healthy"
        and stable
        and stable == status.get("currentPodHash")
        and synced
        and healthy
    ):
        return "healthy", "all traffic is on this version"
    return "pending", f"{phase} {message}".strip()


def serving(replies, commit, needed=10):
    """True when the last `needed` replies through the gateway all came from `commit`."""
    recent = replies[-needed:]
    return len(recent) == needed and all(reply == (200, commit) for reply in recent)


# --- Evidence about a build ---


def find_commit(service, sha):
    query = "branch=main&event=push&status=success&per_page=1" + (f"&head_sha={sha}" if sha else "")
    path = f"repos/{REPO}/actions/workflows/{service}.yml/runs?{query}"
    runs = json.loads(run("gh", "api", path).stdout)
    if not runs["workflow_runs"]:
        raise ReleaseError("no successful build found" + (f" for {sha}" if sha else ""))
    return runs["workflow_runs"][0]["head_sha"]


def resolve_digest(service, commit):
    name = f"{OWNER}/idp-{service}"
    try:
        with urllib.request.urlopen(
            f"https://ghcr.io/token?scope=repository:{name}:pull&service=ghcr.io", timeout=20
        ) as response:
            token = json.load(response)["token"]
        request = urllib.request.Request(
            f"https://ghcr.io/v2/{name}/manifests/sha-{commit}",
            method="HEAD",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.oci.image.index.v1+json, "
                "application/vnd.oci.image.manifest.v1+json, "
                "application/vnd.docker.distribution.manifest.v2+json",
            },
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            digest = response.headers["Docker-Content-Digest"]
    except urllib.error.URLError as error:
        raise ReleaseError(f"registry lookup failed ({error}). Is the package public?") from error
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
        raise ReleaseError("the registry returned no digest")
    return f"ghcr.io/{name}@{digest}"


def verify(image, commit):
    """Require a signature from our pipeline, made while building this exact commit."""
    run(
        "docker", "run", "--rm", tool_image("COSIGN_IMAGE"), "verify",
        "--certificate-identity", SIGNER, "--certificate-oidc-issuer", ISSUER,
        "--certificate-github-workflow-sha", commit, image,
    )  # fmt: skip


def tool_image(name):
    return re.search(rf"^  {name}: (\S+)", (ROOT / "Taskfile.yml").read_text(), re.MULTILINE)[1]


# --- GitOps branch ---


def sync_gitops():
    if not (GITOPS / ".git").exists():
        GITOPS.parent.mkdir(exist_ok=True)
        run("git", "clone", "-q", "--single-branch", "-b", "gitops", REMOTE, GITOPS)
        for key in ("user.name", "user.email"):
            run("git", "config", key, run("git", "config", key).stdout.strip(), cwd=GITOPS)
    run("git", "fetch", "-q", "origin", "gitops", cwd=GITOPS)
    # This clone is a scratch copy owned by this script; the remote is the record.
    run("git", "reset", "-q", "--hard", "origin/gitops", cwd=GITOPS)


def commit_gitops(files, subject, trailers):
    for path, content in files.items():
        target = GITOPS / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8", newline="\n")
    run("git", "add", "-A", cwd=GITOPS)
    if not run("git", "status", "--porcelain", cwd=GITOPS).stdout:
        return False  # Already recorded by an earlier, interrupted run.
    body = "\n".join(f"{key}: {value}" for key, value in trailers.items())
    run("git", "commit", "-q", "-m", subject, "-m", body, cwd=GITOPS)
    run("git", "push", "-q", "origin", "HEAD:gitops", cwd=GITOPS)
    return True


def load_state(path):
    file = GITOPS / path
    return (
        json.loads(file.read_text())
        if file.exists()
        else {"known_good": None, "blocked": [], "history": []}
    )


# --- Watching ---


def kube(*args):
    result = run(
        "kubectl", "--kubeconfig", KUBECONFIG, *args, "-o", "json", check=False, timeout=20
    )
    if result.returncode:
        if "NotFound" in result.stderr:
            return {}
        raise ReleaseError(result.stderr.strip()[-200:])
    return json.loads(result.stdout)


def reachable(release, timeout=60):
    """Call the service the way clients do. Cluster status cannot show a broken gateway."""
    host = re.search(r"^hostname: (\S+)", release["values"], re.MULTILINE)[1]
    request = urllib.request.Request(f"{GATEWAY}/readyz", headers={"Host": host})
    deadline, replies = time.monotonic() + timeout, []
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                replies.append((response.status, response.headers.get("X-App-Version")))
        except urllib.error.HTTPError as error:
            replies.append((error.code, None))
        except OSError as error:
            replies.append((0, type(error).__name__))
        if serving(replies, release["commit"]):
            return True, "clients reach this version"
        time.sleep(0.3)
    return False, f"clients cannot reach this version through the gateway: {replies[-1:]}"


def settle(service, env, release, timeout):
    """A release counts as healthy only if the cluster and real requests both agree."""
    result, detail = observe(service, env, release["image"], timeout)
    if result != "healthy":
        return result, detail
    ok, detail = reachable(release)
    log(f"  {'healthy' if ok else 'failed'}: {detail}")
    return ("healthy" if ok else "failed"), detail


def observe(service, env, image, timeout):
    """Wait for a result. Time without contact with the cluster does not count."""
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        started = time.monotonic()
        try:
            app = kube("-n", "argocd", "get", "application", f"{service}-{env}")
            rollout = kube("-n", f"{service}-{env}", "get", "rollout", service)
            state, detail = outcome(app, rollout, image)
        except (ReleaseError, subprocess.TimeoutExpired) as error:
            state, detail = "unknown", f"cannot reach the cluster: {error}"
            deadline += time.monotonic() - started + 2
        if (state, detail) != last:
            log(f"  {state}: {detail}")
            last = (state, detail)
        if state in ("healthy", "failed"):
            return state, detail
        time.sleep(2)
    return "timeout", f"no result within {timeout} s: {last[1] if last else 'no status'}"


def deploy(service, env, sha, timeout, override=None):
    app_file, state_file = f"apps/{service}-{env}.json", f"state/{service}-{env}.json"
    commit = find_commit(service, sha)
    image = resolve_digest(service, commit)
    log(f"build {commit[:7]} -> {image}")
    verify(image, commit)
    log("signature verified: built by service-ci from this commit")

    sync_gitops()
    state = load_state(state_file)
    if image in state["blocked"]:
        if not override:
            raise ReleaseError(f"{image} was rolled back earlier and is blocked")
        log(f"block overridden: {override}")
        state["blocked"].remove(image)
    release = {
        "commit": commit,
        "image": image,
        "chart_commit": commit,
        "values": run("git", "show", f"{commit}:services/{service}/deploy/{env}.yaml").stdout,
    }
    trailers = {"Service": service, "Environment": env, "Source-Commit": commit, "Image": image}
    if override:
        trailers["Block-Override"] = " ".join(override.split())
    pushed = commit_gitops(
        {app_file: application(service, env, release)},
        f"Deploy {service} {commit[:7]} to {env}",
        trailers,
    )
    log("deployment committed to gitops" if pushed else "already committed; continuing to watch")

    began = time.monotonic()
    result, detail = settle(service, env, release, timeout)
    record = {
        "time": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
        "commit": commit,
        "image": image,
        "seconds": round(time.monotonic() - began),
        "detail": detail,
    }
    if result == "healthy":
        if state["known_good"] != release:
            state["known_good"] = release
            state["history"].append(record | {"result": "succeeded"})
            # Isolation follows a release that brings its own "allow" rule. The other way
            # round, the namespace would refuse all traffic in between.
            around = {f"apps/environment-{service}-{env}.json": environment(service, env, commit)}
            commit_gitops(
                {state_file: state} | around,
                f"Record {service} {commit[:7]} as known good in {env}",
                trailers,
            )
        log(f"SUCCEEDED in {record['seconds']} s")
        return 0

    log(f"release failed: {detail}")
    good = state["known_good"]
    # Too little data or a slow cluster is a reason to roll back, not proof of a bad image.
    if result == "failed":
        state["blocked"].append(image)
    if not good or good["image"] == image:
        state["history"].append(record | {"result": "failed", "rolled_back_to": None})
        commit_gitops(
            {state_file: state}, f"Record failed {service} {commit[:7]} in {env}", trailers
        )
        log("FAILED: there is no earlier known-good version to return to")
        return 2

    began = time.monotonic()
    state["history"].append(record | {"result": "rolled_back", "rolled_back_to": good["commit"]})
    commit_gitops(
        {app_file: application(service, env, good), state_file: state},
        f"Roll back {service} to {good['commit'][:7]} in {env}",
        trailers | {"Reason": " ".join(detail.split()), "Restored-Image": good["image"]},
    )
    log(f"rollback to {good['commit'][:7]} committed")
    result, detail = settle(service, env, good, timeout)
    if result != "healthy":
        log(f"ROLLBACK FAILED: {detail}. A person must act.")
        return 3
    log(f"ROLLED BACK and verified in {round(time.monotonic() - began)} s")
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--service", required=True)
    parser.add_argument("--env", default="dev", choices=["dev"])
    parser.add_argument("--sha", help="full commit SHA; defaults to the latest successful build")
    parser.add_argument("--timeout", type=int, default=420, help="seconds to wait for a result")
    parser.add_argument("--override-block", metavar="REASON", help="release a blocked image")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", args.service):
        parser.error("invalid service name")
    if args.sha and not re.fullmatch(r"[0-9a-f]{40}", args.sha):
        parser.error("--sha must be a full commit SHA")
    try:
        return deploy(args.service, args.env, args.sha, args.timeout, args.override_block)
    except ReleaseError as error:
        log(f"STOPPED: {error}")
        return 4


if __name__ == "__main__":
    sys.exit(main())
