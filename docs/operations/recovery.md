# When something breaks

Services do not need the platform to run. If only the portal is down, visitors notice nothing, and there is time.

| What happened | What to do |
|---|---|
| The computer or Docker was restarted | `docker compose up -d --wait`, then `python scripts/vault.py unlock` |
| Vault is locked | `python scripts/vault.py unlock`. Services go on with the secrets they have |
| The platform's data is damaged | [Restore a backup](#restore-the-databases) |
| The cluster is broken | `task up` brings it back to what the code says |
| The cluster is gone | [Build it again](#build-the-cluster-again) |
| A release could not go back by itself | Releases stop there. Repair the service, then open its environment in the portal and allow releases again |
| Someone changed the cluster by hand | Nothing. Git's version returns within seconds, and the portal shows what was changed |
| GitHub is down | Nothing. Work waits and goes on later. Running services are not affected |
| Monitoring is down | Repair it before releasing. Without numbers no release goes forward |
| The portal says that something is not measured (`NotMeasured`) | It may still work. Open *Status, Targets* in Prometheus and read the error. If it is a name that is not found, restart CoreDNS |

**The portal shows a warning about the platform itself:**

| Warning | What to do |
|---|---|
| Hardly any free connection | `SELECT usename, state, count(*) FROM pg_stat_activity GROUP BY 1, 2` shows who holds them. Restart that part |
| Background work is waiting | `docker compose ps worker` and its log. If it runs, look at *Failed jobs* in the portal |
| Images are not scanned | The scanner cannot fetch its list of vulnerabilities. The worker's log says why |

## Restore the databases

The service `backup` saves all databases every day and keeps 14 copies.

```
python scripts/database.py list
python scripts/database.py restore 20270101T030000Z.sql.gz
```

It saves the present state first. If something fails, the platform stays stopped. What happened after the backup is lost, but not what runs: that is in Git and the cluster.

**Check that backups work** with `python scripts/database.py drill`. It restores into an empty server beside the real one and compares every table. It also checks that no audit entry has disappeared since the backup before.

Each backup is restored into an empty server right after it is made. One that does not come back completely is not counted as a backup.

**What can be lost:** up to a day. Before something risky, run `python scripts/database.py backup`. In the cloud the database itself keeps every change of the last week.

## Keep copies away from this computer

Backups contain password hashes and sessions, so they leave this computer only encrypted. The key that opens them must not be on this computer.

1. Put in a stick and run `python scripts/database.py keys E:\idp-backup-key.txt`. Print the file or copy it to a second place. **Without it nobody can read a copy.**
2. Say in `.env` where copies go, one of these:

   | Place | In `.env` |
   |---|---|
   | Another disk or a synchronized folder | `BACKUP_TARGET=/away` and `BACKUP_AWAY=D:/idp-copies` |
   | Google Cloud Storage | `BACKUP_TARGET=:gcs,bucket_policy_only:my-bucket/idp`, and the login in `.env.backup` as rclone describes it |
   | Any other that rclone knows | The same way |

3. `docker compose up -d`, then `python scripts/database.py backup` and `python scripts/database.py kit`. Both must say `sent`.

`kit` sends `.env` and Vault's keys and newest copy. Repeat it after you changed a key. A copy that could not be sent is tried again every 5 minutes, and the chat room of `IDP_NOTIFY_URL` hears about a failed backup.

## This computer is gone

On the new one, with Docker, Git and Python:

1. Clone this repository. `python scripts/dev_env.py`, then add `BACKUP_TARGET` and `BACKUP_AWAY` as before.
2. `python scripts/database.py open E:\idp-backup-key.txt FOLDER`, and copy `.env` and `.kube` from that folder over the new ones.
3. `docker compose up -d --build --wait`
4. `python scripts/database.py fetch E:\idp-backup-key.txt`, then `restore` with the name it says.
5. `task up`, then `python scripts/vault.py restore .kube/vault-DATE.snap`.

`scripts/check_backup.sh` proves in CI that the content comes back from an encrypted copy and the key alone.

## Build the cluster again

1. If Vault still answers, save it: `python scripts/vault.py backup`.
2. `task down`, then `task up`. Services return by themselves from Git.
3. Databases that services had asked for live in the cluster. Their content is lost with it.

## Nobody can sign in as administrator

`docker compose exec api python -m app.users.recover EMAIL` gives the role to somebody who has signed in before, and ends their old sessions. It is written to the audit log. In a cluster: `kubectl exec -n idp-platform deploy/idp-api -- python -m app.users.recover EMAIL`.

**An account was stolen:** *Settings* in the portal signs a person out everywhere or disables them. It works with their next click.

## Replace a key

| Key | How |
|---|---|
| A service's secret | Save a new value in the portal and release. Visitors notice nothing |
| The key for reading images | `python scripts/registry_token.py`, then `python scripts/registry_access.py` and `docker compose up -d` |
| Vault's unlock key | `python scripts/vault.py rotate`, then `python scripts/database.py kit`. Older copies of Vault still need the old one, which it keeps |
| The platform's accounts in the cluster | `python scripts/cluster_access.py` |
| The GitHub App's key | Make a new one in the App's settings on GitHub, put it in `.env`, `docker compose up -d`, then delete the old one |
