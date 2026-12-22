# G4 results: Kubernetes and Helm

Run on 2026-12-22 on the local `idp` cluster. The exit gate is met. Run it again with `python tests/e2e/cluster.py` (about 2 minutes, in temporary namespaces).

| Exit gate | Result |
|---|---|
| Pod kill | Replaced in 4.9 s, 0 of 222 requests failed |
| Node drain | Pods moved to another node, 0 of 254 failed |
| Readiness failure | Frozen pod out of traffic after 9.1 s, back after it recovered, not restarted, 6 of 18 failed |
| Liveness failure | Frozen pod restarted after 47 s, 6 of 775 failed |
| Memory limit | Killed at its limit (`OOMKilled`) and restarted, 5 of 52 failed |
| Scale up | 2 to 4 pods in 17.5 s, 0 of 12,342 failed |
| Scale down | Back to 2 pods in 39.6 s, 0 of 181 failed |
| Network isolation | Only the gateway and Prometheus reach a service. Other namespaces, other environments and the internet are cut off. Each block has a control that does connect |

A frozen pod loses a few requests until its probe notices. That is expected: the gateway cannot know earlier. Planned events (a killed pod, a drained node, scaling) lose none.

Three runs were made. The second failed at scaling down because the test's own "quiet" traffic kept CPU at 40%, where the autoscaler rightly keeps 4 pods. The test now sends less in that phase, and its pass criteria did not change.

## Built

- **`charts/idp-service`** runs a web service (canary Rollout behind the gateway) or a worker (Deployment without incoming traffic). It adds autoscaling, one-at-a-time disruption, and a rule that lets in only the gateway and Prometheus. Settings without a digest, hostname or memory limit are refused.
- **`charts/idp-environment`** is one service in one environment: a namespace with restricted pod security, a quota, default limits, and no traffic in or out except name lookups.
- **Releases** apply the environment after the first healthy release that carries its own "allow" rule. The other order would cut off a running service. `sample-api` moved this way under traffic: 3,879 requests, none failed.
- **The platform's cluster account can only read.** It gets 403 for Secrets, and cannot create, change, delete or enter a pod.
- **Portal pages** for environments and for one service in one environment: pods and why they are unhealthy, autoscaling, limits, warnings, and whether it matches Git. Another team's service gives 404. If the cluster cannot be reached or refuses the token, the page says **Unknown**, never "broken".

`scripts/check_charts.sh` renders both charts, checks them against the Kubernetes schemas and proves bad settings are refused. It runs in CI. The failure tests do not: they need the cluster.

## Connect the platform to the cluster

1. Run `python scripts/cluster_access.py`. It creates the reader account and saves its token in `.env`.
2. Run `docker compose up -d --wait`.

The token does not expire. To revoke it, delete the Secret `platform-reader` in `idp-system`.

## Limits

- All environments share one cluster. Namespaces, quotas and network rules separate services, but a fault in the cluster or a node affects every environment. This is not true production isolation.
- A service cannot yet open any outgoing connection except name lookups. Rules for databases and other services come with the features that need them.
- Images in the organization are private and the chart has no pull key yet, so services created in the portal cannot run until G5.
- Alert rules come with alerting in G7. Separate Argo CD projects and `service_environments` come with deployments in G5.
- Running production at 10 pods was not tried. The scaling test used 2 to 4 pods to spare this computer.
