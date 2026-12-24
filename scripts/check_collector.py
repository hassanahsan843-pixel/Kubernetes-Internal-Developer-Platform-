"""Run the collector's real rules on made-up secrets, without a cluster.

Usage: python scripts/check_collector.py   (needs docker, PyYAML)
Everything goes in the way it does in the cluster. Only the doors to Kubernetes, Loki and
Tempo are replaced, so that what would be stored is printed and can be searched.
"""

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/e2e"))
from planted import leaks, made_up, print_lines, span_attributes  # noqa: E402

IMAGE = "grafana/alloy:v1.23.0"
NAME = "idp-check-collector"
TRACE = "ab" * 16
PRINTED = 1_780_000_000  # long before it arrives, and it must keep this time


def without(config, head):
    start = config.index(head)
    return config[:start] + config[config.index("\n}\n", start) + 3 :]


def rules():
    values = yaml.safe_load((ROOT / "infrastructure/bootstrap/alloy.yaml").read_text("utf-8"))
    config = values["alloy"]["configMap"]["content"].replace(
        '{{ "{{ ToLower .Value }}" }}', "{{ ToLower .Value }}"
    )
    config = without(config, 'loki.source.kubernetes_events "cluster"')
    config = without(config, 'otelcol.processor.k8sattributes "services"')
    config = without(config, 'loki.write "store"')
    config = without(config, 'otelcol.exporter.otlp "tempo"')
    for old, new in (
        ("processor.k8sattributes.services.input", "processor.transform.sender.input"),
        ("loki.write.store.receiver", "loki.echo.store.receiver"),
        ("otelcol.exporter.otlp.tempo.input", "otelcol.exporter.debug.tempo.input"),
    ):
        assert old in config, old
        config = config.replace(old, new)
    # Like the real step, this fills in only what is missing.
    config += """
otelcol.processor.transform "sender" {
  trace_statements {
    context    = "resource"
    statements = [
      `set(attributes["k8s.namespace.name"], "shop-api-dev") where attributes["k8s.namespace.name"]
        == nil`,
      `set(attributes["service.name"], "shop-api") where attributes["service.name"] == nil`,
    ]
  }
  output {
    traces = [otelcol.processor.transform.services.input]
  }
}
"""
    config += '\nloki.echo "store" {}\n'
    config += 'otelcol.exporter.debug "tempo" {\n  verbosity = "detailed"\n}\n'
    return config, {item["name"]: item["value"] for item in values["alloy"]["extraEnv"]}


def text(**values):
    return [{"key": key, "value": {"stringValue": value}} for key, value in values.items()]


def send(port, path, body):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})  # fmt: skip
    with urllib.request.urlopen(request, timeout=5):
        pass


def feed(values):
    now = time.time_ns()
    harmless = json.dumps({"level": "INFO", "message": "token count: 1500, GET /token fine"})
    lines = [*print_lines(values, "MARK"), harmless]
    send(3100, "/loki/api/v1/push", {"streams": [{
        "stream": {"namespace": "shop-api-dev", "container": "app", "pod": "p"},
        "values": [[str(PRINTED * 10**9 + i), line]
                   for i, line in enumerate("\n".join(lines).split("\n"))],
    }]})  # fmt: skip
    span = {
        "traceId": TRACE, "spanId": "cd" * 8, "name": "planted", "kind": 1,
        "startTimeUnixNano": str(now), "endTimeUnixNano": str(now + 5),
        "status": {"code": 2, "message": lines[0]}, "attributes": text(**span_attributes(values)),
        "events": [{"timeUnixNano": str(now), "name": "exception",
                    "attributes": text(**{"exception.message": lines[4]})}],
    }  # fmt: skip
    resource = {"attributes": text(**{"k8s.namespace.name": "kube-system", "service.name": "IMPOSTOR",
                                      "deployment.environment.name": "production"})}  # fmt: skip
    send(4318, "/v1/traces", {"resourceSpans": [
        {"resource": resource, "scopeSpans": [{"spans": [span]}]}]})  # fmt: skip
    record = {"timeUnixNano": str(now), "severityText": "INFO",
              "body": {"stringValue": f"PLATFORM {values['GitHub token']}"}}  # fmt: skip
    resource = {"attributes": text(**{"service.name": "idp-api"})}
    send(4319, "/v1/logs", {"resourceLogs": [
        {"resource": resource, "scopeLogs": [{"logRecords": [record]}]}]})  # fmt: skip


def node_reader():
    """The part on each node must find a container's file and keep where it came from."""
    values = yaml.safe_load((ROOT / "infrastructure/bootstrap/alloy-logs.yaml").read_text("utf-8"))
    config = without(values["alloy"]["configMap"]["content"], 'discovery.kubernetes "pods"')
    config = without(config, 'loki.write "collector"')
    about = {"namespace": "shop-api-dev", "pod_name": "p-1", "pod_uid": "u-1",
             "pod_container_name": "app"}  # fmt: skip
    target = ", ".join(f'"__meta_kubernetes_{key}" = "{value}"' for key, value in about.items())
    for old, new in (("discovery.kubernetes.pods.targets", f"[{{{target}}}]"),
                     ("loki.write.collector.receiver", "loki.echo.store.receiver")):  # fmt: skip
        assert old in config, old
        config = config.replace(old, new)
    folder = ROOT / ".tmp/node-reader"
    file = folder / "pods/shop-api-dev_p-1_u-1/app/0.log"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("2026-01-01T00:00:00.0Z stdout F NODELINE\n", "utf-8", newline="\n")
    (folder / "config.alloy").write_text(config + '\nloki.echo "store" {}\n', "utf-8", newline="\n")
    name = f"{NAME}-node"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "-v", f"{folder}:/c:ro",
         "-v", f"{folder / 'pods'}:/var/log/pods:ro", IMAGE,
         "run", "--storage.path=/tmp/x", "/c/config.alloy"],
        check=True, stdout=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        for _ in range(30):
            time.sleep(1)
            done = subprocess.run(["docker", "logs", name], capture_output=True, text=True,
                                  encoding="utf-8", check=False)  # fmt: skip
            found = [x for x in (done.stdout + done.stderr).splitlines() if "NODELINE" in x]
            if found:
                break
        else:
            sys.exit("FAIL node reader: it did not read the container's file")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
    if not all(word in found[0] for word in ("shop-api-dev", "p-1", "app")):
        sys.exit(f"FAIL node reader: lost where the line came from: {found[0][:500]}")
    print("PASS node reader")


def main():
    config, environment = rules()
    node_reader()
    folder = ROOT / ".tmp/collector"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.alloy").write_text(config, "utf-8", newline="\n")
    options = [f"--env={name}={value}" for name, value in environment.items()]
    ports = [f"-p=127.0.0.1:{port}:{port}" for port in (3100, 4318, 4319)]
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True, check=False)
    subprocess.run(
        ["docker", "run", "-d", "--name", NAME, *options, *ports, "-v", f"{folder}:/c:ro", IMAGE,
         "run", "--stability.level=experimental", "--storage.path=/tmp/x", "/c/config.alloy"],
        check=True, stdout=subprocess.DEVNULL,
    )  # fmt: skip
    values = made_up()
    try:
        for attempt in range(20):
            try:
                feed(values)
                break
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(1)
        time.sleep(9)  # a trace is kept back for 5 seconds
    finally:
        done = subprocess.run(["docker", "logs", NAME], capture_output=True, text=True,
                              encoding="utf-8", check=False)  # fmt: skip
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True, check=False)
    seen = done.stdout + done.stderr
    wrong = [f"still contains the {name}" for name in leaks(seen, values)]
    for wanted in ("MARK calling with [removed] and [removed]", "PLATFORM [removed]",
                   "token count: 1500, GET /token fine", "app:[removed]@db", TRACE,
                   "deployment.environment.name: Str(dev)",
                   "entry_timestamp=2026-05-28T20:26:40"):  # fmt: skip
        if wanted not in seen:
            wrong.append(f"lost: {wanted}")
    wrong += [f"believed: {claim}" for claim in ("IMPOSTOR", "kube-system") if claim in seen]
    if wrong:
        print("\n".join(line for line in seen.splitlines() if "level=error" in line)[:2000])
        sys.exit("FAIL collector " + "; ".join(wrong))
    print("PASS collector")


if __name__ == "__main__":
    main()
