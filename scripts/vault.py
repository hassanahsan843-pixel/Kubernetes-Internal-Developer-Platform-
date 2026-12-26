"""Set up, unlock and back up the cluster's Vault.

Usage: python scripts/vault.py setup | keys | unlock | status | rotate | backup | restore FILE

  setup   prepares a new Vault, or brings an existing one in line with this file
  keys    copies the platform's own keys from .env into Vault, also after replacing one
  unlock  opens Vault after a restart
  status  says whether it is open
  rotate  replaces the unlock key and the key that the content is encrypted with
  backup  writes an encrypted copy to .kube/vault-DATE.snap
  restore replaces everything in Vault by such a copy, also in a new cluster

The unlock key is made by setup and kept in .kube/vault.json, which Git ignores. Without it,
everything in Vault is lost, so keep a second copy somewhere else. No administrator token is
kept: setup makes one from the unlock key and withdraws it when it is done.

Where a cloud's key service unlocks Vault (infrastructure/bootstrap/vault-cloud.yaml), nobody has
to do it by hand. The key in .kube/vault.json is then a recovery key: it still makes an
administrator, but it cannot open Vault.
"""

import json
import os
import re
import subprocess
import sys
import time
from base64 import b64decode, b64encode
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# An installation elsewhere has its own folder: IDP_INSTALLATION=production means .kube/production.
PLACES = {"": ".kube"} | {n: f".kube/{n}" for n in ("development", "staging", "production")}
KUBE = ROOT / PLACES[os.environ.get("IDP_INSTALLATION", "")]
KEYS = KUBE / "vault.json"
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
# The platform's own keys, in a place that PLATFORM does not reach.
OWN = SERVICES.replace("services/", "platform/", 1)
# A copy of everything, still locked. In a cloud a job makes one every six hours.
COPIES = """
path "sys/storage/raft/snapshot" {
  capabilities = ["read"]
}
"""


def vault(command, *, secret="", text="", check=True):
    """Run Vault's own program next to it. Secrets go in as input, where nobody can list them."""
    script = f"read -r VAULT_TOKEN; export VAULT_TOKEN; exec {command}"
    done = subprocess.run(
        ["kubectl", "--kubeconfig", str(KUBE / "idp.yaml"), "exec", "-i", "-n", "vault",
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


def keep(value):
    if KEYS.exists():
        KEYS.replace(KEYS.with_name(f"vault-old-{datetime.now(UTC):%Y%m%d%H%M%S}.json"))
    KEYS.write_text(json.dumps({"unlock_key": value}), "utf-8")
    KEYS.chmod(0o600)


def by_itself():
    """Whether a key service unlocks this Vault."""
    return status()["type"] != "shamir"


def unlock():
    if status()["sealed"]:
        if by_itself():
            sys.exit("Vault cannot reach its key service. Its log says why. No key of yours helps.")
        vault("vault write sys/unseal key=-", text=key())
    print("Vault is open.")


def allow(making, what="generate-root"):
    """Whether an administrator token can be made with the unlock key. Vault forbids it, because
    strangers could disturb it (CVE-2026-5807). It is only allowed while this program needs it.
    The file is a copy inside the pod, so a restart forbids it too."""
    file = "/tmp/storageconfig.hcl"
    line = r"enable_unauthenticated_access = [\"" + what + r"\"]"
    change = f'printf "\\n%s\\n" "{line}" >> {file}' if making else f"sed -i /^enable_un/d {file}"
    vault(f"sh -c '{change}; kill -HUP $(pidof vault)'")
    time.sleep(2)


def administrator():
    """A new administrator token, made with the unlock key."""
    allow(True)
    try:
        return make()
    finally:
        allow(False)


def make():
    vault("vault operator generate-root -cancel", check=False)
    begun = json.loads(vault("vault operator generate-root -init -format=json"))
    done = json.loads(vault(f"vault operator generate-root -format=json -nonce={begun['nonce']} -",
                            text=key()))  # fmt: skip
    encoded = done["encoded_token"]
    raw = b64decode(encoded + "=" * (-len(encoded) % 4))
    return bytes(a ^ b for a, b in zip(raw, begun["otp"].encode(), strict=True)).decode()


def setup():
    if not status()["initialized"]:
        kind = "recovery" if by_itself() else "key"
        made = json.loads(vault(f"vault operator init -format=json -{kind}-shares=1 "
                                f"-{kind}-threshold=1"))  # fmt: skip
        keep((made["recovery_keys_b64"] if kind == "recovery" else made["unseal_keys_b64"])[0])
        first = made["root_token"]
        for _ in range(20):  # the key service needs a moment
            if not (kind == "recovery" and status()["sealed"]):
                break
            time.sleep(1)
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
    if "platform/" not in json.loads(run("vault secrets list -format=json")):
        run("vault secrets enable -path=platform -version=2 kv")
    if "kubernetes/" not in json.loads(run("vault auth list -format=json")):
        run("vault auth enable kubernetes")
    run("vault write auth/kubernetes/config kubernetes_host=https://kubernetes.default.svc")
    accessor = json.loads(run("vault auth list -format=json"))["kubernetes/"]["accessor"]
    run("vault policy write services -", SERVICES.replace("ACCESSOR", accessor))
    run("vault policy write platform -", PLATFORM)
    run("vault policy write platform-keys -", OWN.replace("ACCESSOR", accessor))
    run("vault write auth/kubernetes/role/platform-keys bound_service_account_names=secrets "
        "bound_service_account_namespaces=kyverno,idp-platform,idp-trial "
        "policies=platform-keys ttl=10m")  # fmt: skip
    run("vault write auth/kubernetes/role/services bound_service_account_names=secrets "
        "bound_service_account_namespaces='*' policies=services ttl=10m")  # fmt: skip
    run("vault policy write copies -", COPIES)
    run("vault write auth/kubernetes/role/backup bound_service_account_names=vault-backup "
        "bound_service_account_namespaces=vault policies=copies ttl=10m")  # fmt: skip
    run("vault write auth/kubernetes/role/platform bound_service_account_names=platform-reader "
        "bound_service_account_namespaces=idp-system policies=platform ttl=5m")  # fmt: skip


def store(entries):
    """Write the platform's own keys: {"namespace/name": {key: value}}."""
    root = administrator()
    try:
        for path, values in entries.items():
            vault(f"vault kv put -mount=platform {path} -", secret=root, text=json.dumps(values))
    finally:
        vault("vault token revoke -self", secret=root)


def own_keys():
    text = (ROOT / ".env").read_text("utf-8")
    found = dict(re.findall(r"^(IDP_(?:GITHUB|REGISTRY)_\w+)=(.+)$", text, re.MULTILINE))
    missing = {"IDP_GITHUB_APP_PRIVATE_KEY", "IDP_REGISTRY_TOKEN"} - found.keys()
    if missing:
        sys.exit(f"Not in .env: {', '.join(sorted(missing))}")
    return {k: v.strip('"').replace("\\n", "\n") for k, v in found.items()}


def reader():
    """The account with which the platform looks at its own cluster."""
    command = ["kubectl", "--kubeconfig", str(KUBE / "idp.yaml"), "get", "secret",
               "platform-reader", "-n", "idp-system", "-o", "jsonpath={.data}"]  # fmt: skip
    # No shell, and the only part that varies is one of the four paths in PLACES.
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args  # noqa: E501
    reply = subprocess.run(command, check=True, capture_output=True)
    data = json.loads(reply.stdout)
    return {
        "IDP_CLUSTER_CA": data["ca.crt"],
        "IDP_CLUSTER_TOKEN": b64decode(data["token"]).decode(),
    }


def keys():
    found = own_keys()
    if "IDP_INSTALLATION" in os.environ:  # there the platform runs inside and reads this too
        found |= reader()
    login = b64encode(f"x-access-token:{found['IDP_REGISTRY_TOKEN']}".encode()).decode()
    store({"kyverno/registry": {"login": json.dumps({"auths": {"ghcr.io": {"auth": login}}})},
           "idp-platform/settings": found})  # fmt: skip
    print(f"Copied into Vault: {', '.join(sorted(found))}")


def rotate():
    unlock()
    root = administrator()
    try:
        vault("vault operator rotate", secret=root)
    finally:
        vault("vault token revoke -self", secret=root)
    target = "-target=recovery " if by_itself() else ""
    allow(True, "rekey")
    try:
        vault(f"vault operator rekey {target}-cancel", check=False)
        begun = json.loads(vault(f"vault operator rekey {target}-init -format=json -key-shares=1 "
                                 "-key-threshold=1 -verify"))  # fmt: skip
        made = json.loads(vault(f"vault operator rekey {target}-format=json "
                                f"-nonce={begun['nonce']} -", text=key()))  # fmt: skip
        new = (made.get("keys_base64") or made["keys_b64"])[0]
        # Saved before Vault believes in it. A crash here leaves both keys on the disk.
        old = key()
        KEYS.with_name("vault-new.json").write_text(json.dumps({"unlock_key": new}), "utf-8")
        vault(f"vault operator rekey {target}-verify -format=json "
              f"-nonce={made['verification_nonce']} -", text=new)  # fmt: skip
    finally:
        allow(False, "rekey")
    assert old != new
    keep(new)
    KEYS.with_name("vault-new.json").unlink()
    print(f"Done. The new key is in {KEYS}. Older copies of Vault still need the one before, "
          "which is beside it. Send both away with: python scripts/database.py kit")  # fmt: skip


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


def restore(name):
    copy = Path(name).read_bytes()
    setup()
    root = administrator()
    # A copy from another cluster is locked with that cluster's key, so Vault has to be told that
    # the difference is meant. After this the present administrator token no longer exists.
    vault(
        "sh -c 'base64 -d > /tmp/copy && vault operator raft snapshot restore -force /tmp/copy; "
        "code=$?; rm -f /tmp/copy; exit $code'",
        secret=root,
        text=b64encode(copy).decode(),
    )
    for held in [KEYS, *sorted(KEYS.parent.glob("vault-old-*.json"), reverse=True)]:
        text = held.read_text("utf-8")
        for _ in range(20):  # it needs a moment until it is locked
            if status()["sealed"]:
                break
            time.sleep(1)
        vault("vault write sys/unseal key=-", text=json.loads(text)["unlock_key"], check=False)
        if not status()["sealed"]:
            if held != KEYS:
                KEYS.replace(KEYS.with_name(f"vault-old-{datetime.now(UTC):%Y%m%d%H%M%S}.json"))
                KEYS.write_text(text, "utf-8")
                KEYS.chmod(0o600)
            time.sleep(3)
            setup()  # a new cluster has a new address for its accounts
            return
    sys.exit("No key in .kube opens this copy. Put its key into .kube/vault-old-1.json, "
             "and run unlock.")  # fmt: skip


def show():
    seen = status()
    print("not set up" if not seen["initialized"] else "locked" if seen["sealed"] else "open")


if __name__ == "__main__":
    parts = {"setup": setup, "keys": keys, "unlock": unlock, "status": show, "rotate": rotate,
             "backup": backup}  # fmt: skip
    if len(sys.argv) == 3 and sys.argv[1] == "restore":
        restore(sys.argv[2])
    elif len(sys.argv) == 2 and sys.argv[1] in parts:
        parts[sys.argv[1]]()
    else:
        sys.exit(__doc__)
