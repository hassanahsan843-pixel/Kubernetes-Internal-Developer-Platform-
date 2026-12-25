"""Compare the stored hourly use with raw measurements, and accept one suggestion for real.

Usage: python tests/e2e/usage.py SERVICE_ID [HOURS]

The platform lets Prometheus add up each hour. Here every single measurement is read and added
up by hand, so a mistake in those questions would show. They may differ by 2%.
"""

import json
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from control_plane import Person
from releases import kube, note, results, run
from reliability import ask

GIB = 2**30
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


def running(namespace, end):
    """For each pod, the times at which it ran."""
    phases = raw("kube_pod_status_phase", ',phase="Running"', namespace, end)
    return {m["pod"]: {round(at) for at, v in values if v == 1} for m, values in phases}


def by_hand(kind, series, alive, end):
    total, start = 0.0, end.timestamp() - 3600
    for labels, values in series:
        if kind == "counter":
            grown = sum(max(b - a, 0) if b >= a else b
                        for (_, a), (_, b) in zip(values, values[1:], strict=False))  # fmt: skip
            # Between the edge of the hour and the nearest measurement it grew at the same pace.
            covered = values[-1][0] - values[0][0]
            step = covered / max(len(values) - 1, 1)
            missing = sum(gap for gap in (values[0][0] - start, end.timestamp() - values[-1][0])
                          if gap < 1.1 * step)  # fmt: skip
            total += grown * (1 + missing / covered) if covered else 0
            continue
        if labels["__name__"].startswith("kube_"):
            ran = alive.get(labels["pod"], ())
            seen = [(at, v) for at, v in values if round(at) in ran]
        else:
            seen = values
        for (at, v), (after, _) in zip(seen, seen[1:] + [(end.timestamp(), 0)], strict=False):
            total += v * min(after - at, 60) / 3600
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
    for environment in ("dev", "staging", "production"):
        namespace = f"{name}-{environment}"
        for n in range(1, hours + 1):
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
    person = Person("devops")
    found = person.call("GET", "/analytics/recommendations")[1]
    mine = [i for i in found if i["service_id"] == service and i["can_accept"]]
    if not mine:
        print("no suggestion for this service now", flush=True)
        return
    one = mine[0]
    path = f"/services/{service}/environments/{one['environment']}/config"
    before = person.call("GET", path)[1]["current"]["version"]
    status, done = person.call("POST", f"/analytics/recommendations/{one['id']}/accept")
    current = person.call("GET", path)[1]["current"]
    saved = current["version"] == before + 1 == done["config_version"]
    note("accepting it makes a new version of the settings", status == 200 and saved,
         current["note"])  # fmt: skip


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    started = time.monotonic()
    label = Person("devops").call("GET", f"/services/{sys.argv[1]}/environments/dev/deployment")[1]
    kube("version")
    compare(label["service"], int(sys.argv[2]) if len(sys.argv) > 2 else 6)
    suggestion(sys.argv[1])
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL", f"after {time.monotonic() - started:.0f} s")
    sys.exit(not good)
