# The platform at Google

Everything is described and tested without an account: the plans, every object and the rights in the database. **It has not run at Google yet**, because that needs an account that pays. Expect small surprises the first time, and begin with `development`.

## What it is

One Google project for each of development, staging and production.

| Part | At Google | On one computer |
|---|---|---|
| Cluster | GKE, private machines, no address for its control plane | kind |
| Machines | One group for the platform, one for services | Two containers |
| Database | Cloud SQL, private, back to any minute of the last week | A container |
| Way in | Load balancer, real names, Let's Encrypt | Ports of this computer |
| Vault | Three copies, unlocked by Cloud KMS, saved every 6 hours | One, unlocked by hand |
| Sign-in | `charts/idp-keycloak` | Keycloak for development |
| Passwords | Made by Terraform, only in Secret Manager, in no plan or state | `.env` |
| Backups | A bucket in which nobody can change or delete a copy before its time | A folder |

| | development | staging | production |
|---|---|---|---|
| Zones | 1 | 1 | 3 |
| Machines | 1 to 4 small ones that may vanish | 2 to 5 | 6 to 18 |
| Standby database | no | no | yes |
| Protected from deletion | no | no | yes |

Ask Google's price calculator before the start. Production costs many times what development does. The budget is an alarm by e-mail, **not a limit**.

## The first time

You need a Google project with billing, a domain, and the programs `gcloud`, `terraform` and `kubectl`. `NAME` is `development`, `staging` or `production`.

1. **Only you can do this step.** It makes the place for Terraform's state, the sign-in for GitHub and the alarm for costs:

   ```
   cd infrastructure/terraform/live/google-start
   gcloud auth application-default login
   terraform init
   terraform apply -var project=PROJECT -var environment=NAME -var billing_account=ACCOUNT -var budget=50
   ```

   Keep the file `terraform.tfstate` that it leaves there. Git ignores it.
2. On GitHub, under *Settings, Secrets and variables, Actions, Variables*, enter the two values it printed. Under *Environments*, make `google-plan` and `google-NAME`. Allow both only for `main`, and give `google-NAME` a required reviewer. **Without the reviewer, everything is changed right after the plan.**
3. *Actions, google, Run workflow* with the layer `google`. Read the plan, then approve.
4. The summary shows name servers: enter them where you bought the domain. It also shows a block of JSON. Save it as a file and run

   ```
   python scripts/google_installation.py NAME BACKEND PORTAL < FILE
   ```

   `BACKEND` and `PORTAL` are the platform's images with their digests. In the file it writes, enter your e-mail address as `administrator`. Open a pull request. The repository is public, so everybody can see the project's name and the domain. Nothing in the file is secret.
5. Run the workflow again with the layer `google-platform`. It installs Argo CD, and Argo CD installs the rest.
6. Set up Vault as soon as its first copy runs, and give it the platform's keys from `.env`:

   ```
   KUBECONFIG=.kube/NAME/idp.yaml gcloud container clusters get-credentials idp --location LOCATION --dns-endpoint
   IDP_INSTALLATION=NAME python scripts/vault.py setup
   IDP_INSTALLATION=NAME python scripts/vault.py keys
   ```

   Copy `.kube/NAME/vault.json` to where the backup key is.
7. Make a person in Keycloak. Its administration has no public address: `kubectl port-forward -n idp-platform service/login 8080:80`. The first administrator is called `first-administrator`, and the password is in Secret Manager as `platform-login-admin`. Make a real administrator and delete that one.

## Afterwards

- **Changes** go through a pull request. Argo CD brings those in `infrastructure/google`. For Terraform, run the workflow.
- **A new version of the platform:** new digests in `infrastructure/google/NAME/installation`.
- **Grafana:** `kubectl port-forward -n monitoring service/monitoring-grafana 3000:80`.
- **The database, back to a minute:** `gcloud sql instances clone SOURCE NEW --point-in-time=TIME`, look at it, then decide.
- **Vault, back to a copy:** fetch it from `vault/` in the bucket, then `IDP_INSTALLATION=NAME python scripts/vault.py restore FILE`.

## Stop paying

Run the workflow with the action `destroy`: first the layer `google-platform`, then `google`. Delete load balancers and disks that Kubernetes left behind, since Terraform does not know them. The bucket with backups refuses to go until its copies have reached their age. Production refuses altogether until `protected` is false in its file.

Doing it again later works. Names that Google never gives back have a random ending.

## Not there yet

- **Databases and storage that developers request** are switched off there. They need the Terraform runner in the cluster and backups of their own.
- **Traffic between two clusters.** Each of the three stands alone.
