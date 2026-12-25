"""Follow one change from the commit to production, and watch the canary the way a visitor does.

Usage: python tests/e2e/commit.py SERVICE_ID OWNER/REPOSITORY

Changes the greeting of a service made from the FastAPI template, through a pull request with
your GitHub sign-in, and merges it. The image that this makes is released to dev, staging and
production. The service must run in all three.
"""

import json
import re
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

from chaos import until
from releases import Lane, note, results, run

GREETING = re.compile(r'"Hello, (\{name\}|Ada)[^"]*"')


class Visitors:
    """Counts which version answers. Every answer of the template names its version."""

    def __init__(self, host):
        self.host, self.stop, self.seen = host, threading.Event(), []
        self.thread = threading.Thread(target=self.visit, daemon=True)

    def visit(self):
        request = urllib.request.Request(
            "http://127.0.0.1:28080/hello/visitor", headers={"Host": self.host}
        )
        while not self.stop.wait(0.1):
            try:
                with urllib.request.urlopen(request, timeout=5) as reply:
                    seen = reply.headers["X-App-Version"], json.load(reply)["message"]
            except urllib.error.URLError as error:
                seen = "failed", str(error)
            self.seen.append((time.monotonic(), *seen))

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()


def merge(repository, word):
    """Open a pull request with the change, wait for its checks and merge it."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place:
        folder = str(Path(place) / "service")
        run("gh", "repo", "clone", repository, folder, "--", "-q", "--depth", "1")
        for name in ("app/main.py", "tests/test_api.py"):
            file = Path(folder, name)
            text = file.read_text("utf-8")
            new = GREETING.sub(rf'"Hello, \1 ({word})"', text)
            if new == text:
                sys.exit(f"{name} has no greeting to change.")
            file.write_text(new, "utf-8", newline="\n")
        run("git", "-C", folder, "switch", "-q", "-c", f"greeting-{word}")
        run("git", "-C", folder, "commit", "-qam", f"Greet with {word}")
        run("git", "-C", folder, "push", "-q", "origin", f"greeting-{word}")
    pull = run("gh", "pr", "create", "-R", repository, "-H", f"greeting-{word}", "-B", "main",
               "-t", f"Greet with {word}", "-b", "Part of a demonstration.").strip()  # fmt: skip
    look = ("gh", "pr", "view", pull, "--json", "mergeStateStatus,mergeCommit")
    clean = until(420, lambda: json.loads(run(*look))["mergeStateStatus"] == "CLEAN", 5)
    note("the pull request passes its checks", bool(clean), pull)
    run("gh", "pr", "merge", pull, "--squash", "--delete-branch")
    return json.loads(run(*look))["mergeCommit"]["oid"]


def image(lane, commit):
    found = until(420, lambda: [b for b in lane.place()["builds"] if b["commit_sha"] == commit], 3)
    return found[0]["id"] if found else None


def release(lane, artifact):
    with Visitors(lane.host) as visitors:
        done = lane.finish(lane.release(artifact))
        time.sleep(2)
    note(f"{lane.environment} succeeds", done["state"] == "succeeded", done["reason"] or "")
    return visitors.seen


def shares(seen):
    """The new version's share of the answers in every ten seconds."""
    begin, new = seen[0][0], seen[-1][1]
    parts = {}
    for at, version, _ in seen:
        parts.setdefault(int((at - begin) // 10), Counter())[version == new] += 1
    return [round(100 * part[True] / part.total()) for part in parts.values()]


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    service, repository = sys.argv[1:]
    begin, word = time.monotonic(), secrets.token_hex(3)
    lanes = [Lane(service, name, "canary") for name in ("dev", "staging", "production")]
    commit = merge(repository, word)
    artifact = image(lanes[0], commit)
    note("its image is built, signed and verified", bool(artifact), commit[:7])
    if artifact:
        steps = {"strategy": "canary", "canary_steps": [25, 50], "replicas": 1, "env": {},
                 "check": {"path": "/hello/idp", "expect": 200}}  # fmt: skip
        body = {"values": steps, "note": "demonstration"}
        lanes[2].expect(201, "POST", f"{lanes[2].base}/config", body)
        for lane in lanes:
            seen = release(lane, artifact)
        note("visitors in production see the change", word in seen[-1][2], seen[-1][2])
        share = shares(seen)
        some = any(5 < part < 75 for part in share)
        note("first some visitors get it, then all", some and share[-1] == 100,
             f"{share} % in steps of 10 s")  # fmt: skip
        failed = sum(version == "failed" for _, version, _ in seen)
        note("nobody notices the switch", not failed, f"{failed} of {len(seen)} failed")
    print(f"From the commit to production in {time.monotonic() - begin:.0f} s")
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL")
    sys.exit(not good)


if __name__ == "__main__":
    main()
