"""Check the Terraform runner's image on a network without internet. Needs no cluster.

Usage: python tests/e2e/runner.py
Every module that can be requested must prepare and validate from what the image holds, and
the runner's login must not open the state of the cluster itself.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "idp-runner-check"
POSTGRES = "idp-control-postgres-1"
INSIDE = """
import socket, sys
import psycopg
from app.core.config import get_settings
from app.infrastructure import terraform
common = {"name": "orders-db", "service": "shop", "environment": "dev", "size": "small"}
bad = 0
for module, more in (("postgres-database", {"storage_gb": 1, "copies": 1}), ("redis-cache", {}),
                     ("object-storage", {"storage_gb": 1})):
    try:
        with terraform.Workspace(module, "req_check", common | more) as work:
            work.run("validate")
        print("ok   prepared without internet:", module)
    except terraform.TerraformError as error:
        bad += 1; print("FAIL", module, error)
url = get_settings().terraform_state_url.get_secret_value()
try:
    psycopg.connect(url.replace("/terraform_requests", "/terraform_layers"), connect_timeout=5)
    bad += 1; print("FAIL the runner can open the cluster's state")
except psycopg.OperationalError as error:
    if "permission denied" not in str(error): raise
    print("ok   the cluster's state is refused")
try:
    socket.create_connection(("1.1.1.1", 443), timeout=4)
    bad += 1; print("FAIL this check has internet, so it proves nothing")
except OSError:
    print("ok   no internet during the check")
sys.exit(bad)
"""


def docker(*command, check=True):
    # Keeps Git for Windows from rewriting paths that are meant for the container.
    env = os.environ | {"MSYS_NO_PATHCONV": "1"}
    done = subprocess.run(["docker", *command], cwd=ROOT, env=env, text=True, check=False,
                          capture_output=True, timeout=300)  # fmt: skip
    if check and done.returncode:
        sys.exit(f"docker {command[0]}: {done.stderr[-500:]}")
    return done


def clean():
    docker("rm", "-f", NAME, check=False)
    docker("network", "disconnect", NAME, POSTGRES, check=False)
    docker("network", "rm", NAME, check=False)


def main():
    clean()
    docker("network", "create", "--internal", NAME)
    try:
        docker("network", "connect", "--alias", "postgres", NAME, POSTGRES)
        docker("compose", "run", "-d", "--no-deps", "--name", NAME, "terraform", "sleep", "120")
        ways = "{{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}"
        for network in docker("inspect", NAME, "--format", ways).stdout.split():
            docker("network", "disconnect", network, NAME)
        docker("network", "connect", NAME, NAME)
        done = docker("exec", "-e", "PYTHONPATH=/srv", NAME, "python", "-c", INSIDE, check=False)
    finally:
        clean()
    print(done.stdout.strip(), done.stderr.strip()[-600:])
    sys.exit(done.returncode)


if __name__ == "__main__":
    main()
