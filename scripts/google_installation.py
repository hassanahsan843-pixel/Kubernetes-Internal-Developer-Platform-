"""Write what Terraform made into infrastructure/google/NAME/installation, for Git.

Usage: terraform output -json installation > FILE
       python scripts/google_installation.py NAME BACKEND PORTAL < FILE
BACKEND and PORTAL are the platform's images with their digests, from the summary of the pipeline.
What people chose in the file stays.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fill(text, values):
    for name, value in values.items():
        if not re.fullmatch(r"[A-Za-z0-9.:/@*_-]+", value):
            raise ValueError(f"{name} has an unexpected value")
        # The value has no backslash, so it is safe as a replacement.
        line = f"  {name}: {json.dumps(value)}"
        text, times = re.subn(rf"^  {name}: .*$", line, text, flags=re.MULTILINE)
        if times != 1:
            raise ValueError(f"the file has no single line for {name}")
    return text


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    file = ROOT / "infrastructure/google" / sys.argv[1] / "installation/installation.yaml"
    values = json.load(sys.stdin) | {"backendImage": sys.argv[2], "portalImage": sys.argv[3]}
    file.write_text(fill(file.read_text("utf-8"), values), "utf-8", newline="\n")
    print(f"Written: {file.relative_to(ROOT)}. Check it, then open a pull request.")


if __name__ == "__main__":
    main()
