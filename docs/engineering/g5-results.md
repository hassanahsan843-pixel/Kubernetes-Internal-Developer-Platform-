# G5 results: progressive delivery

Run on 2026-12-23 and 24 on the local `idp` cluster. The exit gate is met: every failure ended as required at least five times.

| Exit gate | Result |
|---|---|
| R1 The new version crashes | 6 of 6 rolled back in 108 to 242 s, 0 of 5,803 visitor requests failed |
| R2 It never becomes ready | 6 of 6 rolled back at the deadline in 114 to 241 s, 0 of 5,726 failed |
| R3 It answers 20% with errors | 6 of 6 rolled back in 111 to 136 s. Canary and blue-green stopped at their first check. Failed requests: canary 3%, blue-green none, rolling 8 to 10% |
| R4 It answers 2 seconds late | 6 of 6 rolled back in 112 to 137 s, no request failed |
| R5 The image is not in the registry | 5 of 5 rejected before anything was written to Git |
| R6 The business check fails | 6 of 6 rolled back in 126 to 162 s. Failed requests: canary 20 to 23%, blue-green none, rolling 52 to 53% |
| R7 Monitoring is down | 15 of 15 held, and nothing was promoted without data. What happens afterwards is described below |
| R8 The worker is killed at every step | 15 of 15, killed 71 times. Every release ended correctly, with one commit, or two when it had to go back |
| R9 Someone changes replicas or image by hand | 10 of 10 put back in 1 to 2 s, on record after about 27 s |
| Nobody approves their own production release | Refused with 403 every time, and by a rule in the database |
| One image through all three environments | The same digest was running in dev, staging and production |

R1 to R4 and R6 were shared by the canary (dev), blue-green (staging) and rolling (production) strategies while visitors kept sending requests.

**What visitors notice.** Canary shows a bad version to part of the traffic until its first check. Blue-green shows it to nobody. Rolling shows it to everyone until the final check, because nothing holds traffic back; the portal says so when someone picks it. No request was lost to the switch itself.

**When monitoring is down.** A release waits where it is. If monitoring stays away, the release goes back at its deadline. If it returned after about two minutes, the four rolling releases finished, but all eight canary and blue-green releases still went back: the gate's own test requests had ended by then, so there was too little traffic to judge the new version. That is safe, but someone has to start the release again. A service with steady visitors has not been tested in this case.

## Built

- **Releases through Git.** A release is one JSON file in the organization's `idp-gitops` repository. Two ApplicationSets turn it into a namespace and a service. The platform never writes to the cluster.
- **A state machine** that survives a dead worker at any step. No data is never a pass, and time without contact to the cluster uses up no deadline.
- **Four strategies**: canary, blue-green, rolling and recreate, with checks on error rate, latency, restarts, memory and one business request.
- **Rollback** puts back the exact image, settings and chart that worked last. If that fails too, automation stops there until a person clears it.
- **Approvals** for production, promotion of the same image, versioned settings, and a record of changes made by hand.
- **Portal pages** for deployments, approvals, and one service in one environment.
- **`charts/idp-platform`** installs the platform itself. Tested with the published images: 9 of 9 checks. An upgrade lost none of 414 requests, and a migration that cannot finish left the running version alone.

## Found while testing

| Problem | Fix |
|---|---|
| A few requests got 503: the gateway reused a connection that the service was closing | The gateway drops idle connections first, after 3 s |
| Argo Rollouts 1.11 stops enforcing the deadline once an earlier canary was aborted | The platform enforces the deadline itself |
| An old restart of the good version made a rollback look failed | Old restarts no longer count. Pods must be ready and answer correctly |
| Two Argo CD applications managed one namespace and undid each other | One owner |
| After several changes by hand, Argo CD waited up to 5 minutes before repairing | At most 15 s |
| After going back, the failed version's old "timed out" mark made some rollbacks look failed, and production stopped until a person cleared it | Marks older than the step no longer count |
| On a busy computer the gateway answered its own health checks too late and was restarted | More guaranteed processor time and more patient checks |
| Grafana ran 12 unused plugins, exceeded its memory and kept restarting | Turned off |
| Docker's own name lookups stopped for hours | A second lookup server, and known names are answered from memory |
| The portal's image had critical vulnerabilities | A smaller base image, none left |

**About the runs.** This computer also runs other projects and was often short of memory and processor time. Early rounds were spoiled by standby, by a cluster that was paused to free memory, or by the problems above. They are not counted. The results above are from the last complete round of each test, after all fixes. The test starts a case only when memory is available, and repeats a case that failed while part of the cluster itself restarted. That never happened in the last faulty-release and monitoring rounds.

## Run it again

`python tests/e2e/releases.py SERVICE_ID prepare|faults|missing|outage|kill|drift`, one after the other, starting with `prepare`. The service needs a `FAULT` setting like the demo's. `python tests/e2e/self_deploy.py COMMIT` tests the platform's own chart.

## Different from the plan, and limits

- The platform runs outside the cluster. Its chart works, but moving it in means storing the GitHub App key and database password in the cluster, which needs a decision.
- One GitHub App creates repositories and writes releases. The plan had two.
- The key for private images is in a root-only file on each node, not in a Secret.
- A service cannot switch between canary or blue-green and rolling or recreate, because they are different kinds of object.
- Strategies are part of the versioned settings, so there is no `deployment_strategies` table.
- A failed release does not open an incident yet. Incidents come in G8.
- `sample-api` still uses the first release path from M1.
