"""Build a service twice without any cache and compare every file (N10).

Usage: python scripts/check_rebuild.py services/sample-api
"""

import hashlib
import subprocess
import sys
import tarfile
import uuid
from concurrent.futures import ThreadPoolExecutor


def build(folder):
    """Return {path: (type, mode, owner, link, content hash)} for a fresh build."""
    name = f"rebuild-{uuid.uuid4().hex[:8]}"
    command = ["docker", "build", "-q", "--no-cache", "-t", name, folder]
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
    container = subprocess.run(
        ["docker", "create", name], check=True, capture_output=True, text=True
    ).stdout.strip()
    files = {}
    try:
        with subprocess.Popen(["docker", "export", container], stdout=subprocess.PIPE) as export:
            with tarfile.open(fileobj=export.stdout, mode="r|") as tar:
                for entry in tar:
                    content = tar.extractfile(entry).read() if entry.isreg() else b""
                    digest = hashlib.sha256(content).hexdigest()
                    facts = (entry.type, entry.mode, entry.uid, entry.linkname, digest)
                    files[entry.name] = facts
    finally:
        subprocess.run(["docker", "rm", container], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["docker", "rmi", name], check=True, stdout=subprocess.DEVNULL)
    return files


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(build, [sys.argv[1]] * 2)
    different = sorted(p for p in first | second if first.get(p) != second.get(p))
    print(f"{len(first)} files, {len(different)} different")
    for path in different[:20]:
        print(f"  {path}")
    if not first or different:
        sys.exit("FAIL: a rebuild gives a different image")
    print("PASS: a rebuild gives the same files")


if __name__ == "__main__":
    main()
