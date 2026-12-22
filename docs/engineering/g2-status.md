# G2 status: golden paths

As of 2026-12-22. **G2 is not finished.** Its exit gate needs real repositories, and those need a GitHub App in the organization.

| Exit gate | Status |
|---|---|
| The wizard produces a repository whose first pipeline is green | **Not run.** Needs the GitHub App below. `tests/e2e/golden_path.py` is ready to run it |
| Interrupting creation at every step still produces exactly one repository | Met against a simulated GitHub: stopped before and after every call, then resumed. Not yet run against the real one |
| A template upgrade opens a correct pull request | Merging is tested with real Git repositories. The pull request is tested only against the simulated GitHub |

## Built

- FastAPI and background worker templates. A check generates each one with the longest allowed name, then lints, tests, builds and probes it. CI runs it on every push.
- A creation workflow in five saved steps: generate, repository, push, protect, first pipeline. It never overwrites a repository or commit it did not create.
- Template upgrades through a pull request. The developer's changes are kept. Conflicts are left visible, and the pull request opens as a draft that names the files.
- The upgrade uses the platform's own record of where templates come from. The copy in the service repository can be edited by anyone with access, so it is not trusted.
- Each service's shared pipeline is pinned to the commit of its template version, and moves with upgrades.
- Every 15 minutes the platform reads which version each service's main branch uses. The catalog shows that, not what was requested.
- Portal pages for templates, the creation wizard and upgrades.

## Still to do in G2

- Run the exit gate against real GitHub.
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
