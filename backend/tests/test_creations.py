import json
import re
import subprocess
import uuid
from base64 import b64decode
from types import SimpleNamespace

import httpx
import procrastinate
import pytest
from sqlalchemy import func, select, text

from app.applications.models import Service
from app.audit.service import AuditLog, verify
from app.core.config import get_settings
from app.creations import generate as generator
from app.creations import service as creations
from app.creations.github import GitHub
from app.creations.models import Creation
from app.workers import jobs
from tests.conftest import key, unique

FILES = {"service.yaml": b"name: x\n", ".github/workflows/ci.yml": b"on: push\n"}


class Crash(Exception):
    """Stands for the process dying."""


class FakeGitHub:
    """Behaves like the GitHub endpoints used here, and can die around any call."""

    def __init__(self):
        self.repos, self.calls = {}, []
        self.crash_at = self.crash_after = None
        self.fail_with = []  # statuses to answer before behaving normally
        self.build = ("completed", "success")

    def client(self):
        return GitHub(httpx.MockTransport(self.handle))

    def handle(self, request):
        number = len(self.calls)
        self.calls.append(f"{request.method} {request.url.path}")
        if number == self.crash_at:
            raise Crash
        if self.fail_with and "/app" not in request.url.path:
            return httpx.Response(self.fail_with.pop(0), json={"message": "unwell"})
        status, body = self.answer(request)
        if number == self.crash_after:
            raise Crash
        return httpx.Response(status, json=body)

    def answer(self, request):
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/orgs/example-org/installation":
            return 200, {"id": 7}
        if path == "/app/installations/7/access_tokens":
            return 201, {"token": "t"}
        assert request.headers["authorization"] == "Bearer t"
        if (method, path) == ("POST", "/orgs/example-org/repos"):
            if body["name"] in self.repos:
                return 422, {"message": "name already exists on this account"}
            first = {"sha": "init", "files": {"README.md": "x"}, "message": "Initial commit"}
            self.repos[body["name"]] = SimpleNamespace(
                description=body["description"], commits=[first], blobs={}, trees={}, loose={},
                rulesets=[],
            )  # fmt: skip
            return 201, self.view(body["name"])
        _, name, rest = re.fullmatch(r"/repos/(example-org)/([\w-]+)(.*)", path).groups()
        if name not in self.repos:
            return 404, {"message": "Not Found"}
        repo = self.repos[name]
        match method, rest:
            case "GET", "":
                return 200, self.view(name)
            case "PATCH", "":
                repo.description = body["description"]
                return 200, self.view(name)
            case "GET", "/commits":
                wanted = request.url.params["path"]
                return 200, [
                    {"sha": c["sha"], "commit": {"message": c["message"]}}
                    for c in reversed(repo.commits) if wanted in c["files"]
                ]  # fmt: skip
            case "GET", "/git/ref/heads/main":
                return 200, {"object": {"sha": repo.commits[-1]["sha"]}}
            case "POST", "/git/blobs":
                sha = uuid.uuid4().hex
                repo.blobs[sha] = b64decode(body["content"])
                return 201, {"sha": sha}
            case "POST", "/git/trees":
                sha = uuid.uuid4().hex
                repo.trees[sha] = {e["path"]: repo.blobs[e["sha"]] for e in body["tree"]}
                return 201, {"sha": sha}
            case "POST", "/git/commits":
                sha = uuid.uuid4().hex + "00000000"
                repo.loose[sha] = body | {"sha": sha, "files": repo.trees[body["tree"]]}
                return 201, {"sha": sha}
            case "PATCH", "/git/refs/heads/main":
                commit = repo.loose[body["sha"]]
                if commit["parents"] != [repo.commits[-1]["sha"]]:
                    return 422, {"message": "Update is not a fast forward"}
                repo.commits.append(commit)
                return 200, {}
            case "GET", "/rulesets":
                return 200, repo.rulesets
            case "POST", "/rulesets":
                repo.rulesets.append(body)
                return 201, body
            case "GET", "/actions/runs":
                status, conclusion = self.build
                run = {"id": 1, "status": status, "conclusion": conclusion}
                return 200, {"workflow_runs": [run] if status else []}
        raise AssertionError(f"unexpected {method} {path}")

    def view(self, name):
        url = f"https://github.com/example-org/{name}"
        return {"html_url": url, "description": self.repos[name].description}


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(generator, "generate", lambda commit, answers: dict(FILES))
    return fake


@pytest.fixture
def version(signed_in, superuser):
    engineer = signed_in("platform_engineer").http
    template = engineer.get("/api/v1/templates").json()[0]
    number = f"1.{uuid.uuid4().int % 10**9}.{uuid.uuid4().int % 10**6}"
    body = {"version": number, "commit_sha": "a" * 40}
    url = f"/api/v1/templates/{template['id']}/versions"
    reply = engineer.post(url, json=body, headers=key())
    assert reply.status_code == 201, reply.text
    assert engineer.post(url, json=body, headers=key()).json()["code"] == "version_exists"
    return reply.json()["id"]


@pytest.fixture
def start(register, version):
    def make(slug=None):
        made = register()
        body = {"slug": slug or unique("svc"), "description": "Takes payments", "tier": 2,
                "template_version_id": version}  # fmt: skip
        url = f"/api/v1/applications/{made.app['id']}/creations"
        reply = made.owner.http.post(url, json=body, headers=key())
        assert reply.status_code == 202, reply.text
        created = reply.json()
        see = lambda: made.owner.http.get(f"/api/v1/creations/{created['id']}").json()  # noqa: E731
        return SimpleNamespace(id=uuid.UUID(created["id"]), slug=body["slug"], url=url, body=body,
                               owner=made.owner, app=made.app, see=see)  # fmt: skip

    return make


def _assert_complete(made, github, db):
    assert list(github.repos) == [made.slug]
    repo = github.repos[made.slug]
    assert [c["message"].splitlines()[0] for c in repo.commits] == [
        "Initial commit", "Create the service from the platform template",
    ]  # fmt: skip
    assert repo.commits[-1]["files"] == FILES
    assert len(repo.rulesets) == 1
    assert repo.description == "Takes payments"
    now = made.see()
    assert (now["status"], now["step"], now["error"]) == ("succeeded", "done", None)
    assert now["repository_url"] == f"https://github.com/example-org/{made.slug}"
    service = db.scalar(select(Service.id).where(Service.slug == made.slug))
    entries = select(func.count()).where(AuditLog.target_id == str(service))
    for action in ("repository.created", "service.created"):
        assert db.scalar(entries.where(AuditLog.action == action)) == 1
    db.rollback()


def test_interrupting_at_every_github_call_still_creates_exactly_one_repository(start, github, db):
    creations_made = start()
    assert creations.advance(creations_made.id, github.client)
    _assert_complete(creations_made, github, db)
    total = len(github.calls)
    assert total > 15
    for moment in ("crash_at", "crash_after"):  # before GitHub acts, and before we hear back
        for number in range(total):
            made, fake = start(), FakeGitHub()
            setattr(fake, moment, number)
            with pytest.raises(Crash):
                creations.advance(made.id, fake.client)
            assert made.see()["status"] == "running"
            assert creations.advance(made.id, fake.client)
            _assert_complete(made, fake, db)
    assert verify(db)["valid"]


def test_an_existing_repository_is_never_touched(start, github):
    made = start()
    theirs = SimpleNamespace(description="Someone else's", commits=[{"sha": "x"}], rulesets=[])
    github.repos[made.slug] = theirs
    _run_job(made, github)
    now = made.see()
    assert (now["status"], now["step"]) == ("failed", "repository")
    assert "already exists" in now["error"]
    assert theirs.description == "Someone else's" and theirs.commits == [{"sha": "x"}]


def test_a_commit_made_meanwhile_is_not_overwritten(start, github):
    made = start()
    original = github.answer

    def answer(request):
        result = original(request)
        if request.url.path.endswith("/git/commits"):
            other = {"sha": "other", "files": {"theirs": b""}, "message": "Mine"}
            github.repos[made.slug].commits.append(other)
        return result

    github.answer = answer
    _run_job(made, github)
    assert made.see()["status"] == "failed"
    assert github.repos[made.slug].commits[-1]["sha"] == "other"


def _run_job(made, github, attempts=0):
    """Run the job function the way the worker does."""
    jobs_advance = jobs.advance
    jobs.advance = lambda creation: jobs_advance(creation, github.client)
    context = SimpleNamespace(job=SimpleNamespace(attempts=attempts))
    try:
        jobs.create_service.func(context, creation_id=str(made.id))
    finally:
        jobs.advance = jobs_advance


def test_temporary_errors_are_retried_and_then_reported(start, github, db):
    made = start()
    github.fail_with = [502]
    with pytest.raises(creations.GitHubError):  # the queue will run it again
        _run_job(made, github)
    assert made.see()["status"] == "running"
    github.fail_with = [502]
    _run_job(made, github, attempts=jobs.MAX_ATTEMPTS - 1)
    now = made.see()
    assert (now["status"], now["error"]) == ("failed", "GitHub answered 502: unwell")

    retry = made.owner.http.post(f"/api/v1/creations/{made.id}/retry")
    assert retry.json()["status"] == "running"
    assert made.owner.http.post(f"/api/v1/creations/{made.id}/retry").status_code == 409
    _run_job(made, github)
    _assert_complete(made, github, db)


def test_a_permanent_error_is_not_retried(start, github):
    made = start()
    github.fail_with = [403]
    _run_job(made, github)
    assert made.see()["status"] == "failed"


def test_internal_details_are_not_shown(start, github, monkeypatch):
    def broken(*_):
        raise ValueError("password=hunter2")

    monkeypatch.setattr(generator, "generate", broken)
    made = start()
    _run_job(made, github, attempts=jobs.MAX_ATTEMPTS - 1)
    now = made.see()
    assert (now["status"], now["step"]) == ("failed", "generate")
    assert "hunter2" not in json.dumps(now)
    assert not github.repos  # a broken template leaves nothing behind


def test_waiting_for_the_first_build(start, github, db):
    made = start()
    count = text("SELECT count(*) FROM procrastinate_jobs WHERE args->>'creation_id' = :id "
                 "AND scheduled_at > now()")  # fmt: skip
    github.build = ("in_progress", None)
    _run_job(made, github)
    now = made.see()
    assert (now["status"], now["step"]) == ("running", "build")
    assert db.scalar(count, {"id": str(made.id)}) == 1
    github.build = ("completed", "failure")
    _run_job(made, github)
    assert "did not pass: failure" in made.see()["error"]
    made.owner.http.post(f"/api/v1/creations/{made.id}/retry")
    github.build = (None, None)
    db.execute(text("UPDATE creations SET build_deadline = now() WHERE id = :id"), {"id": made.id})
    db.commit()
    _run_job(made, github)
    assert "no result within" in made.see()["error"]


def test_only_the_owning_team_can_see_or_retry(start, signed_in, make_team):
    made = start()
    outsider = signed_in("developer", teams=[make_team()]).http
    assert outsider.get(f"/api/v1/creations/{made.id}").status_code == 404
    assert outsider.post(f"/api/v1/creations/{made.id}/retry").status_code == 404
    other = made.body | {"slug": unique("svc")}
    assert outsider.post(made.url, json=other, headers=key()).status_code == 404
    again = made.owner.http.post(made.url, json=made.body, headers=key())
    assert again.json()["code"] == "slug_taken"
    detail = made.owner.http.get(f"/api/v1/applications/{made.app['id']}").json()
    assert detail["services"][0]["creation_id"] == str(made.id)


def test_creation_is_refused_when_github_is_not_set_up(start, monkeypatch, db):
    made = start()
    monkeypatch.setattr(get_settings(), "github_owner", "")
    assert made.owner.http.get("/api/v1/creations/availability").json() == {"available": False}
    slug = unique("svc")
    reply = made.owner.http.post(made.url, json=made.body | {"slug": slug}, headers=key())
    assert (reply.status_code, reply.json()["code"]) == (503, "github_not_configured")
    assert not db.scalar(select(Service.id).where(Service.slug == slug))


def test_the_worker_knows_the_job(start, db):
    made = start()
    row = db.execute(
        text("SELECT task_name, lock FROM procrastinate_jobs WHERE args->>'creation_id' = :id"),
        {"id": str(made.id)},
    ).one()
    assert row == ("service.create", f"creation:{made.id}")
    assert isinstance(jobs.jobs.tasks["service.create"], procrastinate.tasks.Task)
    assert db.get(Creation, made.id).step == "generate"


# --- Generation, with a real template repository ---


@pytest.fixture
def template(tmp_path, monkeypatch):
    def make(config="", extra=None):
        root = tmp_path / uuid.uuid4().hex
        folder = root / "templates" / "demo"
        folder.mkdir(parents=True)
        (root / "copier.yml").write_text(
            "_subdirectory: 'templates/{{ template }}'\ntemplate: {type: str}\n"
            "service: {type: str}\n" + config
        )
        (folder / "{{_copier_conf.answers_file}}.jinja").write_text(
            "{{ _copier_answers|to_nice_yaml }}"
        )
        (folder / "name.txt.jinja").write_text("{{ service }}")
        if extra:
            extra(folder)

        def git(*arguments):
            command = ["git", "-c", "user.name=t", "-c", "user.email=t@idp.test", *arguments]
            done = subprocess.run(command, cwd=root, check=True, capture_output=True, text=True)
            return done.stdout.strip()

        for step in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"], ["tag", "v1.0.0"]):
            git(*step)
        monkeypatch.setattr(get_settings(), "template_source", f"git+file://{root}")
        return git("rev-parse", "HEAD")

    return make


def test_generation_renders_the_pinned_version(template):
    commit = template()
    files = generator.generate(commit, {"template": "demo", "service": "shop"})
    assert files["name.txt"] == b"shop"
    assert b"_commit: v1.0.0" in files[".copier-answers.yml"]


def test_a_template_that_runs_code_is_refused(template, tmp_path):
    trap = tmp_path / "ran"
    commit = template(config=f"_tasks: ['touch {trap}']\n")
    with pytest.raises(Exception, match="unsafe"):
        generator.generate(commit, {"template": "demo", "service": "shop"})
    assert not trap.exists()


def test_a_template_with_a_link_is_refused(template):
    commit = template(
        config="_preserve_symlinks: true\n",
        extra=lambda folder: (folder / "passwd").symlink_to("/etc/passwd"),
    )
    with pytest.raises(ValueError, match="link"):
        generator.generate(commit, {"template": "demo", "service": "shop"})
