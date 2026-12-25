# G12 results: hardening and evidence

Run on 2026-12-25 on the local `idp` cluster. [Every acceptance criterion with its proof](../testing/acceptance-criteria.md), [security review](../testing/security-review.md), [what to do when something breaks](../operations/recovery.md).

## Targets

| | Target | Measured | |
|---|---|---|---|
| N1 | API answers 95% under 300 ms with 50 people at once | 103 ms, median 21 ms. 0 of 5,393 requests failed | Met |
| N2 | 95% of at least 40 releases succeed | 38 of 40, exactly 95%. See below | Met |
| N3 | Bad releases go back by themselves, every time | 30 of 30 | Met |
| N4 | A new number is in Grafana within 30 s | Median 2.9 s, slowest 3.2 s | Met |
| N5 | A change is in the portal within 10 s | 5.4 and 5.6 s | Met |
| N6 | Every unauthorized action is refused | Every address with every role | Met |
| N7 | Nobody gets around a security check | None got through: 43 cases in CI, the bad images, and live | Met |
| N8 | A killed process loses nothing | 71 kills during 15 releases, nothing lost or done twice | Met |
| N9 | Restore within 30 minutes, at most a day lost | 31 s on the running platform. One backup a day | Met |
| N10 | The same commit gives the same image | Two builds, no file different | Met |

**About N2.** Two services, four releases at a time, median 172 s. Both failures happened when the computer went into standby for four minutes. An earlier attempt was stopped after 10 releases and does not count: the cluster's nodes ran out of memory, and two good releases went back. They have 4.5 GB each since then.

Pipelines took 84 s in the median, 95% under 133 s (13 runs). The whole platform with everything on uses 9.6 GB of memory.

## When parts fail

Visitors kept sending requests to a service. **None of their requests failed in any of these tests.**

| Fails | What happened |
|---|---|
| The platform's database | The API says so (503). A second after the return it works again |
| Sign-in | People who are signed in go on. Nobody new gets in |
| Argo CD | The release waits and goes on afterwards |
| The cluster's API | The portal says "unknown", not "healthy". The release waits, then ends with one commit |
| One gateway proxy | The other one takes over |
| Pods, five times without warning | Back after at most 7 s |
| A slow network (0.4 s per request), a busy processor | The pods stay ready |
| Monitoring | The release waits. Nothing goes forward without numbers |
| The policy checker | No unchecked pod can start for a service. The rest of the cluster goes on |
| The registry | The release goes back. Afterwards it needs a reason to try the same image again |

Redis is on the brief's list, but the platform does not use it. It only offers it to services.

## What these tests found

| Problem | Fix |
|---|---|
| **50 people at once blocked the API**: 55% of the requests failed | Requests take turns for the database, and four processes answer |
| **A good release went back after an outage of the cluster's API.** One single empty answer from monitoring ended the check for good | It asks again and still needs three real measurements. In the repeated test one number was missing 18 times, then the release succeeded |
| **The attack test was never signed in** and had tested almost nothing | It now fails if it does not get through |
| **Prometheus did not see the platform itself for four hours**, and nobody was told | Fixed. The portal now names what is not measured |
| Several releases at once filled the nodes' memory | More memory |
| The alert for "no pod is ready" had no test | It has one, and every alert must name a guide |

## The six showcases in one sitting

All passed together, in 19 minutes, on the version from `main`.

| Showcase | What was seen |
|---|---|
| From a commit to production | 15 min 45 s, with checks, signed image, dev, staging and an approval |
| Live canary | In an earlier run visitors saw the new version in about 25%, then 50%, then 100% of the answers. 0 of 1,784 requests failed in this one |
| Rollback by itself | A version with errors went back |
| Numbers, traces and logs together | From the peak to the log line. 81 of 81 error lines named their trace |
| Infrastructure that another person approves | 34 of 34 checks: database, cache, storage, a stale plan, a killed runner, a change by hand |
| Error budget and incident | Opened by itself with the right release, recovered after the repair. The budget counted 775 of 775 failures |

The first attempt failed at the infrastructure test. It starts a foreign program next to a service, and the policies from G9 rightly refused that. The test now asks for an exception, and a security engineer approves it.

## Limits

- Everything ran on one laptop, which also did other work. The numbers are true for it and say little about bigger installations.
- N2 is met without any reserve.
- After an outage of the cluster's API, Kubernetes' numbers came back only after about three minutes. A release then takes that much longer.
- If monitoring is away for more than about two minutes, a canary still goes back. Its own test requests have ended by then.
- When the registry is away, the platform treats the image as bad, although the image is not to blame. Someone has to give a reason to try it again.
- Attack and load came from the same computer.
- An assistant that explains incidents with a language model, optional in the plan, was not built. It needs a decision about costs and about sending logs elsewhere.

## Run it again

| Test | Command |
|---|---|
| The six showcases | `python tests/e2e/demonstration.py DEMO_ID SERVICE_ID OWNER/REPOSITORY` |
| Failures | `python tests/e2e/chaos.py SERVICE_ID`, `python tests/e2e/chaos_mesh.py SERVICE_ID` |
| Load | `python tests/performance/api.py SERVICE_ID` |
| 40 releases | `python tests/performance/releases.py 40 SERVICE_ID SERVICE_ID` |
| Restore | `python scripts/database.py drill` |
| Twelve steps in the browser | `python tests/browser/scenario.py` |
