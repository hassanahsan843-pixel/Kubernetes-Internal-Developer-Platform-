"""What the platform asks Prometheus about use. `scripts/check_usage.py` tries it out."""

GIB = 2**30

PLACE = 'namespace=~".+-(dev|staging|production)"'
RUNNING = f'on (namespace, pod) (kube_pod_status_phase{{{PLACE},phase="Running"}} == 1)'


def _hourly(what: str) -> str:
    """The average of an hour, looked at every 15 seconds. Times one hour, that is unit-hours.

    Pods of a release live for seconds, so looking once a minute counts them badly. Moments
    without numbers do not lower the average, up to a tenth of the hour. A longer silence
    counts as no use, because the computer was probably off.
    """
    seen = "scalar(count_over_time(count(kube_pod_info)[1h:15s]) >= 216 or vector(240))"
    return f"sum by (namespace, name) (sum_over_time(({what})[1h:15s])) / {seen}"


def _by_pod(what: str) -> str:
    return f'label_replace(sum by (namespace, pod) ({what}), "name", "$1", "pod", "(.*)")'


def _requested(resource: str) -> str:
    return _by_pod(f'kube_pod_container_resource_requests{{{PLACE},resource="{resource}"}} '
                   f"and {RUNNING}")  # fmt: skip


def _counted(metric: str, more: str = "") -> str:
    """How much a counter grew in an hour.

    Not with increase(): it guesses what happened before the first and after the last measurement,
    and makes a pod that lived for half a minute a quarter bigger. A pod from before the hour that
    was not seen when it began counts from its first measurement, a new pod from zero.
    """
    series = f"{metric}{{{PLACE}{more}}}"
    older = (f"on (namespace, pod) (max by (namespace, pod) "
             f"(max_over_time(kube_pod_start_time{{{PLACE}}}[1h])) < time() - 3600)")  # fmt: skip
    grown = (
        f"max_over_time({series}[1h]) - (({series} offset 1h) "
        f"or (min_over_time({series}[1h]) and {older}) or max_over_time({series}[1h]) * 0)"
    )
    return f"sum by (namespace, name) ({_by_pod(grown)})"


CLAIMS = "kube_persistentvolumeclaim_resource_requests_storage_bytes"
QUERIES = {  # column, question, how many of what it answers make one unit
    "cpu_used": (_counted("container_cpu_usage_seconds_total", ',container!=""'), 3600),
    "cpu_requested": (_hourly(_requested("cpu")), 1),
    "memory_used": (
        # A pod that has ended keeps its last value for five minutes.
        _hourly(_by_pod(f'container_memory_working_set_bytes{{{PLACE},container!=""}} '
                        f"and {RUNNING}")), GIB),
    "memory_requested": (_hourly(_requested("memory")), GIB),
    "storage": (_hourly(
        f'label_replace({CLAIMS}{{{PLACE}}}, "name", "$1", "persistentvolumeclaim", "(.*)")'),
        GIB),
    "received": (_counted("container_network_receive_bytes_total"), GIB),
    "sent": (_counted("container_network_transmit_bytes_total"), GIB),
}  # fmt: skip
# Both sources of numbers have to be there. The storage ones come from the second.
MEASURED = ("sum(count_over_time((count(container_memory_working_set_bytes) "
            "and count(kube_pod_info))[1h:1m])) / 60")  # fmt: skip

APP = f'{PLACE},container="app"'
WEEKLY = {
    "memory": f"max by (namespace) (quantile_over_time(0.95, "
              f"container_memory_working_set_bytes{{{APP}}}[7d])) / {2**20}",
    "cpu": "max by (namespace) (quantile_over_time(0.95, (sum by (namespace, pod) "
           f"(rate(container_cpu_usage_seconds_total{{{APP}}}[5m])))[7d:5m])) * 1000",
    "throttled": f"sum by (namespace) (increase(container_cpu_cfs_throttled_periods_total{{{APP}}}"
                 "[1d])) / sum by (namespace) (increase(container_cpu_cfs_periods_total"
                 f"{{{APP}}}[1d]))",
}  # fmt: skip
VISITS = ('sum by (namespace) (label_replace(rate(envoy_cluster_upstream_rq_xx[1h]), "namespace", '
          '"$1", "envoy_cluster_name", "httproute/([^/]+)/.*"))')  # fmt: skip
