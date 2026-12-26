# From one computer to production

A senior engineer reviewed this repository in December 2026. This is every suggestion, what the code really did at that time, and what happens with it. The design stays: the portal, the API and its workers decide, Git describes, Argo CD applies.

The local platform keeps working through all of this. It is the place where every change is tested first.

## Stages

| Stage | Content | State |
|---|---|---|
| P1 | Repository: protected branches, owners, compatibility, licenses, evidence for our own images | Done |
| P2 | Backend: database connections, several workers, releases during outages, notifications | Done, live test open |
| P3 | Recovery: encrypted copies elsewhere, Vault without unlocking by hand, sign-in for production | Done, live test open |
| P4 | Google Cloud: network, cluster, database, keys, backups, sign-in without stored keys | Built, needs an account to run |
| P5 | Numbers: costs, delivery, model evaluation on real releases | Built, the model waits for real releases |
| P6 | Public demonstration | Needs the owner's account and budget |

## Critical suggestions

| Suggestion | What we found | Decision |
|---|---|---|
| Protect `main` | True. Anyone who may push controls the cluster | P1. Pull request and all checks, no exception for anyone. **No required approval yet**: GitHub never lets people approve their own work, so one maintainer would be locked out. `--reviews 1` switches it on when there is a second person |
| Sign-in for production | True. Keycloak runs in development mode | P3. Sessions were already stored hashed on the server and can be ended at once |
| Vault and its key | True. It has to be unlocked by hand | P3 for the settings, P4 for the key service |
| Recovery | True. Backups are on the same disk and not encrypted | P3 |
| Only made for kind | True | P4. Google Cloud first, as advised. Amazon and Azure only when somebody needs them |

## Suggestions about the code

| Suggestion | What we found | Decision |
|---|---|---|
| A budget for database connections | True. Four processes could open 52, and nothing checked the sum | P2 |
| Several workers | Jobs were already safe for it, but it was never tested | P2 |
| Remove old idempotency keys | **Already there**: after 7 days | – |
| Remove old webhook deliveries | **Already there**: after 30 days | – |
| Numbers about webhooks | True, there were none | P2 |
| Old vulnerability lists | **Mostly there**: a list older than 3 days is refused and the scan repeated. Nobody was told | P2 makes it visible |
| Monitoring away means wait, not go back | True | P2 |
| Registry away means wait | True, and worse than described: **an image that could not be fetched was marked as proven bad** | P2 |
| Errors of the API that are not JSON | Half true. HTML was handled, broken JSON was not | P2 |
| More copies under load | True for the platform's own chart. Services already have it | P3 |
| Tests that inject faults into releases | **Already there**: a worker is killed at every step | P2 adds two workers at once |

## Suggestions about the pipeline

| Suggestion | Decision |
|---|---|
| Old and new version side by side: API and database | P1. The version before runs its own tests on the new database |
| Licenses | P1. It found one GPL package, which came with Copier |
| Compare the contents of releases | P1 |
| Unsafe settings in Terraform and Kubernetes files | P1. One finding, accepted with a reason |
| Contents list and build record for our own images | P1. Services had them, the platform did not |
| Automatic updates | P1. The Renovate file never did anything, because its app was not installed. GitHub's own Dependabot needs no app |
| Approval before the cloud changes, no stored cloud keys | P4 |

## Not now

| Suggestion | Why |
|---|---|
| Several clusters | The review itself says later. Pretending with one cluster proves nothing |
| Queues, DNS and more in the catalog | Each needs its own operation and tests. Databases, caches and storage show the pattern |
| Trained on real releases | There are too few: a model would learn a handful of tests. P5 collects them and says when there are enough |
| 99% successful releases, 99.9% availability | Goals for a cloud installation. A laptop that sleeps cannot measure them |
| Neon, Render, Cloudflare Pages | They would show the portal without the platform |

## What only the owner can do

1. A Google Cloud project with a billing account and a limit.
2. A domain name, for certificates that browsers accept.
3. A place away from this computer for backups and the keys that open them.

## How a release behaves during an outage (P2)

| Situation | Before | Now |
|---|---|---|
| Errors or slowness above the limit | Goes back | Goes back |
| Monitoring is away | Went back after about 2 minutes | Stays where it is for up to an hour. That time counts against no deadline |
| Monitoring is back, but nobody visits | Went back for lack of data | The platform sends requests itself, a share reaches the new version. Only for canary |
| Monitoring works, but knows nothing about this version | Goes back after 5 minutes | The same. That is the version's fault |
| Registry is away before the release | Waits | Waits |
| Registry goes away while pods start | Went back, **image marked as bad** | Goes back, image not marked. The next try needs no reason |
| Signature wrong, vulnerability with a fix | Refused | Refused |

With blue-green the controller has its own deadline, so there a long outage still ends in going back.

**PgBouncer** was advised and is not used. The sum of all processes fits into 150 connections with room for a second worker, a test adds them up, and the queue needs `LISTEN`, which does not work through PgBouncer's transaction mode.

## Recovery and sign-in (P3)

| Part | What there is now | Tested by |
|---|---|---|
| Backups | Restored at once as a check, encrypted for a key that is elsewhere, sent to any storage | `scripts/check_backup.sh`: everything lost but the copy and the key |
| Vault | `rotate` replaces its keys. In a cloud, its key service unlocks it, with three copies | `scripts/check_vault.py`, with a second Vault as the key service |
| Keycloak | `charts/idp-keycloak`: production mode, no test users, a second factor for everybody, administration not public | `scripts/check_keycloak.py` starts it as the chart says |
| Sessions | End all of one's own or of a person, disable a person, get an administrator back | `test_auth.py` |
| Settings | The API refuses to start with a real address and without https | `test_auth.py` |
| The platform's chart | More copies under load, spread over zones, and a refusal if the database has too few connections | `scripts/check_charts.sh` |

**No sign-out after a while without activity.** The portal asks for news by itself, so every open page would look active. A session ends after 8 hours in any case.

**Still open:** databases that services asked for live only in the cluster and have no backup. In the cloud they are switched off until they do.

## Google Cloud (P4)

[The guide](../operations/google-cloud.md) lists the parts. Decisions:

| Question | Answer |
|---|---|
| Which gateway? | The same as locally. Releases move traffic with it, and that is what was tested |
| Cloud SQL or a database in the cluster? | Cloud SQL. It goes back to any minute, and it survives the cluster |
| How does GitHub sign in? | As itself, only from `main`, only in an environment that waits for a person. No key exists |
| How does the cluster sign in? | Each account by its name. No key exists |
| Who can reach the control plane? | It has no address. Google asks who is there first |

`scripts/check_google.py` builds all three installations, checks 237 objects and looks for anything that only works on one computer.

**It found a fault in our own checks.** `scripts/test_terraform.sh` said PASS for a folder without tests, whatever was wrong in it. It no longer does, and every folder that existed before is valid.

## Measuring (P5)

| Question | Where | How |
|---|---|---|
| What does each team cost? | Resources and cost | Each namespace belongs to one service, and each service to one team |
| What is reserved and never used? | Resources and cost | Per hour, so a busy hour does not hide a quiet one |
| What will the next month cost? | Resources and cost | From the last week, between the cheapest and the dearest of four. Says nothing before seven well measured days |
| How long from a template to the first release, and to production? | Deployments | From services started in the last 90 days. Those that never got there are counted, but have no time |
| Which templates are used, and are they up to date? | Deployments | All services |
| What of the API is used? | Deployments | Counts from Prometheus, nothing about who |
| Were the risk estimates right? | Deployments, once `IDP_RISK_ESTIMATES` is on | One day after each release |

### Learning from real releases

The model still learned from **invented** releases. It gives advice, and no release depends on it. To train it on real ones:

```
docker compose exec -T worker python -m app.risk.quality > releases.jsonl
python ml/train.py --data releases.jsonl
```

- The file has no names of people or services. Its version is a hash of its content, and the model remembers it.
- The split is by time. A release whose outcome was not known yet when the next part began is left out, because nobody could have learned from it.
- With fewer than 10 releases of each outcome in any part, nothing is trained. The portal asks for more: 300, with 50 of each.
- The new model replaces the old one only if it is surely better than always giving the usual shares.
- The portal compares it with always saying what happens most often, shows how far its percentages are off, and which inputs no longer look like those it learned from.
