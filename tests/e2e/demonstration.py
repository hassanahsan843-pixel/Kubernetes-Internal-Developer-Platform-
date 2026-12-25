"""The brief's six showcases in one sitting.

Usage: python tests/e2e/demonstration.py DEMO_SERVICE_ID SERVICE_ID OWNER/REPOSITORY

The demo service contains the FAULT switch. The other one, with its repository, gets a commit.
Both must run in dev, staging and production. What each part prints is kept in
.tmp/demonstration, and the end of it is shown here.
"""

import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / ".tmp/demonstration"
results = {}


def show(title, script, *arguments):
    begin = time.monotonic()
    file = OUTPUT / f"{script}-{arguments[-1].split('/')[-1]}.log"
    with file.open("w", encoding="utf-8") as out:
        command = [sys.executable, "-u", f"tests/e2e/{script}.py", *arguments]
        done = subprocess.run(command, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, check=False)
    results[title] = done.returncode == 0
    word = "PASS" if results[title] else "FAIL"
    print(f"{word} {title}, {time.monotonic() - begin:.0f} s, see {file.name}", flush=True)


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    demo, service, repository = sys.argv[1:]
    OUTPUT.mkdir(parents=True, exist_ok=True)
    # The lanes use different environments, so they do not disturb each other.
    lanes = [
        [("From a commit to production, with a live canary", "commit", service, repository)],
        [("Rollback by itself, and from the peak to the log line", "observability", demo, "spike"),
         ("Infrastructure that another person approves", "infrastructure", demo)],
        [("Error budget, incident and recovery", "reliability", demo, "errors")],
    ]  # fmt: skip
    threads = [threading.Thread(target=lambda lane=lane: [show(*part) for part in lane])
               for lane in lanes]  # fmt: skip
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    good = len(results) == sum(map(len, lanes)) and all(results.values())
    print("PASS" if good else "FAIL")
    sys.exit(not good)


if __name__ == "__main__":
    main()
