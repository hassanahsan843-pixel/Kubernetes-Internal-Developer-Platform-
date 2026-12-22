# M1 results: first vertical slice

Run on 2026-12-22. One development environment, 20 requests per second from the same laptop, one run of each case.

A commit is tested, scanned, built and signed by GitHub Actions. `scripts/release.py` verifies the signature, commits the release to the `gitops` branch, and Argo CD applies it. Argo Rollouts shifts traffic while Prometheus measures the new version.

| Case | Result | What clients saw |
|---|---|---|
| First deployment (`7dceb84`) | Succeeded in 76 s | |
| Healthy release (`48913ce`) | Succeeded in 168 s, 25 → 50 → 100% | 4,085 requests, 0 failed |
| Faulty release (`16510da`), machine overloaded | **Not accepted as proof** | 404 of 4,633 failed |
| Faulty release (`254596e`), machine calm | Rolled back | 27 of 2,345 failed (1.2%); last 97 all succeeded |

In the accepted faulty run, the gate measured 8.3% errors against a 1% limit. It aborted about 38 s after the canary started. Recovery in the cluster, in Git and for clients was verified 45 s later. Releasing the blocked image again was refused.

Of the 27 failures, 19 were the deliberate fault. Seven dropped connections in the first seconds, before the release began, and one 503 were not explained.

## What the rejected run taught us

The machine was starved of CPU by other work. The gate had no data, so it paused and never promoted, which is correct. But the only gateway proxy restarted and stayed broken, and the controller reported "healthy" from Kubernetes status while no client could connect.

- The controller now calls the service through the gateway before reporting success or recovery.
- The end-to-end proof fails unless clients have recovered.
- The gateway runs two proxies.

`inconclusiveLimit` must stay below the measurement count. Raising it to tolerate slow metrics could let a release pass with no data.

## Limits of this milestone

- State lives in a branch of this repository, and one person's credentials write it. A separate repository and GitHub App need an organization.
- The controller runs on demand. The platform API replaces it in G5.
- Signatures are checked by the controller, not yet by the cluster (G9).
- The plan's repeated-run targets (N2, N3) are not covered by single runs.
