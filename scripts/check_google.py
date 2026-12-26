"""Prove that the settings for Google fit together, without an account there.

It builds every installation, checks each object against its schema, looks for anything that only
works on one computer, renders the charts with these values, and runs roles.sql on a database whose
logins have the same rights as Google's. Needs kubectl and Docker.
"""

import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import google_installation  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "infrastructure/google"
HELM = "alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
CATALOG = ("https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/"
           "{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json")  # fmt: skip
NAMES, PARTS = (
    ("development", "staging", "production"),
    ("apps", "settings", "policies", "platform"),
)
LOCAL = re.compile(r"localhost(?!, 127)|host\.docker\.internal|NodePort|idp-control|\.test\b")
DATABASE = "idp-google-check"


def run(*command, given=None, check=True):
    done = subprocess.run(command, input=given, capture_output=True, text=True, encoding="utf-8",
                          check=False)  # fmt: skip
    if check and done.returncode:
        sys.exit(f"FAIL {' '.join(command[:3])}: {(done.stderr + done.stdout)[-1500:]}")
    return done.stdout


def helm(*command, given):
    return run("docker", "run", "--rm", "-i", "-v", f"{ROOT.as_posix()}:/w:ro", HELM, "template",
               *command, "-f", "-", given=yaml.safe_dump(given))  # fmt: skip


def build(name):
    texts = {part: run("kubectl", "kustomize", str(HOME / name / part)) for part in PARTS}
    return {part: [i for i in yaml.safe_load_all(text) if i] for part, text in texts.items()}


def one(items, kind, name):
    found = [i for i in items if i["kind"] == kind and i["metadata"]["name"] == name]
    assert len(found) == 1, f"{len(found)} of {kind} {name}"
    return found[0]


def look(name, parts):
    data = yaml.safe_load((HOME / name / "installation/installation.yaml").read_text("utf-8"))[
        "data"
    ]
    for part, items in parts.items():
        for item in items:
            title = f"{name}/{part}: {item['kind']} {item['metadata']['name']}"
            text = json.dumps(item)
            # Vault's own certificate also names the machine it runs on, and Loki's settings too.
            if title.endswith("Certificate vault"):
                continue
            assert not LOCAL.search(text), (
                f"{title} is made for one computer: {LOCAL.search(text)[0]}"
            )
    apps = {i["metadata"]["name"]: i["spec"] for i in parts["apps"] if i["kind"] == "Application"}
    assert "metrics-server" not in apps
    for title, spec in apps.items():
        path = spec.get("source", {}).get("path")
        assert path is None or path == "apps" or (ROOT / path).is_dir(), (
            f"{title}: no folder {path}"
        )
    assert apps["settings"]["source"]["path"].startswith(f"infrastructure/google/{name}/")
    gateway = one(parts["settings"], "EnvoyProxy", "nodeport")["spec"]["provider"]["kubernetes"]
    assert gateway["envoyService"]["loadBalancerIP"] == data["address"]
    names = one(parts["settings"], "Certificate", "gateway")["spec"]["dnsNames"]
    assert names == [f"*.{p}{data['domain']}" for p in ("", "dev.", "staging.", "production.")]
    listeners = one(parts["settings"], "Gateway", "idp")["spec"]["listeners"]
    assert listeners[0]["allowedRoutes"]["namespaces"]["from"] == "Same", "http is open"
    rule = one(parts["policies"], "ValidatingPolicy", "restrict-public-routes")["spec"]
    assert rule["variables"][0]["expression"] == f"'{data['domain']}'"
    return apps


def charts(apps):
    """The charts of the platform, exactly as Argo CD will ask for them."""
    login = helm("login", "/w/charts/idp-keycloak", "-n", "idp-platform",
                 given=apps["login"]["source"]["helm"]["valuesObject"])  # fmt: skip
    idp = helm("idp", "/w/charts/idp-platform", "-n", "idp-platform",
               given=apps["idp"]["source"]["helm"]["valuesObject"])  # fmt: skip
    spec = apps["vault"]["sources"][0]
    files = [f.replace("$settings", "/w") for f in spec["helm"]["valueFiles"]]
    vault = helm("vault", "vault", "--repo", spec["repoURL"], "--version", spec["targetRevision"],
                 "-n", "vault", *(w for f in files for w in ("-f", f)),
                 given=spec["helm"]["valuesObject"])  # fmt: skip
    items = [i for i in yaml.safe_load_all(vault) if i]
    config = one(items, "ConfigMap", "vault-config")["data"]["extraconfig-from-values.hcl"]
    assert 'seal "gcpckms"' in config and "retry_join" in config
    server = one(items, "StatefulSet", "vault")["spec"]
    env = {e["name"]: e.get("value") for e in server["template"]["spec"]["containers"][0]["env"]}
    assert server["replicas"] == 3 and env["VAULT_GCPCKMS_SEAL_KEY_RING"] == "idp-000000"
    assert env["GOOGLE_PROJECT"] and env["VAULT_CACERT"], env
    settings = one([i for i in yaml.safe_load_all(idp) if i], "Deployment", "idp-api")
    container = settings["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e["value"] for e in container["env"]}
    assert env["IDP_OIDC_ISSUER"].startswith("https://login.") and env["IDP_PUBLIC_URL"]
    return login, idp, vault


def schemas(texts):
    checker = ["docker", "run", "--rm", "-i", "--user", "0", "-v", "idp-schemas:/cache",
               "ghcr.io/yannh/kubeconform:v0.8.0", "-strict", "-summary", "-cache", "/cache",
               "-kubernetes-version", "1.36.0", "-schema-location", "default",
               "-schema-location", CATALOG]  # fmt: skip
    for wait in (5, 15, 30, 0):
        done = subprocess.run(checker, input="\n---\n".join(texts), capture_output=True, text=True,
                              check=False)  # fmt: skip
        if done.returncode == 0:
            return done.stdout.strip()
        if "Invalid: 0," not in done.stdout:
            break
        time.sleep(wait)
    sys.exit(f"FAIL {done.stdout}{done.stderr}")


def roles():
    """At Google the administrator is no superuser, and every login starts as an administrator."""
    image = re.search(r"image: (postgres:\S+)", (ROOT / "compose.yaml").read_text("utf-8"))[1]
    run("docker", "run", "-d", "--rm", "--name", DATABASE, "--network", "none", "--tmpfs",
        "/var/lib/postgresql", "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image)  # fmt: skip

    def sql(user, database, text, check=True):
        command = ["docker", "exec", "-i", DATABASE, "psql", "-h", "127.0.0.1", "-U", user, "-d",
                   database, "-v", "ON_ERROR_STOP=1", "-At"]  # fmt: skip
        return subprocess.run(command, input=text, capture_output=True, text=True, check=check)

    try:
        for _ in range(60):
            if "accepting" in run("docker", "exec", DATABASE, "pg_isready", "-h", "127.0.0.1",
                                  check=False):  # fmt: skip
                break
            time.sleep(0.5)
        start = "CREATE ROLE cloudsqlsuperuser CREATEDB CREATEROLE;"
        for name in ("admin", "idp_owner", "idp_app", "keycloak"):
            start += f"CREATE ROLE {name} LOGIN CREATEDB CREATEROLE IN ROLE cloudsqlsuperuser;"
        start += "GRANT cloudsqlsuperuser, idp_owner, idp_app, keycloak TO admin WITH ADMIN OPTION;"
        for name in ("idp", "keycloak"):
            start += f"\nCREATE DATABASE {name} OWNER cloudsqlsuperuser;"
        sql("postgres", "postgres", start)
        script = (HOME / "platform/roles.sql").read_text("utf-8")
        for _ in range(2):
            done = sql("admin", "postgres", script, check=False)
            assert done.returncode == 0, done.stderr
        sql("idp_owner", "idp", "CREATE TABLE t (n int); GRANT SELECT ON t TO idp_app")
        assert sql("idp_app", "idp", "SELECT count(*) FROM t").stdout.strip() == "0"
        for user, database, text in (("idp_app", "idp", "CREATE ROLE thief LOGIN"),
                                     ("idp_app", "idp", "CREATE DATABASE thief"),
                                     ("idp_app", "idp", "DROP TABLE t"),
                                     ("idp_app", "idp", "CREATE TABLE x (n int)"),
                                     ("idp_app", "keycloak", "SELECT 1"),
                                     ("keycloak", "idp", "SELECT 1")):  # fmt: skip
            assert sql(user, database, text, check=False).returncode, f"{user} may: {text}"
    finally:
        run("docker", "rm", "-f", DATABASE, check=False)


def main():
    first = (HOME / "production/installation/installation.yaml").read_text("utf-8")
    assert '"other-region"' in google_installation.fill(first, {"region": "other-region"})
    with ThreadPoolExecutor(5) as pool:
        database = pool.submit(roles)
        built = dict(zip(NAMES, pool.map(build, NAMES), strict=True))
        apps = {name: look(name, parts) for name, parts in built.items()}
        rendered = pool.submit(charts, apps["production"])
        texts = [yaml.safe_dump_all(items) for parts in built.values() for items in parts.values()]
        print(schemas([*texts, *rendered.result()]))
        database.result()
    print("PASS three installations at Google, their charts and the rights in their database")


if __name__ == "__main__":
    main()
