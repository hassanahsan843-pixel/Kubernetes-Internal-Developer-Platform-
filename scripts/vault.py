"""Set up, unlock and back up the cluster's Vault.

Usage: python scripts/vault.py setup | unlock | status | backup

  setup   prepares a new Vault, or brings an existing one in line with this file
  unlock  opens Vault after a restart
  status  says whether it is open
  backup  writes an encrypted copy to .kube/vault-DATE.snap

The unlock key is made by setup and kept in .kube/vault.json, which Git ignores. Without it,
everything in Vault is lost, so keep a second copy somewhere else. No administrator token is
kept: setup makes one from the unlock key and withdraws it when it is done.
"""

import json
import subprocess
import sys
from base64 import b64decode
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEYS = ROOT / ".kube/vault.json"
# A service reads what is stored under its own namespace, and nothing else.
SERVICES = """
path "services/data/{{identity.entity.aliases.ACCESSOR.metadata.service_account_namespace}}/*" {
  capabilities = ["read"]
}
"""
# The platform stores new versions. It has no way to read one.
PLATFORM = """
path "services/data/+/+" {
  capabilities = ["create", "update"]
}
"""


def vault(command, *, secret="", text="", check=True):
    """Run Vault's own program next to it. Secrets go in as input, where nobody can list them."""
    script = f"read -r VAULT_TOKEN; export VAULT_TOKEN; exec {command}"
    done = subprocess.run(
        ["kubectl", "--kubeconfig", str(ROOT / ".kube/idp.yaml"), "exec", "-i", "-n", "vault",
         "vault-0", "-c", "vault", "--", "sh", "-c", script],
        input=f"{secret}\n{text}".encode(), capture_output=True, timeout=60, check=False,
    )  # fmt: skip
    if check and done.returncode:
        sys.exit(f"{command.split(' -')[0]}: {done.stderr.decode()[-500:]}")
    return done.stdout


def status():
    # This program answers with exit code 2 when Vault is locked.
    text = vault("vault status -format=json", check=False)
    if not text:
        sys.exit("Vault does not run yet, or the cluster cannot be reached.")
    return json.loads(text)


def key():
    if not KEYS.exists():
        sys.exit(f"The unlock key is missing: {KEYS}. Without it Vault cannot be opened.")
    return json.loads(KEYS.read_text("utf-8"))["unlock_key"]


def unlock():
    if status()["sealed"]:
        vault("vault operator unseal -", text=key())
    print("Vault is open.")


def administrator():
    """A new administrator token, made with the unlock key."""
    vault("vault operator generate-root -cancel", check=False)
    begun = json.loads(vault("vault operator generate-root -init -format=json"))
    done = json.loads(vault(f"vault operator generate-root -format=json -nonce={begun['nonce']} -",
                            text=key()))  # fmt: skip
    encoded = done["encoded_token"]
    raw = b64decode(encoded + "=" * (-len(encoded) % 4))
    return bytes(a ^ b for a, b in zip(raw, begun["otp"].encode(), strict=True)).decode()


def setup():
    if not status()["initialized"]:
        if KEYS.exists():
            KEYS.replace(KEYS.with_name(f"vault-old-{datetime.now(UTC):%Y%m%d%H%M%S}.json"))
        made = json.loads(vault("vault operator init -format=json -key-shares=1 -key-threshold=1"))
        KEYS.write_text(json.dumps({"unlock_key": made["unseal_keys_b64"][0]}), "utf-8")
        KEYS.chmod(0o600)
        first = made["root_token"]
        unlock()
        vault("vault token revoke -self", secret=first)
    unlock()
    root = administrator()
    try:
        configure(root)
    finally:
        vault("vault token revoke -self", secret=root)
    print(f"Vault is ready. Keep a second copy of {KEYS} away from this computer.")


def configure(root):
    def run(command, text="", **options):
        return vault(command, secret=root, text=text, **options)

    # What was asked by whom, with every value hidden. It goes to the ordinary logs.
    if "stdout/" not in json.loads(run("vault audit list -format=json", check=False) or b"{}"):
        run("vault audit enable -path=stdout file file_path=stdout")
    if "services/" not in json.loads(run("vault secrets list -format=json")):
        run("vault secrets enable -path=services -version=2 kv")
    run("vault write services/config max_versions=50")
    if "kubernetes/" not in json.loads(run("vault auth list -format=json")):
        run("vault auth enable kubernetes")
    run("vault write auth/kubernetes/config kubernetes_host=https://kubernetes.default.svc")
    accessor = json.loads(run("vault auth list -format=json"))["kubernetes/"]["accessor"]
    run("vault policy write services -", SERVICES.replace("ACCESSOR", accessor))
    run("vault policy write platform -", PLATFORM)
    run("vault write auth/kubernetes/role/services bound_service_account_names=secrets "
        "bound_service_account_namespaces='*' policies=services ttl=10m")  # fmt: skip
    run("vault write auth/kubernetes/role/platform bound_service_account_names=platform-reader "
        "bound_service_account_namespaces=idp-system policies=platform ttl=5m")  # fmt: skip


def backup():
    unlock()
    root = administrator()
    try:
        copy = vault("sh -c 'vault operator raft snapshot save /tmp/copy >&2 && cat /tmp/copy; "
                     "rm -f /tmp/copy'", secret=root)  # fmt: skip
    finally:
        vault("vault token revoke -self", secret=root)
    file = KEYS.with_name(f"vault-{datetime.now(UTC):%Y%m%d%H%M%S}.snap")
    file.write_bytes(copy)
    print(f"Saved {file} ({len(copy)} bytes). It can only be opened with the unlock key.")


def show():
    seen = status()
    print("not set up" if not seen["initialized"] else "locked" if seen["sealed"] else "open")


if __name__ == "__main__":
    parts = {"setup": setup, "unlock": unlock, "status": show, "backup": backup}
    if len(sys.argv) != 2 or sys.argv[1] not in parts:
        sys.exit(__doc__)
    parts[sys.argv[1]]()
