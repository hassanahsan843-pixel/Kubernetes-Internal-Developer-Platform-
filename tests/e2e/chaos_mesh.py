"""Faults that need Chaos Mesh: crashes, slow networks, busy processors, no monitoring, no policies,
no registry.

Usage: python tests/e2e/chaos_mesh.py SERVICE_ID [crash delay busy monitoring policies registry]

Installs Chaos Mesh in the cluster "idp", breaks one thing after the other while the service has
visitors, and removes everything again. The service must run in dev. It gets two pods for the test.
"""

import json
import subprocess
import sys
import time
import urllib.request

from chaos import until, visitors
from releases import Lane, Traffic, kube, note, results, run
from security import offer, pods

HELM = "alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
SPACE = "chaos-mesh"
KUBE = ["kubectl", "--kubeconfig", ".kube/idp.yaml"]


def apply(text, action="apply"):
    done = subprocess.run([*KUBE, action, "-f", "-"], input=text, capture_output=True, text=True,
                          check=False, encoding="utf-8")  # fmt: skip
    if done.returncode:
        raise RuntimeError(done.stderr[-600:])


def install():
    options = ("controllerManager.replicaCount=1,controllerManager.leaderElection.enabled=false,"
               "dashboard.create=false,dnsServer.create=false,chaosDaemon.runtime=containerd,"
               "chaosDaemon.socketPath=/run/containerd/containerd.sock")  # fmt: skip
    script = (f"helm template {SPACE} chaos-mesh --repo https://charts.chaos-mesh.org "
              f"--version 2.8.10 -n {SPACE} --include-crds --set {options}")  # fmt: skip
    made = run("docker", "run", "--rm", "--dns", "1.1.1.1", "--entrypoint", "sh", HELM, "-c",
               script, timeout=120)  # fmt: skip
    kube("create", "namespace", SPACE, check=False)
    kube("label", "namespace", SPACE, "pod-security.kubernetes.io/enforce=privileged")
    done = subprocess.run([*KUBE, "apply", "--server-side", "-f", "-"], input=made, text=True,
                          capture_output=True, check=False, encoding="utf-8")  # fmt: skip
    if done.returncode:
        raise RuntimeError(done.stderr[-600:])
    kube("wait", "-n", SPACE, "--for=condition=Ready", "pod", "--all", "--timeout=240s",
         timeout=250)  # fmt: skip
    return made


def fault(kind, namespace, labels, **spec):
    return json.dumps({
        "apiVersion": "chaos-mesh.org/v1alpha1", "kind": kind,
        "metadata": {"name": "test", "namespace": namespace},
        "spec": {"mode": "one", "selector": {"namespaces": [namespace], "labelSelectors": labels}}
        | spec,
    })  # fmt: skip


class Fault:
    """Broken inside the `with`, whole again afterwards."""

    def __init__(self, *what, **spec):
        self.text = fault(*what, **spec)
        self.kind, self.namespace = what[:2]

    def __enter__(self):
        apply(self.text)
        if not until(60, self.active):
            raise RuntimeError(f"{self.kind} did not start: {self.state()}")

    def state(self):
        text = kube("get", self.kind, "test", "-n", self.namespace, "-o", "json")
        return json.loads(text).get("status", {}).get("conditions", [])

    def active(self):
        return any(c["type"] == "AllInjected" and c["status"] == "True" for c in self.state())

    def __exit__(self, *_):
        kube("delete", self.kind, "test", "-n", self.namespace, "--timeout=60s", timeout=70)


def ready(lane, count):
    found = json.loads(kube("get", "pods", "-n", f"{lane.name}-dev", "-l", f"app={lane.name}",
                            "-o", "json"))["items"]  # fmt: skip
    good = [p for p in found if any(c["type"] == "Ready" and c["status"] == "True"
                                    for c in p["status"].get("conditions", []))]  # fmt: skip
    return len(good) == len(found) == count


def crash(lane):
    """One of two pods is killed without a warning, five times."""
    app = (f"{lane.name}-dev", {"app": lane.name})
    slowest = 0
    with Traffic(lane.host) as traffic:
        for _ in range(5):
            begin = time.monotonic()
            with Fault("PodChaos", *app, action="pod-kill", gracePeriod=0):
                pass
            if not until(90, lambda: ready(lane, 2)):
                break
            slowest = max(slowest, time.monotonic() - begin)
        note("killed pods come back", ready(lane, 2), f"after {slowest:.0f} s at most")
    codes = [code for code in traffic.seen if code != 200]
    # A pod that dies in the middle of an answer cannot finish it. Others must not notice.
    note("hardly a visitor notices", len(codes) <= 5, traffic.failed())


def delay(lane):
    app = (f"{lane.name}-dev", {"app": lane.name})
    with Traffic(lane.host) as traffic:
        with Fault("NetworkChaos", *app, action="delay", mode="all", direction="to",
                   delay={"latency": "200ms", "jitter": "50ms"}):  # fmt: skip
            begin = time.monotonic()
            request = urllib.request.Request("http://127.0.0.1:28080/hello/visitor",
                                             headers={"Host": lane.host})  # fmt: skip
            urllib.request.urlopen(request, timeout=10).close()
            took = time.monotonic() - begin
            time.sleep(15)
        note("the network was really slow", took > 0.15, f"{took * 1000:.0f} ms")
        note("the pods stay ready", ready(lane, 2))
    visitors(traffic)


def busy(lane):
    app = (f"{lane.name}-dev", {"app": lane.name})
    with Traffic(lane.host) as traffic:
        with Fault("StressChaos", *app, stressors={"cpu": {"workers": 2, "load": 100}}):
            time.sleep(25)
        note("the pods stay ready", ready(lane, 2))
    visitors(traffic)


def monitoring(lane):
    """Prometheus goes away in the middle of a release. No data is never a pass."""
    with Traffic(lane.host) as traffic:
        chosen = {"app.kubernetes.io/name": "prometheus"}
        with Fault("PodChaos", "monitoring", chosen, action="pod-failure"):
            waiting = lane.release()
            time.sleep(75)
            held = lane.get(waiting)
            note("a release without numbers waits", not held["finished_at"],
                 f"{held['state']}: {held['observation']}")  # fmt: skip
        done = lane.finish(waiting)
        # Both are safe: it had enough numbers in the end, or it went back for lack of them.
        note("it ends safely", done["state"] in ("succeeded", "rolled_back"),
             f"{done['state']} {done['reason'] or ''}")  # fmt: skip
    visitors(traffic)


def policies(lane):
    """Nobody can check new pods. Then none may start in a service's place, but others may."""
    pod = pods(lane)[0]
    chosen = {"app.kubernetes.io/component": "admission-controller"}
    with Traffic(lane.host) as traffic:
        with Fault("PodChaos", "kyverno", chosen, action="pod-failure", mode="all"):
            time.sleep(5)
            place = {"name": "try", "labels": {"app": lane.name}, "namespace": f"{lane.name}-dev"}
            mine = {"apiVersion": "v1", "kind": "Pod", "spec": pod["spec"], "metadata": place}
            mine["spec"].pop("nodeName", None)
            note("no unchecked pod starts", "kyverno" in offer(mine), offer(mine)[-120:])
            other = {"apiVersion": "v1", "kind": "Pod", "metadata": {
                "name": "try", "namespace": "default"}, "spec": {"containers": [
                    {"name": "a", "image": "busybox:1.37"}]}}  # fmt: skip
            note("the rest of the cluster goes on", not offer(other), offer(other)[-120:])
        note("afterwards pods start again", bool(until(90, lambda: not offer(mine))))
    visitors(traffic)


def registry(lane):
    """The registry cannot be reached, and the node of the new pod does not have the image."""
    nodes = ("idp-worker", "idp-worker2")
    pods = json.loads(kube("get", "pods", "-A", "-l", f"app={lane.name}", "-o", "json"))["items"]
    image = lane.get(lane.place()["known_good"]["id"])["image"]
    digest = image.split("@")[1]
    note("the test can say something", bool(pods))
    with Traffic(lane.host) as traffic:
        try:
            for node in nodes:
                run("docker", "exec", node, "sh", "-c",
                    "cp /etc/hosts /root/hosts.keep; "
                    "echo '127.0.0.1 ghcr.io' >> /etc/hosts")  # fmt: skip
                # Running containers keep their files. Only a new pod needs the image again.
                run("docker", "exec", node, "sh", "-c",
                    f"for i in $(ctr -n k8s.io images ls -q | grep {digest}); "
                    "do ctr -n k8s.io images rm $i; done")  # fmt: skip
            done = lane.finish(lane.release())
            note("the release goes back", done["state"] == "rolled_back", done["reason"])
        finally:
            for node in nodes:
                run("docker", "exec", node, "sh", "-c",
                    "[ ! -f /root/hosts.keep ] || { cat /root/hosts.keep > /etc/hosts; "
                    "rm /root/hosts.keep; }")  # fmt: skip
        done = lane.finish(lane.release(override_reason="The registry is back"))
        note("with the registry it succeeds", done["state"] == "succeeded", done["reason"])
    visitors(traffic)


def main():
    parts = {f.__name__: f for f in (crash, delay, busy, monitoring, policies, registry)}
    if len(sys.argv) < 2 or set(sys.argv[2:]) - parts.keys():
        sys.exit(__doc__)
    if run(*KUBE, "config", "view", "-o", "jsonpath={.clusters[*].name}").strip() != "kind-idp":
        sys.exit("This is not the cluster idp.")
    lane = Lane(sys.argv[1], "dev", "canary")
    before = lane.expect(200, "GET", f"{lane.base}/config")["current"]["values"]
    made = install()
    try:
        lane.expect(201, "POST", f"{lane.base}/config",
                    {"values": before | {"replicas": 2}, "note": "two pods"})  # fmt: skip
        done = lane.finish(lane.release())
        note("two pods run", done["state"] == "succeeded" and ready(lane, 2), done["reason"])
        for part in sys.argv[2:] or parts:
            print(f"== {part}", flush=True)
            parts[part](lane)
    finally:
        lane.expect(201, "POST", f"{lane.base}/config", {"values": before, "note": "chaos over"})
        for kind in ("podchaos", "networkchaos", "stresschaos"):
            kube("delete", kind, "-A", "--all", "--timeout=60s", check=False, timeout=70)
        apply(made, "delete")
        kube("delete", "namespace", SPACE, "--timeout=120s", check=False, timeout=130)
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL")
    sys.exit(not good)


if __name__ == "__main__":
    main()
