"""The scripts that save and restore name a volume. It has to be the one that compose.yaml makes."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_restoring_reads_the_volume_that_backups_are_written_to():
    spec = importlib.util.spec_from_file_location("database", ROOT / "scripts/database.py")
    database = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(database)
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))
    mounts = dict(str(v).split(":")[:2][::-1] for v in compose["services"]["backup"]["volumes"]
                  if not str(v).startswith("$"))  # fmt: skip
    assert database.VOLUME == f"{compose['name']}_{mounts['/backups']}"
