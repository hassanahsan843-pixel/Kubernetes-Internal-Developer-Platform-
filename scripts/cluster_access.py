"""Give the platform its two accounts in the idp cluster, without showing their tokens.

Usage: python scripts/cluster_access.py
The reader can only look. The runner can change the data namespaces and nothing else.
Run it again after creating the cluster anew, because the tokens are new too.
"""

import json
import subprocess
import sys
import time
from base64 import b64decode

from github_app import ENV, store

KUBE = ("kubectl", "--kubeconfig", str(ENV.parent / ".kube/idp.yaml"))


def token(name, namespace):
    command = [*KUBE, "get", "secret", name, "-n", namespace, "-o", "json"]
    for _ in range(60):  # the cluster fills in the token a moment later
        found = subprocess.run(command, check=False, capture_output=True, text=True)
        data = json.loads(found.stdout).get("data", {}) if found.returncode == 0 else {}
        if "token" in data:
            return data
        time.sleep(1)
    sys.exit(f"The cluster has no token for {name} in {namespace}.")


def main():
    if not ENV.exists():
        sys.exit("Run python scripts/dev_env.py first.")
    reader, runner = token("platform-reader", "idp-system"), token("runner", "idp-terraform")
    # Containers reach the cluster's port on this computer through Docker Desktop.
    store({
        "IDP_CLUSTER_URL": "https://host.docker.internal:26443",
        "IDP_CLUSTER_CA": reader["ca.crt"],
        "IDP_CLUSTER_TOKEN": b64decode(reader["token"]).decode(),
        "IDP_TERRAFORM_CLUSTER_TOKEN": b64decode(runner["token"]).decode(),
        "IDP_TERRAFORM_ENABLED": "true",
    })  # fmt: skip
    print("Saved in .env. Now run: docker compose up -d --wait")


if __name__ == "__main__":
    main()
