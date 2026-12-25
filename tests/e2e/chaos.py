"""Take parts of the platform away while a service has visitors. Nothing may be claimed that is
not known, visitors may not notice, and everything must go on afterwards.

Usage: python tests/e2e/chaos.py SERVICE_ID [database signin cluster argocd gateway]

The service must run in dev. Only the cluster "idp" and the containers of idp-control are touched.
"""

import contextlib
import json
import sys
import time

from control_plane import Person
from releases import Lane, Traffic, kube, note, results, run


def until(seconds, look, every=1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            if found := look():
                return found
        time.sleep(every)
    return None


def answers(lane):
    return lane.person.call("GET", "/applications")[0] == 200


def visitors(traffic):
    note("visitors notice nothing", set(traffic.seen) == {200}, traffic.failed())


def database(lane):
    with Traffic(lane.host) as traffic:
        run("docker", "compose", "stop", "postgres")
        try:
            status, reply = lane.person.call("GET", "/applications")
            note("the API says that its database is away",
                 (status, reply.get("code")) == (503, "database_unavailable"), status)  # fmt: skip
        finally:
            run("docker", "compose", "start", "postgres")
        begin = time.monotonic()
        back = until(60, lambda: answers(lane))
        note("it works again by itself", bool(back), f"after {time.monotonic() - begin:.0f} s")
        released = lane.finish(lane.start())
        note("the worker goes on too", released["state"] == "succeeded", released["reason"])
    visitors(traffic)


def signin(lane):
    run("docker", "compose", "stop", "keycloak")
    try:
        note("people who are signed in go on", answers(lane))
        try:
            Person("developer")
            said = "signed in"
        except (OSError, TypeError) as error:
            said = repr(error)
        note("nobody new gets in", said != "signed in", said[:120])
    finally:
        run("docker", "compose", "start", "keycloak")
    note("signing in works again", bool(until(120, lambda: Person("developer"), 3)))


def cluster(lane):
    """The API of the cluster stops. Pods and the gateway go on without it."""
    node, file = "idp-control-plane", "/etc/kubernetes/manifests/kube-apiserver.yaml"
    path = f"{lane.base}/resources"
    with Traffic(lane.host) as traffic:
        run("docker", "exec", node, "mv", file, "/root/apiserver.yaml")
        try:
            seen = until(90, lambda: lane.person.call("GET", path)[1].get("health") == "unknown")
            note("the portal says unknown, not healthy", bool(seen), lane.person.call("GET", path))
            waiting = lane.start()
            time.sleep(20)
            state = lane.get(waiting)
            note("a release waits and claims nothing", not state["finished_at"], state["state"])
        finally:
            run("docker", "exec", node, "mv", "/root/apiserver.yaml", file)
        note("the cluster is back", bool(until(180, lambda: kube("get", "--raw", "/readyz"), 3)))
        done = lane.finish(waiting)
        note("the release ends correctly", done["state"] == "succeeded", done["reason"])
        note("with one commit", lane.commits(waiting) == 1)
    visitors(traffic)


def argocd(lane):
    name = "statefulset/argocd-application-controller"
    with Traffic(lane.host) as traffic:
        kube("scale", "-n", "argocd", name, "--replicas=0")
        try:
            kube("wait", "-n", "argocd", "--for=delete", "pod/argocd-application-controller-0",
                 "--timeout=60s", timeout=70)  # fmt: skip
            waiting = lane.start()
            state = until(90, lambda: (s := lane.get(waiting))["state"] == "syncing" and s)
            time.sleep(20)
            state = lane.get(waiting)
            note("a release waits for Argo CD", state["state"] == "syncing", state["state"])
        finally:
            kube("scale", "-n", "argocd", name, "--replicas=1")
        done = lane.finish(waiting)
        note("it goes on afterwards", done["state"] == "succeeded", done["reason"])
    visitors(traffic)


def gateway(lane):
    chosen = ("get", "pods", "-n", "envoy-gateway-system", "-l",
              "gateway.envoyproxy.io/owning-gateway-name=idp", "-o", "json")  # fmt: skip
    names = [p["metadata"]["name"] for p in json.loads(kube(*chosen))["items"]]
    with Traffic(lane.host) as traffic:
        time.sleep(2)
        kube("delete", "pod", "-n", "envoy-gateway-system", names[0], timeout=120)

        def whole():
            items = json.loads(kube(*chosen))["items"]
            ready = [all(c["ready"] for c in i["status"].get("containerStatuses", [{"ready": 0}]))
                     for i in items]  # fmt: skip
            return len(ready) == len(names) and all(ready)

        note("a second proxy is there again", bool(until(120, whole)))
    visitors(traffic)


if __name__ == "__main__":
    parts = {"database": database, "signin": signin, "cluster": cluster, "argocd": argocd,
             "gateway": gateway}  # fmt: skip
    if len(sys.argv) < 2 or set(sys.argv[2:]) - parts.keys():
        sys.exit(__doc__)
    if run("kubectl", "--kubeconfig", ".kube/idp.yaml", "config", "view", "-o",
           "jsonpath={.clusters[*].name}").strip() != "kind-idp":  # fmt: skip
        sys.exit("This is not the cluster idp.")
    dev = Lane(sys.argv[1], "dev", "canary")
    dev.strategy = dev.get(dev.place()["known_good"]["id"])["strategy"]
    for part in sys.argv[2:] or parts:
        print(f"== {part}", flush=True)
        parts[part](dev)
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL")
    sys.exit(not good)
