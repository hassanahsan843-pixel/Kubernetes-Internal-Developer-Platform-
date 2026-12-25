"""Compare the stored hourly use with raw measurements, and accept one suggestion for real.

Usage: python tests/e2e/usage.py SERVICE_ID [compare [HOURS] | suggestion]

The platform lets Prometheus add up each hour. Here every single measurement is read and added
up by hand, so a mistake in those questions would show. They may differ by 2%.
"""

import json
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from control_plane import Person
from releases import Lane, kube, note, results, run
from reliability import ask

GIB = 2**30
TIGHT = 88  # MB. The demo service uses about 78 of them
REQUESTS = "kube_pod_container_resource_requests"
COLUMNS = {
    "cpu_used": ("container_cpu_usage_seconds_total", ',container!=""', "counter", 3600),
    "cpu_requested": (REQUESTS, ',resource="cpu"', "gauge", 1),
    "memory_used": ("container_memory_working_set_bytes", ',container!=""', "gauge", GIB),
    "memory_requested": (REQUESTS, ',resource="memory"', "gauge", GIB),
    "received": ("container_network_receive_bytes_total", "", "counter", GIB),
    "sent": ("container_network_transmit_bytes_total", "", "counter", GIB),
}  # fmt: skip


def raw(metric, more, namespace, end, seconds=3600):
    """Every measurement of one hour, by series."""
    found = ask("query", query=f'{metric}{{namespace="{namespace}"{more}}}[{seconds}s]',
                time=end.timestamp())  # fmt: skip
    return [(s["metric"], [(at, float(v)) for at, v in s["values"]]) for s in found["result"]]


def gap(end):
    """The longest time in this hour without numbers about pods, or about what they use."""
    longest = 0.0
    for source in ("kube_node_info", 'container_memory_working_set_bytes{namespace="kube-system"}'):
        found = ask("query", query=f"{source}[3600s]", time=end.timestamp())["result"]
        times = {at for series in found for at, _ in series["values"]}
        times = sorted(times | {end.timestamp() - 3600, end.timestamp()})
        longest = max(longest, *(b - a for a, b in zip(times, times[1:], strict=False)))
    return longest


def running(namespace, end):
    """For each pod, the times at which it ran."""
    phases = raw("kube_pod_status_phase", ',phase="Running"', namespace, end)
    return {m["pod"]: {round(at) for at, v in values if v == 1} for m, values in phases}


def by_hand(kind, series, alive, end):
    total, start = 0.0, end.timestamp() - 3600
    for labels, measured in series:
        values = measured
        if labels["__name__"].startswith("kube_"):
            ran = alive.get(labels["pod"], ())
            values = [(at, v) for at, v in measured if round(at) in ran]
        if not values:
            continue
        times = [at for at, _ in values]
        step = (times[-1] - times[0]) / (len(values) - 1) if len(values) > 1 else 15
        if kind == "counter":
            total += sum(max(b - a, 0) if b >= a else b
                         for (_, a), (_, b) in zip(values, values[1:], strict=False))  # fmt: skip
            pace = (values[-1][1] - values[0][1]) / max(times[-1] - times[0], 1)
            if labels["pod"] in alive and min(alive[labels["pod"]]) - start > 20:
                total += values[0][1]  # a new pod: it began at zero
            else:
                total += pace * min(times[0] - start, step)
            if end.timestamp() - times[-1] < step:
                total += pace * (end.timestamp() - times[-1])
            continue
        # Between two measurements it is halfway. Each end reaches half a step further.
        area = sum((a + b) / 2 * (after - at)
                   for (at, a), (after, b) in zip(values, values[1:], strict=False))  # fmt: skip
        area += values[0][1] * min(times[0] - start, step / 2)
        area += values[-1][1] * min(end.timestamp() - times[-1], step / 2)
        total += area / 3600
    return total


def stored(namespace, hour):
    sql = ("SELECT row_to_json(u) FROM resource_usage u JOIN service_environments e "
           "ON e.id = u.service_environment_id "
           f"WHERE e.namespace = '{namespace}' AND u.hour = '{hour.isoformat()}'")  # fmt: skip
    text = run("docker", "compose", "exec", "-T", "postgres", "psql", "-U", "postgres", "idp",
               "-Atc", sql)  # fmt: skip
    return json.loads(text) if text.strip() else None


def compare(name, hours):
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    worst, checked = defaultdict(float), 0
    ends = {n: now - (n - 1) * timedelta(hours=1) for n in range(1, hours + 1)}
    gaps = {n: gap(end) for n, end in ends.items()}
    whole = [n for n, longest in gaps.items() if longest <= 150]
    for n in sorted(gaps.keys() - set(whole)):
        print(f"  the hour before {ends[n]:%d %b %H:%M} is left out: Prometheus read nothing for "
              f"{gaps[n]:.0f} s, so nobody knows the truth")  # fmt: skip
    for environment in ("dev", "staging", "production"):
        namespace = f"{name}-{environment}"
        for n in whole:
            hour = now - n * timedelta(hours=1)
            held = stored(namespace, hour)
            if not held:
                continue
            alive = running(namespace, hour + timedelta(hours=1))
            for column, (metric, more, kind, unit) in COLUMNS.items():
                end = hour + timedelta(hours=1)
                hand = by_hand(kind, raw(metric, more, namespace, end), alive, end) / unit
                if hand < 1e-6:
                    continue
                off = abs(held[column] - hand) / hand
                worst[column] = max(worst[column], off)
                checked += 1
                if off > 0.02:
                    print(f"  {namespace} {hour:%H:%M} {column}: {held[column]:.6g} stored, "
                          f"{hand:.6g} by hand")  # fmt: skip
    note("something was compared", checked > 0, f"{checked} numbers")
    for column in COLUMNS:
        note(f"{column} is right within 2%", worst[column] <= 0.02, f"at most {worst[column]:.2%}")


def suggestion(service):
    """A service with far too little room gets a suggestion, and it becomes a tracked change."""
    lane = Lane(service, "dev", "canary")
    person = lane.person
    before = person.call("GET", f"{lane.base}/config")[1]["current"]["values"]

    def release(values):
        lane.expect(201, "POST", f"{lane.base}/config", {"values": values, "note": "usage test"})
        return deploy()

    def deploy():
        return lane.finish(lane.release())["state"] == "succeeded"

    def limit():
        text = kube("get", "pods", "-n", f"{lane.name}-dev", "-l", f"app={lane.name}",
                    "--field-selector=status.phase=Running", "-o", "json")  # fmt: skip
        pods = json.loads(text)["items"]
        return {p["spec"]["containers"][0]["resources"]["limits"]["memory"] for p in pods}

    try:
        note("the service runs with little room", release(before | {"memory_mb": TIGHT}), limit())
        # The platform does this every hour.
        run("docker", "compose", "exec", "-T", "worker", "python", "-c",
            "from app.workers.jobs import usage; usage.advise()")  # fmt: skip
        found = person.call("GET", "/analytics/recommendations")[1]
        mine = [one for one in found if one["service_id"] == service and one["can_accept"]
                and one["environment"] == "dev" and one["rule"] == "memory-risk"]  # fmt: skip
        note("the platform suggests more", len(mine) == 1, mine and mine[0]["evidence"])
        version = person.call("GET", f"{lane.base}/config")[1]["current"]["version"]
        done = lane.expect(200, "POST", f"/analytics/recommendations/{mine[0]['id']}/accept")
        current = person.call("GET", f"{lane.base}/config")[1]["current"]
        note("accepting it makes a new version of the settings",
             current["version"] == version + 1 == done["config_version"],
             f"{current['created_by']}: {current['note']}")  # fmt: skip
        want = current["values"]["memory_mb"]
        note("nothing changes until somebody releases it", limit() == {f"{TIGHT}Mi"}, limit())
        note("the release brings it to the cluster", deploy() and limit() == {f"{want}Mi"}, limit())
    finally:
        lane.expect(201, "POST", f"{lane.base}/config",
                    {"values": before, "note": "usage test over"})  # fmt: skip


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    started = time.monotonic()
    service, part, hours = (*sys.argv[1:4], "", "")[:3]
    if part != "suggestion":
        path = f"/services/{service}/environments/dev/deployment"
        compare(Person("devops").call("GET", path)[1]["service"], int(hours or 6))
    if part != "compare":
        suggestion(service)
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL", f"after {time.monotonic() - started:.0f} s")
    sys.exit(not good)
