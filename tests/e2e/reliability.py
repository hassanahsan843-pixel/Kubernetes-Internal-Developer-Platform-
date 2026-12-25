"""Break a service in production and follow the outage from the first alert to the closed incident.

Usage: python tests/e2e/reliability.py SERVICE_ID errors|down

  errors  the release passes its checks and starts to answer every request with an error later
  down    the release passes its checks and its pods stop being ready later

The service must contain the FAULT switch with the values "late-errors" and "late-down".
"""

import json
import sys
import time
import urllib.parse
from datetime import UTC, datetime

from control_plane import Person
from releases import Lane, Traffic, kube, note, results

PROMETHEUS = "/api/v1/namespaces/monitoring/services"
PROMETHEUS += "/prometheus-operated:9090/proxy/api/v1"


def ask(path, **query):
    address = f"{PROMETHEUS}/{path}?{urllib.parse.urlencode(query)}"
    return json.loads(kube("get", "--raw", address, timeout=60))["data"]


def until(seconds, look, every=2):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := look():
            return found
        time.sleep(every)
    return None


class Production(Lane):
    """A site reliability engineer releases here, because the budget may be used up."""

    def __init__(self, service):
        super().__init__(service, "production", "canary")
        # Changing the strategy of a running service would interrupt it, so the platform refuses.
        known = self.place()["known_good"]
        if known:
            self.strategy = self.get(known["id"])["strategy"]
        self.owner = self.person  # changes the settings of the service
        self.person, self.approver = Person("sre"), Person("devops")

    def start(self, fault=""):
        self.person, engineer = self.owner, self.person
        try:
            self.settings(fault)
        finally:
            self.person = engineer
        body = {"service_id": self.service, "environment": "production", "test": True,
                "artifact_id": self.place()["builds"][0]["id"],
                "override_reason": "Planned outage test"}  # fmt: skip
        made = self.expect(202, "POST", "/deployments", body)
        self.approve(made["id"])
        return made["id"]

    def incidents(self):
        items = self.expect(200, "GET", "/incidents?state=all&limit=50")["items"]
        return [i for i in items if (i["service_id"], i["environment"])
                == (self.service, "production")]  # fmt: skip


def objective(lane):
    """The availability objective of the service, with its alerts loaded in the cluster."""
    found = [o for o in lane.expect(200, "GET", "/slos") if o["service_id"] == lane.service
             and (o["environment"], o["kind"]) == ("production", "availability")]  # fmt: skip
    body = {"service_id": lane.service, "environment": "production", "kind": "availability",
            "objective": 99.5, "window_days": 30}  # fmt: skip
    slo = found[0] if found else lane.expect(201, "POST", "/slos", body)
    namespace = f"{lane.name}-production"

    def loaded():
        rules = [r for g in ask("rules", type="alert")["groups"] for r in g["rules"]]
        return any(r["labels"].get("namespace") == namespace and r["health"] == "ok"
                   and r["name"] == "ErrorBudgetBurn" for r in rules)  # fmt: skip

    note("the alerts of the objective run in the cluster", bool(until(420, loaded, 5)), namespace)
    return slo["id"]


def outage(lane, slo, kind):
    before = {i["id"] for i in lane.incidents()}
    open_now = [i["number"] for i in lane.incidents() if i["state"] not in ("resolved", "closed")]
    if open_now:
        sys.exit(f"Close the open incidents {open_now} first.")

    def bad():
        budget = lane.expect(200, "GET", f"/slos/{slo}/budget")
        return budget["total"] - budget["good"]

    # Whatever happened earlier must be counted before, or it would look like part of this outage.
    begin = datetime.now(UTC).isoformat()

    def measured():
        at = lane.expect(200, "GET", f"/slos/{slo}/budget")["measured_at"]
        return at and datetime.fromisoformat(at) > datetime.fromisoformat(begin)

    until(400, measured, 5)
    counted = bad()
    # Prometheus estimates the edges of each hour, so failures from shortly before move by up to
    # 2% when they are measured again. A few new ones cannot be told apart from that.
    place = f'envoy_cluster_name=~"httproute/{lane.name}-production/.+"'
    recent = ask("query", query=f"sum(increase(envoy_cluster_upstream_rq_xx{{{place},"
                 'envoy_response_code_class="5"}[2h]))')["result"]  # fmt: skip
    slack = 2 + 0.02 * (float(recent[0]["value"][1]) if recent else 0)
    with Traffic(lane.host) as traffic:
        time.sleep(30)
        guilty = lane.finish(lane.start(f"late-{kind}"))
        note("the faulty release passes its checks", guilty["state"] == "succeeded",
             guilty["reason"])  # fmt: skip
        if guilty["state"] != "succeeded":
            return

        def unready():
            chosen = ("-n", f"{lane.name}-production", "-l", f"idp/release={guilty['id']}")
            pods = json.loads(kube("get", "pods", *chosen, "-o", "json"))["items"]
            return pods and not any(c["ready"] for p in pods
                                    for c in p["status"]["containerStatuses"])  # fmt: skip

        if kind == "errors":
            began = until(600, lambda: [c for c in traffic.seen[-8:] if c != 200][3:], 0.5)
            note("visitors get errors", bool(began), traffic.failed())
        else:
            # The gateway still sends visitors to a pod that is not ready if there is no other.
            # This one still answers, so only the cluster knows that something is wrong.
            note("no pod is ready any more", bool(until(600, unready, 2)), traffic.failed())
        started = datetime.now(UTC)

        def opened():
            return [i for i in lane.incidents() if i["id"] not in before]

        new = until(600, opened)
        note("an incident opens by itself", bool(new))
        if not new:
            return
        incident = f"/incidents/{new[0]['id']}"
        took = (datetime.now(UTC) - started).total_seconds()
        note("it opens within five minutes", took < 300, f"{took:.0f} s")
        note("it names the responsible release", new[0]["deployment_id"] == guilty["id"],
             new[0]["title"])  # fmt: skip
        lane.expect(200, "POST", f"{incident}/transition", {"state": "acknowledged"})
        time.sleep(60)  # more alerts join in
        repair = lane.finish(lane.start())
        note("a repair is released", repair["state"] == "succeeded", repair["reason"])
        time.sleep(20)
        recovered = until(900, lambda: lane.expect(200, "GET", incident)["recovered_at"], 5)
        note("the incident sees the recovery", bool(recovered), recovered)
        note("visitors get answers again", set(traffic.seen[-20:]) == {200}, traffic.seen[-3:])
    seen = lane.expect(200, "GET", incident)
    note("one outage is one incident", len(opened()) == 1, [i["title"] for i in opened()])
    print("alerts:", [e["message"] for e in seen["events"] if e["kind"] == "alert"], flush=True)

    failed = sum(code != 200 for code in traffic.seen)
    until(420, lambda: bad() >= counted + 0.9 * failed - slack, 10)
    found = bad() - counted
    note("the budget counts what visitors saw", 0.9 * failed - slack <= found
         <= 1.1 * failed + slack, f"{found:.0f} counted, {failed} seen by visitors, "
         f"{slack:.0f} uncertain")  # fmt: skip
    close(lane, incident, seen["severity"])


def close(lane, incident, severity):
    lane.expect(200, "POST", f"{incident}/transition", {"state": "resolved"})
    if severity <= 2:  # a lesser one may be closed without a report
        status, reply = lane.person.call("POST", f"{incident}/transition", {"state": "closed"})
        note("a serious incident needs its report", status in (409, 422), f"{status} {reply}")
    text = lane.expect(200, "GET", f"{incident}/report")["text"]
    if severity <= 2:
        status, reply = lane.person.call("PUT", f"{incident}/report", {"text": text})
        note("an unfinished report is refused", status == 422, f"{status} {reply}")
    text = text.replace("TODO", "This outage was made on purpose, to test the platform.")
    lane.expect(200, "PUT", f"{incident}/report", {"text": text})
    if lane.expect(200, "GET", incident)["state"] != "closed":
        lane.expect(200, "POST", f"{incident}/transition", {"state": "closed"})
    note("the incident is closed", lane.expect(200, "GET", incident)["state"] == "closed")


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in ("errors", "down"):
        sys.exit(__doc__)
    lane = Production(sys.argv[1])
    outage(lane, objective(lane), sys.argv[2])
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL")
    sys.exit(not good)


if __name__ == "__main__":
    main()
