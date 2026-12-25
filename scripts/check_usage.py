"""Check what the platform asks Prometheus about use, with Prometheus' own test tool.

Usage: python scripts/check_usage.py
Made-up pods live, end and go silent in the hour from 1:00 to 2:00. The answers are compared
with values worked out by hand. Needs Docker, no cluster.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.usage.questions import GIB, MEASURED, QUERIES, VISITS, WEEKLY  # noqa: E402

IMAGE = "prom/prometheus:v3.17.0"  # the version in the cluster
STEP = 15  # seconds between two measurements


def pod(name, cpu, running, start=0, memory=None):
    """The series of one pod with one core and 1 GiB reserved."""
    here = f'namespace="shop-dev",pod="{name}"'
    app = f'{here},container="app"'
    asked = f"kube_pod_container_resource_requests{{{app},resource="
    return [
        (f"container_cpu_usage_seconds_total{{{app}}}", cpu),
        (f"container_network_receive_bytes_total{{{here}}}", cpu),
        (f"container_memory_working_set_bytes{{{app}}}", memory or f"{GIB}x480"),
        (f'kube_pod_status_phase{{{here},phase="Running"}}', running),
        (f"kube_pod_start_time{{{here}}}", running.replace("1x", f"{start}x")),
        (f'{asked}"cpu"}}', running),
        (f'{asked}"memory"}}', running.replace("1x", f"{GIB}x")),
    ]


def case(name, series, seen="1x480", **expected):
    """`expected` is in cores times seconds, core hours or GiB hours."""
    series = [*series, ('kube_pod_info{pod="any"}', seen)]
    tests = []
    for column, value in expected.items():
        query, unit = QUERIES[column]
        scale = 1 if column in ("cpu_used", "received") else unit
        tests.append({
            "expr": f"round(sum by (namespace) ({query}) / {scale}, 0.0001)", "eval_time": "2h",
            "exp_samples": [{"labels": '{namespace="shop-dev"}', "value": value}]})  # fmt: skip
    return {"name": name, "interval": f"{STEP}s", "promql_expr_test": tests,
            "input_series": [{"series": s, "values": v} for s, v in series]}  # fmt: skip


def cases():
    # One core all the time. Half of the two hours are before the hour that is asked about.
    old = pod("old", "0+15x480", "1x480")
    yield case("a pod that always runs", old, cpu_used=3600, received=3600, cpu_requested=1,
               memory_used=1, memory_requested=1)  # fmt: skip
    # Seen three times from 1:15 on, 12 seconds of work in all. increase() would say more.
    short = pod("check", "_x300 2 7 12", "_x300 1x2 stale", start=4500, memory=f"_x300 {GIB}x2")
    yield case("a pod that lives for 45 seconds", short, cpu_used=12, received=12,
               cpu_requested=0.0125, memory_used=0.0125, memory_requested=0.0125)  # fmt: skip
    # Its counter stood at 5000 when it was seen for the first time in this hour.
    late = pod("late", "_x360 5000+15x120", "1x480")
    yield case("an old pod that was not seen at first", late, cpu_used=1800, received=1800)
    # Two minutes without any numbers. It ran all the same.
    gap = "1x300 stale _x7 1x171"
    yield case("a short silence", pod("old", "0+15x480", gap), seen=gap,
               cpu_requested=1, memory_used=1, memory_requested=1)  # fmt: skip
    # From 1:30 on the computer is off.
    half = "1x360 stale"
    yield case("half an hour of silence", pod("old", "0+15x360", half), seen=half, cpu_used=1800,
               cpu_requested=0.5, memory_used=0.5, memory_requested=0.5)  # fmt: skip


def main():
    tests = list(cases())
    asked = {"measured": MEASURED, "visits": VISITS, **WEEKLY,
             **{name: query for name, (query, _) in QUERIES.items()}}  # fmt: skip
    rules = [{"record": f"check:{name}", "expr": query} for name, query in asked.items()]
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        # JSON is also YAML.
        Path(folder, "rules.json").write_text(
            json.dumps({"groups": [{"name": "usage", "rules": rules}]}))  # fmt: skip
        Path(folder, "tests.json").write_text(json.dumps({"tests": tests}))
        os.chmod(folder, 0o755)
        command = ["docker", "run", "--rm", "--network", "none", "-v", f"{folder}:/w:ro",
                   "-w", "/w", "--entrypoint", "promtool", IMAGE]  # fmt: skip
        for arguments in (["check", "rules", "rules.json"], ["test", "rules", "tests.json"]):
            done = subprocess.run([*command, *arguments], capture_output=True, text=True,
                                  check=False, encoding="utf-8")  # fmt: skip
            if done.returncode:
                sys.exit(f"FAIL {' '.join(arguments)}\n{done.stdout[-6000:]}{done.stderr[-3000:]}")
    print(f"PASS {len(asked)} questions, {len(tests)} cases: {', '.join(t['name'] for t in tests)}")


if __name__ == "__main__":
    main()
