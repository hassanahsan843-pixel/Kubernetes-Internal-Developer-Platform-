"""Compares the signed list of an image's contents with today's known vulnerabilities.

The image itself is not downloaded again. Its contents cannot change, only what is known
about them.
"""

import json
import logging
import os
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.pipelines.evidence import Unavailable

LEVELS = ("critical", "high", "medium", "low", "unknown")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Found:
    vulnerability: str
    package: str
    installed: str
    fixed: str
    severity: str
    title: str
    url: str


@dataclass(frozen=True)
class Report:
    known_until: datetime
    findings: tuple[Found, ...]

    @property
    def counts(self) -> dict[str, int]:
        seen = Counter(item.severity for item in self.findings)
        return {level: seen[level] for level in LEVELS}


def _trivy(*arguments: str, cache: str) -> str:
    environment = {"PATH": os.environ["PATH"], "HOME": cache, "TRIVY_CACHE_DIR": cache,
                   "TRIVY_DISABLE_VEX_NOTICE": "true"}  # fmt: skip
    try:
        done = subprocess.run(  # noqa: S603
            ["trivy", *arguments],  # noqa: S607
            env=environment, capture_output=True, text=True,
            timeout=300, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unavailable("The scanner could not run.") from error
    if done.returncode:
        log.warning("trivy could not finish: %s", done.stderr[-500:])
        raise Unavailable("The scan could not be completed.")
    return done.stdout


def scan(contents: dict, cache: str) -> Report:
    """`contents` is the CycloneDX document that the pipeline signed."""
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "contents.json"
        file.write_text(json.dumps(contents), encoding="utf-8")
        text = _trivy("sbom", "--quiet", "--scanners", "vuln", "--format", "json", str(file),
                      cache=cache)  # fmt: skip
    version = json.loads(_trivy("version", "--format", "json", cache=cache))
    try:
        return read(json.loads(text), version)
    except (KeyError, TypeError, ValueError) as error:
        raise Unavailable("The scanner gave an answer that cannot be read.") from error


def read(report: dict, version: dict) -> Report:
    found = {}
    for result in report.get("Results") or []:
        for item in result.get("Vulnerabilities") or []:
            level = item["Severity"].lower()
            one = Found(
                vulnerability=item["VulnerabilityID"][:60], package=item["PkgName"][:300],
                installed=item["InstalledVersion"][:200],
                fixed=item.get("FixedVersion", "")[:300],
                severity=level if level in LEVELS else "unknown",
                title=" ".join(item.get("Title", "").split())[:300],
                url=item.get("PrimaryURL", "")[:300],
            )  # fmt: skip
            found[one.vulnerability, one.package, one.installed] = one
    known = datetime.fromisoformat(version["VulnerabilityDB"]["UpdatedAt"])
    return Report(known, tuple(found.values()))
