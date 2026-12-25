"""Attack a throwaway copy of the platform with OWASP ZAP.

Usage: python tests/security/zap.py [portal|api]

One scan reads the portal like a visitor. The other sends attacks to every address of the API with
an administrator's session, because that one reaches the most code. Findings of medium or high
risk fail the test, unless ACCEPTED says why they do not matter. Reports are in .tmp/zap.
"""

import base64
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".tmp/zap"
RISKS = ("info", "low", "medium", "high")
ACCEPTED: dict[str, str] = {}
SESSION, CSRF = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
KEY = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
SCANS = {
    "portal": ["zap-baseline.py", "-t", "http://portal:8080/", "-j", "-m", "1"],
    "api": ["zap-api-scan.py", "-t", "http://portal:8080/api/openapi.json", "-f", "openapi"],
}


def compose(*command, check=False, **options):
    env = os.environ | {"ZAP_SESSION": SESSION, "ZAP_CSRF": CSRF, "IDP_COOKIE_KEY": KEY}
    command = ["docker", "compose", "-f", "tests/security/compose.yaml", *command]
    return subprocess.run(command, cwd=ROOT, env=env, check=check, **options)


def headers():
    wanted = {"Cookie": f"idp_session={SESSION}", "x-csrf-token": CSRF}
    config = []
    for number, (name, value) in enumerate(wanted.items()):
        entry = {"description": name, "enabled": "true", "matchtype": "REQ_HEADER",
                 "matchstr": name, "regex": "false", "replacement": value}  # fmt: skip
        config += [f"-config replacer.full_list({number}).{k}={v}" for k, v in entry.items()]
    return ["-z", " ".join(config)]


def judge(name):
    good = True
    for site in json.loads((OUT / f"{name}.json").read_text("utf-8"))["site"]:
        for alert in site["alerts"]:
            risk, first = int(alert["riskcode"]), alert["instances"][0]
            bad = risk >= 2 and alert["pluginid"] not in ACCEPTED
            good &= not bad
            print(
                f"{'FAIL' if bad else 'note'} {name} {RISKS[risk]:6} {alert['pluginid']} "
                f"{alert['alert']} ({alert['count']}x, {first['method']} {first['uri']})"
            )
    return good


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    OUT.chmod(0o777)  # ZAP runs as another user
    good = True
    try:
        started = compose("up", "-d", "--build", "--wait", "postgres", "api", "portal")
        if started.returncode:
            compose("logs", "--tail", "30", "api")
            sys.exit("The copy did not start.")
        for name, command in SCANS.items():
            if name not in (sys.argv[1:] or SCANS):
                continue
            (OUT / f"{name}.json").unlink(missing_ok=True)
            extra = headers() if name == "api" else []
            # -I: warnings do not decide here, judge() does.
            with (OUT / f"{name}.log").open("w", encoding="utf-8") as log:
                compose("run", "--rm", "--no-deps", "zap", *command, *extra,
                        "-I", "-J", f"{name}.json",
                        stdout=log, stderr=log, timeout=2400)  # fmt: skip
            good &= judge(name)
        code = "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/readyz').status)"
        alive = compose("exec", "-T", "api", "python", "-c", code, capture_output=True, text=True)
        good &= alive.stdout.strip() == "200"
        print(f"The API still answers: {alive.stdout.strip()}")
        log = compose("logs", "--no-log-prefix", "api", capture_output=True, encoding="utf-8")
        failed = [line for line in log.stdout.splitlines() if '"status": 500' in line]
        good &= not failed
        print(f"Internal errors: {len(failed)}", *sorted(set(failed))[:5], sep="\n  ")
    finally:
        compose("--profile", "attack", "down", "-v", "--remove-orphans")
    print("PASS" if good else "FAIL")
    sys.exit(not good)


if __name__ == "__main__":
    main()
