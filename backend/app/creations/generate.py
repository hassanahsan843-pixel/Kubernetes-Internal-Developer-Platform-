"""Render a project from a published template version."""

import re
import tempfile
from pathlib import Path

from copier import run_copy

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
