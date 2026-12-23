"""Let the idp cluster download the organization's private images.

Usage: python scripts/registry_access.py
Copies the read-only package key from .env to a file on each node that only the node's
own image downloader reads. No service, namespace or Git repository ever holds it.
Run it again after creating the cluster anew or replacing the key.
"""

import json
import re
import subprocess
import sys
from base64 import b64encode

from github_app import ENV


def main():
    found = re.search(r"^IDP_REGISTRY_TOKEN=(\S+)$", ENV.read_text(encoding="ascii"), re.MULTILINE)
    if not found:
        sys.exit("Run python scripts/registry_token.py first.")
    login = b64encode(f"x-access-token:{found[1]}".encode()).decode()
    content = json.dumps({"auths": {"ghcr.io": {"auth": login}}})
    command = ["docker", "ps", "-q", "--filter", "label=io.x-k8s.kind.cluster=idp"]
    nodes = subprocess.run(command, check=True, capture_output=True, text=True).stdout.split()
    if not nodes:
        sys.exit("The idp cluster is not running.")
    file = "/var/lib/kubelet/config.json"
    for node in nodes:
        # Through standard input, because other processes can read arguments.
        shell = f"umask 077; cat > {file}.new && mv {file}.new {file} && systemctl restart kubelet"
        command = ["docker", "exec", "-i", node, "sh", "-ec", shell]
        subprocess.run(command, check=True, input=content, text=True)
    print(f"{len(nodes)} nodes can download private images.")


if __name__ == "__main__":
    main()
