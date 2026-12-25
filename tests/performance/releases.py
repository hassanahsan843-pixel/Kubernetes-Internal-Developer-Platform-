"""N2: how many ordinary releases succeed, and how long they take.

Usage: python tests/performance/releases.py COUNT SERVICE_ID [SERVICE_ID ...]
Releases good versions of each service in dev and staging, all places at the same time. Nothing
is repeated and nothing is left out. The services must run in both.
"""

import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/e2e"))
from releases import Lane  # noqa: E402


class Place(Lane):
    """Releases with the settings it has. Only a harmless variable changes."""

    def settings(self, fault=""):
        values = self.expect(200, "GET", f"{self.base}/config")["current"]["values"]
        values["env"] = values.get("env", {}) | {"RUN": str(time.time_ns())}
        self.expect(201, "POST", f"{self.base}/config", {"values": values, "note": "N2"})


def work(place, count):
    found = []
    for _ in range(count):
        begin = time.monotonic()
        try:
            done = place.finish(place.start())
            state, reason = done["state"], done["reason"] or ""
        except RuntimeError as error:
            state, reason = "error", str(error)
        took = time.monotonic() - begin
        found.append((state, took))
        print(f"{time.strftime('%H:%M:%S')} {place.name} {place.environment} {state} "
              f"{took:.0f} s {reason}", flush=True)  # fmt: skip
    return found


def main():
    count, services = int(sys.argv[1]), sys.argv[2:]
    places = [Place(s, e, "") for s in services for e in ("dev", "staging")]
    each = -(-count // len(places))  # rounded up
    with ThreadPoolExecutor(len(places)) as pool:
        found = [r for part in pool.map(lambda p: work(p, each), places) for r in part]
    good = sorted(took for state, took in found if state == "succeeded")
    share = len(good) / len(found)
    print(
        json.dumps(
            {
                "releases": len(found),
                "succeeded": len(good),
                "share": round(share, 3),
                "median_seconds": round(statistics.median(good or [0])),
                "p95_seconds": round(good[int(0.95 * (len(good) - 1))] if good else 0),
            }
        )
    )
    print("PASS" if len(found) >= 40 and share >= 0.95 else "FAIL")
    sys.exit(not (len(found) >= 40 and share >= 0.95))


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    main()
