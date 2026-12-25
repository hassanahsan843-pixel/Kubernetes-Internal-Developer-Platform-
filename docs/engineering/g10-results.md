# G10 results: use, cost and suggestions

Run on 2026-12-25 on the local `idp` cluster.

| Exit gate | Result |
|---|---|
| Hourly numbers match direct Prometheus queries within 2% | 35 of 36 numbers within 0.6%. One is 2.28% off, see below |
| Each rule for a suggestion is tested with a fixture | All six, also right at their limits, and nine cases in which nothing may be suggested |
| Accepting one produces a tracked change | Live: "uses 78 MB, which is 89% of its limit of 88 MB", accepted, new version of the settings with name and reason, and 128 MB in the cluster after the release |

## Built

- **Use of every hour** for each service and environment: processor, memory, storage and network, used and reserved.
- **Costs** as an estimate from prices that a platform engineer sets. Each hour counts what was reserved or used, whichever is more. Old hours keep their old price.
- **Suggestions** for memory, processor, idle services and automatic scaling. The platform never changes anything by itself, and accepting one still needs a release.
- **How much was measured** stands next to every sum.

## The comparison found a real mistake

`python tests/e2e/usage.py` adds up every single measurement by hand. At first the stored numbers were up to 7.5% off in hours with releases:

| Cause | Effect | Fix |
|---|---|---|
| Prometheus' `increase` guesses what lies outside the first and last measurement | A check that ran for half a minute counted a quarter too much | Last value minus the value when the hour began |
| Ended pods keep their memory value for five minutes | Too much memory after each release | Only running pods count |
| Two minutes without numbers counted as no use | 3% too little | An average of the measured moments, up to a tenth of an hour of silence |

The calculation by hand was corrected too: it assumed equal distances between measurements.

`python scripts/check_usage.py` now tries the same questions in CI with Prometheus' own tool, on made-up pods with known answers. It fails with the old questions.

## Limits

- **The one number over 2%** is memory in an hour with eleven releases. Its 22 pods lived for seconds or minutes and are measured every 10 to 17 seconds, so nobody can know their start and end better.
- Only two hours were measured without a break of more than 150 seconds, because the computer and the cluster were restarted often. The others were left out of the comparison.
- Four of the six rules need a week of measurements. They are tested with made-up weeks, not live.
- The prices are examples. A local cluster has no bill.

## Run it again

`python tests/e2e/usage.py SERVICE_ID compare 24` and `python tests/e2e/usage.py SERVICE_ID suggestion`.
