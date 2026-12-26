"""Check the alert rules of the services and the platform, with Prometheus' own test tool.

Usage: python scripts/check_slo_rules.py
Feeds made-up traffic to the rules and compares numbers and alerts with values worked out by
hand. Every alert must name a guide that exists. Needs Docker, no cluster.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID

import yaml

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
                {"exp_labels": labels | {"burn": burn}, "exp_annotations": {"summary": text[burn],
                                                               "runbook": slo.GUIDE}}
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


def alert(name, rule, series, labels, summary, runbook, quiet, firing):
    """An alert of the platform itself: silent at one minute, there at another."""
    there = [{"exp_labels": labels, "exp_annotations": {"summary": summary, "runbook": runbook}}]
    return {"name": name, "interval": "1m", "input_series": series, "alert_rule_test": [
        {"eval_time": f"{quiet}m", "alertname": rule, "exp_alerts": []},
        {"eval_time": f"{firing}m", "alertname": rule, "exp_alerts": there}]}  # fmt: skip


def platform_cases():
    guide, own = "docs/operations/recovery.md", {"app": "idp-platform", "job": "platform"}
    up = 'up{app="idp-platform",job="platform"}'
    text = "Prometheus gets no numbers from "
    yield alert(
        "the platform cannot be reached",
        "NotMeasured",
        [{"series": up, "values": "1x10 0x20"}],
        own,
        text + "idp-platform",
        guide,
        14,
        18,
    )
    yield alert("the platform is not even asked", "NotMeasured",
                [{"series": up, "values": "1x10 stale"}], {"app": "idp-platform"},
                text + "idp-platform", guide, 14, 18)  # fmt: skip
    for name, rule, high, more, summary in (
        ("connections run out", "DatabaseNearlyFull", "idp_database_connections", {},
         "The platform's database has hardly any free connection"),
        ("work waits", "JobsNotDone", "idp_jobs_oldest_waiting_seconds", {"queue": "default"},
         "Background work has been waiting for minutes, so releases stand still"),
        ("scans are missing", "ScansOverdue", "idp_scans_overdue", {},
         "Images in use have not been scanned for three days"),
    ):  # fmt: skip
        labels = ",".join(f'{k}="{v}"' for k, v in ({"instance": "a"} | more).items())
        series = [{"series": f"{high}{{{labels}}}", "values": "0x10 900x200"}]
        if rule == "DatabaseNearlyFull":
            series = [{"series": f'{high}{{{labels},login="{n}"}}', "values": "10x10 45x200"}
                      for n in "ab"]  # fmt: skip
            series.append({"series": 'idp_database_connections_limit{instance="a"}',
                           "values": "100x210"})  # fmt: skip
        yield alert(name, rule, series, {"scope": "platform"} | more, summary, guide, 12, 80)
    # A new version of a service that is starting is not the platform's trouble.
    yield alert(
        "a node is silent, and a service too",
        "NotMeasured",
        [
            {"series": up, "values": "1x30"},
            {"series": 'up{job="kubelet",namespace="kube-system"}', "values": "1x10 0x20"},
            {"series": 'up{job="shop",namespace="shop-dev"}', "values": "0x30"},
        ],
        {"job": "kubelet", "namespace": "kube-system"},
        text + "kubelet",
        guide,
        14,
        18,
    )
    place = 'namespace="shop-dev"'
    yield alert(
        "no pod is ready",
        "ServiceDown",
        [
            {"series": f"kube_replicaset_spec_replicas{{{place}}}", "values": "2x30"},
            {"series": f'kube_pod_status_ready{{condition="true",{place}}}', "values": "1x10 0x20"},
        ],
        {"namespace": "shop-dev", "burn": "down"},
        "No pod is ready to answer",
        slo.GUIDE,
        10,
        13,
    )


def own_groups():
    for file in sorted((ROOT / "infrastructure/platform").rglob("*.yaml")):
        for item in yaml.safe_load_all(file.read_text("utf-8")):
            if item and item["kind"] == "PrometheusRule":
                yield from item["spec"]["groups"]


def main():
    tests, own = [*cases(), *platform_cases()], list(own_groups())
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        groups = {"groups": slo.rules([WEB, SLOW]) + slo.rules([WORK]) + own}
        for rule in (r for g in groups["groups"] for r in g["rules"] if "alert" in r):
            if not (ROOT / rule["annotations"].get("runbook", "missing")).is_file():
                sys.exit(f"FAIL {rule['alert']} does not say what to do")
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
