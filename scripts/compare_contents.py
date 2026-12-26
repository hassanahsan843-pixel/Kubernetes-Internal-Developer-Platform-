"""Show how the contents of an image changed since the release before.

Usage: python scripts/compare_contents.py BEFORE.json AFTER.json   (CycloneDX lists)
"""

import json
import sys
from collections import defaultdict
from pathlib import Path


def read(file):
    found = defaultdict(set)
    for item in json.loads(Path(file).read_text("utf-8")).get("components", []):
        if item.get("version"):
            kind = item.get("purl", "").removeprefix("pkg:").partition("/")[0]
            found[f"{item['name']} ({kind or item['type']})"].add(item["version"])
    return found


def compare(before, after):
    rows = []
    for name in sorted(before.keys() | after.keys()):
        old, new = (", ".join(sorted(side.get(name, ()))) for side in (before, after))
        if old != new:
            rows.append(f"| {name} | {old or '–'} | {new or '–'} |")
    return rows


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    rows = compare(read(sys.argv[1]), read(sys.argv[2]))
    print("\n".join(["| Package | Before | Now |", "|---|---|---|", *rows])
          if rows else "The contents did not change.")  # fmt: skip
