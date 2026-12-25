"""N1: how fast the platform's API answers 50 people at once.

Usage: python tests/performance/api.py SERVICE_ID [SECONDS]
Needs the running platform. Only reads.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/e2e"))
from control_plane import Person  # noqa: E402

IMAGE = "grafana/k6:2.4.0"


def main():
    service, lasts = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "60"
    person = Person("sre")
    place = f"/services/{service}/environments/production"
    pages = [
        ["/me", "/applications", "/deployments"],
        ["/me", f"{place}/deployment", f"{place}/config"],
        ["/me", "/slos", "/analytics/dora"],
        ["/me", "/incidents?state=all"],
        ["/me", "/pipelines", "/templates"],
    ]
    for path in {p for page in pages for p in page}:
        status, _ = person.call("GET", path)
        if status != 200:
            sys.exit(f"{path} answers {status}")
    # The names alone are arguments. The session stays out of the list of processes.
    env = os.environ | {"PAGES": json.dumps(pages), "LASTS": f"{lasts}s", "MSYS_NO_PATHCONV": "1",
                        "COOKIE": "; ".join(f"{c.name}={c.value}" for c in person.jar)}  # fmt: skip
    folder = Path(__file__).parent
    done = subprocess.run(
        ["docker", "run", "--rm", "-e", "PAGES", "-e", "LASTS", "-e", "COOKIE", "-v",
         f"{folder}:/w:ro", IMAGE, "run", "--quiet", "/w/api.js"],
        env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )  # fmt: skip
    if not done.stdout.startswith("{"):
        sys.exit(done.stdout[-2000:] + done.stderr[-2000:])
    seen = json.loads(done.stdout)
    times = seen["http_req_duration"]["values"]
    print("requests", seen["http_reqs"]["values"]["count"],
          "failed", f"{seen['http_req_failed']['values']['rate']:.2%}")  # fmt: skip
    print("milliseconds", {k: round(v) for k, v in times.items()})
    print("PASS" if done.returncode == 0 else "FAIL")
    sys.exit(done.returncode)


if __name__ == "__main__":
    main()
