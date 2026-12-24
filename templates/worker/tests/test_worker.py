import json
import logging
import threading
import time
import urllib.error
import urllib.request

import pytest

from app import telemetry
from app.main import STUCK_SECONDS, Worker, serve


@pytest.fixture
def running():
    worker = Worker()
    server = serve(worker, port=0)
    yield worker, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def fetch(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, ""


def test_health_and_metrics(running):
    worker, url = running
    worker.run_once()
    assert fetch(f"{url}/readyz")[0] == 200
    assert 'worker_runs_total{result="success"}' in fetch(f"{url}/metrics")[1]
    assert fetch(f"{url}/other")[0] == 404


def test_a_hung_worker_fails_its_probe(running):
    worker, url = running
    worker.last_seen = time.monotonic() - STUCK_SECONDS - 1
    assert fetch(f"{url}/livez")[0] == 503


def test_a_failure_does_not_stop_the_worker():
    calls = []

    def work():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        worker.stopping.set()

    worker = Worker(work, interval=0.01)
    thread = threading.Thread(target=worker.run)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert len(calls) == 2


def test_a_failure_leads_from_the_metric_to_the_log(running, caplog):
    telemetry.start()
    caplog.handler.setFormatter(telemetry.JsonFormatter())
    logging.getLogger("worker").addHandler(caplog.handler)
    seen = []

    def work():
        seen.append(telemetry.trace_id())
        raise RuntimeError("boom")

    Worker(work).run_once()
    logging.getLogger("worker").removeHandler(caplog.handler)
    line = json.loads(caplog.text.splitlines()[0])
    assert line["trace_id"] == seen[0] and "boom" in line["exception"]
    request = urllib.request.Request(
        f"{running[1]}/metrics", headers={"Accept": "application/openmetrics-text; version=1.0.0"}
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert f'trace_id="{seen[0]}"' in response.read().decode()
