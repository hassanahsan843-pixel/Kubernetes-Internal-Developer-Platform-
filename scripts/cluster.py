"""Create, change or delete the idp cluster with Terraform.

Usage: python scripts/cluster.py up|plan|down [--with-data]
  up    makes everything as the code describes, from nothing if need be
  plan  shows what "up" would change
  down  deletes the idp cluster and nothing else. If it holds requested databases or
        storage, that needs --with-data, because their content cannot be made again.

Terraform's state is in the control plane's PostgreSQL, which runs outside the cluster.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KUBE = ("kubectl", "--kubeconfig", str(ROOT / ".kube/idp.yaml"))
IMAGE = "idp-terraform:local"
STATES = {"idp_layers": ("terraform_layers", "IDP_TERRAFORM_LAYERS_PASSWORD"),
          "idp_requests": ("terraform_requests", "IDP_TERRAFORM_REQUESTS_PASSWORD")}  # fmt: skip


def run(*command, **options):
    return subprocess.run(command, check=True, cwd=ROOT, text=True, **options)


def setting(name):
    text = (ROOT / ".env").read_text(encoding="ascii")
    found = re.search(rf"^{name}=(\S+)$", text, re.MULTILINE)
    if not found:
        sys.exit(f"{name} is missing. Run python scripts/dev_env.py first.")
    return found[1]


def states():
    """One database and login for the cluster's own state, another for requested resources.

    The first holds administrator access to the cluster, so the runner must not read it.
    """
    sql = []
    for role, (database, password) in STATES.items():
        sql.append(f"""
SELECT 'CREATE ROLE {role} LOGIN' WHERE NOT EXISTS (
  SELECT FROM pg_roles WHERE rolname = '{role}') \\gexec
ALTER ROLE {role} PASSWORD '{setting(password)}';
SELECT 'CREATE DATABASE {database} OWNER {role}' WHERE NOT EXISTS (
  SELECT FROM pg_database WHERE datname = '{database}') \\gexec
REVOKE CONNECT ON DATABASE {database} FROM PUBLIC;""")
    run("docker", "compose", "up", "-d", "--wait", "postgres")
    run("docker", "compose", "exec", "-T", "postgres", "psql", "-qU", "postgres", "-v",
        "ON_ERROR_STOP=1", input="\n".join(sql), stdout=subprocess.DEVNULL)  # fmt: skip


def terraform(layer, *command, network="bridge", **options):
    database, password = STATES["idp_layers"]
    address = f"host.docker.internal:25432/{database}?sslmode=disable"
    secret = os.environ | {"PG_CONN_STR": f"postgres://idp_layers:{setting(password)}@{address}"}
    volumes = (f"{ROOT.as_posix()}:/work", "idp-terraform:/data",
               "//var/run/docker.sock:/var/run/docker.sock")  # fmt: skip
    return run(
        "docker", "run", "--rm", "--network", network, "--dns", "1.1.1.1",
        "--add-host", "host.docker.internal:host-gateway", *(f"-v={v}" for v in volumes),
        "-w", f"/work/infrastructure/terraform/live/{layer}", "-e", "PG_CONN_STR",
        "-e", f"TF_DATA_DIR=/data/{layer}", "-e", "TF_IN_AUTOMATION=1", IMAGE, *command,
        env=secret, **options,
    )  # fmt: skip


def prepare():
    run("docker", "build", "-q", "-t", IMAGE, "infrastructure/terraform",
        stdout=subprocess.DEVNULL)  # fmt: skip
    states()
    terraform("cluster", "init", "-input=false", stdout=subprocess.DEVNULL)


def access_files():
    text = terraform("cluster", "output", "-raw", "kubeconfig", stdout=subprocess.PIPE).stdout
    folder = ROOT / ".kube"
    folder.mkdir(exist_ok=True)
    (folder / "idp.yaml").write_text(text, encoding="ascii", newline="\n")
    inside = re.sub(r"https://127\.0\.0\.1:\d+", "https://idp-control-plane:6443", text)
    (folder / "idp-internal.yaml").write_text(inside, encoding="ascii", newline="\n")


def open_vault():
    """Set Vault up as soon as it runs. Returns whether it is open."""
    found = subprocess.run([*KUBE, "get", "pod", "vault-0", "-n", "vault", "-o",
                            "jsonpath={.status.containerStatuses[0].ready}"],
                           capture_output=True, text=True, check=False)  # fmt: skip
    if found.stdout != "true":
        return False
    command = [sys.executable, "scripts/vault.py", "setup"]
    return subprocess.run(command, cwd=ROOT, check=False).returncode == 0


def healthy(minutes=25):
    """Wait until Argo CD reports that everything it installs is in place and works."""
    until, last, opened = time.monotonic() + minutes * 60, None, False
    while time.monotonic() < until:
        opened = opened or open_vault()
        found = subprocess.run([*KUBE, "get", "applications", "-n", "argocd", "-o", "json"],
                               capture_output=True, text=True, check=False)  # fmt: skip
        waiting = ["everything"]
        if found.returncode == 0 and (items := json.loads(found.stdout)["items"]):
            waiting = [a["metadata"]["name"] for a in items
                       if a.get("status", {}).get("sync", {}).get("status") != "Synced"
                       or a["status"].get("health", {}).get("status") != "Healthy"]  # fmt: skip
            names = {a["metadata"]["name"] for a in items}
            if not waiting and {"delivery", "root"} <= names:
                return
        if waiting != last:
            print(f"{time.strftime('%H:%M:%S')} waiting for {', '.join(waiting)}", flush=True)
            last = waiting
        time.sleep(5)
    sys.exit("The cluster did not become healthy in time.")


def up():
    start = time.monotonic()
    prepare()
    terraform("cluster", "apply", "-input=false", "-auto-approve")
    access_files()
    run(sys.executable, "scripts/registry_access.py")
    terraform("bootstrap", "init", "-input=false", stdout=subprocess.DEVNULL, network="kind")
    terraform("bootstrap", "apply", "-input=false", "-auto-approve", network="kind")
    healthy()
    run(sys.executable, "scripts/cluster_access.py")
    run("docker", "compose", "up", "-d", "--build", "--wait")
    print(f"The cluster is ready after {(time.monotonic() - start) / 60:.0f} minutes.")


def plan():
    prepare()
    terraform("cluster", "plan", "-input=false")
    terraform("bootstrap", "init", "-input=false", stdout=subprocess.DEVNULL, network="kind")
    terraform("bootstrap", "plan", "-input=false", network="kind")


def requested():
    """Names of requested databases and storage that exist in the cluster."""
    sql = """SELECT CASE WHEN to_regclass('infrastructure_resources') IS NULL THEN ''
      ELSE query_to_xml($$SELECT name, module FROM infrastructure_resources
        WHERE status NOT IN ('requested', 'cancelled', 'deleted')$$, true, true, '')::text END"""
    done = run("docker", "compose", "exec", "-T", "postgres", "psql", "-U", "postgres", "idp",
               "-Atc", sql, stdout=subprocess.PIPE)  # fmt: skip
    return re.findall(r"<name>(.+?)</name>", done.stdout)


def down():
    prepare()
    if (names := requested()) and "--with-data" not in sys.argv:
        sys.exit(f"This would delete the content of {', '.join(names)} for good. "
                 "Add --with-data if that is what you want.")  # fmt: skip
    terraform("cluster", "destroy", "-input=false", "-auto-approve")
    # What the second layer describes went with the cluster, so forget it too.
    sql = "DROP SCHEMA IF EXISTS bootstrap CASCADE"
    run("docker", "compose", "exec", "-T", "postgres", "psql", "-qU", "postgres", "-d",
        "terraform_layers", "-c", sql)  # fmt: skip


if __name__ == "__main__":
    actions = {"up": up, "plan": plan, "down": down}
    if (
        sys.argv[1:2] == []
        or sys.argv[1] not in actions
        or sys.argv[2:] not in ([], ["--with-data"])
    ):
        sys.exit(__doc__)
    actions[sys.argv[1]]()
