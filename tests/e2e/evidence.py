"""Check the artifact verifier against real images in public registries.

Run inside the platform's worker, which has the verifier and Cosign:
  docker compose exec -T worker python - < tests/e2e/evidence.py
"""

import sys
from concurrent.futures import ThreadPoolExecutor

from app.pipelines import evidence

PLATFORM = "hassanahsan843-pixel/Kubernetes-Internal-Developer-Platform-"
NAME = "hassanahsan843-pixel/idp-sample-api"
SIGNER = f"https://github.com/{PLATFORM}/.github/workflows/service-ci.yml@refs/heads/main"
GOOD = "0a1c1b15de7d30ac8f2e4f83244f78ac4a1fbf6e"  # signed, with all evidence


def verdict(name, tag, signer, repository, commit):
    try:
        digest = evidence.find_digest(name, tag)
        expected = evidence.Expected((signer,), repository, commit)
        proof = evidence.check(f"ghcr.io/{name}@{digest}", expected)
    except evidence.Rejected as error:
        return "rejected", str(error)
    return "verified", f"{proof.components} components, {proof.vulnerabilities}"


def main():
    bare = sys.argv[1] if len(sys.argv) > 1 else ""
    good = (NAME, f"sha-{GOOD}", SIGNER, PLATFORM, GOOD)
    cases = {
        "our image": ("verified", good),
        "unsigned image": ("rejected", ("astral-sh/uv", "0.13.7", SIGNER, PLATFORM, GOOD)),
        "another commit": ("rejected", (*good[:4], "f" * 40)),
        "another repository": ("rejected", (*good[:3], "example/other", GOOD)),
        "another pipeline": ("rejected", (*good[:2], SIGNER + "x", *good[3:])),
        "no such image": ("rejected", (NAME, "sha-none", *good[2:])),
    }
    if bare:
        cases["signed without evidence"] = (
            "rejected", (NAME, f"sha-{bare}", SIGNER, PLATFORM, bare)
        )  # fmt: skip
    with ThreadPoolExecutor(2) as pool:
        results = pool.map(lambda case: verdict(*case[1]), cases.values())
    failed = False
    for (name, (expected, _)), (actual, why) in zip(cases.items(), results, strict=True):
        failed |= actual != expected
        print(f"{'ok  ' if actual == expected else 'FAIL'} {name}: {actual}. {why}")
    sys.exit(failed)


main()
