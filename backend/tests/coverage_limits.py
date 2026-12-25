"""Fails when too little of the code is tested: 85% in all, 95% where a mistake is dangerous."""

import json
import sys

STRICT = ("app/auth/", "app/deployments/", "app/core/permissions.py", "app/security/")

files = json.load(open(sys.argv[1]))["files"]  # noqa: SIM115


def share(prefixes):
    found = [f["summary"] for name, f in files.items() if name.startswith(prefixes)]
    lines = sum(s["num_statements"] for s in found)
    return 100 * sum(s["covered_lines"] for s in found) / lines if lines else 0


wrong = False
for prefixes, least in [(("app/",), 85), *(((name,), 95) for name in STRICT)]:
    now = share(prefixes)
    wrong |= now < least
    print(f"{'ok  ' if now >= least else 'FAIL'} {prefixes[0]:24} {now:5.1f}% of {least}%")
for name, file in sorted(files.items()):
    if name.startswith(STRICT) and file["summary"]["percent_covered"] < 95:
        print(f"     {name}: lines {file['missing_lines']}")
sys.exit(wrong)
