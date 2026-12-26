# Security review

Done on 2026-12-25 for the state of this repository. It was a review by its builder with tools and tests, not by an independent person.

## Automatic checks

They run in CI on every change, the attack also every night.

| Check | Result |
|---|---|
| Secrets in the whole history (Gitleaks) | 133 commits, none found |
| Insecure code (Semgrep: Python, TypeScript, Docker, Actions, Terraform, OWASP) | 332 files. One serious finding, an SQL text made of fixed values. It could not be abused and is gone |
| Dependencies with a known, fixable hole (Trivy, high and critical) | 0 in seven lists of packages |
| Attack with OWASP ZAP | 14,985 requests as a signed-in person with every role. No medium or high finding, no internal error |
| Wrong input to every address of the API (Schemathesis) | As administrator, as developer and as a stranger: nothing unexpected |
| Every role against every address | A test fails if a new address has no rule |

Semgrep cannot read Helm templates. `scripts/check_charts.sh` and `scripts/check_policies.py` cover those.

## What this review found

| Finding | State |
|---|---|
| **The attack test had tested almost nothing.** It lost its session, and 94% of its requests ended at the sign-in | Fixed. It now fails if it does not get through. 66 of 92 operations answered it properly. The others were refused for their input or need something the copy does not have |
| **50 people at once blocked the API**, so anyone with an account could have stopped it | Fixed, with a test |
| **The platform's own code was not scanned**, only that of the services | Fixed |
| **`main` is not protected.** Argo CD brings it to the cluster, so whoever may push there controls the cluster | Fixed on 2026-12-26: pull request and all checks, for everybody |
| Prometheus did not see the platform itself for four hours, and nothing said so | Fixed. The portal names what is not measured. Tried live: shown after 6 minutes, gone a minute after the repair |

## Accepted, because this runs on one computer

- Keycloak runs in development mode and without TLS. The portal is only reachable from this computer. For production there is `charts/idp-keycloak`.
- The platform reads its keys from `.env`. Its chart takes them from Vault, which was tested with a trial installation.
- Backups on this disk are not encrypted. Copies elsewhere are, once the owner has chosen a place.
- Whoever controls Docker on this computer controls everything.
- The API has no limit on requests of its own. Keycloak limits wrong passwords.

The threats and their tests are in [the results of G9](../engineering/g9-results.md).
