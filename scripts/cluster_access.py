"""Give the platform read-only access to the idp cluster.

Usage: python scripts/cluster_access.py
Creates the reader account and stores its token in .env without showing it.
"""

import json
import subprocess
import sys
import time
from base64 import b64decode

from github_app import ENV, store

ROOT = ENV.parent
KUBE = ("kubectl", "--kubeconfig", str(ROOT / ".kube/idp.yaml"))


def main():
    if not ENV.exists():
        sys.exit("Run python scripts/dev_env.py first.")
    manifest = ROOT / "infrastructure/bootstrap/platform-reader.yaml"
    subprocess.run([*KUBE, "apply", "-f", str(manifest)], check=True)
    command = [*KUBE, "get", "secret", "platform-reader", "-n", "idp-system", "-o", "json"]
    for _ in range(20):  # the cluster fills in the token a moment later
        found = subprocess.run(command, check=True, capture_output=True, text=True).stdout
        data = json.loads(found).get("data", {})
        if "token" in data:
            break
        time.sleep(0.5)
    else:
        sys.exit("The cluster did not create a token.")
    # Containers reach the cluster's port on this computer through Docker Desktop.
    store({
        "IDP_CLUSTER_URL": "https://host.docker.internal:26443",
        "IDP_CLUSTER_CA": data["ca.crt"],
        "IDP_CLUSTER_TOKEN": b64decode(data["token"]).decode(),
    })  # fmt: skip
    print("Saved in .env. Now run: docker compose up -d --wait")


if __name__ == "__main__":
    main()
