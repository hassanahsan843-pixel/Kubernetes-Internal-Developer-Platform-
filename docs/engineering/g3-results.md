# G3 results: CI and artifacts

Run on 2026-12-22 against the real organization. The exit gate is met.

| Exit gate | Status |
|---|---|
| Planted secret, vulnerable dependency, insecure code and failing test each block the build | Met on the real `demo-fastapi-868940`. Each pull request failed at the intended job and built no image (`tests/e2e/gates.py`) |
| An unsigned image is never deployable | The verifier is proven on real images: ours passed, and unsigned, wrong commit, wrong repository, wrong pipeline, missing, and signed without evidence were all refused (`tests/e2e/evidence.py`). In the organization, `demo-fastapi-868940` at `8dc1451` was verified as signed by the pipeline of template 1.2.0, and four images built before evidence was required were rejected. Deployments arrive in G5 and must require a verified artifact |
| Missed webhooks are recovered by polling | Met. GitHub has never sent this platform a notification, and every run was recorded, including those from before this feature. A test recovers 250 missed runs |
| The rebuild comparison passes | Met for `sample-api` and the FastAPI template: two uncached builds, no file different (`scripts/check_rebuild.py`). The worker template was not compared |

## Built

- A `secure` job runs Semgrep and a dependency scan. An image is built only after it, the tests and the secret scan pass.
- Each published image gets a signed contents list, vulnerability scan and build record, and then a signature.
- The platform follows every pipeline run. It looks every 30 seconds while something is active and every 2 minutes otherwise.
- An artifact counts as verified only if a published version of the shared pipeline signed it, for that exact repository, commit and `main`, with all three pieces of evidence and no fixable critical vulnerability. The database refuses a verified artifact without proof.
- If the registry or signature service is unreachable, the artifact stays pending. It is neither passed nor rejected.
- A webhook receiver that checks the signature and ignores repeats. A notification only starts a poll, so nothing in it is trusted. It is off until `IDP_GITHUB_WEBHOOK_SECRET` is set, because GitHub cannot reach a laptop.
- Portal pages for pipeline history, one pipeline with its image and logs, and running a pipeline again. That was tried on a real failed pipeline: attempt 2 ran and the fault was blocked again.

## Reading private images

The App was given **Packages: read**, and its token carries it, but the registry still answers "installation not allowed to Read organization package". GitHub documents that Packages accepts only classic personal access tokens outside its own pipelines. So the platform uses a second key that can do nothing except read packages:

1. Create a classic token with the single scope `read:packages` and an expiry date.
2. Run `python scripts/registry_token.py` and paste it. The script refuses any other scope.
3. Run `docker compose up -d --wait`.

The key belongs to the person who made it and must be replaced when it expires. Without it, images stay pending and cannot be used. The App's Packages permission is not needed and can be set back to **No access**.

## Differences from the plan

- Pipelines start from GitHub events or by running one again. There is no trigger for an arbitrary branch.
- The license policy, the coverage limit and the `manifest` job are not built. The manifest job needs the chart from G4.
- Semgrep's rules are downloaded at run time, so a new rule can fail a build that passed before.
- There is no separate `pipelines` table, because every service has exactly one pipeline.

## Watch

Registering an application had a p95 of 256 and 281 ms in two undisturbed runs, against a limit of 300 ms. It reached 534 ms while two images were being built on the same computer.

Checking one image took 14 to 50 s, because Cosign runs four times. That delays a deployment but not the portal.
