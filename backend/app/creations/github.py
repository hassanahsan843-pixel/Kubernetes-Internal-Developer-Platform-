"""The few GitHub operations that service creation needs.

Every operation first looks at what already exists, so running it again after a
crash finishes the work instead of repeating it.
"""

import time
from base64 import b64decode, b64encode

import httpx
from joserfc import jwt
from joserfc.jwk import RSAKey

from app.core.config import get_settings

INITIAL_MESSAGE = "Create the service from the platform template"
MAX_ARCHIVE = 50 * 1024 * 1024
LARGEST_LOG = 512 * 1024
RULESET = "platform: protect main"


class GitHubError(Exception):
    """`retry` is true when the same request may succeed later."""

    def __init__(self, message: str, *, retry: bool = False):
        super().__init__(message)
        self.retry = retry


class GitHub:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        settings = get_settings()
        self.owner = settings.github_owner
        self.client = httpx.Client(
            base_url=settings.github_api_url,
            transport=transport,
            timeout=20,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "developer-platform",
            },
        )
        self._sign_in()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()

    def _call(self, method: str, path: str, *, missing_ok: bool = False, **options):
        try:
            reply = self.client.request(method, path, **options)
        except httpx.HTTPError as error:
            raise GitHubError("GitHub could not be reached.", retry=True) from error
        if reply.status_code in {404, 409} and missing_ok:
            return None
        if reply.is_success:
            return reply.json() if reply.content else {}
        limited = reply.status_code == 429 or (
            reply.status_code == 403
            and (
                reply.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in reply.headers
            )
        )
        try:
            reason = str(reply.json().get("message", ""))[:200]
        except ValueError:
            reason = ""
        raise GitHubError(
            f"GitHub answered {reply.status_code}: {reason or 'no reason given'}",
            retry=limited or reply.status_code >= 500,
        )

    def _sign_in(self) -> None:
        """Use a GitHub App: a token that lasts an hour and belongs to no person."""
        settings = get_settings()
        now = int(time.time())
        key = RSAKey.import_key(settings.github_app_private_key.get_secret_value())
        claims = {"iss": settings.github_app_id, "iat": now - 60, "exp": now + 540}
        assertion = jwt.encode({"alg": "RS256"}, claims, key)
        self.client.headers["Authorization"] = f"Bearer {assertion}"
        installation = self._call("GET", f"/orgs/{self.owner}/installation")
        token = self._call("POST", f"/app/installations/{installation['id']}/access_tokens")
        self.token = token["token"]  # valid for an hour
        self.client.headers["Authorization"] = f"Bearer {self.token}"

    def ensure_repository(self, name: str, marker: str) -> str:
        """Create the repository, or recognise the one this same request created."""
        found = self._call("GET", f"/repos/{self.owner}/{name}", missing_ok=True)
        if found is None:
            body = {
                "name": name,
                "private": False,
                "description": marker,
                "auto_init": True,  # the Git data API needs a first commit
                "delete_branch_on_merge": True,
                "has_wiki": False,
            }
            found = self._call("POST", f"/orgs/{self.owner}/repos", json=body)
        # The description holds the marker until the files are pushed.
        if marker not in (found["description"] or ""):
            raise GitHubError(f"A repository named {name} already exists and is not ours to use.")
        return found["html_url"]

    def ensure_files(self, name: str, marker: str, files: dict[str, bytes]) -> str:
        """Add all files as one commit and return its hash."""
        base = f"/repos/{self.owner}/{name}"
        history = self._call("GET", f"{base}/commits", params={"path": "service.yaml"})
        for item in history:
            if marker in item["commit"]["message"]:
                return item["sha"]
        head = self._call("GET", f"{base}/git/ref/heads/main")["object"]["sha"]
        tree = []
        for path, content in sorted(files.items()):
            body = {"content": b64encode(content).decode(), "encoding": "base64"}
            blob = self._call("POST", f"{base}/git/blobs", json=body)["sha"]
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob})
        # No base tree: the commit contains exactly the generated files.
        tree_sha = self._call("POST", f"{base}/git/trees", json={"tree": tree})["sha"]
        body = {
            "message": f"{INITIAL_MESSAGE}\n\n{marker}",
            "tree": tree_sha,
            "parents": [head],
        }
        commit = self._call("POST", f"{base}/git/commits", json=body)["sha"]
        # Not forced, so this fails rather than discarding someone else's commit.
        self._call("PATCH", f"{base}/git/refs/heads/main", json={"sha": commit, "force": False})
        return commit

    def describe(self, name: str, description: str) -> None:
        self._call("PATCH", f"/repos/{self.owner}/{name}", json={"description": description})

    def ensure_protected(self, name: str) -> None:
        """Changes to main need a pull request with a passing pipeline."""
        base = f"/repos/{self.owner}/{name}/rulesets"
        if any(item["name"] == RULESET for item in self._call("GET", base)):
            return
        checks = [{"context": f"ci / {job}"} for job in ("verify", "secrets", "image")]
        review = {
            "required_approving_review_count": 0,
            "dismiss_stale_reviews_on_push": True,
            "require_code_owner_review": False,
            "require_last_push_approval": False,
            "required_review_thread_resolution": True,
        }
        rules = [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": review},
            {
                "type": "required_status_checks",
                "parameters": {
                    "required_status_checks": checks,
                    "strict_required_status_checks_policy": False,
                },
            },
        ]
        body = {
            "name": RULESET,
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "rules": rules,
        }
        self._call("POST", base, json=body)

    # --- Template upgrades ---

    def main_commit(self, name: str) -> str:
        return self._call("GET", f"/repos/{self.owner}/{name}/git/ref/heads/main")["object"]["sha"]

    def branch_base(self, name: str, branch: str) -> str | None:
        """The commit a branch of ours started from, if the branch exists."""
        base = f"/repos/{self.owner}/{name}"
        found = self._call("GET", f"{base}/git/ref/heads/{branch}", missing_ok=True)
        if not found:
            return None
        commit = self._call("GET", f"{base}/git/commits/{found['object']['sha']}")
        return commit["parents"][0]["sha"]

    def read_file(self, name: str, path: str, ref: str = "main") -> bytes | None:
        url = f"/repos/{self.owner}/{name}/contents/{path}"
        found = self._call("GET", url, missing_ok=True, params={"ref": ref})
        return b64decode(found["content"]) if found and found.get("type") == "file" else None

    def archive(self, name: str, commit: str) -> bytes:
        """All files of a commit, as a compressed archive."""
        url = f"/repos/{self.owner}/{name}/tarball/{commit}"
        content = bytearray()
        try:
            with self.client.stream("GET", url, follow_redirects=True) as reply:
                if not reply.is_success:
                    raise GitHubError(
                        f"GitHub answered {reply.status_code} for the repository's files.",
                        retry=reply.status_code >= 500,
                    )
                for part in reply.iter_bytes():
                    content += part
                    if len(content) > MAX_ARCHIVE:
                        raise GitHubError("The repository is too large to upgrade automatically.")
        except httpx.HTTPError as error:
            raise GitHubError("GitHub could not be reached.", retry=True) from error
        return bytes(content)

    def ensure_branch(self, name: str, branch: str, parent: str, message: str,
                      changes: dict[str, tuple[str, bytes] | None]) -> None:  # fmt: skip
        """Create a branch holding one commit. None as a change deletes the file."""
        if self.branch_base(name, branch):
            return
        base = f"/repos/{self.owner}/{name}"
        tree = []
        for path, change in sorted(changes.items()):
            sha, mode = None, "100644"
            if change:
                mode, content = change
                body = {"content": b64encode(content).decode(), "encoding": "base64"}
                sha = self._call("POST", f"{base}/git/blobs", json=body)["sha"]
            tree.append({"path": path, "mode": mode, "type": "blob", "sha": sha})
        start = self._call("GET", f"{base}/git/commits/{parent}")["tree"]["sha"]
        body = {"base_tree": start, "tree": tree}
        tree_sha = self._call("POST", f"{base}/git/trees", json=body)["sha"]
        body = {"message": message, "tree": tree_sha, "parents": [parent]}
        commit = self._call("POST", f"{base}/git/commits", json=body)["sha"]
        body = {"ref": f"refs/heads/{branch}", "sha": commit}
        self._call("POST", f"{base}/git/refs", json=body)

    def pulls(self, name: str, **query) -> list[dict]:
        params = {"per_page": 100, **query}
        return self._call("GET", f"/repos/{self.owner}/{name}/pulls", params=params)

    def pull_for(self, name: str, branch: str) -> str | None:
        found = self.pulls(name, head=f"{self.owner}:{branch}", state="all")
        return found[0]["html_url"] if found else None

    def open_pull(self, name: str, branch: str, title: str, body: str, *, draft: bool) -> str:
        request = {"title": title, "head": branch, "base": "main", "body": body, "draft": draft}
        return self._call("POST", f"/repos/{self.owner}/{name}/pulls", json=request)["html_url"]

    # --- Pipelines ---

    def runs(self, name: str, page: int) -> list[dict]:
        params = {"per_page": 100, "page": page}
        path = f"/repos/{self.owner}/{name}/actions/runs"
        return self._call("GET", path, params=params)["workflow_runs"]

    def run(self, name: str, run: int) -> dict:
        return self._call("GET", f"/repos/{self.owner}/{name}/actions/runs/{run}")

    def run_attempt(self, name: str, run: int, attempt: int) -> dict:
        path = f"/repos/{self.owner}/{name}/actions/runs/{run}/attempts/{attempt}"
        return self._call("GET", path)

    def run_jobs(self, name: str, run: int, attempt: int) -> list[dict]:
        path = f"/repos/{self.owner}/{name}/actions/runs/{run}/attempts/{attempt}/jobs"
        return self._call("GET", path, params={"per_page": 100})["jobs"]

    def rerun(self, name: str, run: int, *, only_failed: bool) -> None:
        action = "rerun-failed-jobs" if only_failed else "rerun"
        self._call("POST", f"/repos/{self.owner}/{name}/actions/runs/{run}/{action}")

    def job_log(self, name: str, job: int) -> tuple[bytes | None, bool]:
        """The end of a job's log, where failures are, and whether the start was cut off."""
        url = f"/repos/{self.owner}/{name}/actions/jobs/{job}/logs"
        kept, total = b"", 0
        try:
            with self.client.stream("GET", url, follow_redirects=True) as reply:
                if reply.status_code in (404, 410):
                    return None, False
                if not reply.is_success:
                    raise GitHubError(f"GitHub answered {reply.status_code} for the log.")
                for part in reply.iter_bytes():
                    total += len(part)
                    kept = (kept + part)[-LARGEST_LOG:]
        except httpx.HTTPError as error:
            raise GitHubError("GitHub could not be reached.", retry=True) from error
        return kept, total > LARGEST_LOG

    def build_result(self, name: str, commit: str) -> str | None:
        """The conclusion of the newest pipeline for a commit, or None while it runs."""
        path = f"/repos/{self.owner}/{name}/actions/runs"
        runs = self._call("GET", path, params={"head_sha": commit, "event": "push"})
        newest = max(runs["workflow_runs"], key=lambda run: run["id"], default=None)
        return newest["conclusion"] if newest and newest["status"] == "completed" else None
