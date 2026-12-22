"""Prove that each planted fault stops the build of a real service.

Usage: python tests/e2e/gates.py OWNER/SERVICE
Opens one pull request per fault with your GitHub sign-in, checks that the right job
stops it and that no image is built, then closes the pull request and deletes its branch.
"""

import json
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

UV = "ghcr.io/astral-sh/uv:0.13.7-python3.14-trixie-slim"


def run(*command, cwd=None, check=True):
    result = subprocess.run(
        command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if check and result.returncode:
        sys.exit(f"{' '.join(command[:4])} failed: {result.stderr[-500:]}")
    return result.stdout


def append(folder, name, text):
    with (folder / name).open("a", encoding="utf-8", newline="\n") as file:
        file.write(text)


def failing_test(folder):
    append(folder, "tests/test_api.py", "\n\ndef test_planted():\n    assert 1 == 2\n")


def insecure_code(folder):
    code = "import subprocess\n\n\ndef run(command: str) -> int:\n"
    append(folder, "app/planted.py", code + "    return subprocess.call(command, shell=True)\n")


def vulnerable_dependency(folder):
    mount = f"{folder.as_posix()}:/w"
    run("docker", "run", "--rm", "-v", mount, "-w", "/w", UV,
        "uv", "add", "-q", "--no-sync", "h11==0.14.0")  # fmt: skip


def secret(folder):  # random and valid nowhere
    append(folder, "app/planted.py", f'PAYMENT_API_KEY = "{secrets.token_hex(20)}"\n')


FAULTS = {
    failing_test: ("ci / verify", "uv run --no-sync pytest"),
    insecure_code: ("ci / secure", "Insecure code"),
    vulnerable_dependency: ("ci / secure", "Vulnerable dependencies"),
    secret: ("ci / secrets", "gitleaks"),
}


def open_pull(repository, plant):
    name = plant.__name__.replace("_", "-")
    branch = f"gate-{name}-{secrets.token_hex(3)}"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place:
        folder = Path(place) / "service"
        run("gh", "repo", "clone", repository, str(folder), "--", "-q", "--depth", "1")
        run("git", "switch", "-q", "-c", branch, cwd=folder)
        plant(folder)
        run("git", "add", "-A", cwd=folder)
        run("git", "commit", "-q", "-m", f"Plant a fault: {name}", cwd=folder)
        run("git", "push", "-q", "origin", branch, cwd=folder)
        run("gh", "pr", "create", "-R", repository, "-H", branch, "-B", "main",
            "-t", f"Gate test: {name}", "-b", "A planted fault. It must be blocked. Do not merge.",
            cwd=folder)  # fmt: skip
        return branch, run("git", "rev-parse", "HEAD", cwd=folder).strip()


def outcome(repository, commit):
    """The jobs of the finished run for one commit, or None while it runs."""
    path = f"repos/{repository}/actions/runs?head_sha={commit}"
    runs = json.loads(run("gh", "api", path))["workflow_runs"]
    if not runs or runs[0]["status"] != "completed":
        return None
    path = f"repos/{repository}/actions/runs/{runs[0]['id']}/jobs"
    return {job["name"]: job for job in json.loads(run("gh", "api", path))["jobs"]}


def judge(repository, plant, commit):
    job, step = FAULTS[plant]
    until = time.monotonic() + 300
    while (jobs := outcome(repository, commit)) is None:
        if time.monotonic() > until:
            return False, "the pipeline did not finish"
        time.sleep(5)
    failed = [s["name"] for s in jobs[job]["steps"] if s["conclusion"] == "failure"]
    if jobs["ci / image"]["conclusion"] != "skipped":
        return False, "an image was built"
    return any(step in name for name in failed), f"{job} failed at {[n[:40] for n in failed]}"


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    repository, good = sys.argv[1], True
    # Secrets are searched for in every branch, so that fault must be alone.
    for group in ([failing_test, insecure_code, vulnerable_dependency], [secret]):
        opened = {}
        try:
            for plant in group:
                opened[plant] = open_pull(repository, plant)
            for plant, (_, commit) in opened.items():
                blocked, why = judge(repository, plant, commit)
                good &= blocked
                print(f"{'ok  ' if blocked else 'FAIL'} {plant.__name__}: {why}", flush=True)
        finally:
            for branch, _ in opened.values():
                run("gh", "pr", "close", branch, "-R", repository, "--delete-branch", check=False)
                delete = (
                    "gh",
                    "api",
                    "-X",
                    "DELETE",
                    f"repos/{repository}/git/refs/heads/{branch}",
                )
                run(*delete, check=False)
    sys.exit(0 if good else "FAIL")


if __name__ == "__main__":
    main()
