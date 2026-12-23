# Terraform

| Layer | Holds | Changed by |
|---|---|---|
| `live/cluster` | The kind cluster and its limits | `task up` |
| `live/bootstrap` | Argo CD, the closed `data-*` namespaces, the runner's account | `task up` |
| One state per request | What a developer asked for in the portal | The Terraform runner, after an approval |

Everything else in the cluster comes from `infrastructure/platform` through Argo CD. Each object has one owner.

State is in the control plane's PostgreSQL, which runs outside the cluster. The layers and the requests have separate databases and logins, because the first holds administrator access to the cluster.

## Modules

| Module | Makes | Inputs |
|---|---|---|
| `kind-cluster` | One control plane, two workers, ports on 127.0.0.1 only | `name`, `node_image` (by digest), `ports`, `memory_mb` |
| `argocd-bootstrap` | Argo CD and the application that installs the rest | `chart_version`, `values`, `repository`, `revision`, `path` |
| `environment` | A closed namespace with a quota and default limits | `name`, `environment`, `quota` |
| `postgres-database` | PostgreSQL 18 run by CloudNativePG, with TLS | `size`, `storage_gb` (1 to 20), `copies` (1 or 2) |
| `redis-cache` | Redis without a disk | `size` |
| `object-storage` | SeaweedFS with one S3 bucket | `size`, `storage_gb` (1 to 20) |

The last three also take `name`, `service` and `environment`, and return `connection`: address, port, database and the name of the secret. Only pods of that service in that environment can connect. Passwords are made inside the cluster or written straight to it, so they are never in a plan or in the state.

Test all of them with `task terraform-test`. It needs no cluster.
