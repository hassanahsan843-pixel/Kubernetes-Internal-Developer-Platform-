# G7 results: observability

Run on 2026-12-24 and 25 on the local `idp` cluster. The exit gate is met.

| Exit gate | Result |
|---|---|
| From an error spike to the responsible log line in three clicks | Yes: the moment in the chart, a failed trace, its log line. All 77 error lines named their trace, and all 20 failed requests that were looked up had been kept |
| N4: a new number is in Grafana within 30 s | Median 2.9 s, slowest 3.2 s |
| N5: a change of state is in the portal within 10 s | A stopped pod 5.4 s, a stopped release 5.6 s, both with the page's own delay |
| No planted secret is stored | None in 1,053 log lines, the trace or the platform's own logs. None of the platform's 13 real secrets in 151,519 lines |
| A service cannot write into another one's traces | It claimed to be in `kube-system` and was stored under its own name |

## Built

- **Loki, Tempo and Alloy**, installed by Argo CD. A reader on each node takes what containers print. One collector removes secrets before anything is stored.
- **Traces** in the services made from the template (1.3.0) and in the platform itself, through its job queue too.
- **Pages** for the state of all services, one service's numbers with its releases, its traces and its logs.
- **Dashboards as code** in Grafana, linked with traces and logs.

## Found while testing

Each of these looked fine from the outside. Only the live test showed them.

| Problem | Fix |
|---|---|
| No container log was ever stored, only cluster events: the path to the files lacked the namespace and the pod | Fixed, and CI now runs the real reader on a real file |
| A service could store traces under another service's name | What a service says about who it is gets removed first. CI sends such a claim |
| Log lines got the time of their arrival, up to 5 s late | They keep the time when they were printed. CI checks it |
| Two of three log readers and Grafana sat exactly at their memory limit. The system read their program files from disk again and again, which used more than two processor cores and lost the last lines of stopping pods | Enough memory: from 1,242 to 13 thousandths of a core |
| The API server did the same with its memory | See the results of G6 |
| The speed test took "unknown" for an answer | It waits for a real one |

## Run it again

`python tests/e2e/observability.py SERVICE_ID spike|secrets|speed`. The service needs a `FAULT` setting like the demo's.

## Limits

- Secrets are recognised by their shape or by the word in front of them. A bare password in a sentence cannot be recognised.
- This computer also runs other projects. When memory is short, everything here becomes slow, and a release can go back because its pods start too late. That is safe, but it has to be started again.
