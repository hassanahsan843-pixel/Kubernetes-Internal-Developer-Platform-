"""Decides from signed evidence alone whether an image may be used.

What a pipeline says about itself is never enough: every fact here comes from the
registry and from signatures that only the shared pipeline can make.
"""

import json
import logging
import os
import re
import subprocess
import tempfile
from base64 import b64decode, b64encode
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

ISSUER = "https://token.actions.githubusercontent.com"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MANIFESTS = ", ".join(
    ["application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json"]
)
# What Cosign says when the check ran and the answer is no.
REFUSED = (
    "no signatures found",
    "no matching signatures",
    "no matching attestations",
    "no matching CertificateIdentity found",
    "none of the attestations matched the predicate type",
    "none of the expected identities matched",
)
log = logging.getLogger(__name__)


class Rejected(Exception):
    """The evidence is missing or wrong. Trying again cannot change that."""


class Unavailable(Exception):
    """The check could not run. The image stays unusable until it does."""


@dataclass(frozen=True)
class Evidence:
    signer: str
    components: int
    vulnerabilities: dict[str, int]
    scanned_at: datetime


@dataclass(frozen=True)
class Expected:
    """What the signature must say."""

    signers: tuple[str, ...]
    repository: str  # OWNER/NAME
    commit: str
    ref: str = "refs/heads/main"


def find_digest(name: str, tag: str, token: str = "", registry: str = "ghcr.io",
                transport: httpx.BaseTransport | None = None) -> str:  # fmt: skip
    """Resolve a tag to the content it names right now. Public images need no token."""
    auth = ("x-access-token", token) if token else None
    try:
        with httpx.Client(base_url=f"https://{registry}", timeout=20, transport=transport) as http:
            scope = {"scope": f"repository:{name}:pull", "service": registry}
            granted = http.get("/token", params=scope, auth=auth)
            bearer = granted.json().get("token") if granted.is_success else None
            if not bearer:
                raise Unavailable("The registry did not give the platform access to this image.")
            headers = {"Authorization": f"Bearer {bearer}", "Accept": MANIFESTS}
            reply = http.head(f"/v2/{name}/manifests/{tag}", headers=headers)
    except (httpx.HTTPError, ValueError) as error:
        raise Unavailable("The registry could not be reached.") from error
    if reply.status_code == 404:
        raise Rejected("The pipeline succeeded, but it published no image for this commit.")
    if reply.status_code in (401, 403):
        raise Unavailable("The registry did not give the platform access to this image.")
    digest = reply.headers.get("docker-content-digest", "")
    if not reply.is_success or not DIGEST.fullmatch(digest):
        raise Unavailable(f"The registry answered {reply.status_code} without a digest.")
    return digest


def _cosign(command: list[str], signer: str, expected: Expected, image: str, token: str) -> str:
    arguments = [
        "cosign", *command,
        "--certificate-identity", signer,
        "--certificate-oidc-issuer", ISSUER,
        "--certificate-github-workflow-repository", expected.repository,
        "--certificate-github-workflow-ref", expected.ref,
        "--certificate-github-workflow-sha", expected.commit,
        "--output", "json", image,
    ]  # fmt: skip
    with tempfile.TemporaryDirectory() as folder:
        environment = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", folder)}
        if token:  # in a private file, because other processes can read arguments
            login = b64encode(f"x-access-token:{token}".encode()).decode()
            config = {"auths": {image.split("/", 1)[0]: {"auth": login}}}
            file = Path(folder) / "config.json"
            file.touch(mode=0o600)
            file.write_text(json.dumps(config))
            environment["DOCKER_CONFIG"] = folder
        try:
            result = subprocess.run(  # noqa: S603
                arguments, env=environment, capture_output=True, text=True, timeout=90, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Unavailable("The signature check could not run.") from error
    if result.returncode:
        # The exit code is the same for a wrong signature and a broken network.
        if any(answer in result.stderr for answer in REFUSED):
            raise Rejected("signature")
        log.warning("cosign could not finish: %s", result.stderr[-500:])
        raise Unavailable("The signature check could not be completed.")
    return result.stdout


def _statement(kind: str, signer: str, expected: Expected, image: str, token: str) -> dict:
    """The newest signed statement of one kind about exactly this image."""
    command = ["verify-attestation", "--type", kind]
    lines = _cosign(command, signer, expected, image, token).splitlines()
    statements = [json.loads(b64decode(json.loads(line)["payload"])) for line in lines if line]
    digest = image.rsplit("@sha256:", 1)[1]
    about = [s for s in statements if {"sha256": digest} in [x["digest"] for x in s["subject"]]]
    if not about:
        raise Rejected("signature")
    return about[-1]["predicate"]


def check(image: str, expected: Expected, token: str = "") -> Evidence:
    """Verify the signature, provenance, contents and scan of `NAME@sha256:...`."""
    if not expected.signers or not DIGEST.fullmatch(image.rpartition("@")[2]):
        raise Rejected("There is nothing to check this image against.")
    signer = _signer(expected, image, token)
    found = {}
    for kind, label in (("slsaprovenance1", "build record"), ("cyclonedx", "contents list"),
                        ("vuln", "vulnerability scan")):  # fmt: skip
        try:
            found[kind] = _statement(kind, signer, expected, image, token)
        except Rejected:
            raise Rejected(f"The image has no valid signed {label}.") from None
    try:
        return _read(found, expected, signer)
    except (KeyError, TypeError, ValueError, IndexError) as error:
        raise Rejected("The signed evidence is incomplete.") from error


def contents(image: str, expected: Expected, token: str = "") -> dict:
    """The signed list of what is inside the image."""
    return _statement("cyclonedx", expected.signers[0], expected, image, token)


def _signer(expected: Expected, image: str, token: str) -> str:
    """The allowed pipeline that signed this image for the expected commit."""
    for signer in expected.signers:
        try:
            _cosign(["verify"], signer, expected, image, token)
        except Rejected:
            continue
        return signer
    raise Rejected("The image has no valid signature from the platform's pipeline.")


def _read(found: dict, expected: Expected, signer: str) -> Evidence:
    build = found["slsaprovenance1"]["buildDefinition"]
    source = build["resolvedDependencies"][0]
    if source["digest"]["gitCommit"] != expected.commit or not source["uri"].endswith(
        f"/{expected.repository}"
    ):
        raise Rejected("The build record names a different commit or repository.")
    counts: Counter = Counter()
    scan = found["vuln"]
    for result in scan["scanner"]["result"]["Results"]:
        for item in result.get("Vulnerabilities") or []:
            counts[item["Severity"].lower()] += 1
            if item["Severity"] == "CRITICAL" and item.get("FixedVersion"):
                counts["fixable_critical"] += 1
    if counts["fixable_critical"]:
        raise Rejected("The image has critical vulnerabilities that already have a fix.")
    return Evidence(
        signer=signer,
        components=len(found["cyclonedx"]["components"]),
        vulnerabilities={k: counts[k] for k in ("critical", "high", "medium", "low", "unknown")},
        scanned_at=datetime.fromisoformat(scan["metadata"]["scanFinishedOn"]),
    )
