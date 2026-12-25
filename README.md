# Internal developer platform

A portal where developers create a service from a template, release it safely, and see how it runs. It runs on Kubernetes on one computer.

| Someone wants to | The platform does |
|---|---|
| Start a new service | Makes the repository, the pipeline and the environments from a tested template |
| Release a version | Takes only a scanned and signed image, writes the change to Git, and lets a few visitors try it first |
| Not worry about a bad release | Compares the new version's errors and speed with limits and goes back by itself |
| Know what is wrong | Leads from a number to the failed request and its log line, and names the release behind an outage |
| Get a database, cache or storage | Plans it with Terraform, and another person approves exactly that plan |
| Know what it costs | Measures what each service uses and suggests better sizes |

## Start it

You need Docker Desktop with about 15 GB of memory, Python 3.12 or newer, `kubectl` and [Task](https://taskfile.dev).

1. `task preflight` checks this computer.
2. `task control-up` starts the portal at <http://localhost:28173>. There is one local test account per role, for example `developer` and `sre`. Their password is `IDP_TEST_USER_PASSWORD` in `.env`.
3. `python scripts/github_app.py ORGANIZATION` connects a GitHub organization, and `python scripts/registry_token.py` lets the platform read its images.
4. `task up` creates the cluster `idp` and everything in it. This takes 10 to 25 minutes.

Step 2 is enough to look around. After a restart of the computer, run `python scripts/vault.py unlock`.

## How it fits together

```mermaid
flowchart LR
  person([Developer]) --> portal[Portal and API]
  portal --> db[(PostgreSQL)]
  portal --> worker[Worker]
  worker -->|desired state| git[(GitOps repository)]
  git --> argo[Argo CD]
  argo --> cluster[Services in Kubernetes]
  repo[Service repository] -->|tested, scanned, signed| registry[(Registry)]
  registry --> cluster
  cluster -->|numbers, logs, traces| monitoring[Prometheus, Loki, Tempo]
  monitoring -->|go on or go back| worker
```

The platform only reads the cluster. It changes services through Git, so every change has an author, a reason and a way back.

## Where things are

| Folder | Content |
|---|---|
| `backend`, `frontend` | API, worker and portal |
| `templates` | What new services start from |
| `charts`, `infrastructure` | How services and the cluster are set up |
| `tests`, `ml` | Tests on the real cluster, and the experiment with a risk model |
| `docs` | [What was measured](docs/testing/acceptance-criteria.md), [what to do when something breaks](docs/operations/recovery.md), and the results of each step |

[IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) explains the decisions.
