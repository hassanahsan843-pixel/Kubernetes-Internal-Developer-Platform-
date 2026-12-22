import io
import itertools
import json
import re
import subprocess
import tarfile
import uuid
from base64 import b64decode, b64encode
from pathlib import Path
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
from app.templates.models import TemplateVersion
from app.upgrades import service as upgrades
from app.workers import jobs
from tests.conftest import key, unique

FILES = {"service.yaml": b"name: x\n", ".github/workflows/ci.yml": b"on: push\n"}


NUMBERS = itertools.count(1)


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
        download = "/tarball/" in request.url.path
        status, body = (200, None) if download else self.answer(request)
        if number == self.crash_after:
            raise Crash
        return httpx.Response(status, content=b"archive" if download else json.dumps(body))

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
                rulesets=[], branches={}, pulls=[],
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
                files = dict(repo.trees.get(body.get("base_tree"), {}))
                for e in body["tree"]:
                    if e["sha"]:
                        files[e["path"]] = repo.blobs[e["sha"]]
                    else:
                        del files[e["path"]]
                repo.trees[sha] = files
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
            case "POST", "/git/refs":
                branch = body["ref"].removeprefix("refs/heads/")
                if branch in repo.branches:
                    return 422, {"message": "Reference already exists"}
                repo.branches[branch] = repo.loose[body["sha"]]
                return 201, {}
            case "GET", "/pulls":
                query, found = request.url.params, repo.pulls
                if "head" in query:
                    found = [p for p in found if f"example-org:{p['head']['ref']}" == query["head"]]
                if query["state"] == "open":
                    found = [p for p in found if p["state"] == "open"]
                return 200, found
            case "POST", "/pulls":
                url = f"https://github.com/example-org/{name}/pull/{len(repo.pulls) + 1}"
                pull = {"html_url": url, "state": "open", "sent": body}
                repo.pulls.append(pull | {"head": {"ref": body["head"]}})
                return 201, repo.pulls[-1]
            case "GET", "/actions/runs":
                status, conclusion = self.build
                run = {"id": 1, "status": status, "conclusion": conclusion}
                return 200, {"workflow_runs": [run] if status else []}
        if rest.startswith("/git/ref/heads/"):
            found = repo.branches.get(rest.removeprefix("/git/ref/heads/"))
            return (200, {"object": {"sha": found["sha"]}}) if found else (404, {"message": "No"})
        if rest.startswith("/git/commits/"):
            commit = repo.loose[rest.rsplit("/", 1)[1]]
            parents = [{"sha": sha} for sha in commit["parents"]]
            return 200, {"tree": {"sha": commit["tree"]}, "parents": parents}
        if rest.startswith("/contents/"):
            found = repo.commits[-1]["files"].get(rest.removeprefix("/contents/"))
            if found is None:
                return 404, {"message": "Not Found"}
            return 200, {"type": "file", "content": b64encode(found).decode()}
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
    number = f"1.{next(NUMBERS)}.0"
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
    assert row == ("service.create", f"creation_id:{made.id}")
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
        return publish(root, "v1.0.0")

    def publish(root, tag):
        def git(*arguments):
            command = ["git", "-c", "user.name=t", "-c", "user.email=t@idp.test", *arguments]
            done = subprocess.run(command, cwd=root, check=True, capture_output=True, text=True)
            return done.stdout.strip()

        for step in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"], ["tag", tag]):
            git(*step)
        monkeypatch.setattr(get_settings(), "template_source", f"git+file://{root}")
        return git("rev-parse", "HEAD")

    make.publish = lambda tag: publish(Path(get_settings().template_source[11:]), tag)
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


def _archive(files, links=()):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content in files.items():
            entry = tarfile.TarInfo(f"org-repo-abc/{name}")
            entry.size = len(content)
            entry.mode = 0o755 if name.endswith(".sh") else 0o644
            tar.addfile(entry, io.BytesIO(content))
        for name, target in links:
            entry = tarfile.TarInfo(f"org-repo-abc/{name}")
            entry.type, entry.linkname = tarfile.SYMTYPE, target
            tar.addfile(entry)
    return data.getvalue()


ANSWERS = {"template": "demo", "service": "shop"}


@pytest.fixture
def two_versions(template):
    lines = [f"line {n}" for n in range(1, 21)]

    def first(folder):
        (folder / "app.txt").write_text("\n".join(lines) + "\n")
        (folder / "old.txt").write_text("unused\n")

    old = template(extra=first)
    folder = Path(get_settings().template_source[11:]) / "templates" / "demo"
    (folder / "app.txt").write_text("\n".join(["line 1 (new)", *lines[1:]]) + "\n")
    (folder / "old.txt").unlink()
    (folder / "added.txt").write_text("hello\n")
    return SimpleNamespace(old=old, new=template.publish("v1.1.0"), lines=lines)


def test_an_upgrade_keeps_the_developers_work(two_versions):
    files = generator.generate(two_versions.old, ANSWERS)
    files["app.txt"] = files["app.txt"].replace(b"line 20", b"line 20 (mine)")
    files |= {"mine.py": b"print()\n", "run.sh": b"echo\n", ".gitignore": b"mine.py\n"}
    changes, conflicts = generator.upgrade(
        _archive(files), two_versions.old, two_versions.new, ANSWERS
    )
    assert conflicts == []
    assert set(changes) == {"app.txt", "old.txt", "added.txt", ".copier-answers.yml"}
    merged = changes["app.txt"][1].decode()
    assert merged.startswith("line 1 (new)\n") and merged.endswith("line 20 (mine)\n")
    assert changes["old.txt"] is None
    assert changes["added.txt"] == ("100644", b"hello\n")
    assert b"_commit: v1.1.0" in changes[".copier-answers.yml"][1]


def test_an_upgrade_shows_a_real_conflict(two_versions):
    files = generator.generate(two_versions.old, ANSWERS)
    files["app.txt"] = files["app.txt"].replace(b"line 1\n", b"line 1 (mine)\n")
    changes, conflicts = generator.upgrade(
        _archive(files), two_versions.old, two_versions.new, ANSWERS
    )
    assert conflicts == ["app.txt"]
    assert b"line 1 (mine)" in changes["app.txt"][1] and b"line 1 (new)" in changes["app.txt"][1]


def test_an_upgrade_ignores_a_forged_template_location(two_versions, tmp_path):
    files = generator.generate(two_versions.old, ANSWERS)
    files[".copier-answers.yml"] = f"_commit: v1.0.0\n_src_path: {tmp_path}/evil\n".encode()
    changes, _ = generator.upgrade(_archive(files), two_versions.old, two_versions.new, ANSWERS)
    assert b"evil" not in changes[".copier-answers.yml"][1]
    assert changes["added.txt"]


def test_an_upgrade_cannot_write_outside_its_folder(two_versions, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("safe")
    files = generator.generate(two_versions.old, ANSWERS)
    with pytest.raises(tarfile.FilterError):
        archive = _archive(files, links=[("escape", str(outside))])
        generator.upgrade(archive, two_versions.old, two_versions.new, ANSWERS)
    del files[".copier-answers.yml"]
    archive = _archive(files | {"target.txt": b"mine"}, [(".copier-answers.yml", "target.txt")])
    changes, _ = generator.upgrade(archive, two_versions.old, two_versions.new, ANSWERS)
    assert "target.txt" not in changes
    assert outside.read_text() == "safe"


# --- The upgrade workflow, against the simulated GitHub ---


@pytest.fixture
def upgradable(start, signed_in, superuser, monkeypatch, db):
    """A finished service and a newer version of its template."""

    def make(conflicts=()):
        made, fake = start(), FakeGitHub()
        old = superuser.execute(
            "SELECT v.version, v.template_id FROM template_versions v "
            "JOIN creations c ON c.template_version_id = v.id WHERE c.id = %s", [made.id]
        ).fetchone()  # fmt: skip
        content = f"_commit: v{old[0]}\n".encode()
        files = FILES | {".copier-answers.yml": content, "gone.txt": b"x"}
        monkeypatch.setattr(generator, "generate", lambda *_: files)
        assert creations.advance(made.id, fake.client)
        engineer = signed_in("platform_engineer").http
        number = f"2.{next(NUMBERS)}.0"
        reply = engineer.post(
            f"/api/v1/templates/{old[1]}/versions",
            json={"version": number, "commit_sha": "b" * 40}, headers=key(),
        )  # fmt: skip
        changes = {
            ".copier-answers.yml": ("100644", f"_commit: v{number}\n".encode()), "gone.txt": None
        }  # fmt: skip
        monkeypatch.setattr(generator, "upgrade", lambda *_: (changes, list(conflicts)))
        url = f"/api/v1/applications/{made.app['id']}"
        see = lambda: made.owner.http.get(url).json()["services"][0]  # noqa: E731
        service = see()["id"]
        upgrade_url = f"/api/v1/services/{service}/template-upgrade"
        body = {"template_version_id": reply.json()["id"]}
        begin = lambda who=made.owner.http: who.post(upgrade_url, json=body, headers=key())  # noqa: E731
        return SimpleNamespace(made=made, fake=fake, version=number, see=see, begin=begin,
                               repo=fake.repos[made.slug], service=service)  # fmt: skip

    return make


def _assert_one_pull(case, *, draft=False):
    (pull,) = case.repo.pulls
    ((branch, commit),) = case.repo.branches.items()
    assert pull["head"]["ref"] == branch and pull["sent"]["draft"] is draft
    assert commit["files"][".copier-answers.yml"] == f"_commit: v{case.version}\n".encode()
    assert commit["files"]["service.yaml"] == FILES["service.yaml"]
    assert "gone.txt" not in commit["files"]
    assert len(case.repo.commits) == 2  # main is untouched
    shown = case.see()["upgrade"]
    assert (shown["status"], shown["pull_request_url"]) == ("opened", pull["html_url"])


def test_interrupting_an_upgrade_at_every_call_still_opens_one_pull_request(upgradable):
    case = upgradable()
    already = len(case.fake.calls)
    upgrades.advance(uuid.UUID(case.begin().json()["id"]), case.fake.client)
    _assert_one_pull(case)
    total = len(case.fake.calls) - already
    assert total > 12
    for moment in ("crash_at", "crash_after"):
        for number in range(total):
            case = upgradable()
            upgrade = uuid.UUID(case.begin().json()["id"])
            setattr(case.fake, moment, len(case.fake.calls) + number)
            with pytest.raises(Crash):
                upgrades.advance(upgrade, case.fake.client)
            assert case.see()["upgrade"]["status"] == "running"
            upgrades.advance(upgrade, case.fake.client)
            _assert_one_pull(case)


def test_a_conflict_opens_a_draft_that_names_the_files(upgradable):
    case = upgradable(conflicts=["app/main.py"])
    upgrades.advance(uuid.UUID(case.begin().json()["id"]), case.fake.client)
    _assert_one_pull(case, draft=True)
    assert "`app/main.py`" in case.repo.pulls[0]["sent"]["body"]
    assert case.see()["upgrade"]["conflicts"] == ["app/main.py"]


def test_the_catalog_follows_what_is_merged(upgradable, monkeypatch, db):
    case = upgradable()
    assert case.see()["template"]["newest_version"] == case.version
    upgrades.advance(uuid.UUID(case.begin().json()["id"]), case.fake.client)
    # Other tests' services do not exist on this simulated GitHub, and are skipped.
    upgrades.refresh(case.fake.client)
    assert case.see()["template"]["version"] != case.version  # opened, not merged
    case.repo.commits.append(next(iter(case.repo.branches.values())))
    upgrades.refresh(case.fake.client)
    assert case.see()["template"]["version"] == case.version
    assert case.begin().json()["code"] == "not_newer"


def test_upgrade_requests_are_checked(upgradable, signed_in, make_team, start):
    case = upgradable()
    outsider = signed_in("developer", teams=[make_team()]).http
    assert case.begin(outsider).status_code == 404
    upgrade = case.begin().json()["id"]
    assert case.begin().json()["code"] == "upgrade_running"
    case.repo.pulls.append({"html_url": "https://github.com/x/pull/1", "state": "open",
                            "head": {"ref": "platform/upgrade-1.5.0-aaaa"}})  # fmt: skip
    context = SimpleNamespace(job=SimpleNamespace(attempts=0))
    real = upgrades.advance
    jobs.upgrades.advance = lambda u: real(u, case.fake.client)
    try:
        jobs.upgrade_service.func(context, upgrade_id=upgrade)
    finally:
        jobs.upgrades.advance = real
    shown = case.see()["upgrade"]
    assert shown["status"] == "failed" and "still open" in shown["error"]
    assert not case.repo.branches


@pytest.mark.parametrize(
    "content",
    [None, b"", b"_commit: v9.9.9\n", b"_commit: abc\n", b"x: |\n  _commit: v1.0.0\n",
     b"_commit: --upload-pack=x\n"],
)  # fmt: skip
def test_an_unknown_version_is_never_guessed(content):
    published = [TemplateVersion(version="1.0.0", commit_sha="a" * 40)]
    assert upgrades.current_version(content, published) is None
    assert upgrades.current_version(b"_commit: v1.0.0\n", published)
    assert upgrades.current_version(b"_commit: aaaaaaa\n", published)
