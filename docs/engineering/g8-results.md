# G8 results: objectives and incidents

Run on 2026-12-24 and 25 on the local `idp` cluster.

| Exit gate | Result |
|---|---|
| Objectives match numbers worked out by hand | Backend tests with fixed numbers, and 11 kinds of made-up traffic through the real alert rules in Prometheus' own test tool |
| An injected outage creates one incident, linked to the responsible deployment | Yes, for both kinds of outage below: one incident each, with the right release |

Two releases passed all their checks and broke five minutes later, with steady visitors:

| | Every request fails | The pod says it is not ready |
|---|---|---|
| Incident opened by itself | 66 s after the first failure | 79 s after the alert began |
| Alerts, incidents | 2 alerts, 1 incident | 1 alert, 1 incident |
| Failed visitor requests | 980. The budget counted 957, because Prometheus estimates between its readings | 0. The gateway keeps using a pod that is not ready when there is no other, and this one still answered |
| Incident saw the recovery | 4 min 45 s after the repair was released | 6 s after |

After six quiet minutes without visitors, no old outage came back.

## Built

- **Objectives** for availability and speed, counted at the gateway, because a service that is down cannot count what it did not answer.
- **Error budgets.** Below a quarter, a release needs the canary strategy. At zero, only a site reliability engineer can release a repair, with a reason that is kept.
- **Alerts** made from each objective and written to Git: for a fast, a medium and a slow use of the budget.
- **Incidents** open by themselves from an alert or a failed production release. They name the release before the trouble and collect what happened. A serious one can only be closed with a finished report.
- **Delivery numbers** (DORA) on the page for deployments. Tests are left out unless someone asks for them.

## Found while testing

The unit tests had passed. The live outages showed the rest.

| Problem | Fix |
|---|---|
| An incident stayed open up to 25 minutes after the repair, because one alert remembers half an hour | It ends when the last five minutes are good again. Without visitors nothing is proven, and it stays |
| That fix brought an outage back that was already repaired, as soon as visitors stayed away. A second incident opened for it | The last known five minutes count |
| A short total outage also starts the three-day alert, which then kept the incident open for hours | That alert counts only for an incident that is nothing else |
| Rules that were already in Git kept their old form after an update of the platform | The platform renews them when it starts |
| The delivery numbers left out test releases but counted their incidents | Both are left out |

The computer's containers were shut down without warning between two runs. Afterwards nothing was lost: every service came back by itself in under three minutes, and the failures from before the shutdown were still counted.

## Run it again

`python tests/e2e/reliability.py SERVICE_ID errors|down` and `python scripts/check_slo_rules.py`. The service needs the demo's `FAULT` setting.

## Limits

- The test itself had two mistakes, both corrected. The corrected version ran in G12: incidents after 77 and 103 s, and 985 of 1,008 failures counted.
- The budget counts failures to within about 2% of those in the same hour, because Prometheus estimates the edges of each hour.
- With fewer than five failures no alert starts, so one failed request at night wakes nobody.
- An outage is noticed after about a minute. The gateway is read every few seconds, but one bad moment is not yet an outage.
- Without visitors, only a service whose pods are all gone is noticed.
