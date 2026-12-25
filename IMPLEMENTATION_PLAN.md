# Internal Developer Platform: Implementation Plan

| | |
|---|---|
| Status | All generations are done. [Proof for every acceptance criterion](docs/testing/acceptance-criteria.md). Results: [G0](docs/engineering/g0-results.md), [M1](docs/engineering/m1-results.md), [G1](docs/engineering/g1-results.md), [G2](docs/engineering/g2-results.md), [G3](docs/engineering/g3-results.md), [G4](docs/engineering/g4-results.md), [G5](docs/engineering/g5-results.md), [G6](docs/engineering/g6-results.md), [G7](docs/engineering/g7-results.md), [G8](docs/engineering/g8-results.md), [G9](docs/engineering/g9-results.md), [G10](docs/engineering/g10-results.md), [G11](docs/engineering/g11-results.md), [G12](docs/engineering/g12-results.md) |
| Baseline date | 2026-12-22 (tool versions and machine state were checked on this date) |
| Working name | `idp`. The brief mentions `devtron.ai`; Devtron is an existing product in this same space, so choose your own name before publishing. |

**How to use this document.** Sections 1–4 fix the scope and the decisions. Sections 5–14 specify how each part works. Section 15 is the build order with exit gates. Section 19 traces every requirement in the brief to where it gets built. Work through section 15 in order, and do not start a generation until the previous exit gate passes.

---

## 1. Scope

### 1.1 What is being built

A platform where a developer picks a template, gets a repository with a working pipeline, and pushes code. The platform then validates, builds, signs, deploys, verifies, monitors and, if necessary, rolls back that code without the developer touching Kubernetes.

### 1.2 Users

| Role | Can do |
|---|---|
| Developer | Create and deploy services owned by their team |
| Platform Engineer | Maintain templates, the base chart and platform settings |
| DevOps Engineer | Manage pipelines, approve infrastructure and production deployments |
| SRE | Manage SLOs and incidents, approve production deployments, roll back anything |
| Security Engineer | Manage policies, grant time-limited exceptions, read audit logs |
| Administrator | Manage users, teams and roles |

### 1.3 Out of scope

Custom scheduler, container runtime, CI engine or GitOps controller; replacements for GitHub, Prometheus or Grafana; billing; multi-region; a service mesh; and any autonomous change to production by AI. The service mesh in the brief's diagram is replaced by Gateway API traffic splitting, which provides canary releases at a fraction of the memory.

### 1.4 Non-functional targets

These are project targets to be measured, not industry standards. Every published result must state hardware, workload, duration, sample size and method.

| ID | Requirement | Target | Proven by |
|---|---|---|---|
| N1 | Platform API latency, p95 | < 300 ms at 50 virtual users | k6 |
| N2 | Deployment success in controlled tests | ≥ 95% of at least 40 runs | Scripted deployment loop |
| N3 | Automated rollback in defined failure scenarios (section 9.5) | 100% | Rollback suite, 5 runs per scenario |
| N4 | New metric visible in Grafana | < 30 s | Timed probe |
| N5 | Deployment status reflected in the portal | < 10 s after the cluster state changes | Timed probe |
| N6 | Unauthorized operations rejected | 100% of the generated permission matrix | API security suite |
| N7 | Critical security gate bypasses | 0 | Admission test suite |
| N8 | Loss of a control-plane process | No lost or duplicated deployment | Kill tests |
| N9 | Platform database recovery | RPO ≤ 24 h, RTO ≤ 30 min | Restore drill |
| N10 | Reproducibility | Same commit and inputs give equivalent artifacts (matching SBOM and file contents) | Rebuild comparison |

---

## 2. Constraints found on this machine

| Finding | Consequence |
|---|---|
| Docker has 15.2 GiB of memory. Containers from other projects currently use **about 11.9 GiB** of it. | **Blocker.** About 3 GiB is free and this platform needs roughly 9–10 GiB at full size. See 2.1. |
| Windows reported 5.8 GB free of 31.2 GB | The Docker VM can grow only a little |
| Ports 3000, 5432, 6379, 8000, 8081 and 8443 are in use, and several in 18000–18300 | This project uses its own 2xxxx range (2.2) |
| Other kind clusters and a local registry already exist | Use a new cluster named `idp`. Never touch or reuse the others. |
| `helm`, `terraform`, `argocd`, `trivy` and `cosign` are missing; `make` is missing but `task` is installed | Use `Taskfile.yml` in place of a Makefile. Install the rest in G0. |
| Only a Java 17 runtime is present, and `go` is not runnable from Git Bash | Not a problem: template builds run inside containers |
| Windows Application Control blocks some unsigned programs, including Helm | Use the container versions: `task helm`, `task cosign`, `task lint` |
| The project path contains spaces | Quote every path in scripts. The G0 smoke test covers this. |
| Git line-ending handling is not configured | Commit `.gitattributes` with `eol=lf` first, or shell scripts will break inside Linux containers |
| GitHub is signed in as a personal account with no organization | A free organization is needed (decision D2) |

### 2.1 Memory budget

These are planning estimates. G0 measured 3.6 GiB for the cluster with Argo CD, Rollouts, Envoy Gateway and Kyverno, before any platform services, so expect a total of 9–10 GiB.

| Profile | Contents | Estimate |
|---|---|---|
| `core` | kind (1 control plane, 2 workers), Argo CD, Argo Rollouts, Envoy Gateway, platform API, worker, web, PostgreSQL, Redis | 3.2 GiB |
| `obs` | Prometheus, Alertmanager, Grafana, Loki, Tempo, Alloy | 2.2 GiB |
| `sec` | Keycloak, Vault, External Secrets, Kyverno, cert-manager | 1.6 GiB |
| `apps` | Sample services in three environments | 0.8 GiB |
| `chaos` | Chaos Mesh, only during experiments | 0.4 GiB |

**Required action:** pause your other project stacks while working on this one. Raising the Docker VM to about 20 GiB with `.wslconfig` adds margin but does not replace pausing them, and it restarts every running container. Both are your call, and the plan's scripts never stop anything outside `idp`.

### 2.2 Reserved ports (all bound to 127.0.0.1)

| Service | Port | Service | Port |
|---|---|---|---|
| Gateway HTTP / HTTPS | 28080 / 28443 | PostgreSQL | 25432 |
| Platform API (dev) | 28000 | Redis | 26379 |
| Portal (dev) | 28173 | Keycloak | 28180 |
| Kubernetes API | 26443 | | |

Argo CD, Grafana and Vault are reached through the gateway at `*.idp.localhost:28443`. The preflight script checks each port and Windows' reserved port ranges before anything starts.

---

## 3. Architecture decisions

These rows are the record of each decision. Items marked **▲** change something in the brief.

| ID | Decision | Reason |
|---|---|---|
| D1 ▲ | **Build a thin end-to-end slice before the generations.** | The brief's first milestone needs metrics-based rollback, but its generation order puts observability (G7) after deployment strategies (G5). The slice brings in minimal Prometheus early. |
| D2 | **Use a free GitHub organization with public repositories.** | GitHub Apps can create repositories in an organization but not in a personal account with an installation token. On the Free plan, required reviewers for environments work only on public repositories. Public GHCR images also need no pull secrets. |
| D3 ▲ | **Keep the GitOps repository separate** from the platform monorepo. M1 uses a separate `gitops` branch until the organization exists. | Different write permissions, no CI trigger loops, and a clean deployment history. |
| D4 | **CI never holds cluster or GitOps credentials.** The control plane verifies the build and writes the deployment commit. | A compromised build cannot deploy itself. |
| D5 | **Pull-based integration.** Polling reconciliation is the source of truth; webhooks only make it faster. | GitHub cannot reach a laptop. A missed webhook must never lose state. |
| D6 | **Jobs are stored in PostgreSQL (Procrastinate).** Redis is only for caching, rate limits and live-update fan-out. | A job is enqueued in the same transaction as the state change, so neither can exist without the other. Losing Redis loses no work. |
| D7 ▲ | **Envoy Gateway with Gateway API**, not an Ingress controller. | ingress-nginx is retired and its repository is archived. Gateway API also gives weighted traffic for canaries. |
| D8 | **Argo Rollouts for canary and blue-green; native Deployments for rolling and recreate.** | Rollouts has no recreate strategy. Native Deployments have no metric gates, so the platform's release verifier supplies them. |
| D9 ▲ | **Kyverno CEL policies only** (`policies.kyverno.io`: `ValidatingPolicy`, `ImageValidatingPolicy`). | Kyverno 1.20 blocks creation of the older `ClusterPolicy` type that most tutorials use. |
| D10 ▲ | **Grafana Alloy** for collecting logs and traces. | Promtail is deprecated and merged into Alloy. |
| D11 | **One shared, versioned Helm chart** (`idp-service`); services supply only values. | A security fix to the chart reaches every service. Templates do not carry copied manifests. |
| D12 | **Copier** for templates. | It records the template version and performs three-way merges, which is exactly the "upgrade without overwriting code" requirement. |
| D13 | **Backend-for-frontend login.** The API holds tokens and the browser gets an HttpOnly session cookie. | Tokens never reach JavaScript. |
| D14 | **Keycloak** as the OIDC provider, shared by the portal, Argo CD and Grafana. | One identity and one set of groups. |
| D15 | **Every Kubernetes resource has exactly one owner.** Terraform owns the cluster, Argo CD installation and requested data resources. Argo CD owns everything else. | Two controllers managing one object will fight. |
| D16 | **Terraform state in PostgreSQL** (the `pg` backend), in its own database. | Provides remote state with locking at no cloud cost. |
| D17 | **Keep Vault and Terraform** as the brief asks. | Both now use the Business Source License, which allows this use. OpenBao and OpenTofu are open-source alternatives if licensing matters. |
| D18 | **Rollback always changes Git.** | An aborted rollout restores traffic, but Git would still request the bad version. See 9.4. |
| D19 | **The control plane reads the cluster but never writes to it.** | Its service account has `get/list/watch` only. Every change goes through Git or Terraform. |
| D20 | **Backend is a modular monolith** with separate API and worker processes. | Clean domain boundaries without distributed-system overhead. |

---

## 4. Version baseline

Pin exact versions and image digests. Pin GitHub Actions by full commit SHA. At the start of each generation, re-check the versions it introduces. **Do not adopt releases less than 7 days old unless they fix a vulnerability you are exposed to.** In March 2026 an attacker redirected nearly all `trivy-action` tags to malicious code, and SHA pinning is what protects against that.

| Component | Baseline | Note |
|---|---|---|
| kind / node image | 0.33.0 / `v1.36.4` | 1.36 is in the tested range of Argo CD 3.6 and Envoy Gateway 1.10. Pin the digest from kind's release notes. |
| Argo CD | 3.6.x | Tested on Kubernetes 1.34–1.37. Renders with Helm 4. |
| Argo Rollouts | 1.11.0 | Gateway API plugin 0.18.0. Pin its checksum. |
| Envoy Gateway | 1.10.x | Use its bundled Gateway API 1.6.1, **not** the newer 1.7 |
| Helm | 4.3.x | Must match Argo CD's major version |
| Kyverno | 1.20.x | Confirm Kubernetes 1.36 support in G0 |
| Terraform | 1.17.x | |
| kube-prometheus-stack | 96.x | Prometheus 3.17, Grafana 13.x |
| Loki | 3.7.x, community chart 22.x | The chart moved to `grafana-community`. Use `deploymentMode: Monolithic`. |
| Tempo | 3.1.x | Single-process mode only. Microservices mode requires Kafka. |
| Alloy | 1.23.x | |
| External Secrets | 2.15.0 | 3.0.0 is four days old; reassess in G9 |
| Vault | 2.2.x | |
| Keycloak | 26.8.x | |
| cert-manager | 1.21.x or 1.22.x | |
| CloudNativePG | 1.31.x | |
| Chaos Mesh | 2.8.x | |
| PostgreSQL | 18.7 | 19.0 is one month old |
| Redis | 8.12.x | |
| Python | 3.14.x, managed by uv | Your system Python is 3.15; 3.14 is the safer choice for ML libraries |
| FastAPI / SQLAlchemy | 0.168.x / 2.1.x | |
| React / Vite / Tailwind | 19.3 / 8.4 / 4.3 | |
| Trivy / Syft / Cosign | 0.77 / 1.5x / 3.1 | |
| Gitleaks / Semgrep / k6 | 8.30 / 1.190 / 2.4 | |

---

## 5. System architecture

```
                      Browser
                         | session cookie
                         v
 CONTROL PLANE    +-------------+   enqueue in same   +-------------------+
                  | Portal + API|----- transaction -->| Worker            |
                  +------+------+                     | reconcilers, jobs |
                         |                            +---+-----+-----+---+
                 PostgreSQL / Redis                       |     |     |
 .........................................................|.....|.....|.......
 EXECUTION PLANE                                          |     |     |
          create repo, read runs, verify image            |     |     | read-only
        +-------------------------------------------------+     |     | watch
        v                                                       v     |
   GitHub + Actions --> GHCR (signed digest)        GitOps repository  |
   test, scan, build,          |                          |           |
   SBOM, sign                  |                    Argo CD pulls     |
                               |                          v           |
                               +----- image pull --> Kubernetes <-----+
                                                      Kyverno admits
                                                      Rollouts shifts traffic
                                                          |
                                       Prometheus / Loki / Tempo / Grafana
                                                          |
                                     Alertmanager --> incident API --> rollback
```

**Trust boundaries**

| Component | Holds | Does not hold |
|---|---|---|
| Service CI job | Short-lived `GITHUB_TOKEN` for its own repository and packages | GitOps, cluster or platform credentials |
| `idp-provisioner` GitHub App | Repository creation and workflow files | GitOps write access |
| `idp-gitops` GitHub App | Contents write on the GitOps repository only | Administration of any repository |
| Platform service account | Kubernetes `get/list/watch`, excluding Secrets | Any write verb |
| Terraform runner | Write access to data namespaces only | Application namespaces |

**Where the control plane runs.** During development it runs in Docker Compose with hot reload, on kind's Docker network. From G5 it is also packaged as a Helm chart and deployed by its own Argo CD, so the platform delivers itself.

**Environments.** Development, staging and production are namespaces named `<service>-<env>` with separate quotas, network policies and Argo CD projects. Sharing one cluster is not true production isolation, and the documentation must say so.

---

## 6. Repositories

| Repository | Contents | Who writes |
|---|---|---|
| `idp-platform` | The monorepo below | Pull requests |
| `idp-workflows` | Reusable CI workflows, tagged releases | Platform engineers |
| `idp-gitops` | Desired state for all environments | `idp-gitops` App; humans by pull request |
| `<service>` | One per generated service | Owning team |

```
idp-platform/
├── backend/
│   ├── app/{core,auth,users,teams,applications,templates,repositories,
│   │        pipelines,artifacts,environments,deployments,configuration,
│   │        infrastructure,policies,monitoring,slo,incidents,analytics,
│   │        audit,integrations,workers}/
│   ├── migrations/
│   └── tests/{unit,integration,security}/
├── frontend/src/{app,features,components,lib}/
├── charts/{idp-service,idp-platform}/
├── templates/{fastapi,worker,nodejs,react,spring-boot}/
├── infrastructure/{kind,terraform/{modules,live}}/
├── policies/                 # Kyverno policies and their tests
├── observability/            # dashboards, rules, collector configuration
├── ml/
├── tests/{e2e,performance,chaos,rollback}/
├── docs/{architecture,engineering,security,testing,operations}/
├── compose.yaml
└── Taskfile.yml

idp-gitops/
├── platform/                 # Argo CD apps for shared components
├── appsets/                  # ApplicationSet reading services/*/*/app.json
└── services/<service>/<env>/{app.json,values.yaml}
```

Create a directory only when something goes in it. Each backend domain contains `router.py`, `schemas.py`, `service.py`, `models.py` and `repository.py`. Domains call each other's `service` layer and never each other's tables; `import-linter` enforces this in CI.

---

## 7. Control plane

### 7.1 Data model

All tables have a UUIDv7 `id` plus `created_at` and `updated_at` in UTC. Enumerations are text columns with check constraints. Schema changes go through Alembic only.

| Group | Table | Key columns and rules |
|---|---|---|
| Identity | `users` | `oidc_subject` unique, `email`, `status` |
| | `teams` | `slug` unique, `cost_center` |
| | `team_members` | unique (`team_id`, `user_id`) |
| | `roles` | `name`, `permissions[]` |
| | `user_roles` | `user_id`, `role_id`, optional `team_id`, optional `environment_id` scope |
| | `sessions` | `token_hash`, encrypted refresh token, `expires_at`, `revoked_at` |
| Catalog | `applications` | `slug` unique, `owner_team_id`, `lifecycle` (a product grouping) |
| | `services` | `application_id`, `slug` unique, `runtime`, `tier`, `template_version_id` (the deployable unit) |
| | `repositories` | `github_id` unique, `full_name`, `default_branch` |
| | `templates`, `template_versions` | `semver`, `git_ref`, `input_schema`, `status` |
| Delivery | `pipelines`, `pipeline_runs` | `github_run_id` unique with `attempt`, `commit_sha`, `status`, stage timings |
| | `artifacts` | `image_digest` unique per repository, `sbom_ref`, `signature_verified`, `vulnerability_summary` |
| | `environments` | `name`, `rank`, `requires_approval` |
| | `service_environments` | unique (`service_id`, `environment_id`), `namespace`, `known_good_deployment_id` |
| | `deployment_strategies` | `kind`, `steps`, `gate_config` |
| | `deployments` | `artifact_id`, `config_version_id`, `strategy_id`, `state`, `git_commit_sha`, `rollback_of_id` |
| | `deployment_events` | append-only, `sequence`, `type`, `payload` |
| | `approvals` | `subject_type`, `subject_id`, `requested_by`, `decided_by`, `decision` |
| Configuration | `config_versions` | immutable, `version`, `values`, `checksum` |
| | `secret_references` | Vault path and key only, never a value |
| | `feature_flags` | per service and environment |
| Infrastructure | `infrastructure_resources` | `module`, `inputs`, `state_key`, `status` |
| | `terraform_runs` | `plan_digest`, `plan_summary`, `state_serial`, `status` |
| Governance | `policies`, `policy_versions` | `mode` (audit or enforce), `checksum` |
| | `policy_evaluations` | `subject`, `result`, `message` |
| | `policy_exceptions` | `approved_by`, `reason`, mandatory `expires_at` |
| | `audit_logs` | append-only, `actor`, `action`, `target`, `before`, `after`, `correlation_id`, `prev_hash`, `hash` |
| Reliability | `slo_definitions`, `slo_measurements` | `objective`, `window_days`; daily good and total counts |
| | `incidents`, `incident_events` | `severity`, `state`, `fingerprint`, `deployment_id` |
| Analytics | `resource_usage` | hourly rollups only |
| | `recommendations` | `rule_id`, `evidence`, `status` |
| | `model_predictions` | `model_version`, `features`, `probabilities`, `actual_outcome` |
| Plumbing | `idempotency_keys` | unique (`user_id`, `key`), `request_hash`, `response` |
| | `webhook_deliveries` | `delivery_id` unique, `status` |

**Rules the database enforces**

- One active deployment per service and environment, using a partial unique index on `deployments(service_environment_id)` where the state is not terminal.
- `audit_logs`, `deployment_events` and `config_versions` reject updates and deletes, through both a trigger and the application role's grants. The audit hash chain makes tampering detectable.
- `decided_by <> requested_by` for production approvals.
- Raw metrics, logs and traces never enter PostgreSQL.

### 7.2 API

Base path `/api/v1`. OpenAPI is generated from code and committed; CI fails if it drifts. The frontend client is generated from it.

| Area | Endpoints |
|---|---|
| Auth | `GET /auth/login`, `GET /auth/callback`, `POST /auth/logout`, `GET /me` |
| Users and teams | `GET /users`, CRUD `/teams`, `PUT /teams/{id}/members/{user}`, `PUT /users/{id}/roles` |
| Catalog | `POST, GET /applications`, `GET, PATCH /applications/{id}`, `POST /applications/{id}/services`, `GET, PATCH /services/{id}` |
| Templates | `POST, GET /templates`, `POST /templates/{id}/versions`, `GET /templates/{id}/adoption`, `POST /services/{id}/template-upgrade` |
| Pipelines | `POST /pipelines/trigger`, `GET /pipelines`, `GET /pipelines/{id}`, `GET /pipelines/{id}/logs`, `GET /artifacts/{id}` |
| Deployments | `POST, GET /deployments`, `GET /deployments/{id}`, `POST /deployments/{id}/rollback`, `POST /deployments/{id}/promote`, `POST /deployments/{id}/cancel` |
| Approvals | `GET /approvals`, `POST /approvals/{id}/decision` |
| Environments | `GET /environments`, `GET /services/{id}/environments/{env}/resources` |
| Configuration | `GET, POST /services/{id}/environments/{env}/config`, `POST .../config/{version}/restore`, `PUT .../secrets/{name}` (write-only) |
| Infrastructure | `GET /infrastructure/modules`, `POST /infrastructure/requests`, `GET /infrastructure/requests/{id}` |
| Observability | `GET /metrics/{service}`, `GET /logs/{service}`, `GET /traces/{service}` |
| Reliability | CRUD `/slos`, `GET /slos/{id}/budget`, `GET /incidents`, `POST /incidents/{id}/acknowledge`, `POST /incidents/{id}/transition`, `GET /incidents/{id}/report` |
| Governance | `GET /policies`, `GET /policies/evaluations`, `POST /policy-exceptions`, `GET /audit-logs` |
| Analytics | `GET /analytics/deployments`, `/analytics/dora`, `/analytics/resources`, `/analytics/recommendations` |
| Machine and live | `POST /webhooks/github`, `POST /webhooks/alertmanager`, `GET /events/stream`, `GET /healthz`, `GET /readyz` |

**Conventions**

- Errors use `application/problem+json` with a stable `code` and `correlation_id`.
- Lists use cursor pagination.
- Long operations return `202` with a resource to follow. No request waits for a pipeline.
- `POST` operations that create work require `Idempotency-Key`. Reusing a key with a different body returns `409`.
- Updates use `ETag` and `If-Match`.
- GitHub webhooks are checked with HMAC-SHA256 on the raw body in constant time, then de-duplicated by delivery ID.
- Metric and log queries are built from approved templates. Clients never send raw PromQL or LogQL.
- Live updates use Server-Sent Events, filtered by the viewer's team, with replay from `Last-Event-ID`.

### 7.3 Authorization

Default deny. Each route declares one permission, and a test fails if a route declares none. Queries are filtered by team in the repository layer, so a missing check cannot leak another team's rows. Inaccessible resources return `404`, not `403`.

| Permission | Dev | Platform | DevOps | SRE | Security | Admin |
|---|---|---|---|---|---|---|
| Create or edit own team's services | ✓ | ✓ | ✓ | – | – | ✓ |
| Deploy to dev or staging | own team | ✓ | ✓ | ✓ | – | – |
| Request production deployment | own team | ✓ | ✓ | ✓ | – | – |
| Approve production deployment (never one's own) | – | – | ✓ | ✓ | – | – |
| Roll back | own team | – | ✓ | ✓ | – | – |
| Approve infrastructure (never one's own) | – | ✓ | ✓ | – | – | – |
| Manage templates | – | ✓ | – | – | – | – |
| Manage SLOs and incidents | own team | – | – | ✓ | – | – |
| Manage policies and exceptions | – | – | – | – | ✓ | – |
| Read all audit logs | – | – | – | – | ✓ | ✓ |
| Manage users and roles | – | – | – | – | – | ✓ |

An administrator deliberately cannot deploy or approve. The seed data creates one test user per role so that separation of duties can be demonstrated by one person.

### 7.4 Workers and reconciliation

Every long-running operation is a stored state machine, advanced by a job that can be killed and re-run at any point. Each step reads the real external state first, then acts.

| Reconciler | Trigger | Responsibility |
|---|---|---|
| `github-runs` | Webhook, and every 30 s while runs are active | Pipeline status, artifact discovery |
| `deployment` | State change, watch event, and every 10 s while active | Drives section 9.2 |
| `cluster-watch` | Kubernetes watch with resync | Health and drift of Applications, Rollouts and Pods |
| `terraform` | Request or approval | Plan and apply |
| `slo` | Hourly | Error budget and daily measurements |
| `usage` | Hourly | Resource rollups and recommendations |
| `retention` | Daily | Expired sessions, keys, exceptions |

Retries use exponential backoff with jitter and a cap. Exhausted jobs move to a failed state visible in the portal, where an operator can requeue them. External clients have timeouts and circuit breakers. A lock per service and environment prevents concurrent advancement.

### 7.5 Portal

React and TypeScript in strict mode, TanStack Query for server state, React Router, Tailwind, and native form validation backed by the API. Targets WCAG 2.2 AA with full keyboard use.

| # | Page | Gen | # | Page | Gen |
|---|---|---|---|---|---|
| 1 | Login | G1 | 12 | Infrastructure management | G6 |
| 2 | Main dashboard | G1, grows | 13 | Monitoring | G7 |
| 3 | Application catalog | G1 | 14 | SLO management | G8 |
| 4 | Creation wizard | G2 | 15 | Incident management | G8 |
| 5 | Application details | G1, grows | 16 | Security and compliance | G9 |
| 6 | Pipeline history | G3 | 17 | Team management | G1 |
| 7 | Pipeline logs | G3 | 18 | Template catalog | G2 |
| 8 | Deployment management | G5 | 19 | Resource analytics | G10 |
| 9 | Deployment history | G5 | 20 | Audit logs | G1 |
| 10 | Kubernetes resource explorer | G4 | 21 | Platform settings | G1, grows |
| 11 | Environment management | G4 | | | |

Every page handles five states: loading, empty, error, partial data and **stale**. When a source such as Prometheus is unavailable, the portal shows "unknown" with the age of the last data. It never shows green by default. The dashboard answers all eight questions in the brief: registered, healthy, deploying, failed, running pipelines, SLO violations, capacity and recent incidents.

---

## 8. Golden paths and CI

### 8.1 Templates

Each template includes source, tests, a multi-stage non-root Dockerfile, `/livez`, `/readyz`, `/startupz`, `/metrics`, JSON logs with trace IDs, OpenTelemetry setup, a CI caller workflow, a `service.yaml` ownership file and a README.

Order: **FastAPI** (used for the slice), background worker, Node.js, React, Spring Boot. A template is published only when CI generates a project from it, builds it, deploys it to a temporary kind cluster and passes the probes.

**Creating an application** is a resumable sequence: validate → reserve name → generate with Copier → create repository → push → apply branch rules → register service → write GitOps entries → wait for the first green build. Each step checks whether it is already done. On failure the portal shows the failed step with a retry option. A repository is never deleted automatically.

**Upgrades** run `copier update` and open a pull request in the service repository. Conflicts are left visible for the owner. **Compliance** is a scheduled check of each service against the current standard, with results shown per service.

### 8.2 Pipeline

Service repositories contain a short caller; the logic lives in `idp-workflows` at a pinned version.

| Job | Contents | Blocks on |
|---|---|---|
| `verify` | Install from lockfile, format, lint, types, complexity and duplication checks | Any failure |
| `test` | Unit and integration tests, API contract tests, coverage | Failure, or coverage under 80% |
| `secure` | Gitleaks, Semgrep, dependency vulnerabilities, license policy | Any secret; high-confidence findings; fixable critical vulnerabilities |
| `manifest` | Render the chart, schema validation, Kyverno policy test | Any violation |
| `build` | BuildKit build by digest, Trivy image scan, Syft SBOM (CycloneDX) | Fixable critical vulnerabilities |
| `publish` | Push to GHCR; sign with Cosign keyless; attest SBOM, vulnerability result and provenance | Default branch only |

`verify`, `test`, `secure` and `manifest` run in parallel.

**Rules**

- Default `permissions: read-all`. Only `publish` gets `packages: write` and `id-token: write`.
- Pull requests from forks never receive write tokens. `pull_request_target` is not used.
- One build, one digest. The same digest moves from dev to staging to production. Tags are for people; deployments always use digests.
- `SOURCE_DATE_EPOCH`, pinned base digests and lockfiles support N10.
- The signature's identity is the reusable workflow. An image built any other way is refused at admission (section 11.3).

### 8.3 From build to deployable artifact

When a run finishes, the worker resolves the digest from the registry, verifies the signature, workflow identity and attestations, and records the artifact. An unverified artifact cannot be selected for deployment. This trusts cryptographic evidence, not the pipeline's self-reported status.

---

## 9. Deployment and rollback

### 9.1 The `idp-service` chart

Renders a Deployment or Rollout, Services, HTTPRoute, HPA, PodDisruptionBudget, ServiceAccount, NetworkPolicy, ServiceMonitor and alert rules. Defaults:

- Runs as non-root with a read-only root filesystem, all capabilities dropped, `RuntimeDefault` seccomp and no service account token.
- Requests and limits are required, and all three probes are configured.
- HPA of 2–10 replicas at 70% CPU in production. When the HPA is on, `replicas` is omitted from the manifest so Argo CD does not fight it.
- Topology spread across nodes, `preStop` delay and graceful shutdown.
- `values.schema.json` rejects invalid configuration before it reaches Git.

### 9.2 Deployment state machine

```
REQUESTED -> VALIDATING -> AWAITING_APPROVAL -> COMMITTING -> SYNCING
                 |          (production only)                   |
              REJECTED                                          v
                                             VERIFYING <- PROGRESSING
                                                 |              |
                                     pass        |     fail     |
                                  SUCCEEDED <----+----> ROLLING_BACK
                                                           |      |
                                                  ROLLED_BACK   ROLLBACK_FAILED
```

`CANCELLED` is possible before `COMMITTING`. Loss of contact with the cluster is recorded separately as `observation = unknown`, because an unreachable API says nothing about whether the deployment failed.

- **VALIDATING** checks permission, artifact verification, configuration schema, policies, quota, the promotion path (production requires success in staging with the same digest) and that no other deployment is active.
- **COMMITTING** writes one commit with a `Deployment-Id` trailer. After a crash, the worker searches for that trailer before writing, so a deployment can never be committed twice.
- **VERIFYING** applies the release gates and then a bake period. Only then does the release become the environment's **known-good** version.

### 9.3 Strategies

| Strategy | Mechanism | Verified by | Availability |
|---|---|---|---|
| Rolling | Deployment, `maxUnavailable: 0` | Platform release verifier | No downtime |
| Recreate | Deployment, `Recreate` | Platform release verifier | Downtime, with an explicit warning; blocked for tier-1 services |
| Canary | Rollout, HTTPRoute weights 5 → 25 → 50 → 100% | AnalysisRun at each step | No downtime |
| Blue-green | Rollout with active and preview Services | Pre- and post-promotion analysis | No downtime; doubles pods briefly |

**Release gates** (configurable per service, default 5 minutes per canary step):

| Gate | Default |
|---|---|
| Readiness | All new pods ready before the deadline |
| Error rate | < 1% 5xx on the new version |
| Latency | p95 < 500 ms and no more than 1.5× the stable version |
| Restarts | 0 on new pods |
| Saturation | Memory < 90% of limit |
| Availability | Gateway-side success rate, which catches crashes the app cannot report |
| Business check | Optional HTTP check defined by the service |

**No data is never a pass.** A gate needs a minimum request count. With missing data, or with Prometheus unreachable, the result is inconclusive: the rollout pauses, traffic stays where it is, and the owner is notified. After a timeout it rolls back. Demonstrations use k6 for steady traffic.

**Integration details that commonly break**

- Argo CD must ignore HTTPRoute backend weights and use `RespectIgnoreDifferences=true`. Otherwise self-heal resets the canary mid-rollout.
- The Gateway API plugin supports canary only. Blue-green switches Service selectors behind a fixed route.
- Version-specific metrics require the pod template hash as a label.
- The chart must write out every defaulted HTTPRoute field (`group`, `kind`, `matches`). Otherwise Argo CD reports permanent drift.
- The Rollouts chart needs `providerRBAC.providers.gatewayAPI: true`.
- The Envoy service needs `externalTrafficPolicy: Cluster` to be reachable from Windows.
- The plugin is downloaded at controller start. Pin its checksum and bake it into the deployment so a restart does not depend on GitHub.

### 9.4 Rollback

1. **Restore traffic.** For canary and blue-green, Argo Rollouts aborts inside the cluster and traffic returns to the stable version at once, even if the control plane is down.
2. **Correct Git.** The platform commits the known-good digest, configuration version and chart version together. Without this step Git still requests the broken release, Argo CD reports the service as degraded, and any later sync could retry it.
3. **Verify recovery** using the same gates.
4. **Record** the reason and gate evidence, open an incident, write the audit event and block the failed artifact from being redeployed without an override.

Rolling and recreate deployments have no separate step 1, so recovery starts with the Git commit and is slower. The portal states this when the strategy is chosen.

| Special case | Behavior |
|---|---|
| First deployment, no known-good version | Mark failed, keep the evidence, open an incident. Nothing exists to roll back to. |
| Rollback itself fails | `ROLLBACK_FAILED`, SEV1 incident, automation stops for that service until a person acts |
| Database migrations | Never reversed automatically. Changes follow expand → migrate → contract across separate releases, so the previous version always works with the current schema. A release marked as contracting requires approval and disables automatic rollback. |
| Shared secret changed | Rollback restores references, not old secret values |

### 9.5 Failure scenarios that must pass (N3)

| ID | Injected failure | Expected result |
|---|---|---|
| R1 | Container crashes on start | Rolled back |
| R2 | Readiness never succeeds | Rolled back at the deadline |
| R3 | 20% of requests return 500 | Canary aborted at the first gate |
| R4 | 2 s of added latency | Canary aborted |
| R5 | Image digest does not exist | Rejected before commit; if removed later, rolled back |
| R6 | Business check fails | Rolled back |
| R7 | Prometheus down during a gate | Paused, never promoted |
| R8 | Worker killed at each state | Resumes; exactly one commit |
| R9 | Manual `kubectl` change to replicas or image | Drift detected and reverted |

---

## 10. Infrastructure as Code

**Layers.** `cluster` (kind, node configuration) → `bootstrap` (CRDs, Argo CD, root application) → everything else through Argo CD. The `requests` layer contains developer-requested resources, each with its own state.

**Modules.** `kind-cluster`, `argocd-bootstrap`, `environment` (namespace, quota, limits, default-deny network policy), `postgres-database` (CloudNativePG), `redis-cache`, `object-storage` (SeaweedFS, because MinIO's repository is archived). Each has input validation, documentation and `terraform test`. DNS uses `*.localhost`, and load balancing uses the gateway's mapped ports.

**Request flow**

1. The developer picks a catalog module and fills in a validated form. Free-form Terraform is not accepted.
2. The platform checks quota and generates the configuration.
3. An isolated runner executes `init`, `validate` and `plan -out`.
4. The portal shows the change summary. Any delete or replace is highlighted and needs a second confirmation.
5. Someone other than the requester approves.
6. The runner applies **that exact plan file**. If the state has changed since planning, it is discarded and re-planned.
7. Connection details go to Vault, and the service catalog is updated.

Plan and state files can contain secrets, so both are encrypted or access-restricted and never shown raw. A nightly plan detects drift.

A cloud (for example EKS) version of the `cluster` module is an extension after G12. It costs money, so it is never created without your explicit approval.

---

## 11. Security

### 11.1 Threat model summary

| Threat | Control | Test |
|---|---|---|
| Developer deploys another team's service | Team-scoped authorization in the data layer | Permission matrix |
| Compromised CI job deploys malicious code | CI has no deployment credentials; signature identity check | Unsigned and wrongly signed images are refused |
| Compromised third-party Action | SHA pinning, minimal permissions, 7-day delay | Lint rejects tag references |
| Direct `kubectl` change to production | Read-only access, Argo CD self-heal, audit | R9 |
| Forged webhook | HMAC, replay protection | Invalid, altered and replayed payloads |
| Secret in Git or logs | Gitleaks before commit and in CI, log redaction, write-only API | Planted canary secrets |
| Stolen session | HttpOnly, Secure and SameSite cookies, CSRF token, rotation, revocation | Session suite |
| Server-side request forgery through repository or check URLs | Allow-list; private address ranges blocked | SSRF suite |
| Insider alters history | Append-only audit with hash chain | Tamper test |
| Container escape or lateral movement | Restricted pod security, default-deny network policy | Cross-namespace connection test |

### 11.2 Secrets

Vault runs with persistent storage, not development mode, and authenticates workloads by Kubernetes service account. External Secrets copies approved paths into the service's namespace. Each service can read only its own path. Database credentials are short-lived where the client supports it, and rotation triggers a controlled restart.

Vault seals on every restart. A documented task unseals it with keys kept outside the repository. Existing workloads keep running while Vault is sealed.

Before G9, local secrets live in an untracked `.env` file and in Kubernetes Secrets created by the bootstrap task. Nothing is ever committed.

### 11.3 Admission policies

Signature policies set a 30 s webhook timeout, because a first check can take 10 s. Each policy starts in audit mode, is measured, then enforced. The same files run in CI, so developers see violations before merging.

| Policy | Rule |
|---|---|
| `require-non-root` | No root user, no privilege escalation |
| `deny-privileged` | No privileged pods, host namespaces or host paths |
| `require-resources` | Requests and limits on every container |
| `require-probes` | Readiness and liveness on services |
| `allowed-registries` | Approved registry paths, digests only |
| `verify-signature` | Signed by the approved workflow identity |
| `verify-scan` | Signed scan attestation with no unapproved critical vulnerabilities and an age limit |
| `restrict-public-routes` | Public exposure requires approval |

Admission cannot scan an image itself, so `verify-scan` relies on the signed CI attestation. A scheduled scan of running images opens findings for vulnerabilities discovered later. Policies fail closed for service namespaces and exclude core system namespaces, so a Kyverno outage cannot lock up the cluster. Exceptions need a reason, an approver and an expiry date.

### 11.4 Other controls

Pod Security Admission `restricted` on all service namespaces, TLS at the gateway through cert-manager with a local CA, resource quotas, least-privilege service accounts, and Kubernetes API access bound to localhost.

---

## 12. Observability and SRE

### 12.1 Telemetry

| Signal | Path | Retention |
|---|---|---|
| Metrics | App and cluster → Prometheus, 15 s scrape | 15 days, size-capped |
| Logs | Containers, Kubernetes events → Alloy → Loki | 7 days |
| Traces | OpenTelemetry → Alloy → Tempo | 3 days; keep all errors, sample the rest |

Logs carry `trace_id`, `span_id`, `correlation_id`, `service`, `env` and `version`. Only low-cardinality fields become Loki labels. Grafana links metrics to traces through exemplars and traces to logs through `trace_id`. The platform instruments itself in the same way, and passes trace context through its job queue.

CI logs are fetched from GitHub on demand. Audit logs stay in PostgreSQL as the system of record, with a copy in Loki for searching.

**Dashboards**, stored as code: platform health, service overview, deployment comparison (new vs stable), cluster capacity, pipelines and DORA, SLOs. The portal links to them and shows key charts natively.

### 12.2 SLOs

SLIs are request-based: good events divided by total events. This keeps them valid when the laptop sleeps, because no traffic means no failures counted. Prometheus rules are generated from `slo_definitions` and committed to Git. Daily good and total counts are saved in PostgreSQL, so a 30-day window works with 15 days of metrics.

Error budget = 1 − objective. For 99.9% over 30 days this is 43.2 minutes of full outage.

| Alert | Burn rate | Windows | Action |
|---|---|---|---|
| Fast | 14.4× | 1 h and 5 min | Page |
| Medium | 6× | 6 h and 30 min | Page |
| Slow | 1× | 3 days and 6 h | Ticket |

When less than 25% of the budget remains, production deployments show a warning and require canary. At 0%, only fixes with an SRE override proceed. SLAs are modeled as reporting targets, with a note that they are not contractual.

### 12.3 Incidents

`DETECTED → ACKNOWLEDGED → INVESTIGATING → MITIGATING → RESOLVED → CLOSED`. Reopening is allowed from `RESOLVED`.

- Created by alerts, failed rollbacks or people. Alerts with the same fingerprint update the open incident.
- The timeline attaches deployments and configuration changes from the previous 60 minutes, plus links to logs and traces for the time window.
- Severity comes from service tier and impact.
- Closing a SEV1 or SEV2 requires a post-incident report, generated as a draft from the timeline.
- MTTD and MTTR are calculated from recorded timestamps.

### 12.4 DORA metrics

| Metric | Definition used here |
|---|---|
| Deployment frequency | Successful production deployments per day |
| Lead time | Commit time to production success, median and p90 |
| Change failure rate | Production deployments that were rolled back or linked to an incident, divided by all |
| Failed deployment recovery time | Failure detection to verified recovery |

Test and demonstration deployments are flagged and excluded.

---

## 13. Resources and intelligence

### 13.1 Resource and cost analytics

Hourly rollups of CPU, memory, storage and network by service, team and environment. Cost is a configurable rate card applied to requested or used resources, whichever is greater, and is labeled as an estimate.

| Rule | Condition | Suggestion |
|---|---|---|
| Memory risk | p95 > 85% of limit | Increase the limit |
| Over-provisioned | p95 < 30% of request for 7 days | Reduce the request to p95 plus 30% |
| CPU throttling | > 10% of periods throttled | Increase CPU |
| Fixed replicas with variable load | Peak more than 3× the trough | Enable autoscaling |
| Idle | No requests for 7 days | Review or remove |

Each suggestion shows its evidence. Accepting one creates a normal configuration change that passes through the usual gates.

### 13.2 Machine learning (G11, optional)

**Boundary.** Predictions are advisory. They can suggest canary, extra checks or review. They can never approve a release, skip a gate or change infrastructure.

**Deployment risk model**

- **Labels** come from recorded outcomes, not opinion: low = clean success; medium = success with manual intervention or gate warnings; high = failed or rolled back.
- **Features** are the ten in the brief, using only values known before the deployment.
- **Network** is 10 → 32 (ReLU) → 16 (ReLU) → 3 (softmax) with cross-entropy loss. Implement forward and backward passes by hand in NumPy, verify gradients numerically, then reproduce the result in PyTorch.
- **Baselines:** a rule-based score, logistic regression and gradient boosting. If the network does not beat them, report that and serve the best model.
- **Evaluation:** split by time, not at random. Report per-class precision, recall and F1, confusion matrix, PR-AUC, false positive rate, calibration and latency.

**The data problem.** This project will generate only a few hundred deployments, which is not enough to train a reliable model. Synthetic data can prove the pipeline works, but results on it must be labeled synthetic and never presented as real predictive accuracy. Predictions run in shadow mode against actual outcomes until there is evidence that they help.

**Anomaly detection.** Start with seasonal statistical thresholds, then compare Isolation Forest, using injected faults as ground truth.

**Incident assistant.** Summarizes an incident from its timeline, metrics and redacted logs, and cites the evidence for each claim. It has read-only access. Log content is treated as untrusted input, since it can contain text designed to manipulate a model. The feature is off by default and the platform works fully without it.

---

## 14. Failure handling

| Failure | Behavior |
|---|---|
| PostgreSQL | API returns `503` for all writes; running services are unaffected; restore procedure documented |
| Redis | Cache bypassed; live updates fall back to polling; rate limiting uses a stricter in-process limit |
| GitHub | Work stays queued with backoff; running services are unaffected |
| Registry | Deployment blocked in `VALIDATING`; existing pods continue |
| Kubernetes API | Status shows unknown; reconciliation resumes on return |
| Argo CD | Git keeps the desired state; the deployment waits in `SYNCING` and raises an alert |
| Prometheus | Gates become inconclusive, so nothing is promoted; the portal shows monitoring as degraded |
| Vault | Existing secrets stay mounted; new deployments needing new secrets wait |
| Keycloak | Current sessions continue until expiry; new logins fail with a clear message |
| Kyverno | Service namespaces refuse new pods; system namespaces continue |
| Application pod | Kubernetes restarts or replaces it |
| Rollback | Stops automation and escalates (9.4) |

**Backups.** A nightly encrypted database dump, copied outside the Docker VM, along with Vault snapshots. Git is already distributed. The cluster itself is disposable and is rebuilt from Terraform and Git. A restore drill is part of G12.

---

## 15. Build order

Every generation ends with: tests passing in CI, documentation updated, a recorded demonstration, and its exit gate met. Sizes are relative (S, M, L, XL).

### G0: Preflight and technical spikes (M)

Tasks: create the GitHub organization and two Apps; install missing tools at pinned versions; set up repository standards (`.gitattributes`, pre-commit with Gitleaks, Renovate, branch rules); write `task preflight`, `task up` and `task down`; and run the spikes below. Spikes are throwaway experiments that test the riskiest assumptions while changing course is still cheap.

| Spike | Question | If it fails |
|---|---|---|
| S1 | Do all profiles fit in memory? Measure each. | Two nodes, shorter retention, run profiles separately |
| S2 | Does kind's default network actually block traffic denied by NetworkPolicy? | Install Calico |
| S3 | Does a canary shift HTTPRoute weights with Argo CD self-heal on? | Pod-ratio canary |
| S4 | After an abort, does the Git correction return the app to healthy with no traffic loss? | Redesign 9.4 before building on it |
| S5 | Can a GitHub App create a repository and push workflow files? | User-token flow |
| S6 | Can Kyverno verify a keyless signature from a reusable workflow identity on Kubernetes 1.36? | Verify in the control plane plus registry allow-list |
| S7 | Does a Copier update produce a clean pull request on an edited project? | Limit upgrades to platform-owned files |

**Exit gate:** all spikes have a recorded answer, and `task up` then `task down` works twice from clean without affecting other containers.

### M1: First vertical slice (L)

The brief's 12-step milestone with the minimum of each part: one hand-made FastAPI service, a basic pipeline, one environment, Argo CD, a canary with one error-rate gate, basic Prometheus and Grafana, and a small script-level version of the Git correction.

**Exit gate:** a pushed commit reaches the cluster with no manual step; a faulty commit is detected and the previous version is restored in both the cluster and Git; both runs are recorded.

### G1: Platform foundation (L)

Backend skeleton, core middleware, migrations, Keycloak login, sessions, teams, roles, authorization, audit log, job queue, application registry, and portal pages 1–3, 5, 17, 20 and 21.

**Exit gate:** the full permission matrix passes; the audit tamper test passes; killing the worker mid-job loses nothing; API p95 is under 300 ms.

### G2: Golden paths (L)

Template registry, Copier generation, resumable creation workflow, FastAPI and worker templates, catalog detail, and pages 4 and 18. Node.js, React and Spring Boot templates follow once the first two are proven.

**Exit gate:** the wizard produces a repository whose first pipeline is green; interrupting creation at every step and retrying produces exactly one repository; a template upgrade opens a correct pull request.

### G3: CI and artifacts (L)

Reusable workflows from 8.2, signing, attestations, artifact verification, run reconciliation, and pages 6–7.

**Exit gate:** planted secret, vulnerable dependency, insecure code and failing test each block the build; an unsigned image is never deployable; missed webhooks are recovered by polling; the rebuild comparison passes.

### G4: Kubernetes and Helm (L)

`idp-service` chart, environments, quotas, HPA, network policies, probes, resource explorer, and pages 10–11.

**Exit gate:** pod kill, node drain, liveness failure, readiness failure, memory limit, HPA scale up and down, and network isolation tests all pass.

### G5: GitOps and progressive delivery (XL)

ApplicationSets, the complete state machine, all four strategies, gates, rollback, approvals, promotion, drift detection, pages 8–9, and the platform's own Helm deployment.

**Exit gate:** R1–R9 pass five times each; production cannot be approved by its requester; the same digest is proven through all three environments.

### G6: Infrastructure as Code (L)

Rebuild the cluster from Terraform, modules, state backend, request workflow, drift check, and page 12.

**Exit gate:** destroying and recreating the `idp` cluster returns every service to healthy from code alone; a database request completes end to end; a stale plan is refused.

### G7: Observability (L)

Loki, Tempo, Alloy, correlation, dashboards as code, live log viewing, and page 13.

**Exit gate:** starting from an error spike, a user reaches the responsible trace and log line in three clicks; N4 and N5 are met; a log scan finds no planted secrets.

### G8: SRE and incidents (L)

SLO definitions, generated rules, burn-rate alerts, budget policy, incidents, reports, DORA, and pages 14–15.

**Exit gate:** SLO calculations match hand-computed fixtures and `promtool` tests; an injected outage creates one incident linked to the responsible deployment.

### G9: Security and compliance (L)

Vault, External Secrets, full Kyverno set in enforce mode, exceptions, scheduled rescans, TLS, and page 16.

**Exit gate:** every rule in 11.3 has a passing and a failing test; secret rotation works without downtime; no secrets remain in `.env` for the in-cluster deployment; the threat model tests pass.

### G10: Resources and cost (M)

Rollups, quotas in the portal, rate card, recommendations, and page 19.

**Exit gate:** rollups match direct Prometheus queries within 2%; each recommendation rule is tested with a fixture; accepting one produces a tracked change.

### G11: Intelligent automation (L, optional)

Section 13.2.

**Exit gate:** gradient check passes; models are compared honestly with baselines; disabling the feature changes no deployment decision.

### G12: Hardening and evidence (L)

Load, chaos and recovery tests, security review, documentation, and a final measured report.

**Exit gate:** section 17 is complete with evidence for every item.

**Dependencies.** G0 → M1 → G1 → G2 → G3 → G4 → G5, in order. After G5, G6 and G7 can go in either order. G8 needs G7. G9 needs G5. G10 needs G7. G11 needs G8 and real deployment history. **G0 to G6 matter most.** If time is short, drop G11 first, then the Java and React templates, then G10.

---

## 16. Test strategy

| Layer | Tool | Covers | Runs |
|---|---|---|---|
| Unit | Pytest, Hypothesis, Vitest | State machines, quotas, SLO math, permissions, rollback eligibility | Every push |
| Integration | Testcontainers | PostgreSQL, Redis, queue, fake GitHub | Every push |
| Contract | Schemathesis, recorded fixtures | API vs OpenAPI; GitHub, Argo CD and Prometheus responses | Every push |
| Chart and policy | `helm template`, kubeconform, Kyverno CLI, `promtool` | Manifests, policies, alert rules | Every push |
| Cluster | Pytest on temporary kind | G4 and G5 behavior | Pull requests to main |
| End to end | Playwright | The brief's 12-step scenario | Nightly and before release |
| Security | Generated permission matrix, admission tests, ZAP | Section 11.1 | Every push / nightly |
| Performance | k6 | API load, concurrent users, deployment time | Per generation |
| Chaos | Chaos Mesh | Pod kill, network delay, dependency loss, resource pressure, every row of section 14 | G12 and on demand |

**Rules.** Coverage is at least 85% for the backend and 95% for `deployments`, `policies` and `auth`. A bug fix starts with a failing test. Flaky tests are fixed or removed, never retried until green. Tests never use the real GitHub organization, except a small nightly suite with its own prefix. Chaos experiments are restricted to the `idp` cluster by a context check.

---

## 17. Final acceptance

Each item needs a linked artifact (test report, recording or measurement) in `docs/testing/acceptance-criteria.md`.

| # | Criterion | Generation |
|---|---|---|
| 1 | Create an application from a golden-path template | G2 |
| 2 | Repository triggers an automated pipeline | G3 |
| 3 | Tests and security scans run automatically | G3 |
| 4 | Images are built, scanned and stored | G3 |
| 5 | Deployments are managed through GitOps | G5 |
| 6 | Multiple environments are supported | G4, G5 |
| 7 | Rolling and canary deployments work | G5 |
| 8 | Failed releases roll back automatically | G5 |
| 9 | Kubernetes resource health is visible | G4 |
| 10 | Metrics, logs and traces are correlated | G7 |
| 11 | SLOs and error budgets are calculated | G8 |
| 12 | Incidents can be generated and investigated | G8 |
| 13 | Infrastructure is provisioned through Terraform | G6 |
| 14 | Unauthorized operations are blocked | G1, G9 |
| 15 | Resource usage is measured | G10 |
| 16 | Unit, integration, E2E, security and performance tests pass | G12 |
| 17 | A recovery procedure is documented and rehearsed | G12 |
| 18 | Real measurements are in the documentation | G12 |

**Final demonstration:** the six showcases in the brief, run in one sitting: commit to production, live canary, correlated telemetry, automatic rollback, a reviewed Terraform change, and error budget with incident recovery.

---

## 18. Risks

| Risk | Likelihood | Impact | Response |
|---|---|---|---|
| Not enough memory with other projects running | **High** | High | 2.1; profiles; measured in S1 |
| Scope is too large to finish | **High** | High | Strict exit gates; documented drop order; M1 is already a complete demonstration |
| Upstream tools change quickly | High | Medium | Pinned versions, re-check per generation, Renovate |
| Argo CD, Rollouts and Gateway API conflict | Medium | High | S3 and S4 before any code depends on them |
| Several kind clusters exhaust file-watch limits ("too many open files") | Medium | Medium | Preflight check; pause unused clusters |
| Supply-chain attack through CI | Low | High | SHA pinning, minimal permissions, release delay |
| Laptop sleep creates gaps and false alerts | High | Low | Request-based SLIs; restart grace period |
| Low traffic makes gates meaningless | High | Medium | Minimum sample size; k6 traffic |
| Local results presented as production-grade | Medium | High | Method stated with every number; single-cluster limits documented |

---

## 19. Coverage of the brief

| Brief section | Covered in |
|---|---|
| 1 Objectives and users | 1 |
| 2 Control and execution planes | 5 |
| 3 Technology stack | 3, 4 |
| System 1: Portal | 7.5, 8.1; G1, G2 |
| System 2: CI | 8.2, 8.3; G3 |
| System 3: Kubernetes | 9.1; G4 |
| System 4: GitOps; deployment strategies | 9; G5 |
| System 5: Terraform | 10; G6 |
| System 6: Observability | 12.1; G7 |
| System 7: SRE and chaos | 12.2–12.4, 16; G8, G12 |
| System 8: Security | 11; G9 |
| System 9: Golden paths | 8.1; G2 |
| System 10: Configuration and secrets | 7.1, 7.2, 11.2; G5, G9 |
| System 11: Resources and cost | 13.1; G10 |
| System 12 and ML section | 13.2; G11 |
| Database, API and frontend | 7 |
| Workflows A, B, C, D | 8.1; 8.2–9.2; 9.4; 10 |
| Testing, KPIs | 16, 1.4, 12.4 |
| Failure handling | 14 |
| Boundaries, generations, repository structure | 1.3, 15, 6 |
| Acceptance criteria | 17 |

Configuration resolves in this order, with later values winning: platform defaults → environment → service → runtime flags. The merged result is validated, versioned and stored with each deployment, so a rollback restores the exact configuration that ran.

**Documentation.** The brief's `docs/` structure is adopted as is. Each document is written in the generation that creates its subject. The operations set includes a runbook for every alert, and CI fails if an alert has no runbook link.

---

## 20. Decisions needed from you before G0

| # | Decision | Recommendation |
|---|---|---|
| 1 | GitHub organization | Create a free one, with public repositories. Only you can do this. |
| 2 | Memory | Pause the other project stacks while working on this one |
| 3 | Name | Pick a name that is not Devtron; `idp` is used until then |

---

## Sources for time-sensitive facts

- [Ingress NGINX retirement](https://www.kubernetes.io/blog/2025/11/11/ingress-nginx-retirement/)
- [Argo CD 3.6 tested Kubernetes versions](https://argo-cd.readthedocs.io/en/release-3.6/operator-manual/tested-kubernetes-versions/) and [3.5 upgrade notes on Helm 4](https://argo-cd.readthedocs.io/en/stable/operator-manual/upgrading/3.4-3.5/)
- [Kyverno 1.20.0 release](https://github.com/kyverno/kyverno/releases/tag/v1.20.0) and [migration to CEL policies](https://kyverno.io/docs/guides/migration-to-cel/)
- [Rollouts Gateway API plugin](https://rollouts-plugin-trafficrouter-gatewayapi.readthedocs.io/en/latest/quick-start/) and [its canary-only limit](https://www.doit.com/blog/unlock-powerful-progressive-delivery-with-gateway-api-and-argo-rollouts)
- [Trivy compromise advisory](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23)
- [Loki community chart move](https://grafana.com/docs/loki/latest/setup/upgrade/upgrade-to-community/) and [Promtail deprecation](https://grafana.com/docs/loki/latest/release-notes/v3-5/)
- [Tempo 3.0 release notes](https://grafana.com/docs/tempo/latest/release-notes/v3-0/)
- [GitHub environments by plan](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)
