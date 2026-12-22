import httpx
import pytest

from app.core.config import get_settings
from app.environments import cluster
from tests.conftest import key, unique

IMAGE = "ghcr.io/o/idp-shop@sha256:" + "a" * 64


class FakeCluster:
    def __init__(self):
        self.objects, self.asked, self.fail = {}, [], None

    def client(self):
        return cluster.Cluster(httpx.MockTransport(self.handle))

    def handle(self, request):
        path = request.url.path
        self.asked.append((request.method, path))
        assert request.headers["authorization"] == "Bearer reader"
        if self.fail and self.fail in path:
            if self.fail == "/pods":
                raise httpx.ConnectTimeout("slow")
            return httpx.Response(500)
        found = self.objects.get(path)
        return httpx.Response(200 if found else 404, json=found or {})

    def add(self, namespace, service, *, rollout=True, label=None):
        inside = f"namespaces/{namespace}"
        meta = {"name": service, "generation": 1}
        template = {"spec": {"containers": [{"image": IMAGE}]}}
        status = {"phase": "Healthy", "readyReplicas": 2, "observedGeneration": 1,
                  "updatedReplicas": 2, "availableReplicas": 2}  # fmt: skip
        group = "argoproj.io/v1alpha1" if rollout else "apps/v1"
        kind = "rollouts" if rollout else "deployments"
        self.workload = {"metadata": meta, "spec": {"replicas": 2, "template": template},
                         "status": status}  # fmt: skip
        self.objects |= {
            f"/api/v1/{inside}": {"metadata": {"labels": {"idp/service": label or service}}},
            f"/apis/{group}/{inside}/{kind}/{service}": self.workload,
            f"/api/v1/{inside}/pods": {"items": [self.pod("one"), self.pod("two")]},
            f"/api/v1/{inside}/events": {"items": []},
        }
        self.pods = self.objects[f"/api/v1/{inside}/pods"]["items"]

    @staticmethod
    def pod(name):
        status = {"phase": "Running", "startTime": "2026-01-01T00:00:00Z",
                  "containerStatuses": [
                      {"ready": True, "restartCount": 0, "state": {}}]}  # fmt: skip
        return {"metadata": {"name": name}, "spec": {"nodeName": "n1"}, "status": status}


@pytest.fixture
def fake(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "cluster_url", "https://cluster.invalid")
    monkeypatch.setattr(settings, "cluster_token", type(settings.cluster_token)("reader"))
    return FakeCluster()


def test_a_healthy_service_is_described(fake):
    fake.add("shop-dev", "shop")
    inside = "namespaces/shop-dev"
    fake.objects |= {
        f"/apis/autoscaling/v2/{inside}/horizontalpodautoscalers/shop": {
            "spec": {"minReplicas": 2, "maxReplicas": 10, "metrics": [
                {"resource": {"name": "cpu", "target": {"averageUtilization": 70}}}]},
            "status": {"currentReplicas": 2, "desiredReplicas": 3, "currentMetrics": [
                {"resource": {"name": "cpu", "current": {"averageUtilization": 85}}}]},
        },
        f"/api/v1/{inside}/resourcequotas/environment": {
            "status": {"hard": {"pods": "10", "requests.cpu": "1"}, "used": {"pods": "2"}}},
        "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/shop-dev": {
            "status": {"sync": {"status": "Synced", "revision": "abc"},
                       "health": {"status": "Healthy"}}},
    }  # fmt: skip
    seen = cluster.look("shop", "dev", fake.client)
    assert (seen.state, seen.workload.kind, seen.workload.phase) == (
        "running",
        "Rollout",
        "healthy",
    )
    assert (seen.workload.ready, seen.workload.image) == (2, IMAGE)
    assert [p.ready for p in seen.pods] == [True, True]
    assert (seen.autoscaler.cpu_percent, seen.autoscaler.cpu_target) == (85, 70)
    assert [(q.resource, q.used, q.limit) for q in seen.quotas] == [
        ("pods", "2", "10"), ("requests.cpu", "0", "1")
    ]  # fmt: skip
    assert (seen.sync.status, seen.sync.health) == ("Synced", "Healthy")
    assert {method for method, _ in fake.asked} == {"GET"}


def test_problems_are_named(fake):
    fake.add("shop-dev", "shop")
    fake.workload["status"] |= {"phase": "Degraded", "message": "metric failed", "readyReplicas": 0}
    first, second = fake.pods
    first["status"]["containerStatuses"][0] |= {
        "ready": False, "restartCount": 4, "state": {"waiting": {"reason": "ImagePullBackOff"}}
    }  # fmt: skip
    second["status"]["containerStatuses"][0]["lastState"] = {"terminated": {"reason": "OOMKilled"}}
    condition = {"type": "PodScheduled", "status": "False", "message": "Insufficient memory"}
    stuck = {"metadata": {"name": "three"}, "spec": {},
             "status": {"phase": "Pending", "conditions": [condition]}}  # fmt: skip
    leaving = fake.pod("four")
    leaving["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
    fake.pods += [stuck, leaving]
    event = {"metadata": {}, "reason": "Unhealthy", "message": "probe failed", "count": 3,
             "involvedObject": {"kind": "Pod", "name": "one"}}  # fmt: skip
    newer = event | {"lastTimestamp": "2026-01-01T00:00:00Z", "reason": "BackOff"}
    fake.objects["/api/v1/namespaces/shop-dev/events"]["items"] = [event, newer]
    seen = cluster.look("shop", "dev", fake.client)
    assert (seen.workload.phase, seen.workload.message) == ("degraded", "metric failed")
    assert [p.problem for p in seen.pods] == [
        "ImagePullBackOff", "Last stop: OOMKilled", "Insufficient memory", None
    ]  # fmt: skip
    assert (seen.pods[3].phase, seen.pods[3].ready) == ("Stopping", False)
    assert [(e.reason, e.count) for e in seen.warnings] == [("BackOff", 3), ("Unhealthy", 3)]


@pytest.mark.parametrize(
    ("change", "phase"),
    [({}, "healthy"), ({"updatedReplicas": 1}, "progressing"),
     ({"observedGeneration": 0}, "progressing"),
     ({"conditions": [{"type": "Progressing", "status": "False", "message": "late"}]}, "degraded")],
)  # fmt: skip
def test_a_worker_is_a_deployment(fake, change, phase):
    fake.add("shop-dev", "shop", rollout=False)
    fake.workload["status"] |= change
    seen = cluster.look("shop", "dev", fake.client).workload
    assert (seen.kind, seen.phase) == ("Deployment", phase)


def test_no_namespace_means_not_deployed(fake):
    assert cluster.look("shop", "dev", fake.client).state == "not_deployed"


def test_a_namespace_of_something_else_is_never_shown(fake):
    fake.add("shop-dev", "shop", label="other")
    seen = cluster.look("shop", "dev", fake.client)
    assert (seen.state, seen.pods, seen.workload) == ("not_deployed", [], None)


@pytest.mark.parametrize("part", ["/pods", "/api/v1/namespaces/shop-dev", "/events"])
def test_an_unreachable_cluster_is_unknown_and_not_broken(fake, part):
    fake.add("shop-dev", "shop")
    fake.fail = part
    seen = cluster.look("shop", "dev", fake.client)
    assert (seen.state, seen.workload, seen.pods) == ("unknown", None, [])


def test_without_a_cluster_everything_is_unknown():
    assert cluster.look("shop", "dev").state == "unknown"


def test_only_the_owning_team_can_look(register, signed_in, make_team, fake, monkeypatch):
    made = register()
    slug = unique("svc")
    body = {"slug": slug, "runtime": "python", "tier": 3}
    url = f"/api/v1/applications/{made.app['id']}/services"
    service = made.owner.http.post(url, json=body, headers=key()).json()
    fake.add(f"{slug}-dev", slug)
    monkeypatch.setattr("app.environments.router.look", lambda *a: cluster.look(*a, fake.client))
    path = f"/api/v1/services/{service['id']}/environments"
    seen = made.owner.http.get(f"{path}/dev/resources").json()
    assert (seen["state"], seen["service"], len(seen["pods"])) == ("running", slug, 2)
    assert made.owner.http.get(f"{path}/nowhere/resources").status_code == 404
    before = len(fake.asked)
    outsider = signed_in("developer", teams=[make_team()]).http
    assert outsider.get(f"{path}/dev/resources").status_code == 404
    assert len(fake.asked) == before
    names = [e["slug"] for e in outsider.get("/api/v1/environments").json()]
    assert names == ["dev", "staging", "production"]
