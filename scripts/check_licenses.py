"""Refuse a package whose license this project did not agree to.

Usage: python scripts/check_licenses.py IMAGE

Reads the Python packages inside the backend image and the portal's package-lock.json. Packages of
the operating system are not judged: every Linux image has GPL ones, and nothing is linked to them.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

ALLOWED = re.compile(
    r"\b(MIT|MIT-0|MIT-CMU|BSD|0BSD|BSD-[23]-Clause|Apache|Apache-2\.0|ISC|PSF-2\.0|Python-2\.0"
    r"|Python Software Foundation|MPL-2\.0|Mozilla Public License 2\.0|Unlicense|CC0-1\.0"
    r"|CC-BY-4\.0|BlueOak-1\.0\.0|Zlib|HPND)\b",
    re.IGNORECASE,
)
STRICT = re.compile(r"GPL|SSPL|proprietary", re.IGNORECASE)
# psycopg is LGPL: free to use as long as it stays unchanged. jinja2-ansible-filters is GPL and
# comes with Copier. That is fine while this repository is public. Before the images are ever given away
# without their source, Copier has to run as a program of its own.
AGREED = {"psycopg", "psycopg-binary", "psycopg-pool", "jinja2-ansible-filters"}
READ = """
import importlib.metadata as m, json
print(json.dumps({d.metadata["Name"]: [d.metadata.get("License-Expression") or "",
    *[c.split("::")[-1] for c in d.metadata.get_all("Classifier") or [] if c.startswith("License")],
    (d.metadata.get("License") or "")[:60]] for d in m.distributions()}))
"""


def python(image):
    done = subprocess.run(["docker", "run", "--rm", "--network", "none", image, "python", "-c",
                           READ], capture_output=True, text=True, check=True)  # fmt: skip
    return {
        name: " / ".join(filter(None, found)) for name, found in json.loads(done.stdout).items()
    }


def portal():
    lock = Path(__file__).resolve().parents[1] / "frontend/package-lock.json"
    packages = json.loads(lock.read_text("utf-8"))["packages"]
    return {path.rpartition("node_modules/")[2]: str(item.get("license", ""))
            for path, item in packages.items() if path}  # fmt: skip


def fine(said):
    """A choice counts when one side is allowed. Without a choice, every part has to be."""
    return any(ALLOWED.search(part) and not STRICT.search(part) for part in said.split(" OR "))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    found = python(sys.argv[1]) | portal()
    wrong = {n: said for n, said in found.items() if n not in AGREED and not fine(said)}
    for name, said in sorted(wrong.items()):
        print(f"{name}: {said or 'names no license'}")
    print(f"{'FAIL' if wrong else 'PASS'} licenses of {len(found)} packages")
    sys.exit(bool(wrong))
