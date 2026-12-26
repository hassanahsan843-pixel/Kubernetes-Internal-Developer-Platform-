"""Start Keycloak exactly as charts/idp-keycloak says, and see what visitors get. Needs Docker."""

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
NET = "idp-keycloak-check"
HELM = "alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
SITE, PORTAL = "https://login.example.com", "https://idp.example.com"
SECRETS = {"KC_DB_PASSWORD": "x", "KC_BOOTSTRAP_ADMIN_USERNAME": "first",
           "KC_BOOTSTRAP_ADMIN_PASSWORD": "only-here",
           "IDP_OIDC_CLIENT_SECRET": "x" * 40}  # fmt: skip


def docker(*command, check=True):
    done = subprocess.run(["docker", *command], capture_output=True, text=True, check=False,
                          encoding="utf-8")  # fmt: skip
    if check and done.returncode:
        sys.exit(f"docker {command[0]}: {done.stderr[-600:]}")
    return done.stdout


def ask(port, path, data=None, token=None):
    # What the gateway adds after it has ended TLS.
    headers = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "login.example.com",
               "X-Forwarded-Port": "443"}  # fmt: skip
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data, headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()
    except OSError:
        return 0, ""


def main():
    rendered = docker(
        "run", "--rm", "-v", f"{ROOT.as_posix()}/charts:/charts:ro", HELM, "template", "login",
        "/charts/idp-keycloak", "--set", f"hostname={SITE[8:]},publicUrl={PORTAL}",
        "--set", f"database.url=jdbc:postgresql://{NET}-db:5432/keycloak",
    )  # fmt: skip
    parts = {p["kind"]: p for p in yaml.safe_load_all(rendered) if p}
    pod = parts["Deployment"]["spec"]["template"]["spec"]["containers"][0]
    settings = SECRETS | {item["name"]: item["value"] for item in pod["env"]}
    folder = ROOT / ".tmp/keycloak-check"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "realm.json").write_text(parts["ConfigMap"]["data"]["realm.json"], "utf-8")
    database = re.search(r"image: (postgres:\S+)", (ROOT / "compose.yaml").read_text("utf-8"))[1]
    names = [f"{NET}-db", NET]
    docker("network", "create", NET)
    try:
        docker("run", "-d", "--name", names[0], "--network", NET, "--tmpfs", "/var/lib/postgresql",
               "-e", "POSTGRES_USER=keycloak", "-e", "POSTGRES_PASSWORD=x", database)  # fmt: skip
        time.sleep(3)
        given = [word for name, value in settings.items() for word in ("-e", f"{name}={value}")]
        docker("run", "-d", "--name", NET, "--network", NET, "--memory", "1280m", "--cap-drop",
               "ALL", "--user", "1000", "-p", "127.0.0.1::8080", "-v",
               f"{folder.as_posix()}:/opt/keycloak/data/import:ro", *given, pod["image"],
               *pod["args"])  # fmt: skip
        port = docker("port", NET, "8080").split(":")[-1].strip()
        end = time.monotonic() + 240  # it builds itself first
        while ask(port, "/realms/idp")[0] != 200:
            if time.monotonic() > end:
                sys.exit(docker("logs", "--tail", "30", NET) or "It did not start.")
            time.sleep(1)
        seen = json.loads(ask(port, "/realms/idp/.well-known/openid-configuration")[1])
        assert seen["issuer"] == f"{SITE}/realms/idp", seen["issuer"]
        assert seen["token_endpoint"].startswith("https://"), seen["token_endpoint"]

        begin = "/realms/idp/protocol/openid-connect/auth?response_type=code&client_id=idp-portal"
        begin += "&scope=openid&code_challenge=" + "a" * 43 + "&code_challenge_method=S256"
        code, page = ask(port, f"{begin}&redirect_uri={PORTAL}/api/v1/auth/callback")
        assert code == 200 and 'name="password"' in page, "there is no sign-in page"
        assert ask(port, f"{begin}&redirect_uri=https://evil.example/")[0] == 400
        local = "http://localhost:28173/api/v1/auth/callback"
        assert ask(port, f"{begin}&redirect_uri={local}")[0] == 400, "it still trusts this computer"

        login = b"grant_type=password&client_id=admin-cli&username=first&password=only-here"
        reply = ask(port, "/realms/master/protocol/openid-connect/token", login)[1]
        token = json.loads(reply)["access_token"]
        assert json.loads(ask(port, "/admin/realms/idp/users", token=token)[1]) == [], "test users"
        realm = json.loads(ask(port, "/admin/realms/idp", token=token)[1])
        assert "length(12)" in realm["passwordPolicy"] and realm["bruteForceProtected"]
        actions = ask(port, "/admin/realms/idp/authentication/required-actions", token=token)[1]
        second = [a for a in json.loads(actions) if a["alias"] == "CONFIGURE_TOTP"]
        assert second[0]["defaultAction"], "nobody has to set up a second factor"
        clients = ask(port, "/admin/realms/idp/clients?clientId=idp-portal", token=token)[1]
        assert json.loads(clients)[0]["redirectUris"] == [f"{PORTAL}/api/v1/auth/callback"]
    finally:
        for name in names:
            docker("rm", "-f", "-v", name, check=False)
        docker("network", "rm", NET, check=False)
    routes = parts["HTTPRoute"]["spec"]["rules"][0]["matches"]
    open_to_all = [match["path"]["value"] for match in routes]
    assert open_to_all == ["/realms/idp", "/resources"], "the administration is public"
    print("PASS Keycloak signs in over https, without test users, and with a second factor")


if __name__ == "__main__":
    main()
