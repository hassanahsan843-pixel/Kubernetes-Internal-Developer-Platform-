# G2 results: golden paths

Run on 2026-12-22 against the real organization `Kubernetes-Internal-Dev-Platform`.

| Exit gate | Result |
|---|---|
| The wizard produces a repository whose first pipeline is green | Met. `demo-fastapi-868940` was ready in 118 s, through the same API the wizard uses |
| Interrupting creation at every step still produces exactly one repository | Met. Against a simulated GitHub it was stopped before and after every call. For `demo-worker-f783ed` the real worker was killed twice, during and after the repository step, and it finished in 175 s with one repository and one platform commit |
| A template upgrade opens a correct pull request | Met. After a developer had changed the same files, the 1.0.0 to 1.1.0 pull request held only the template's changes, had no conflicts and passed its checks |

On the real repository, a direct push to `main` was refused, and so was a merge before the checks passed. After the upgrade was merged, the catalog showed 1.1.0.

The wizard's pages are tested against a simulated API. They have not been clicked through against real GitHub.

## Built

- FastAPI and background worker templates. A check generates each one with the longest allowed name, then lints, tests, builds and probes it. CI runs it on every push.
- A creation workflow in five saved steps: generate, repository, push, protect, first pipeline. It never overwrites a repository or commit it did not create.
- Template upgrades through a pull request. The developer's changes are kept. Conflicts are left visible, and the pull request opens as a draft that names the files.
- The upgrade uses the platform's own record of where templates come from. The copy in the service repository can be edited by anyone with access, so it is not trusted.
- Each service's shared pipeline is pinned to the commit of its template version, and moves with upgrades.
- Every 15 minutes the platform reads which version each service's main branch uses. The catalog shows that, not what was requested.
- Portal pages for templates, the creation wizard and upgrades.

## Moved to later generations

- Compliance checks beyond the template version.
- OpenTelemetry and trace IDs in the templates. They arrive with the tracing backend in G7, as a first real upgrade.
- GitOps entries for new services arrive with deployments in G5. The release controller currently expects images signed by the pipeline on `main`; it must then also accept the pinned commits.

## Connecting GitHub

The organization is `Kubernetes-Internal-Dev-Platform`.

1. Run `python scripts/github_app.py Kubernetes-Internal-Dev-Platform` and open the address it prints.
2. Continue to GitHub and create the App. Its key is written to `.env`, which Git ignores, and is not displayed.
3. Install the App on the organization for **all repositories**, so that it can work on the ones it creates.
4. Run `task control-up`, then `python tests/e2e/golden_path.py`.

The App can create and administer repositories, write code, pipelines and pull requests, and read pipeline results. It cannot read organization members or secrets.
