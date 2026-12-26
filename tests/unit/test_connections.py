"""No setup may open more connections than its database allows."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def number(file, pattern):
    return int(re.search(pattern, (ROOT / "backend/app/core" / file).read_text("utf-8"))[1])


def test_the_local_platform_fits_with_a_second_worker():
    services = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))["services"]
    usual = number("config.py", r"database_connections: int = (\d+)")
    spare = number("db.py", r"SPARE = (\d+)")
    queue = 4 + 1  # what procrastinate opens for itself: its pool, and one that listens

    def process(name):
        set_to = services[name]["environment"].get("IDP_DATABASE_CONNECTIONS", usual)
        return int(set_to) + spare

    api = int(re.search(r"--workers (\d+)", services["api"]["command"][2])[1]) * process("api")
    workers = 2 * (process("worker") + queue)
    runner = process("terraform") + queue + 2  # Terraform's own state
    keycloak = int(services["keycloak"]["environment"]["KC_DB_POOL_MAX_SIZE"])
    others = 3 + 3  # migration, backup and a person, and what PostgreSQL keeps for itself
    allowed = int(re.search(r"max_connections=(\d+)", " ".join(services["postgres"]["command"]))[1])
    assert api + workers + runner + keycloak + others <= allowed
