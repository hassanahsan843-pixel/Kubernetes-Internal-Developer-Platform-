import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from release import application, outcome

NEW, OLD = "ghcr.io/o/idp-x@sha256:" + "a" * 64, "ghcr.io/o/idp-x@sha256:" + "b" * 64
RELEASE = {"commit": "c" * 40, "image": NEW, "chart_commit": "c" * 40, "values": "replicas: 2\n"}


def cluster(image=NEW, app_image=NEW, sync="Synced", health="Healthy", generation=3, **status):
    app = application("x", "dev", RELEASE | {"image": app_image})
    app["status"] = {"sync": {"status": sync}, "health": {"status": health}}
    base = {"observedGeneration": "3", "phase": "Healthy", "stableRS": "h1", "currentPodHash": "h1"}
    rollout = {
        "metadata": {"generation": generation},
        "spec": {"template": {"spec": {"containers": [{"image": image}]}}},
        "status": base | status,
    }
    return app, rollout


def test_healthy_when_new_version_is_stable():
    assert outcome(*cluster(), NEW)[0] == "healthy"


@pytest.mark.parametrize(
    "state",
    [
        {"app_image": OLD},  # Argo CD has not read the commit
        {"image": OLD},  # not applied yet
        {"image": OLD, "phase": "Degraded", "abort": True},  # leftover failure of the old version
        {"generation": 4},  # the rollout controller has not caught up
        {"stableRS": "h0"},  # canary still in progress
        {"phase": "Paused", "message": "InconclusiveAnalysisRun"},  # no data is not a pass
        {"sync": "OutOfSync"},
        {"health": "Progressing"},
    ],
)
def test_never_reports_a_result_early(state):
    assert outcome(*cluster(**state), NEW)[0] == "pending"


@pytest.mark.parametrize("state", [{"abort": True, "phase": "Progressing"}, {"phase": "Degraded"}])
def test_failed(state):
    assert outcome(*cluster(message="gate failed", **state), NEW) == ("failed", "gate failed")


def test_missing_resources_are_pending():
    assert outcome({}, {}, NEW)[0] == "pending"


def test_application_pins_image_settings_and_chart_together():
    before = copy.deepcopy(RELEASE)
    source = application("x", "dev", RELEASE)["spec"]["source"]
    assert source["targetRevision"] == RELEASE["chart_commit"]
    assert source["helm"]["values"] == f"replicas: 2\nimage: {NEW}\nversion: {'c' * 40}\n"
    assert RELEASE == before
