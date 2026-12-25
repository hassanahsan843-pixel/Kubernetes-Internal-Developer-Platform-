"""Failure scenarios R1 to R9 on a real service, through the platform's own API.

Usage: python tests/e2e/releases.py SERVICE_ID prepare|faults|missing|outage|kill|drift [--rounds N]

The service must contain the FAULT switch (see demo-fastapi-868940/app/faults.py).
Environments are used side by side, each with its own strategy, and steady requests
go through the gateway the whole time.
"""

import argparse
import collections
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from control_plane import Person

ROOT = Path(__file__).resolve().parents[2]
GITOPS = "Kubernetes-Internal-Dev-Platform/idp-gitops"
FAULTS = {  # what must be named as the cause
    "R1 crash": ("crash", ("progress", "ready", "unavailable", "timed out")),
    "R2 never ready": ("unready", ("progress", "ready", "unavailable", "timed out")),
    "R3 errors": ("errors", ("error", "business-check", "failed requests")),
    "R4 slow": ("slow", ("latency", "p95")),
    "R6 business": ("business", ("business-check", "failed requests")),
}
results = collections.defaultdict(list)
printing = threading.Lock()


def note(name, passed, detail=""):
    with printing:
        results[name].append(passed)
        print(f"{time.strftime('%H:%M:%S')} {'ok  ' if passed else 'FAIL'} {name}: {detail}",
              flush=True)  # fmt: skip


def run(*command, check=True, timeout=60):
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False,
                          cwd=ROOT, timeout=timeout)  # fmt: skip
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(command[:5])}: {done.stderr[-400:]}")
    return done.stdout


def kube(*command, **options):
    return run("kubectl", "--kubeconfig", ".kube/idp.yaml", *command, **options)


class Traffic:
    """What visitors of one environment see."""

    def __init__(self, host):
        self.host, self.seen, self.stop = host, [], threading.Event()
        self.broken = []
        self.threads = [threading.Thread(target=self.send, daemon=True) for _ in range(2)]

    def send(self):
        while not self.stop.is_set():
            request = urllib.request.Request("http://127.0.0.1:28080/hello/visitor",
                                             headers={"Host": self.host})  # fmt: skip
            try:
                with urllib.request.urlopen(request, timeout=5) as reply:
                    code = reply.status
            except urllib.error.HTTPError as error:
                code = error.code
            except OSError as error:
                code = repr(error)
            if code != 200:
                self.broken.append(f"{time.strftime('%H:%M:%S')} {code}")
            self.seen.append(code)
            self.stop.wait(0.3)

    def __enter__(self):
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()

    def failed(self, since=0):
        part = self.seen[since:]
        failed = sum(code != 200 for code in part)
        return f"{failed} of {len(part)} visitor requests failed {self.broken[:4] or ''}"


class Lane:
    """One environment of the service."""

    def __init__(self, service, environment, strategy):
        self.service, self.environment, self.strategy = service, environment, strategy
        self.person, self.approver = Person("devops"), Person("sre")
        self.base = f"/services/{service}/environments/{environment}"
        self.name = self.place()["service"]
        self.host = f"{self.name}.{environment}.idp.localhost"

    def place(self):
        return self.expect(200, "GET", f"{self.base}/deployment")

    def expect(self, status, method, path, body=None):
        got, reply = self.person.call(method, path, body)
        if got != status:
            raise RuntimeError(f"{method} {path}: {got} {reply}")
        return reply

    def settings(self, fault=""):
        # A new value each time, so every run is a release of its own.
        env = {"RUN": uuid.uuid4().hex[:8]} | ({"FAULT": fault} if fault else {})
        values = {"strategy": self.strategy, "env": env, "ready_seconds": 30, "replicas": 1,
                  "canary_steps": [50], "autoscaling": {"enabled": False},
                  "check": {"path": "/hello/idp", "expect": 200}}  # fmt: skip
        self.expect(201, "POST", f"{self.base}/config", {"values": values, "note": fault})

    def start(self, fault="", artifact=None):
        self.settings(fault)
        return self.release(artifact)

    def release(self, artifact=None, **more):
        """Release the newest settings as they are."""
        body = {"service_id": self.service, "environment": self.environment,
                "artifact_id": artifact or self.place()["builds"][0]["id"]} | more  # fmt: skip
        made = self.expect(202, "POST", "/deployments", body)
        if self.environment == "production":
            self.approve(made["id"])
        return made["id"]

    def approve(self, deployment):
        until = time.monotonic() + 90
        while (seen := self.get(deployment))["state"] != "awaiting_approval":
            if time.monotonic() > until or seen["finished_at"]:
                raise RuntimeError(f"no approval was asked for: {seen['state']} {seen['reason']}")
            time.sleep(1)
        path = f"/approvals/{seen['approval']['id']}/decision"
        status, reply = self.person.call("POST", path, {"decision": "approved"})
        note("own approval refused", (status, reply["code"]) == (403, "own_request"), str(status))
        status, reply = self.approver.call("POST", path, {"decision": "approved"})
        if status != 200:
            raise RuntimeError(f"approval: {status} {reply}")

    def get(self, deployment):
        return self.expect(200, "GET", f"/deployments/{deployment}")

    def finish(self, deployment, seconds=900, watch=None):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            try:
                seen = self.get(deployment)
            except OSError, RuntimeError:
                time.sleep(1)
                continue
            if watch:
                watch(self, seen)
            if seen["finished_at"]:
                return seen
            time.sleep(0.3 if watch else 1.5)
        raise RuntimeError(f"{deployment} did not finish: {seen['state']} {seen['observation']}")

    def commits(self, deployment):
        path = f"services/{self.name}/{self.environment}.json"
        found = run("gh", "api", f"repos/{GITOPS}/commits?path={path}&per_page=30")
        return sum(f"Deployment-Id: {deployment}" in c["commit"]["message"]
                   for c in json.loads(found))  # fmt: skip

    def answers(self):
        with Traffic(self.host) as traffic:
            time.sleep(3)
        return len(traffic.seen) > 5 and all(code == 200 for code in traffic.seen)


def components():
    """How often each part of the cluster itself has restarted."""
    found = json.loads(kube("get", "pods", "-A", "-o", "json"))["items"]
    own = ("argo-rollouts", "argocd", "envoy-gateway-system", "kube-system", "monitoring")
    return {p["metadata"]["name"]: sum(c["restartCount"] for c in p["status"]
                                       .get("containerStatuses", []))
            for p in found if p["metadata"]["namespace"] in own}  # fmt: skip


def calm():
    """Wait until programs on this computer no longer wait for memory."""
    until, said = time.monotonic() + 1800, False
    while time.monotonic() < until:
        text = run("docker", "exec", "idp-control-plane", "cat", "/proc/pressure/memory")
        if float(text.split("avg60=")[1].split()[0]) < 8:
            return
        if not said:
            print(
                f"{time.strftime('%H:%M:%S')} waiting: the computer is short of memory", flush=True
            )
            said = True
        time.sleep(10)
    raise RuntimeError("the computer stayed short of memory for 30 minutes")


def fairly(case):
    """Run a case. If it fails while a part of the cluster itself restarted, that says nothing
    about the platform, so it is announced and done again."""
    for attempt in range(4):
        calm()
        before = components()
        result = case()
        after = components()
        broken = sorted(n for n, count in after.items() if count > before.get(n, count))
        if result[1] or not broken or attempt == 3:
            return result
        # The result is shown all the same, so nothing is hidden by repeating it.
        print(f"{time.strftime('%H:%M:%S')} void {result[0]}: {broken} restarted meanwhile. "
              f"It failed with: {result[2]}", flush=True)  # fmt: skip
        calm()


def prepare(lanes):
    """One good release everywhere, the same image moving from one place to the next."""
    images = set()
    for lane in lanes:
        done = lane.finish(lane.start())
        images.add(done["image"])
        note(f"good release, {lane.strategy}", done["state"] == "succeeded",
             f"{done['state']} {done['reason'] or ''}")  # fmt: skip
    note("same image everywhere", len(images) == 1, images)


def faults(lanes, rounds):
    def work(lane, count):
        for _ in range(count):
            for name, (fault, causes) in FAULTS.items():
                note(*fairly(lambda n=name, f=fault, c=causes: one(lane, n, f, c)))

    def one(lane, name, fault, causes):
        known, start = lane.place()["known_good"]["id"], time.monotonic()
        with Traffic(lane.host) as traffic:
            done = lane.finish(lane.start(fault))
        reason = (done["reason"] or "").lower()
        checks = {
            "rolled back": done["state"] == "rolled_back",
            "cause named": any(cause in reason for cause in causes),
            "good version kept": lane.place()["known_good"]["id"] == known,
            "two commits": lane.commits(done["id"]) == 2,
            "answers afterwards": lane.answers(),
            # Some visitors meet the fault itself. None may be lost on the way.
            "no lost requests": not any(b[9:] in ("502", "503", "504")
                                        for b in traffic.broken),
        }  # fmt: skip
        wrong = [check for check, passed in checks.items() if not passed]
        return (f"{name}, {lane.strategy}", not wrong, f"{wrong or ''} "
                f"{done['state']} in {time.monotonic() - start:.0f} s, {traffic.failed()}. "
                f"{done['reason']}")  # fmt: skip

    with ThreadPoolExecutor(len(lanes)) as pool:
        for job in [pool.submit(work, *pair) for pair in zip(lanes, rounds, strict=True)]:
            if error := job.exception():
                note("every fault was tried", False, error)


def missing(lanes, rounds):
    """R5: an image that is not in the registry, although our records say it was verified."""
    lane, fake = lanes[0], uuid.uuid4()
    sql = (
        "INSERT INTO artifacts (id, service_id, run_id, commit_sha, status, image, digest, signer,"
        " components, vulnerabilities, scanned_at, verified_at) SELECT "
        f"'{fake}', service_id, run_id, '{fake.hex}00000000', 'verified', image, "
        f"'sha256:{fake.hex * 2}', signer, components, vulnerabilities, now(), now() "
        f"FROM artifacts WHERE service_id = '{lane.service}' AND status = 'verified' LIMIT 1"
    )
    database = ("docker", "compose", "exec", "-T", "postgres", "psql", "-U", "postgres", "idp",
                "-qc")  # fmt: skip
    run(*database, sql)
    try:
        for _ in range(rounds):
            done = lane.finish(lane.start(artifact=str(fake)))
            good = done["state"] == "rejected" and lane.commits(done["id"]) == 0
            note("R5 missing image", good, f"{done['state']}, no commit. {done['reason']}")
    finally:
        run(*database, f"UPDATE artifacts SET status = 'rejected' WHERE id = '{fake}'")


def prometheus(count):
    name = "monitoring-kube-prometheus-prometheus"
    patch = json.dumps({"spec": {"replicas": count}})
    kube("patch", "prometheus", name, "-n", "monitoring", "--type=merge", "-p", patch)
    kube("wait", "-n", "monitoring", f"prometheus/{name}", "--timeout=400s",
         f"--for=jsonpath={{.status.availableReplicas}}={count}", timeout=420)  # fmt: skip


def outage(lanes, rounds):
    """R7: no monitoring while a release waits for its checks."""

    def hold(lane, to_the_end):
        deployment, start, promoted = lane.start(), time.monotonic(), False
        while time.monotonic() - start < (900 if to_the_end else 130):
            seen = lane.get(deployment)
            promoted |= seen["state"] == "succeeded"
            if seen["finished_at"]:
                break
            time.sleep(3)
        return deployment, seen, promoted

    for number in range(rounds):
        prometheus(0)
        try:
            with ThreadPoolExecutor(len(lanes)) as pool:
                jobs = [pool.submit(hold, lane, number == 0) for lane in lanes]
                held = [job.result() for job in jobs]
        finally:
            prometheus(1)
        for lane, (deployment, seen, promoted) in zip(lanes, held, strict=True):
            ended = f"{seen['state']}, {seen['observation'] or seen['reason']}"
            note(f"R7 no monitoring, {lane.strategy}", not promoted and lane.answers(), ended)
            if number == 0:
                note(f"R7 goes back in the end, {lane.strategy}", seen["state"] == "rolled_back",
                     seen["reason"])  # fmt: skip
            else:
                done = lane.finish(deployment)
                note(f"R7 ends safely once monitoring is back, {lane.strategy}",
                     done["state"] in ("succeeded", "rolled_back"), done["state"])  # fmt: skip


def kill(lanes, rounds):
    """R8: the worker dies once in every state of every deployment."""
    kills, lock, struck = collections.Counter(), threading.Lock(), set()

    def watch(_, seen):
        key = seen["id"], seen["state"]
        with lock:
            if seen["finished_at"] or key in struck or seen["state"] == "awaiting_approval":
                return
            struck.add(key)
            kills[seen["state"]] += 1
            run("docker", "kill", "idp-control-worker-1")
            run("docker", "start", "idp-control-worker-1")

    def work(lane):
        for number in range(rounds):
            fault = "errors" if number % 2 else ""
            done = lane.finish(lane.start(fault), 1500, watch)
            wanted = ("rolled_back", 2) if fault else ("succeeded", 1)
            got = done["state"], lane.commits(done["id"])
            note(f"R8 killed worker, {lane.strategy}", got == wanted,
                 f"{got[0]} with {got[1]} commits {done['reason'] or ''}")  # fmt: skip

    with ThreadPoolExecutor(len(lanes)) as pool:
        for job in [pool.submit(work, lane) for lane in lanes]:
            job.result()
    print("kills by state:", dict(kills))


def drift(lanes, rounds):
    """R9: someone edits the running service by hand."""
    lane = lanes[0]
    place = ("-n", f"{lane.name}-{lane.environment}")

    def current():
        return json.loads(kube("get", "rollout", lane.name, *place, "-o", "json"))["spec"]

    wanted = current()
    image = wanted["template"]["spec"]["containers"][0]["image"]
    other = "docker.io/library/python@sha256:" + "0" * 64
    changes = {
        "replicas": [{"op": "replace", "path": "/spec/replicas", "value": 3}],
        "image": [{"op": "replace", "path": "/spec/template/spec/containers/0/image",
                   "value": other}],
    }  # fmt: skip
    # The release just before must not be taken for the cause.
    for _ in range(rounds):
        for name, change in changes.items():
            before, start = lane.place()["drift"], time.monotonic()
            kube("patch", "rollout", lane.name, *place, "--type=json", "-p", json.dumps(change))
            back = recorded = None
            while time.monotonic() - start < 120 and None in (back, recorded):
                spec = current()
                now = spec["replicas"], spec["template"]["spec"]["containers"][0]["image"]
                if back is None and now == (wanted["replicas"], image):
                    back = time.monotonic() - start
                if lane.place()["drift"][:1] != before[:1]:
                    recorded = time.monotonic() - start
                time.sleep(0.5)
            good = None not in (back, recorded) and lane.answers()
            took = [f"{t:.0f} s" if t is not None else "never" for t in (back, recorded)]
            note(f"R9 changed {name}", good, f"put back after {took[0]}, recorded after {took[1]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("service")
    actions = {f.__name__: f for f in (prepare, faults, missing, outage, kill, drift)}
    parser.add_argument("action", choices=actions)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    plan = {"dev": "canary", "staging": "bluegreen", "production": "rolling"}
    lanes = [Lane(args.service, name, strategy) for name, strategy in plan.items()]
    start = time.monotonic()
    if args.action == "prepare":
        prepare(lanes)
    elif args.action == "faults":
        faults(lanes, [-(-args.rounds // len(lanes))] * len(lanes))  # shared out, rounded up
    else:
        actions[args.action](lanes, args.rounds)
    print(f"\nafter {time.monotonic() - start:.0f} s")
    for name, passed in sorted(results.items()):
        print(f"{'PASS' if all(passed) else 'FAIL'} {sum(passed)}/{len(passed)} {name}")
    sys.exit(0 if all(all(passed) for passed in results.values()) else 1)


if __name__ == "__main__":
    main()
