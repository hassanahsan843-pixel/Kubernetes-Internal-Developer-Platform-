"""Break a running service in seven ways and check that Kubernetes copes.

Usage: python tests/e2e/cluster.py
Works in temporary namespaces of the idp cluster and removes them afterwards.
Two services are tested at once: one is disrupted, the other is scaled and probed.
"""

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELM = "alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
IMAGE = (
    "ghcr.io/hassanahsan843-pixel/idp-sample-api"
    "@sha256:bbca8e681a12c160537dea563307e0687a71f7a665d4e610e0813aae6af63b44"
)
DISRUPTED, SCALED, WORKER, PROBE = "g4-web", "g4-scale", "g4-worker", "g4-probe"
results = []


def run(*command, text=None, check=True, timeout=90):
    result = subprocess.run(
        command, input=text, capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, check=False, cwd=ROOT,
    )  # fmt: skip
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(command[:8])}: {result.stderr[-600:]}")
    return result


def kube(*command, **options):
    return run("kubectl", "--kubeconfig", ".kube/idp.yaml", *command, **options)


def read(*command):
    return json.loads(kube(*command, "-o", "json").stdout)


def check(name, passed, detail=""):
    results.append(passed)
    print(f"{'ok  ' if passed else 'FAIL'} {name}{f': {detail}' if detail else ''}", flush=True)


def wait(what, ready, seconds=60):
    """Return how long it took, or None if it never happened."""
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        if ready():
            return round(time.monotonic() - start, 1)
        time.sleep(0.5)
    print(f"     gave up waiting: {what}", flush=True)
    return None


def render(chart, release, namespace, **values):
    sets = [part for name, value in values.items() for part in ("--set", f"{name}={value}")]
    return run("docker", "run", "--rm", "-v", f"{(ROOT / 'charts').as_posix()}:/charts:ro", HELM,
               "template", release, f"/charts/{chart}", "-n", namespace, *sets).stdout  # fmt: skip


def deploy(service, environment, **more):
    namespace = f"{service}-{environment}"
    kube("apply", "-f", "-", text=render("idp-environment", "e", namespace, service=service,
                                         environment=environment))  # fmt: skip
    values = {
        "image": IMAGE, "hostname": f"{service}.idp.localhost",
        "resources.requests.cpu": "50m", "resources.requests.memory": "96Mi",
        "resources.limits.memory": "192Mi",
    } | more  # fmt: skip
    text = render("idp-service", service, namespace, **values)
    kube("apply", "-n", namespace, "-f", "-", text=text)
    return namespace


def pods(namespace, app):
    found = read("get", "pods", "-n", namespace, "-l", f"app={app}")["items"]
    return [pod for pod in found if "deletionTimestamp" not in pod["metadata"]]


def is_ready(pod):
    conditions = pod["status"].get("conditions", [])
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)


def restarts(pod):
    return pod["status"]["containerStatuses"][0]["restartCount"]


class Traffic:
    """Steady requests through the gateway, the way a user would send them."""

    def __init__(self, service, threads=2, pause=0.1):
        self.service, self.pause, self.seen, self.stop = service, pause, [], threading.Event()
        self.threads = [threading.Thread(target=self.send, daemon=True) for _ in range(threads)]

    def send(self):
        url = "http://127.0.0.1:28080/items/1"
        while not self.stop.is_set():
            request = urllib.request.Request(url, headers={"Host": f"{self.service}.idp.localhost"})
            try:
                with urllib.request.urlopen(request, timeout=3) as reply:
                    code = reply.status
            except urllib.error.HTTPError as error:
                code = error.code
            except OSError as error:
                code = type(error).__name__
            self.seen.append(code)
            self.stop.wait(self.pause)

    def __enter__(self):
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        for thread in self.threads:
            thread.join(5)

    @property
    def failed(self):
        return [code for code in self.seen if code != 200]

    def summary(self):
        return f"{len(self.failed)} of {len(self.seen)} requests failed"


def healthy(namespace, service, count):
    found = pods(namespace, service)
    return len(found) == count and all(is_ready(pod) for pod in found)


def signal(pod, name):
    """Freeze or resume the app from outside. A container cannot stop its own first process."""
    node, status = pod["spec"]["nodeName"], pod["status"]["containerStatuses"][0]
    identifier = status["containerID"].rsplit("/", 1)[1]
    found = json.loads(run("docker", "exec", node, "crictl", "inspect", identifier).stdout)
    run("docker", "exec", node, "kill", f"-{name}", str(found["info"]["pid"]))


def current(namespace, pod):
    return read("get", "pod", "-n", namespace, pod["metadata"]["name"])


def serving(namespace, service, pod):
    """Whether the Service would send this pod a request."""
    label = f"kubernetes.io/service-name={service}-stable"
    slices = read("get", "endpointslices", "-n", namespace, "-l", label)["items"]
    address = pod["status"]["podIP"]
    return any(e["conditions"]["ready"] for s in slices for e in s["endpoints"] or []
               if address in e["addresses"])  # fmt: skip


def disruptions(namespace, service):
    steady = lambda: healthy(namespace, service, 2)  # noqa: E731

    with Traffic(service) as traffic:
        time.sleep(1)
        victim = pods(namespace, service)[0]["metadata"]["name"]
        kube("delete", "pod", "-n", namespace, victim, "--wait=false")
        took = wait("a replacement pod", steady)
        time.sleep(7)  # until the old pod has really gone
    check("pod kill", took is not None and not traffic.failed,
          f"replaced in {took} s, {traffic.summary()}")  # fmt: skip

    with Traffic(service) as traffic:
        node = pods(namespace, service)[0]["spec"]["nodeName"]
        try:
            kube("drain", node, "--pod-selector", f"app={service}", "--ignore-daemonsets")
            took = wait("pods on another node", steady)
            moved = all(p["spec"]["nodeName"] != node for p in pods(namespace, service))
        finally:
            kube("uncordon", node)
        time.sleep(7)
    check("node drain", took is not None and moved and not traffic.failed, traffic.summary())

    with Traffic(service) as traffic:
        victim = pods(namespace, service)[0]
        before = restarts(victim)
        signal(victim, "STOP")
        out = wait("removal from traffic", lambda: not serving(namespace, service, victim), 25)
        signal(victim, "CONT")
        back = wait("return to traffic", lambda: serving(namespace, service, victim), 25)
        same = restarts(current(namespace, victim)) == before
    check("readiness failure", None not in (out, back) and same,
          f"out of traffic after {out} s, back after {back} s, not restarted, "
          f"{traffic.summary()}")  # fmt: skip

    with Traffic(service) as traffic:
        signal(victim, "STOP")
        took = wait("a restart", lambda: restarts(current(namespace, victim)) > before, 90)
        settled = wait("recovery", steady)
        traffic.seen.append(200)
        after = len(traffic.seen)
        time.sleep(4)
        clean = all(code == 200 for code in traffic.seen[after:])
    check("liveness failure", None not in (took, settled) and clean,
          f"restarted after {took} s, {traffic.summary()}")  # fmt: skip

    victim = pods(namespace, service)[1]
    before = restarts(victim)
    with Traffic(service) as traffic:
        eat = "x = []\nwhile True: x.append(bytearray(10_000_000))"
        name = victim["metadata"]["name"]
        kube("exec", "-n", namespace, name, "--", "python", "-c", eat, check=False)
        took = wait("a restart", lambda: restarts(current(namespace, victim)) > before)
        status = current(namespace, victim)["status"]["containerStatuses"][0]
        reason = (status["lastState"].get("terminated") or {}).get("reason")
        settled = wait("recovery", steady)
    check("memory limit", None not in (took, settled) and reason == "OOMKilled",
          f"{reason}, restarted, {traffic.summary()}")  # fmt: skip


def scaling(namespace, service):
    def replicas():
        return len(pods(namespace, service))

    ready = wait("CPU measurements", lambda: read("get", "hpa", "-n", namespace, service)["status"]
                 .get("currentMetrics"), 90)  # fmt: skip
    if ready is None:
        check("scale up", False, "no CPU measurement")
        return
    with Traffic(service, threads=8, pause=0) as traffic:
        up = wait("more pods", lambda: replicas() >= 4 and healthy(namespace, service, 4), 100)
    check("scale up", up is not None, f"2 to {replicas()} pods in {up} s, {traffic.summary()}")
    # Light enough that two pods are plenty, but steady enough to notice a lost request.
    with Traffic(service, threads=2, pause=0.5) as traffic:
        down = wait("fewer pods", lambda: replicas() == 2, 150)
        time.sleep(7)
    check("scale down", down is not None and not traffic.failed,
          f"to {replicas()} pods in {down} s, {traffic.summary()}")  # fmt: skip


def connects(namespace, target, url, host=""):
    """Whether a pod can open a URL. Any HTTP answer counts, a refused lookup does not."""
    code = (
        "import sys, urllib.request as u, urllib.error as e\n"
        "try: u.urlopen(u.Request(sys.argv[1], headers={'Host': sys.argv[2]} if sys.argv[2] "
        "else {}), timeout=4)\n"
        "except e.HTTPError: pass\n"
        "except OSError as x: print(x); sys.exit(7)"
    )
    done = kube("exec", "-n", namespace, target, "--", "python", "-c", code, url, host, check=False)
    if done.returncode not in (0, 7):
        raise RuntimeError(done.stderr[-300:])
    return done.returncode == 0


def isolation(namespace, service, other_namespace, other):
    inside = pods(namespace, service)[0]
    name, address = inside["metadata"]["name"], inside["status"]["podIP"]
    neighbour = pods(other_namespace, other)[0]["status"]["podIP"]
    gateway = [s for s in read("get", "svc", "-n", "envoy-gateway-system")["items"]
               if s["metadata"]["name"].startswith("envoy-envoy-gateway-system-idp")]  # fmt: skip
    door = f"http://{gateway[0]['spec']['clusterIP']}/items/1"
    probe = read("get", "pod", "-n", PROBE, "probe")["status"]["podIP"]
    cases = [
        ("the gateway reaches the service", True,
         (PROBE, "probe", door, f"{service}.idp.localhost")),
        ("another namespace does not", False, (PROBE, "probe", f"http://{address}:8080/livez")),
        ("another environment does not", False,
         (other_namespace, pods(other_namespace, other)[0]["metadata"]["name"],
          f"http://{address}:8080/livez")),
        ("an open pod reaches the internet", True, (PROBE, "probe", "https://github.com")),
        ("the service does not", False, (namespace, name, "https://github.com")),
        ("an open pod reaches an open pod", True, (PROBE, "probe2", f"http://{probe}:8080/livez")),
        ("the service does not", False, (namespace, name, f"http://{probe}:8080/livez")),
        ("the service reaches no other service", False,
         (namespace, name, f"http://{neighbour}:8080/livez")),
    ]  # fmt: skip
    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(lambda case: connects(*case[2]), cases))
    for (label, expected, _), actual in zip(cases, found, strict=True):
        check(f"isolation, {label}", actual is expected)
    lookup = "import socket; socket.getaddrinfo('kubernetes.default.svc.cluster.local', 443)"
    done = kube("exec", "-n", namespace, name, "--", "python", "-c", lookup, check=False)
    check("isolation, name lookup still works", done.returncode == 0)
    query = f"up%7Bnamespace%3D%22{namespace}%22%7D%3D%3D1"
    path = "/api/v1/namespaces/monitoring/services/prometheus-operated:9090/proxy/api/v1/query"
    up = lambda: json.loads(kube("get", "--raw", f"{path}?query={query}").stdout)["data"]["result"]  # noqa: E731
    check("isolation, Prometheus still measures it", wait("a scrape", up, 60) is not None)


def limits(namespace):
    def pod(memory="64Mi", **security):
        safe = {"runAsNonRoot": True, "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
                "seccompProfile": {"type": "RuntimeDefault"}}  # fmt: skip
        container = {"name": "x", "image": IMAGE, "securityContext": safe | security,
                     "resources": {"limits": {"memory": memory}}}  # fmt: skip
        body = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "x"},
                "spec": {"containers": [container]}}  # fmt: skip
        done = kube("create", "-n", namespace, "--dry-run=server", "-f", "-",
                    text=json.dumps(body), check=False)  # fmt: skip
        return done.returncode == 0

    check("limits, an ordinary pod is accepted", pod())
    check("limits, too much memory is refused", not pod(memory="2Gi"))
    check("limits, running as root is refused", not pod(runAsNonRoot=False))
    check("limits, a privileged pod is refused",
          not pod(privileged=True, allowPrivilegeEscalation=True))  # fmt: skip


def open_probe():
    kube("create", "namespace", PROBE)
    for name in ("probe", "probe2"):
        kube("run", name, "-n", PROBE, f"--image={IMAGE}", "--restart=Never")


def main():
    names = [f"{DISRUPTED}-dev", f"{SCALED}-production", f"{WORKER}-staging", PROBE]
    present = {n["metadata"]["name"] for n in read("get", "ns")["items"]}
    if left := present & set(names):
        sys.exit(f"Left over from another run, delete first: {', '.join(sorted(left))}")
    start = time.monotonic()
    try:
        scale = {"autoscaling.enabled": "true", "autoscaling.max": 4, "autoscaling.cpuPercent": 50,
                 "autoscaling.scaleDownSeconds": 15}  # fmt: skip
        with ThreadPoolExecutor(3) as pool:
            first = pool.submit(deploy, DISRUPTED, "dev")
            second = pool.submit(deploy, SCALED, "production", **scale)
            third = pool.submit(deploy, WORKER, "staging", workload="worker")
            pool.submit(open_probe).result()
            web, scaled, worker = first.result(), second.result(), third.result()
        kube("wait", "-n", PROBE, "--for=condition=Ready", "pod", "--all", "--timeout=80s")
        for namespace, service in ((web, DISRUPTED), (scaled, SCALED), (worker, WORKER)):
            took = wait(f"{service} to start", lambda n=namespace, s=service: healthy(n, s, 2), 90)
            check(f"{service} starts with 2 pods", took is not None)
        inside = pods(worker, WORKER)[0]["status"]["podIP"]
        check("isolation, a worker accepts no connection",
              not connects(PROBE, "probe", f"http://{inside}:8080/livez"))  # fmt: skip
        limits(web)
        isolation(web, DISRUPTED, scaled, SCALED)
        with ThreadPoolExecutor(2) as pool:
            for job in [pool.submit(disruptions, web, DISRUPTED),
                        pool.submit(scaling, scaled, SCALED)]:  # fmt: skip
                job.result()
    finally:
        kube("delete", "namespace", *names, "--ignore-not-found", "--wait=false")
    passed = all(results)
    print(f"{'PASS' if passed else 'FAIL'} in {time.monotonic() - start:.0f} s")
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
