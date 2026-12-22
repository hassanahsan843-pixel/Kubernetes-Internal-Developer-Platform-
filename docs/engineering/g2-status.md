# G2 status: golden paths

As of 2026-12-22. **G2 is not finished.** Its exit gate needs real repositories, and those need a GitHub organization and App.

| Exit gate | Status |
|---|---|
| The wizard produces a repository whose first pipeline is green | **Not run.** Needs the GitHub App below |
| Interrupting creation at every step still produces exactly one repository | Met against a simulated GitHub: the workflow was stopped before and after every call, then resumed. Not yet run against the real one |
| A template upgrade opens a correct pull request | **Not built** |

## Built

- FastAPI and background worker templates. A check generates each one with the longest allowed name, then lints, tests, builds and probes it. CI runs it on every push.
- A creation workflow in five saved steps: generate, repository, push, protect, first pipeline. It never overwrites a repository or commit it did not create.
- Portal pages for templates and the creation wizard. Until GitHub is connected, the wizard says so.

## Still to do in G2

- Template upgrades, adoption and compliance.
- Pin the shared pipeline to a version. Generated services currently use `@main`.
- Tag and publish version 1.0.0 of the templates.
- OpenTelemetry and trace IDs in the templates. They arrive with the tracing backend in G7, as a first real upgrade.
- GitOps entries for new services arrive with deployments in G5.

## Connecting GitHub

1. Create a free organization at <https://github.com/account/organizations/new>.
2. In the organization's settings, open Developer settings, then GitHub Apps, and create an app. Turn the webhook off. Give it these repository permissions and nothing else:
   - Administration: read and write
   - Contents: read and write
   - Workflows: read and write
   - Actions: read
3. Generate a private key, then install the app on the organization for all repositories.
4. Add these to `.env`, which Git ignores. Write the key on one line with `\n` between its lines, inside double quotes.

   ```
   IDP_GITHUB_OWNER=your-organization
   IDP_GITHUB_APP_ID=123456
   IDP_GITHUB_APP_PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY-----\n...\n-----END RSA PRIVATE KEY-----\n"
   ```
5. Run `task control-up`.
