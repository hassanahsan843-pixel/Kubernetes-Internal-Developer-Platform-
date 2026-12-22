"""Render a project from a published template version."""

import io
import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

from copier import run_copy, run_update

from app.core.config import get_settings


def generate(commit_sha: str, answers: dict[str, str | int]) -> dict[str, bytes]:
    """Return the generated files. Copier refuses templates that run code of their own."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder, "project")
        run_copy(
            get_settings().template_source, root, data=answers, vcs_ref=commit_sha,
            defaults=True, quiet=True, unsafe=False,
        )  # fmt: skip
        files = {}
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"template contains a link: {path.name}")
            if path.is_file():
                files[path.relative_to(root).as_posix()] = path.read_bytes()
    if not re.search(rb"^_commit: \S", files.get(".copier-answers.yml", b""), re.MULTILINE):
        raise ValueError("the template did not record its version, so it could never be upgraded")
    return files


type Files = dict[str, tuple[str, bytes]]  # path -> (Git file mode, content)
CONFLICT = b"<<<<<<< before updating"


def _snapshot(root: Path) -> Files:
    files: Files = {}
    for path in root.rglob("*"):
        name = path.relative_to(root)
        if name.parts[0] == ".git":
            continue
        if path.is_symlink():
            files[name.as_posix()] = ("120000", str(path.readlink()).encode())
        elif path.is_file():
            mode = "100755" if path.stat().st_mode & 0o100 else "100644"
            files[name.as_posix()] = (mode, path.read_bytes())
    return files


def upgrade(
    archive: bytes, old_commit: str, new_commit: str, answers: dict[str, str | int]
) -> tuple[dict[str, tuple[str, bytes] | None], list[str]]:
    """Merge a newer template version into a service's files.

    Returns the changed files (None means deleted) and those with conflicts.
    The service's own answers file is not trusted: someone could point it at
    another template. The platform's records replace it before the merge.
    """
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            # Refuses absolute paths, links that leave the folder, and devices.
            tar.extractall(folder, filter="data")
        (root,) = Path(folder).iterdir()
        before = _snapshot(root)
        source = {"_commit": old_commit, "_src_path": get_settings().template_source}
        answers_file = root / ".copier-answers.yml"
        answers_file.unlink(missing_ok=True)  # never write through a link
        answers_file.write_text(json.dumps(source | answers))
        for step in (["init", "-q"], ["add", "-A", "-f"], ["commit", "-q", "-m", "current"]):
            identity = ["-c", "user.name=platform", "-c", "user.email=platform@invalid"]
            subprocess.run(["git", *identity, *step], cwd=root, check=True, capture_output=True)  # noqa: S603, S607
        run_update(
            root, data=answers, vcs_ref=new_commit, defaults=True, overwrite=True, quiet=True,
            unsafe=False, conflict="inline",
        )  # fmt: skip
        after = _snapshot(root)
    changes: dict[str, tuple[str, bytes] | None] = {
        path: after.get(path) for path in before | after if before.get(path) != after.get(path)
    }
    if any(change and change[0] == "120000" for change in changes.values()):
        raise ValueError("the upgrade would change a link")
    conflicts = [path for path, change in changes.items() if change and CONFLICT in change[1]]
    return changes, sorted(conflicts)
