# G9 results: security and compliance

Run on 2026-12-25 on the local `idp` cluster.

| Exit gate | Result |
|---|---|
| Every rule has a passing and a failing test | 43 cases for 9 policies in CI, taken from the real chart. The same rules refuse bad pods, services and routes in the cluster |
| A secret is changed without downtime | 0 of 1193 visitor requests failed during a change and the way back |
| No secrets from `.env` for a platform inside the cluster | 12 of 12 checks. Every setting of its trial installation came from Vault, also the real GitHub key |
| The tests of the threat model pass | See below |

## Built

- **Nine admission policies**, enforced for every service. They were measured first: at the end all nine passed for every running pod.
- **Exceptions** with a reason, an approver and an end date. One was approved live: active after 12 s, for one service in one place only, and gone 17 s after its end.
- **Secrets** in Vault. A team can write a value and nobody can read it back, not even the platform. A new value arrives with the next release, and a rollback brings the old one back.
- **The platform's own keys** are in a separate part of Vault. The programs that store secrets for services cannot reach it.
- **Network rules**: a service reaches its own database, the internet only if allowed, and telemetry. Eight other addresses in the cluster and the node were closed.
- **Certificates** from a local authority for the gateway and Vault.
- **Daily scans** of running images, on the security page.

## Threat model

| Threat | Test |
|---|---|
| Deploying another team's service | Permission matrix over every address of the API |
| A pipeline that deploys malicious code | Images signed by strangers, or by another pipeline of our own, are refused in CI and live |
| A changed third-party action | Every action is named by its commit |
| A change by hand in production | R9 in [G5](g5-results.md): put right within seconds and recorded |
| Forged messages from GitHub | Wrong, altered and repeated ones are refused |
| Secrets in Git or logs | Planted secrets in [G7](g7-results.md). No value in 640,000 characters of logs after the test here |
| A stolen session | Expiry, sign-out and disabled accounts end it on the server. Changes need a second token |
| Steering the platform to other addresses | A check is only a path, and redirects are not followed |
| Rewriting history | The database refuses it, and a changed entry breaks the chain |
| Moving on from a broken container | No key for the cluster, no way to Vault, monitoring or other services |

## Found while testing live

| Problem | Fix |
|---|---|
| The check that runs with every canary release would have been blocked | It is allowed by its exact digest. Only the measuring before enforcing showed this |
| Releases used an older chart without secrets | The platform now names the new one |
| Four policies were not ready, because Kyverno may not read routes and helper containers by default | It may read exactly these |
| Vault 2 no longer makes an administrator token from the unlock key (CVE-2026-5807) | The script allows it for the seconds it needs |
| The nodes had too little memory and kept reading programs from disk | 3.25 GB for the workers, 2.75 GB for the control plane |

## Run it again

`python tests/e2e/security.py SERVICE_ID policies|exception|network|secrets|locked`, `python tests/e2e/self_deploy.py COMMIT`, `python scripts/check_policies.py`.

## Limits

- **After a restart Vault is locked** until someone runs `python scripts/vault.py unlock`. Services go on, also new pods, but no secret can be changed. A company would use a key service for this.
- **Losing `.kube/vault.json` means losing Vault.** Keep a second copy away from this computer.
- The platform itself still runs in Docker on this computer and reads `.env`.
- The local address answers on HTTP too, and browsers do not know the local authority.
- The age of a scan is checked when a release is requested, not when a pod starts. Otherwise an old scan could stop a restart during an outage.
- Namespaces of databases have no admission policies of ours, only the restrictions of Kubernetes.
