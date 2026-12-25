# Acceptance: what was asked for, and the proof

Every line was measured on the real cluster or runs in CI. "Again with" is the command that repeats it.

| # | Criterion | Proof | Again with |
|---|---|---|---|
| 1 | Create an application from a golden-path template | Repository, pipeline and first image in 118 s. In the browser: 12 of 12 steps, from the form to the rolled back release. [G2](../engineering/g2-results.md), [G12](../engineering/g12-results.md) | `tests/browser/scenario.py` |
| 2 | The repository starts a pipeline | Every push does. All runs are found, also if GitHub's message is lost. [G3](../engineering/g3-results.md) | `tests/e2e/golden_path.py` |
| 3 | Tests and security scans run by themselves | A failing test, insecure code, a vulnerable package and a secret were planted. Each stopped the pipeline. [G3](../engineering/g3-results.md) | `tests/e2e/gates.py` |
| 4 | Images are built, scanned and stored | Signed, with contents list, scan and build record. Six kinds of bad images were refused. [G3](../engineering/g3-results.md) | `tests/e2e/evidence.py` |
| 5 | Deployments go through Git | The platform cannot write to the cluster. Changes by hand were put back in 1 to 2 s, 10 of 10. [G5](../engineering/g5-results.md) | `tests/e2e/releases.py` |
| 6 | Several environments | One image ran in dev, staging and production. They cannot reach each other. [G4](../engineering/g4-results.md), [G5](../engineering/g5-results.md) | `tests/e2e/cluster.py` |
| 7 | Rolling and canary releases | Both, and blue-green and recreate. [G5](../engineering/g5-results.md) | `tests/e2e/releases.py` |
| 8 | Failed releases go back by themselves | Five kinds of failures, 30 of 30 bad versions. [G5](../engineering/g5-results.md) | `tests/e2e/releases.py` |
| 9 | The state of the cluster is visible | Pods, limits, scaling and warnings. "Unknown" if the cluster does not answer. [G4](../engineering/g4-results.md) | `tests/e2e/chaos.py` |
| 10 | Numbers, logs and traces belong together | From a peak to the log line in three clicks. All 77 error lines named their trace. [G7](../engineering/g7-results.md) | `tests/e2e/observability.py` |
| 11 | Objectives and error budgets | Compared with values worked out by hand, for 11 kinds of traffic. [G8](../engineering/g8-results.md) | `scripts/check_slo_rules.py` |
| 12 | Incidents | Opened by themselves after 66 and 79 s, one per outage, with the right release. [G8](../engineering/g8-results.md) | `tests/e2e/reliability.py` |
| 13 | Infrastructure with Terraform | The whole cluster back in 22 min 46 s. A database 36 s after the request, only after another person approved exactly that plan. [G6](../engineering/g6-results.md) | `tests/e2e/infrastructure.py` |
| 14 | Unauthorized actions are blocked | Every address of the API with every role, a comparison with the plan, nine rules in the cluster, and an attack. [Security review](security-review.md), [G9](../engineering/g9-results.md) | `backend/tests/test_permissions.py`, `tests/e2e/security.py` |
| 15 | Use of resources is measured | 35 of 36 numbers within 0.6% of a calculation by hand, one 2.3% off. [G10](../engineering/g10-results.md) | `tests/e2e/usage.py` |
| 16 | All kinds of tests pass | See below | CI, and the commands above |
| 17 | Recovery is written down and rehearsed | Restored on the running platform in 31 s, nothing missing. [Guide](../operations/recovery.md) | `scripts/database.py drill` |
| 18 | Real measurements are in the documentation | This page and the [results of each generation](../engineering/) | |

## The tests

| Kind | What | Where |
|---|---|---|
| Unit and integration | 436 for the backend, against a real PostgreSQL. 46 for the portal, 23 for Terraform, and those of both templates | CI |
| Contract | 279, with made-up input for every address of the API | CI |
| Rules and charts | 43 cases for policies, 15 for alerts, 5 for measuring use, every kind of chart | CI |
| Security | Attack as a signed-in person, scans of code, packages and history | CI, the attack every night |
| Real cluster | Releases, failures, outages, secrets, infrastructure, use | `tests/e2e`, by hand |
| Browser | The brief's twelve steps | `tests/browser`, by hand |
| Load | 50 people at once, and 40 releases | `tests/performance`, by hand |

The last three need the cluster, GitHub and a quiet computer, so CI cannot run them. CI requires at least 85% coverage of the backend and 95% for sign-in, releases and permissions.

