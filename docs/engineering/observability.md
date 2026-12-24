# How monitoring works

| Kind | Path | Kept |
|---|---|---|
| Numbers | Prometheus reads each service every 5 s, the platform every 15 s | 15 days or 4 GB |
| Log lines | `alloy-logs` on each node → `alloy` → Loki | 7 days |
| Cluster events | `alloy` → Loki | 7 days |
| Traces | service or platform → `alloy` → Tempo | 3 days: every failed request, every one over 0.5 s, and one in five others |

**One collector for everything.** `alloy` is the only way into Loki and Tempo, so secrets are removed in one place, before anything is stored. `python scripts/check_collector.py` runs its real rules on made-up secrets, in CI too.

**How things are linked.** A service writes the trace ID into every log line. On a failed or slow request it also attaches the trace ID to the number itself. The collector is certain to keep those traces, so such a link never leads nowhere. Only `namespace`, `container` and `level` are indexed. The trace ID, version and pod are stored with the line but not indexed, because one value per request would make the index useless.

**Who a trace belongs to** is decided by the sender's address, not by what the service says about itself. A service cannot write into another one's traces.

**Who sees what.** The portal asks Loki, Tempo and Prometheus for one service at a time, after checking the person's team. In a trace that crosses teams, steps of other teams show only how long they took. Grafana cannot separate teams. It is a tool for operators, reachable from this computer only and still without a login (G9).

**The platform watches itself** the same way. A background job continues the trace of the request that started it. The next job in a chain starts a new trace with a link back, so a release that takes ten minutes does not become one endless trace. Each audit entry is also written as a log line with its hash, so an entry removed from the database can still be found.

**No data is not good news.** A service without numbers shows "No data", and a page that gets no answer says so.

## For someone who writes a service

New services do all this already. An older one gets it through the template upgrade in the portal. Set the variable `OTEL_EXPORTER_OTLP_ENDPOINT` to an empty value to send no traces. Do not put a caller's input into a metric label or a span name.
