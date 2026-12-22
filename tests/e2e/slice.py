"""Release a service under steady traffic and report what clients saw.

Usage: python tests/e2e/slice.py --expect succeeded|rolled_back [--sha COMMIT]
Requires the idp cluster with `task bootstrap` applied.
"""

import argparse
import collections
import random
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXIT_CODES = {"succeeded": 0, "rolled_back": 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--expect", required=True, choices=EXIT_CODES)
    parser.add_argument("--sha")
    parser.add_argument("--override-block", metavar="REASON", help="release a blocked image")
    parser.add_argument("--rate", type=int, default=20, help="requests per second")
    args = parser.parse_args()
    start, stop, seen = time.monotonic(), threading.Event(), []

    def client():
        while not stop.is_set():
            sent = time.monotonic()
            url = f"http://127.0.0.1:28080/items/{random.randrange(10)}"
            request = urllib.request.Request(url, headers={"Host": "sample-api.idp.localhost"})
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    code, version = response.status, response.headers.get("X-App-Version", "?")
            except urllib.error.HTTPError as error:
                code, version = error.code, error.headers.get("X-App-Version", "?")
            except OSError as error:
                code, version = 0, type(error).__name__
            seen.append((sent - start, code, version[:7]))
            stop.wait(max(0, 4 / args.rate - (time.monotonic() - sent)))

    for _ in range(4):
        threading.Thread(target=client, daemon=True).start()
    command = [sys.executable, ROOT / "scripts/release.py", "--service", "sample-api"]
    command += ["--sha", args.sha] if args.sha else []
    command += ["--override-block", args.override_block] if args.override_block else []
    result = subprocess.run(command, check=False)
    time.sleep(5)
    stop.set()

    buckets = collections.defaultdict(collections.Counter)
    for at, code, version in list(seen):
        buckets[int(at // 15) * 15][f"{version}:{code}"] += 1
    print("\nResponses by version and status, per 15 s:")
    for second, counts in sorted(buckets.items()):
        print(f"  {second:4d}s  {dict(counts.most_common())}")
    failed = sum(code != 200 for _, code, _ in seen)
    print(f"requests={len(seen)} failed={failed} ({failed / max(1, len(seen)):.1%})")
    final = [code for at, code, _ in seen if at > seen[-1][0] - 5]
    recovered = len(final) >= args.rate and all(code == 200 for code in final)
    print(f"last 5 s: {len(final)} requests, {'all succeeded' if recovered else 'NOT healthy'}")
    passed = result.returncode == EXIT_CODES[args.expect] and recovered
    print(f"{'PASS' if passed else 'FAIL'}: expected {args.expect}, exit {result.returncode}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
