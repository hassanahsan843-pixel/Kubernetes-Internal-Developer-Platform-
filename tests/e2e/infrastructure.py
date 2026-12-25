"""Ask for a database, a cache and storage through the platform, use them, and break things.

Usage: python tests/e2e/infrastructure.py SERVICE_ID
The service must run in dev and staging. Everything made here is deleted again.
"""

import json
import re
import subprocess
import sys
import time
import uuid
from base64 import b64decode
from contextlib import contextmanager
from pathlib import Path

from control_plane import Person

ROOT = Path(__file__).resolve().parents[2]
RUNNER = "idp-control-terraform-1"
PSQL = re.search(r"image: (postgres:\S+)", (ROOT / "compose.yaml").read_text("utf-8"))[1]
passed = []


def note(name, good, detail=""):
    passed.append(bool(good))
    print(f"{time.strftime('%H:%M:%S')} {'ok  ' if good else 'FAIL'} {name} {detail}", flush=True)


def run(*command, given=None, check=True, timeout=120):
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False,
                          cwd=ROOT, input=given, timeout=timeout)  # fmt: skip
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(command[:5])}: {done.stderr[-500:]}")
    return done


def kube(*command, **options):
    return run("kubectl", "--kubeconfig", ".kube/idp.yaml", *command, **options)


def runner(code):
    """Runs inside the runner, with the access that only it has."""
    return run("docker", "exec", "-i", RUNNER, "python", "-", given=code).stdout


def pod(namespace, app):
    found = kube("get", "pods", "-n", namespace, "-l", f"app={app}", "-o", "json").stdout
    ready = [
        p["metadata"]["name"]
        for p in json.loads(found)["items"]
        if p["status"]["phase"] == "Running" and "deletionTimestamp" not in p["metadata"]
    ]
    return ready[0]


def reaches(namespace, app, host, port):
    """Whether a program in that service gets a connection."""
    code = f"import socket; socket.create_connection(({host!r}, {port}), timeout=5)"
    done = kube("exec", "-n", namespace, pod(namespace, app), "-c", "app", "--", "python", "-c",
                code, check=False)  # fmt: skip
    if done.returncode and "timed out" not in done.stderr:
        raise RuntimeError(done.stderr[-300:])  # refused for a reason that proves nothing
    return done.returncode == 0


class Requests:
    def __init__(self, service):
        self.service, self.asker, self.approver = service, Person("devops"), Person("platform")
        seen = self.asker.call("GET", f"/services/{service}/environments/dev/resources")[1]
        self.name = seen["service"]
        # Only members of the owning team may ask. This one could also approve, so the test
        # shows that nobody approves their own request.
        team = self.asker.call("GET", f"/applications/{seen['application_id']}")[1]["owner_team_id"]
        member = f"/teams/{team}/members/{self.asker.me['id']}"
        status, reply = Person("admin").call("PUT", member)
        if status != 204:
            raise RuntimeError(f"joining the team: {status} {reply}")

    def ask(self, action="create", **body):
        if action == "create":
            body |= {"service_id": self.service, "environment": "dev"}
        status, made = self.asker.call(
            "POST", "/infrastructure/requests", {"action": action} | body
        )
        if status != 202:
            raise RuntimeError(f"{action}: {status} {made}")
        return made["id"]

    def get(self, request):
        return self.asker.call("GET", f"/infrastructure/requests/{request}")[1]

    def until(self, request, *states, seconds=600):
        end = time.monotonic() + seconds
        while (seen := self.get(request))["status"] not in states:
            over = seen["status"] in ("failed", "stale", "applied", "cancelled", "rejected")
            if over or time.monotonic() > end:
                raise RuntimeError(f"{seen['status']} instead of {states}: {seen['message']}")
            time.sleep(1)
        return seen

    def decide(self, request, person=None, **body):
        path = f"/infrastructure/requests/{request}/decision"
        return (person or self.approver).call("POST", path, {"decision": "approved"} | body)

    def approve(self, request, **body):
        self.until(request, "awaiting_approval")
        status, reply = self.decide(request, **body)
        if status != 200:
            raise RuntimeError(f"approval: {status} {reply}")

    def finish(self, request, **body):
        self.approve(request, **body)
        return self.until(request, "applied")

    def resource(self, name):
        path = f"/infrastructure/resources?service_id={self.service}"
        found = self.asker.call("GET", path)[1]
        return next((r for r in found if r["name"] == name), None)

    def next_plan(self, request):
        """The plan that replaced one that was thrown away."""
        end = time.monotonic() + 120
        while time.monotonic() < end:
            found = self.asker.call("GET", "/infrastructure/requests")[1]["items"]
            for item in found:
                if item["replaces_id"] == request:
                    return item["id"]
            time.sleep(1)
        raise RuntimeError("no new plan was made")


def secret(connection):
    place = connection["secret"]
    found = kube("get", "secret", place["name"], "-n", place["namespace"], "-o", "json").stdout
    data = json.loads(found)["data"]
    return {k: b64decode(v).decode() for k, v in data.items()}


def sql(requests, connection, query, mode="require"):
    """Signs in from inside the service's own pod, so its network rules apply."""
    namespace = f"{requests.name}-dev"
    custom = ROOT / f".tmp/{uuid.uuid4().hex}.json"
    custom.parent.mkdir(exist_ok=True)
    custom.write_text(json.dumps({"securityContext": {
        "runAsUser": 70, "runAsNonRoot": True, "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]}, "seccompProfile": {"type": "RuntimeDefault"},
    }}))  # fmt: skip
    address = (f"host={connection['host']} dbname={connection['database']} user=app "
               f"sslmode={mode} connect_timeout=8")  # fmt: skip
    # The password arrives on standard input, so it is in no object of the cluster.
    # Windows ends the line with one more character.
    script = ('PGPASSWORD=$(head -n 1 | tr -d "\\r"); export PGPASSWORD; '
              'exec psql "$0" -v ON_ERROR_STOP=1 -Atc "$1"')  # fmt: skip
    where, name = pod(namespace, requests.name), f"sql-{uuid.uuid4().hex[:8]}"
    try:
        # An approved exception takes some seconds to reach the cluster.
        end = time.monotonic() + 120
        while True:
            started = kube("debug", where, "-n", namespace, "-i", "-q", f"--container={name}",
                           f"--image={PSQL}", "--profile=restricted", f"--custom={custom}", "--",
                           "sh", "-c", script, address, query,
                           given=secret(connection)["password"] + "\n", check=False)  # fmt: skip
            if "denied the request" not in started.stderr or time.monotonic() > end:
                break
            time.sleep(3)
    finally:
        custom.unlink()
    # What a short program prints can be gone before kubectl listens, so read its log.
    end = time.monotonic() + 30
    while time.monotonic() < end:
        found = json.loads(kube("get", "pod", where, "-n", namespace, "-o", "json").stdout)
        for state in found["status"].get("ephemeralContainerStatuses", []):
            if state["name"] == name and "terminated" in state["state"]:
                return kube("logs", where, "-n", namespace, "-c", name).stdout.strip()
        time.sleep(1)
    raise RuntimeError(f"psql did not finish: {started.stderr[-300:]}")


def in_state(text):
    dump = run("docker", "compose", "exec", "-T", "postgres", "pg_dump", "-U", "postgres",
               "terraform_requests")  # fmt: skip
    return text in dump.stdout


def database(requests, name):
    start = time.monotonic()
    request = requests.ask(module="postgres-database", name=name, inputs={"storage_gb": 1})
    seen = requests.until(request, "awaiting_approval")
    note("plan is shown before anything happens", seen["plan"] and not seen["destructive"],
         [f"{c['action']} {c['resource']}" for c in seen["plan"]])  # fmt: skip
    empty = kube("get", "cluster.postgresql.cnpg.io", "-n", "data-dev", name, check=False)
    note("nothing exists yet", empty.returncode != 0)
    status, reply = requests.decide(request, requests.asker)
    note("own approval refused", (status, reply["code"]) == (403, "own_request"), reply["code"])
    requests.finish(request)
    item = requests.resource(name)
    connection = item["connection"]
    note("database is ready", item["status"] == "ready", f"in {time.monotonic() - start:.0f} s")
    made = sql(requests, connection, "CREATE TABLE orders (id int); INSERT INTO orders VALUES (7)")
    kept = sql(requests, connection, "SELECT id FROM orders")
    note("the service writes and reads", kept == "7", f"{made} {kept}")
    plain = sql(requests, connection, "SELECT 1", mode="disable")
    note("a connection without encryption is refused", "rejects connection" in plain, plain[-90:])
    password = secret(connection)["password"]
    note("password is not in Terraform's state",
         not in_state(password) and in_state(connection["host"]))  # fmt: skip
    return item


def isolation(requests, connection):
    host, port = connection["host"], connection["port"]
    note("own service connects", reaches(f"{requests.name}-dev", requests.name, host, port))
    others = {"the same service in staging": (f"{requests.name}-staging", requests.name),
              "another service in dev": ("sample-api-dev", "sample-api")}  # fmt: skip
    for who, place in others.items():
        note(f"refused: {who}", not reaches(*place, host, port))


def stale(requests, item):
    request = requests.ask("change", resource_id=item["id"], inputs={"size": "medium"})
    requests.until(request, "awaiting_approval")
    # Someone else's Terraform run writes the state after this plan was made.
    print(
        runner(f"""
import json
from app.infrastructure.terraform import Workspace
key = "request_{item["id"].replace("-", "")}"
inputs = {{"name": "{item["name"]}", "service": "{requests.name}", "environment": "dev"}}
with Workspace("postgres-database", key, inputs) as work:
    state = json.loads(work.run("state", "pull")[1])
    state["serial"] += 1
    (work.path / "new.tfstate").write_text(json.dumps(state))
    work.run("state", "push", "new.tfstate")
"""),
        end="",
    )
    before = cluster(item)["metadata"]["generation"]
    requests.approve(request)
    seen = requests.until(request, "stale")
    note("a stale plan is refused", cluster(item)["metadata"]["generation"] == before,
         seen["message"])  # fmt: skip
    again = requests.next_plan(request)
    seen = requests.until(again, "awaiting_approval")
    note("the new plan needs its own approval", seen["decided_by"] is None)
    requests.finish(again)
    memory = cluster(item)["spec"]["resources"]["limits"]["memory"]
    note("the new plan is applied", memory == "512Mi", memory)
    # A database with one copy restarts to change its size, and is away meanwhile.
    start = time.monotonic()
    while (kept := sql(requests, item["connection"], "SELECT id FROM orders")) != "7":
        if time.monotonic() - start > 120:
            break
    note("data is still there", kept == "7", f"{kept}, {time.monotonic() - start:.0f} s later")


def cluster(item):
    found = kube("get", "cluster.postgresql.cnpg.io", "-n", "data-dev", item["name"], "-o", "json")
    return json.loads(found.stdout)


def drift(requests, item):
    kube("delete", "networkpolicy", item["name"], "-n", "data-dev")
    runner(f"import uuid\nfrom app.infrastructure.service import check\n"
           f"check(uuid.UUID({item['id']!r}))")  # fmt: skip
    seen = requests.resource(item["name"])
    note("a change by hand is noticed", seen["drift"], seen["drift"])
    gone = kube("get", "networkpolicy", item["name"], "-n", "data-dev", check=False)
    note("looking does not change anything", gone.returncode != 0)
    requests.finish(requests.ask("repair", resource_id=item["id"]))
    back = kube("get", "networkpolicy", item["name"], "-n", "data-dev", check=False)
    note("and it is repaired",
         back.returncode == 0 and not requests.resource(item["name"])["drift"])  # fmt: skip


def killed(requests, module, name, kind):
    """The runner dies right after the cluster accepted the first objects."""
    request = requests.ask(module=module, name=name)
    requests.approve(request)
    end = time.monotonic() + 90
    while kube("get", kind, name, "-n", "data-dev", check=False).returncode:
        if time.monotonic() > end:
            raise RuntimeError("nothing was created")
    run("docker", "kill", RUNNER)
    run("docker", "start", RUNNER)
    note(f"{module}: killed in the middle", requests.get(request)["status"] == "applying")
    # The job queue notices the dead runner after a while and does the job again.
    requests.until(request, "stale", seconds=400)
    again = requests.next_plan(request)
    seen = requests.until(again, "awaiting_approval", "applied")
    if seen["status"] == "awaiting_approval":
        requests.finish(again)
    item = requests.resource(name)
    note(f"{module}: finished afterwards", item["status"] == "ready",
         [f"{c['action']} {c['resource']}" for c in seen["plan"]])  # fmt: skip
    return item


def cache_works(requests, item):
    code = """
import socket, sys, time
cache = socket.create_connection((sys.argv[1], 6379), 5)
password = sys.stdin.readline().strip()
cache.sendall(f"AUTH {password}\\r\\nSET a 1\\r\\nGET a\\r\\n".encode())
time.sleep(1)
print(cache.recv(200))
"""
    namespace = f"{requests.name}-dev"
    done = kube("exec", "-i", "-n", namespace, pod(namespace, requests.name), "-c", "app", "--",
                "python", "-c", code, item["connection"]["host"],
                given=secret(item["connection"])["password"] + "\n")  # fmt: skip
    answer = done.stdout.strip()
    note("the service uses the cache", answer == repr(b"+OK\r\n+OK\r\n$1\r\n1\r\n"), answer)


def storage_works(requests, item):
    place = f"{requests.name}-dev", requests.name
    note("the service reaches the storage", reaches(*place, item["connection"]["host"], 8333))


def delete(requests, item):
    request = requests.ask("delete", resource_id=item["id"])
    requests.until(request, "awaiting_approval")
    status, reply = requests.decide(request)
    note(f"deleting {item['name']} needs its name", (status, reply["code"]) == (
        422, "confirmation_needed"))  # fmt: skip
    requests.finish(request, confirm=item["name"])
    end = time.monotonic() + 90
    kinds = "clusters.postgresql.cnpg.io,pods,secrets,networkpolicies,services,pvc"
    while time.monotonic() < end:
        left = kube("get", kinds, "-n", "data-dev", "-l", f"idp/resource={item['name']}", "-o",
                    "name").stdout.split()  # fmt: skip
        if not left:
            break
        time.sleep(2)
    note("nothing is left", not left and requests.resource(item["name"]) is None, left)


@contextmanager
def foreign_images(requests):
    """The program psql is not one of the platform's images, so the test asks for an exception."""
    body = {"service_id": requests.service, "environment": "dev", "days": 1,
            "policy": "allowed-registries", "reason": "psql for the test"}  # fmt: skip
    status, made = requests.asker.call("POST", "/security/exceptions", body)
    if status != 201:
        raise RuntimeError(f"exception: {status} {made}")
    path, judge = f"/security/exceptions/{made['id']}", Person("security")
    said = {"decision": "approved", "comment": "For the length of the test"}
    status, reply = judge.call("POST", f"{path}/decision", said)
    if status != 200:
        raise RuntimeError(f"exception: {status} {reply}")
    try:
        yield
    finally:
        status, reply = judge.call("POST", f"{path}/end")
        note("the exception ends with the test", status == 200, reply if status != 200 else "")


def main():
    requests = Requests(sys.argv[1])
    with foreign_images(requests):
        everything(requests, uuid.uuid4().hex[:5])


def everything(requests, tag):
    item = database(requests, f"orders-{tag}")
    isolation(requests, item["connection"])
    stale(requests, item)
    drift(requests, item)
    delete(requests, item)
    second = killed(requests, "postgres-database", f"events-{tag}", "cluster.postgresql.cnpg.io")
    note("its database answers", sql(requests, second["connection"], "SELECT 2") == "2")
    cache = killed(requests, "redis-cache", f"cache-{tag}", "deployment")
    cache_works(requests, cache)
    note("its password is not in the state either",
         not in_state(secret(cache["connection"])["password"]))  # fmt: skip
    files = f"files-{tag}"
    requests.finish(requests.ask(module="object-storage", name=files, inputs={"storage_gb": 1}))
    storage_works(requests, requests.resource(files))
    for name in (second["name"], cache["name"], files):
        delete(requests, requests.resource(name))


if __name__ == "__main__":
    start = time.monotonic()
    main()
    print(f"{sum(passed)}/{len(passed)} passed in {time.monotonic() - start:.0f} s")
    sys.exit(0 if passed and all(passed) else 1)
