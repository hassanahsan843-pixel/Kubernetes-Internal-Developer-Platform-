"""Check the alert rules that the platform generates, with Prometheus' own test tool.

Usage: python scripts/check_slo_rules.py
Feeds made-up traffic to the rules and compares numbers and alerts with values worked out by
hand. Needs Docker, no cluster.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.reliability import slo  # noqa: E402

IMAGE = "prom/prometheus:v3.17.0"  # the version in the cluster
PLACE = 'envoy_cluster_name="httproute/shop-production/shop/rule/0"'
RATE = 600  # requests per minute


def target(number, **changes):
    values = {"id": UUID(int=number), "kind": "availability", "objective": 99.9,
              "threshold_ms": None, "service": "shop", "environment": "production",
              "worker": False}  # fmt: skip
    return slo.Target(**values | changes)


WEB = target(1)
SLOW = target(2, kind="latency", objective=99.0, threshold_ms=250)
WORK = target(3, objective=99.0, service="mail", worker=True)


def web(good, bad):
    name = "envoy_cluster_upstream_rq_xx"
    return [
        {"series": f'{name}{{{PLACE},envoy_response_code_class="2"}}', "values": good},
        {"series": f'{name}{{{PLACE},envoy_response_code_class="5"}}', "values": bad},
    ]


def case(name, item, series, burning, numbers=()):
    """`burning` lists (minute, names of the alerts that must fire then, and no others)."""
    labels = {"slo": str(item.id), "kind": item.kind, "service": item.service,
              "environment": item.environment, "namespace": item.namespace}  # fmt: skip
    text = {burn: slo.summary(item, burn, rate, long) for burn, rate, long, _ in slo.BURNS}
    return {
        "name": name, "interval": "1m", "input_series": series,
        "alert_rule_test": [
            {"eval_time": f"{minute}m", "alertname": "ErrorBudgetBurn", "exp_alerts": [
                {"exp_labels": labels | {"burn": burn}, "exp_annotations": {"summary": text[burn]}}
                for burn in names]}
            for minute, names in burning
        ],
        "promql_expr_test": [
            {"expr": f'round({record}{{slo="{item.id}"}}, 0.0001)', "eval_time": f"{minute}m",
             "exp_samples": [{"labels": json_labels(labels), "value": value}]}
            for minute, record, value in numbers
        ],
    }  # fmt: skip


def json_labels(labels):
    return "{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}"


def cases():
    steady, none = f"0+{RATE}x600", "0x600"
    # A total outage from minute 120 to 130. The fast alert needs 1.44% of the 36,000 requests
    # of an hour, which is 518 failures or 52 seconds. Five minutes after the end it is over.
    outage = web(f"0+{RATE}x120 {120 * RATE}x10 {120 * RATE}+{RATE}x400", f"0x120 0+{RATE}x10 "
                 f"{10 * RATE}x400")  # fmt: skip
    yield case("a healthy service", WEB, web(steady, none), [(120, []), (500, [])],
               [(120, "slo:error_ratio:rate1h", 0)])  # fmt: skip
    yield case("an outage", WEB, outage, [
        (120, []), (122, ["fast", "medium", "slow"]), (137, ["slow"])
    ], [(130, "slo:error_ratio:rate5m", 1)])  # fmt: skip
    # The same outage, but afterwards nobody visits. That does not prove a recovery.
    silence = web(f"0+{RATE}x120 {120 * RATE}x410", f"0x120 0+{RATE}x10 {10 * RATE}x400")
    yield case("an outage and then silence", WEB, silence, [(137, ["medium", "slow"])])
    # Repaired, ten minutes of good answers, and then nobody visits. The outage stays over.
    quiet = web(f"0+{RATE}x120 {120 * RATE}x10 {120 * RATE}+{RATE}x10 {130 * RATE}x390",
                f"0x120 0+{RATE}x10 {10 * RATE}x400")  # fmt: skip
    yield case("a repair and then silence", WEB, quiet, [
        (140, ["slow"]), (149, ["slow"]), (155, ["slow"]), (165, ["slow"])])  # fmt: skip
    # 1 in 100 fails: ten times the budget. That is over 6 and under 14.4.
    yield case("a tenth too fast for the fast alert", WEB, web("0+594x600", "0+6x600"),
               [(400, ["medium", "slow"])], [(400, "slo:error_ratio:rate6h", 0.01)])  # fmt: skip
    # 1 in 500 fails: twice the budget.
    yield case("a slow leak", WEB, web("0+599x600", "0+1x600"), [(400, ["slow"])],
               [(400, "slo:error_ratio:rate1h", 0.0017)])  # fmt: skip
    # Three requests in the whole time, all failed.
    yield case("hardly any traffic", WEB, web("0x600", "0x100 1 2 3x497"), [(104, []), (300, [])])
    yield case("no traffic", WEB, web("50x600", "9x600"), [(300, [])])
    yield case("no failure was ever counted", WEB, web(steady, none)[:1], [(300, [])],
               [(300, "slo:error_ratio:rate1h", 0)])  # fmt: skip
    # Half of the requests take longer than 250 ms: 50 times the budget of 1%.
    times = "envoy_cluster_upstream_rq_time"
    yield case("slow answers", SLOW, [
        {"series": f"{times}_count{{{PLACE}}}", "values": steady},
        {"series": f'{times}_bucket{{{PLACE},le="250"}}', "values": f"0+{RATE // 2}x600"},
        {"series": f'{times}_bucket{{{PLACE},le="500"}}', "values": steady},
    ], [(400, ["fast", "medium", "slow"])], [(400, "slo:error_ratio:rate1h", 0.5)])  # fmt: skip
    runs = 'worker_runs_total{namespace="mail-production",result="%s"}'
    yield case("a failing worker", WORK, [
        {"series": runs % "success", "values": "0+8x600"},
        {"series": runs % "error", "values": "0+2x600"},
    ], [(400, ["fast", "medium", "slow"])], [(400, "slo:error_ratio:rate1h", 0.2)])  # fmt: skip


def main():
    tests = list(cases())
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        groups = {"groups": slo.rules([WEB, SLOW]) + slo.rules([WORK])}
        # JSON is also YAML.
        Path(folder, "rules.json").write_text(json.dumps(groups))
        Path(folder, "tests.json").write_text(json.dumps(
            {"rule_files": ["rules.json"], "evaluation_interval": "30s", "tests": tests}
        ))  # fmt: skip
        os.chmod(folder, 0o755)
        command = ["docker", "run", "--rm", "--network", "none", "-v", f"{folder}:/w:ro",
                   "-w", "/w", "--entrypoint", "promtool", IMAGE]  # fmt: skip
        for arguments in (["check", "rules", "rules.json"], ["test", "rules", "tests.json"]):
            done = subprocess.run([*command, *arguments], capture_output=True, text=True,
                                  check=False, encoding="utf-8")  # fmt: skip
            if done.returncode:
                sys.exit(f"FAIL {' '.join(arguments)}\n{done.stdout[-6000:]}{done.stderr[-3000:]}")
    print(f"PASS {len(tests)} kinds of traffic: {', '.join(t['name'] for t in tests)}")


if __name__ == "__main__":
    main()
