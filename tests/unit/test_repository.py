"""The scripts that guard the repository itself."""

import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_licenses  # noqa: E402
import compare_contents  # noqa: E402
import protect_repository  # noqa: E402


def test_changed_contents_are_listed(tmp_path):
    def listed(name, *items):
        file = tmp_path / name
        parts = [{"name": n, "version": v, "purl": f"pkg:pypi/{n}@{v}"} for n, v in items]
        file.write_text(json.dumps({"components": [*parts, {"name": "folder", "type": "file"}]}))
        return compare_contents.read(file)

    before = listed("a", ("same", "1"), ("raised", "1"), ("gone", "1"))
    after = listed("b", ("same", "1"), ("raised", "2"), ("new", "1"))
    assert compare_contents.compare(before, after) == [
        "| gone (pypi) | 1 | – |", "| new (pypi) | – | 1 |", "| raised (pypi) | 1 | 2 |",
    ]  # fmt: skip
    assert compare_contents.compare(after, after) == []


def test_licenses():
    for good in (
        "MIT",
        "Apache-2.0 OR MIT",
        " BSD License",
        "(MIT AND CC-BY-4.0)",
        "GPL-2.0 OR MIT",
    ):
        assert check_licenses.fine(good), good
    for bad in (
        "",
        "GPL-3.0-only",
        "AGPL-3.0",
        "Proprietary",
        "SSPL-1.0",
        "PERMITTED",
        "MIT AND GPL-3.0",
    ):
        assert not check_licenses.fine(bad), bad


def test_no_job_can_be_forgotten_by_the_required_check():
    text = (ROOT / ".github/workflows/platform.yml").read_text("utf-8")
    jobs = set(re.findall(r"^  ([\w-]+):$", text.split("\njobs:\n")[1], re.MULTILINE))
    needed = re.search(r"  all-checks:\n    if: always\(\)\n    needs: \[(.*)\]", text)[1]
    assert set(needed.split(", ")) == jobs - {"all-checks", "publish"}


def test_main_needs_the_checks_and_nobody_is_exempt():
    rules = {r["type"]: r.get("parameters") for r in protect_repository.rulesets(0)["main"]}
    assert rules.keys() == {
        "deletion",
        "non_fast_forward",
        "pull_request",
        "required_status_checks",
    }
    wanted = rules["required_status_checks"]["required_status_checks"]
    assert [check["context"] for check in wanted] == ["all-checks"]
    with_review = protect_repository.rulesets(1)["main"][2]["parameters"]
    assert with_review["require_code_owner_review"] and with_review["require_last_push_approval"]


def test_every_place_uses_the_same_keycloak():
    local = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))["services"]["keycloak"]
    chart = yaml.safe_load((ROOT / "charts/idp-keycloak/values.yaml").read_text("utf-8"))
    assert chart["image"] == local["image"]
