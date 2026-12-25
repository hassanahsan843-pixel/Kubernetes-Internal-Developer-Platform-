"""The brief's twelve steps, from signing in to the incident, in a real browser.

Usage: python tests/browser/scenario.py
Needs the running platform with a cluster and GitHub. It creates one public repository named
idp-e2e-api-..., and runs it in all environments. Pictures of a failure are in .tmp/browser.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/e2e"))
from control_plane import password  # noqa: E402

VERSION = "1.66.1"


def main():
    out = ROOT / ".tmp/browser"
    out.mkdir(parents=True, exist_ok=True)
    script = (f"mkdir -p /run/w && cd /run/w && npm i --silent --no-save playwright@{VERSION} "
              "&& cp /src/scenario.js . && exec node scenario.js")  # fmt: skip
    command = ["docker", "run", "--rm", "--dns", "1.1.1.1", "-e", "PW", "-v", f"{out}:/out",
               "--add-host", "host.docker.internal:host-gateway",
               "-v", f"{Path(__file__).parent}:/src:ro",
               f"mcr.microsoft.com/playwright:v{VERSION}-noble", "sh", "-c", script]  # fmt: skip
    sys.exit(subprocess.run(command, env=os.environ | {"PW": password()}, check=False).returncode)


if __name__ == "__main__":
    main()
