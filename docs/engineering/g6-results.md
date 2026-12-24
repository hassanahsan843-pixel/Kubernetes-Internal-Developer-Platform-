# G6 results: infrastructure as code

Run on 2026-12-24 on the local `idp` cluster.

| Exit gate | Result |
|---|---|
| Destroy and recreate the cluster | Removed in 19 s. Back in 22 min 46 s with one command and no help: all 22 applications healthy, every service answering with the same image as before. Other projects were using the same computer meanwhile, and swap was full |
| A database request end to end | Ready 36 s after it was asked for, in the last run. The service writes and reads. The password is not in Terraform's state |
| A stale plan is refused | Refused. A new plan is made by itself and needs its own approval. The data was still there afterwards |

`python tests/e2e/infrastructure.py SERVICE_ID` passes 33 of 33 checks in 10 minutes. It also covers:

- The same service in another environment, and another service, cannot reach the database. Unencrypted connections are refused.
- Nobody approves their own request, and deleting needs the name typed again. Deleting leaves nothing behind.
- A change made by hand is noticed, and nothing is repaired until someone asks.
- The runner was killed right after the cluster accepted the first objects, for a database and for a cache. Both were planned again and finished.
- A cache and an object store work from the service. The store was checked by connecting to it, not by storing a file.

`python tests/e2e/runner.py` proves that the runner prepares every module without internet, and cannot open the state of the cluster itself.

## Built

- **`scripts/cluster.py up`, `plan` and `down`.** Two Terraform layers: the cluster, then Argo CD. Everything else comes from Git. `down` refuses to delete requested databases unless told to.
- **Three modules**: PostgreSQL, a Redis cache and S3 object storage. Passwords are made in the cluster or are never written to the state.
- **Requests in the portal**: a person of the owning team asks, sees the plan, and someone else approves exactly that plan.
- **A separate runner** without internet at run time, with its own login that opens only the state of requested resources.
- **A drift check every night** that changes nothing.

## Found while testing

- The memory limit given to the API server (500 MB) was too low once monitoring and logs ran. It needed 590 MB, so it cleaned its memory without a pause and used about four processor cores. With 1200 MB it uses a quarter of one. The rebuild above was measured before this was fixed.
| Problem | Fix |
|---|---|
| A new cluster stood still: the name lookup fix came from Git, but Argo CD needed lookups to read Git | Terraform applies it before Argo CD |
| A finished database was reported as failed, because the operator adds its own defaults to it | Terraform now expects them |
| A cache never started. The provider fills in "may run as root" when the setting is left out | The setting is written out, for the storage too |
| The Terraform provider leaves an administrator's login for the cluster in its working folder | Ignored by Git. The secret scan had already refused the commit |

## Limits

- Requested databases live in the cluster, so deleting the cluster deletes their content. There is no backup yet.
- A database with one copy is away for a few seconds when its size changes.
- The portal shows the name of the Secret that holds the password. Handing passwords to services comes with Vault in G9.
