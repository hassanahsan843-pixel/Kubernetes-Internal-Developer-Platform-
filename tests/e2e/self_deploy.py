"""Install the platform's own chart with the published images, upgrade it, and break it.

Usage: python tests/e2e/self_deploy.py COMMIT
COMMIT is a commit on main whose images were published. Everything runs in two temporary
namespaces with a throwaway database and generated values. Every key comes from Vault, also the
two real ones that "python scripts/vault.py keys" has put there. The trial has no services, so
the only thing it does with them is to ask GitHub who it is.
"""

import base64
import json
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import vault  # noqa: E402

OWNER, SPACE, STORE = "hassanahsan843-pixel", "idp-trial", "idp-trial-store"
HOST = "idp-trial.idp.localhost"
HELM = "alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
POSTGRES = re.search(r"image: (postgres:\S+)", (ROOT / "compose.yaml").read_text("utf-8"))[1]
passed = []


def run(*command, given=None, check=True, timeout=150):
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False,
                          cwd=ROOT, input=given, timeout=timeout)  # fmt: skip
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(command[:4])}: {done.stderr[-600:]}")
    return done


def kube(*command, **options):
    return run("kubectl", "--kubeconfig", ".kube/idp.yaml", *command, **options)


def helm(*command, **options):
    place = ("-v", f"{ROOT}:/work:ro", "-w", "/work", "-e", "KUBECONFIG=.kube/idp-internal.yaml")
    return run("docker", "run", "--rm", "--network", "kind", *place, HELM, *command, **options)


def note(name, good, detail=""):
    passed.append(bool(good))
    print(f"{'ok  ' if good else 'FAIL'} {name} {detail}", flush=True)


def ask(path):
    request = urllib.request.Request(f"http://127.0.0.1:28080{path}", headers={"Host": HOST})
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()
    except OSError as error:
        return 0, repr(error)


def digest(name, commit):
    seen = run("docker", "buildx", "imagetools", "inspect", "--format", "{{json .Manifest}}",
               f"ghcr.io/{OWNER}/{name}:sha-{commit}")  # fmt: skip
    return f"ghcr.io/{OWNER}/{name}@{json.loads(seen.stdout)['digest']}"


def database(owner, app):
    script = (ROOT / "infrastructure/dev/postgres-init.sh").read_text("utf-8")
    restricted = {"runAsNonRoot": True, "runAsUser": 70, "fsGroup": 70,
                  "seccompProfile": {"type": "RuntimeDefault"}}  # fmt: skip
    env = {"POSTGRES_PASSWORD": secrets.token_hex(12), "IDP_DB_OWNER_PASSWORD": owner,
           "IDP_DB_APP_PASSWORD": app, "KEYCLOAK_DB_PASSWORD": secrets.token_hex(12)}  # fmt: skip
    ready = ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"]
    pod = {"apiVersion": "v1", "kind": "Pod",
           "metadata": {"name": "postgres", "labels": {"app": "postgres"}},
           "spec": {"securityContext": restricted, "containers": [{
               "name": "postgres", "image": POSTGRES,
               "env": [{"name": k, "value": v} for k, v in env.items()],
               "readinessProbe": {"exec": {"command": ready}, "periodSeconds": 2},
               "volumeMounts": [{"name": "data", "mountPath": "/var/lib/postgresql"},
                                {"name": "init", "mountPath": "/docker-entrypoint-initdb.d"}]}],
               "volumes": [{"name": "data", "emptyDir": {}},
                           {"name": "init", "configMap": {"name": "init"}}]}}  # fmt: skip
    service = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "postgres"},
               "spec": {"selector": {"app": "postgres"}, "ports": [{"port": 5432}]}}  # fmt: skip
    init = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "init"},
            "data": {"init.sh": script}}  # fmt: skip
    everything = {"apiVersion": "v1", "kind": "List", "items": [init, pod, service]}
    kube("apply", "-n", STORE, "-f", "-", given=json.dumps(everything))
    kube("wait", "-n", STORE, "pod/postgres", "--for=condition=Ready", "--timeout=90s")


def sql(query):
    return kube("exec", "-n", STORE, "postgres", "--", "psql", "-U", "postgres", "idp", "-Atc",
                query).stdout.strip()  # fmt: skip


def main():
    commit = sys.argv[1]
    images = [digest("idp-backend", commit), digest("idp-portal", commit)]
    label = "pod-security.kubernetes.io/enforce=restricted"
    for space in (SPACE, STORE):
        kube("create", "namespace", space)
    kube("label", "namespace", SPACE, label)
    owner, app = secrets.token_hex(12), secrets.token_hex(12)
    database(owner, app)
    at = f"@postgres.{STORE}.svc.cluster.local:5432/idp"
    values = {
        "IDP_DATABASE_URL": f"postgresql://idp_app:{app}{at}",
        "IDP_MIGRATION_URL": f"postgresql://idp_owner:{owner}{at}",
        "IDP_OIDC_CLIENT_SECRET": secrets.token_hex(12),
        "IDP_COOKIE_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    }
    vault.store({f"{SPACE}/settings": values | vault.own_keys()})
    account = {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "secrets"}}
    secret = {"apiVersion": "external-secrets.io/v1", "kind": "ExternalSecret",
              "metadata": {"name": "idp-platform"},
              "spec": {"refreshPolicy": "CreatedOnce", "dataFrom": [
                  {"extract": {"key": f"{SPACE}/settings"}}], "secretStoreRef": {
                      "kind": "ClusterSecretStore", "name": "vault-platform"}}}  # fmt: skip
    both = {"apiVersion": "v1", "kind": "List", "items": [account, secret]}
    kube("apply", "-n", SPACE, "-f", "-", given=json.dumps(both))
    kube("wait", "-n", SPACE, "externalsecret/idp-platform", "--for=condition=Ready",
         "--timeout=60s")  # fmt: skip
    note("every setting comes from Vault", True)

    def install(*extra, check=True, wait="240s"):
        return helm("upgrade", "--install", "idp", "charts/idp-platform", "-n", SPACE, "--set",
                    f"hostname={HOST}", "--set", f"images.backend={images[0]}", "--set",
                    f"images.portal={images[1]}", *extra, "--wait", "--timeout", wait,
                    check=check, timeout=270)  # fmt: skip

    start = time.monotonic()
    install()
    note("installs with the published images", True, f"in {time.monotonic() - start:.0f} s")
    time.sleep(4)  # the gateway learns about the route
    note("portal answers", ask("/deployments")[0] == 200)
    status, body = ask("/api/v1/me")
    note("API answers behind the same address", (status, "not_signed_in" in body) == (401, True))
    note("database is migrated", sql("SELECT count(*) FROM alembic_version") == "1")
    time.sleep(12)
    note("worker reports for duty", int(sql("SELECT count(*) FROM procrastinate_workers")) >= 1)
    shown = kube("exec", "-n", SPACE, "deploy/idp-api", "--", "printenv", "IDP_MIGRATION_URL",
                 check=False).stdout.strip()  # fmt: skip
    note("API does not know the owner's password", shown == "")
    code = ("from app.creations.github import GitHub\nwith GitHub() as g:\n"
            "  print(g._call('GET', '/installation/repositories')['total_count'] > 0)")  # fmt: skip
    seen = kube("exec", "-n", SPACE, "deploy/idp-worker", "--", "python", "-c", code, check=False)
    note("the GitHub key from Vault works", seen.stdout.strip() == "True", seen.stderr[-200:])

    codes, stop = [], threading.Event()

    def visit():
        while not stop.is_set():
            codes.append(ask("/api/v1/me")[0])
            time.sleep(0.1)

    visitors = [threading.Thread(target=visit, daemon=True) for _ in range(2)]
    for thread in visitors:
        thread.start()
    install("--set-string", "settings.IDP_SESSION_HOURS=9")
    lost = sum(code != 401 for code in codes)
    note("upgrade loses no request", len(codes) > 50 and not lost, f"{lost} of {len(codes)}")

    kube("patch", "secret", "idp-platform", "-n", SPACE, "-p", json.dumps(
        {"stringData": {"IDP_OIDC_CLIENT_SECRET": "changed by hand"}}))  # fmt: skip
    time.sleep(5)
    held = json.loads(kube("get", "secret", "idp-platform", "-n", SPACE, "-o", "json").stdout)
    held = base64.b64decode(held["data"]["IDP_OIDC_CLIENT_SECRET"]).decode()
    note("a secret changed by hand is put right", held == values["IDP_OIDC_CLIENT_SECRET"])

    # A release whose migration cannot finish must leave the running version alone.
    before = len(codes)
    sql("ALTER ROLE idp_owner PASSWORD 'changed'")
    failed = install("--set-string", "settings.IDP_SESSION_HOURS=10", check=False, wait="45s")
    hours = kube("get", "deploy", "idp-api", "-n", SPACE, "-o", "json").stdout
    note("failed migration stops the release", failed.returncode != 0 and '"10"' not in hours)
    stop.set()
    lost = sum(code != 401 for code in codes[before:])
    note("and visitors notice nothing", not lost, f"{lost} of {len(codes) - before}")


if __name__ == "__main__":
    try:
        main()
    finally:
        for name in (SPACE, STORE):  # both were created above
            kube("delete", "namespace", name, "--ignore-not-found", "--wait=false")
        root = vault.administrator()
        for command in (f"kv metadata delete -mount=platform {SPACE}/settings",
                        "token revoke -self"):  # fmt: skip
            vault.vault(f"vault {command}", secret=root, check=False)
    print(f"{sum(passed)}/{len(passed)} passed")
    sys.exit(0 if passed and all(passed) else 1)
