"""The threat model on the running cluster.

Usage: python tests/e2e/security.py SERVICE_ID policies|network|secrets|locked

  policies  pods that break a rule are refused where they would start
  network   a service reaches nothing that is not its own
  secrets   a secret changes under visitors, goes back, and nobody else can read it
  locked    Vault restarts and is locked, and the services go on

The service must run in dev and staging.
"""

import copy
import json
import subprocess
import sys
import time
import uuid

from releases import ROOT, Lane, Traffic, kube, note, results, run

NAME = "ROTATION_TEST"
PORTAL = "ghcr.io/hassanahsan843-pixel/idp-portal@sha256:" \
    "3b7eac3cee92af597ac7dadbc422866f14fcbd1f37628088c2dd5a68a898ca54"  # fmt: skip
PYTHON = "/srv/.venv/bin/python"


def pods(lane):
    found = json.loads(kube("get", "pods", "-n", f"{lane.name}-{lane.environment}", "-l",
                            f"app={lane.name}", "-o", "json"))["items"]  # fmt: skip
    return [p for p in found if p["status"].get("phase") == "Running"
            and not p["metadata"].get("deletionTimestamp")]  # fmt: skip


def inside(lane, code, *values, pod=None):
    """Run a few lines in the service's own pod, with its network and its settings."""
    where = pod or pods(lane)[0]["metadata"]["name"]
    return kube("exec", "-n", f"{lane.name}-{lane.environment}", where, "-c", "app", "--",
                PYTHON, "-c", code, *values).strip()  # fmt: skip


def offer(item):
    """What the cluster says about a new object. Nothing is really made."""
    command = ["kubectl", "--kubeconfig", ".kube/idp.yaml", "create", "--dry-run=server", "-f", "-"]
    done = subprocess.run(command, input=json.dumps(item), capture_output=True, text=True,
                          encoding="utf-8", check=False, cwd=ROOT, timeout=60)  # fmt: skip
    return "" if done.returncode == 0 else done.stderr


def policies(lane):
    running = pods(lane)[0]
    pod = {"apiVersion": "v1", "kind": "Pod", "spec": copy.deepcopy(running["spec"]),
           "metadata": {"name": f"try-{uuid.uuid4().hex[:6]}", "labels": {"app": "try"},
                        "namespace": running["metadata"]["namespace"]}}  # fmt: skip
    pod["spec"].pop("nodeName", None)
    refused = offer(pod)
    note("what the platform deploys is accepted", not refused, refused[-300:])
    image = pod["spec"]["containers"][0]["image"]
    changes = {
        "require-non-root": lambda s, c: s["securityContext"].pop("runAsNonRoot"),
        "deny-privileged": lambda s, c: s.update(hostNetwork=True),
        "require-resources": lambda s, c: c["resources"].pop("limits"),
        "require-probes": lambda s, c: c.pop("readinessProbe"),
        "allowed-registries": lambda s, c: c.update(image="docker.io/library/nginx:latest"),
        # The platform's own portal: a real, signed image in an allowed place, but not from the
        # pipeline for services.
        "verify-signature": lambda s, c: c.update(image=PORTAL),
    }  # fmt: skip
    for policy, change in changes.items():
        bad = copy.deepcopy(pod)
        change(bad["spec"], bad["spec"]["containers"][0])
        said = offer(bad)
        # Kubernetes' own rule for pods comes first and stops some of these already.
        note(f"{policy} refuses", policy in said or "PodSecurity" in said,
             " ".join(said.split())[-170:] or "ACCEPTED")  # fmt: skip
    base = {"metadata": pod["metadata"]}
    service = {"apiVersion": "v1", "kind": "Service", **base,
               "spec": {"type": "NodePort", "ports": [{"port": 80}]}}  # fmt: skip
    note("restrict-public-services refuses", "restrict-public-services" in offer(service))
    route = {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute", **base,
             "spec": {"hostnames": ["shop.example.com"]}}  # fmt: skip
    note("restrict-public-routes refuses", "restrict-public-routes" in offer(route))
    note("the check used the running image", "@sha256:" in image, image[-20:])


def network(lane):
    code = ("import socket,sys\n"
            "for a in sys.argv[1:]:\n"
            "  h,p=a.rsplit(':',1)\n"
            "  try: socket.create_connection((h,int(p)),3).close(); print(a,'open')\n"
            "  except OSError as e: print(a,'closed')")  # fmt: skip
    own = f"{lane.name}.{lane.name}"
    others = [f"{own}-staging.svc:80", "vault.vault.svc:8200", "kubernetes.default.svc:443",
              "monitoring-grafana.monitoring.svc:80", "prometheus-operated.monitoring.svc:9090",
              "loki.monitoring.svc:3100", "argocd-server.argocd.svc:443",
              "169.254.169.254:80", "1.1.1.1:443"]  # fmt: skip
    said = inside(lane, code, *others, "alloy.monitoring.svc:4318").splitlines()
    reached = [line for line in said[:-1] if line.endswith("open")]
    note("nothing but its own is reachable", len(said) == 10 and not reached, reached or said)
    note("it can send its traces", said[-1].endswith("open"), said[-1])
    code = "import os; print(os.path.exists('/var/run/secrets/kubernetes.io/serviceaccount/token'))"
    note("it has no key for the cluster", inside(lane, code) == "False")


def value(lane, pod=None):
    return inside(lane, f"import os; print(os.environ.get('{NAME}'))", pod=pod)


def put(lane, text):
    seen = lane.expect(200, "PUT", f"{lane.base}/secrets/{NAME}", {"value": text})
    return next(i for i in seen["items"] if i["name"] == NAME)["version"]


def secrets(lane):
    old, new = f"old-{uuid.uuid4().hex}", f"new-{uuid.uuid4().hex}"
    put(lane, old)
    first = lane.finish(lane.start())
    note("a release with a secret succeeds", first["state"] == "succeeded", first["reason"])
    note("the service has the secret", value(lane) == old)
    with Traffic(lane.host) as traffic:
        time.sleep(3)
        put(lane, new)
        note("a new value does not reach it by surprise", value(lane) == old)
        second = lane.finish(lane.start())
        note("the change is an ordinary release", second["state"] == "succeeded", second["reason"])
        note("every pod has the new value",
             {value(lane, p["metadata"]["name"]) for p in pods(lane)} == {new})  # fmt: skip
        back = lane.expect(202, "POST", f"/deployments/{second['id']}/rollback", {"reason": "test"})
        third = lane.finish(back["id"])
        note("going back brings the old value", third["state"] == "succeeded"
             and value(lane) == old, third["reason"])  # fmt: skip
    note("no visitor noticed", set(traffic.seen) == {200}, traffic.failed())

    namespace = f"{lane.name}-{lane.environment}"
    thief = {"apiVersion": "external-secrets.io/v1", "kind": "ExternalSecret",
             "metadata": {"name": "try-thief", "namespace": f"{lane.name}-staging"},
             "spec": {"refreshPolicy": "OnChange",
                      "secretStoreRef": {"kind": "ClusterSecretStore", "name": "vault"},
                      "data": [{"secretKey": "X", "remoteRef": {"key": f"{namespace}/{NAME}",
                                                               "property": "value"}}]}}  # fmt: skip
    file = ROOT / ".tmp/thief.json"
    file.write_text(json.dumps(thief), "utf-8")
    try:
        kube("apply", "-f", str(file))
        until, said = time.monotonic() + 40, {}
        while time.monotonic() < until and not said:
            seen = json.loads(kube("get", "externalsecret", "try-thief", "-n",
                                   f"{lane.name}-staging", "-o", "json"))  # fmt: skip
            said = next(iter(seen.get("status", {}).get("conditions", [])), {})
            time.sleep(1)
        note("another place cannot read it", said.get("status") == "False", said.get("message"))
        note("and gets no copy", not kube("get", "secret", "try-thief", "-n",
                                          f"{lane.name}-staging", check=False))  # fmt: skip
    finally:
        kube("delete", "-f", str(file), "--ignore-not-found")
        file.unlink()
    note("the platform cannot read it back", "403" in platform(
        f"v._call('GET', 'services/data/{namespace}/{NAME}')"), "Vault answers 403")  # fmt: skip
    text = run("docker", "compose", "logs", "--since", "15m", "api", "worker")
    text += kube("logs", "-n", "vault", "vault-0", "--since=15m")
    text += run("git", "ls-remote", "origin")
    note("no log holds a value", old not in text and new not in text, f"{len(text)} characters")
    lane.expect(200, "DELETE", f"{lane.base}/secrets/{NAME}")


def platform(line):
    code = ("from app.environments.cluster import Cluster\nfrom app.secrets.vault import Vault\n"
            f"with Cluster() as c:\n  v = Vault(c)\n  v.sign_in()\n  try: print({line})\n"
            "  except Exception as e: print(repr(e))")  # fmt: skip
    return run("docker", "compose", "exec", "-T", "worker", "python", "-c", code)


def locked(lane):
    put(lane, "before")
    good = lane.finish(lane.start())
    note("a release with a secret succeeds", good["state"] == "succeeded", good["reason"])
    with Traffic(lane.host) as traffic:
        kube("delete", "pod", "vault-0", "-n", "vault", timeout=90)
        until, said = time.monotonic() + 120, ""
        while time.monotonic() < until and said != "locked":
            said = run(sys.executable, "scripts/vault.py", "status", check=False).strip()
            time.sleep(2)
        note("Vault is locked after a restart", said == "locked", said)
        status, reply = lane.person.call("PUT", f"{lane.base}/secrets/{NAME}", {"value": "after"})
        note("the platform says so", (status, reply.get("code")) == (503, "vault_sealed"), reply)
        note("visitors noticed nothing", set(traffic.seen) == {200}, traffic.failed())
        gone = pods(lane)[0]["metadata"]["name"]
        kube("delete", "pod", gone, "-n", f"{lane.name}-{lane.environment}", timeout=90)
        until, ready = time.monotonic() + 90, []
        while time.monotonic() < until and not ready:
            ready = [p for p in pods(lane) if all(c["ready"] for c
                                                  in p["status"]["containerStatuses"])]  # fmt: skip
            time.sleep(1)
        note("a new pod still starts with its secret",
             bool(ready) and value(lane, ready[0]["metadata"]["name"]) == "before")  # fmt: skip
        run(sys.executable, "scripts/vault.py", "unlock", timeout=120)
    note("unlocking brings it back", put(lane, "after") > 1)
    lane.expect(200, "DELETE", f"{lane.base}/secrets/{NAME}")


if __name__ == "__main__":
    parts = {"policies": policies, "network": network, "secrets": secrets, "locked": locked}
    if len(sys.argv) != 3 or sys.argv[2] not in parts:
        sys.exit(__doc__)
    dev = Lane(sys.argv[1], "dev", "canary")
    known = dev.place()["known_good"]
    dev.strategy = known["strategy"] if known else "canary"
    parts[sys.argv[2]](dev)
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL")
    sys.exit(not good)
