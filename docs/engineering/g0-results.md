# G0 results: preflight and technical spikes

Run on 2026-12-22 on a development laptop (6 cores, 12 threads, 31 GB RAM, 15.2 GiB Docker VM), with other project stacks running. Each spike ran once unless stated. The repeated runs required by the plan happen in G5.

## Spikes

| Spike | Result | Evidence |
|---|---|---|
| S1 Memory | **Pass** | Measured below, and in G12 with everything on: 9.6 GiB. |
| S2 NetworkPolicy on kind | **Pass** | Traffic allowed, then blocked by default deny, then allowed by an explicit rule. Calico is not needed. |
| S3 Canary with Argo CD self-heal | **Pass** | Weights moved 0 → 25 → 50 → 100%. 2,228 requests, 0 failures. Self-heal did not reset the weights. |
| S4 Abort, then Git correction | **Pass** | The faulty version was aborted about 14 s after first receiving traffic. The Git correction restored `Synced/Healthy` in about 21 s, with 0 failures in 882 requests. |
| S5 GitHub App creates a repository | **Pass** | Blocked at first for lack of an organization. Done in G2. |
| S6 Keyless signature check in Kyverno | **Pass** | On Kubernetes 1.36: approved workflow admitted; wrong identity refused; unsigned image refused. Tested with Argo CD's public image, which is signed by a reusable workflow. |
| S7 Copier upgrade | **Pass** | Separate edits merged cleanly. Edits to the same line became a visible conflict. Developer files were kept. |

During the faulty canary, 97 of 892 requests failed. A canary limits the impact of a bad release; it does not remove it.

The S4 gate read an error rate reported by the test application. Prometheus-based gates are first exercised in M1.

## Memory measured

| State | Control plane | Workers | Total |
|---|---|---|---|
| Empty cluster | 0.97 GiB | 0.22 + 0.21 GiB | 1.4 GiB |
| With Argo CD, Rollouts, Envoy Gateway, Kyverno, a Git server and two test pods | 2.13 GiB | 0.72 + 0.77 GiB | 3.6 GiB |

This is before the platform's own services, observability, Keycloak and Vault. Expect 9–10 GiB in total rather than 8–9. A 1.5 GiB control-plane limit caused memory thrashing and API timeouts, so it is now 2.5 GiB. Raise the worker limit before installing observability.

## Settings these spikes showed to be necessary

| Setting | What happens without it |
|---|---|
| Ship the Rollouts traffic plugin with the controller (`file://` location plus checksum) | The 78 MB download at startup outlasts the liveness probe, which restarts the controller |
| `providerRBAC.providers.gatewayAPI: true` in the Rollouts chart | The controller cannot change HTTPRoutes |
| Write defaulted HTTPRoute fields in the chart: `group`, `kind` and `matches` | Argo CD reports `OutOfSync` permanently, which hides real drift |
| Ignore HTTPRoute backend weights, with `RespectIgnoreDifferences=true` | Self-heal can reset a canary (known behavior; the failure itself was not reproduced) |
| `externalTrafficPolicy: Cluster` on the Envoy service | The gateway is unreachable from Windows when its pod is on another node |
| `webhookConfiguration.timeoutSeconds: 30` on signature policies | The first check took 10 s, equal to the Kubernetes default timeout |
| Apply AnalysisTemplates before Rollouts (sync waves) | Temporary "AnalysisTemplate not found" errors on first deployment |

## Machine finding: Windows Application Control

A Windows policy blocks some unsigned programs, including Helm and some Python command launchers. Blocking of Cosign was intermittent. The policy has been left in place. Helm and Cosign have pinned container versions (`task helm`, `task cosign`), and file checks run in a container (`task lint`). Preflight runs every tool instead of only checking that it is installed.

## Exit gate

| Requirement | Status |
|---|---|
| `task up` and `task down` work twice from clean | Met |
| No effect on other containers | Met. Other stacks and the default kubectl context were left alone. |
| Every spike has a recorded answer | Met later: S5 with the first created service in G2, S1 in G12 |
| Organization, Apps and branch rules exist | Met later: set up by the owner before G2 |
