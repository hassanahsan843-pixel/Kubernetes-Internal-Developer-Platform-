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

**The copies are on the same disk.** `python scripts/database.py copy FOLDER` puts them somewhere else. Keep `.env` and `.kube/vault.json` with them, because a restore needs both.

## Build the cluster again

1. If Vault still answers, save it: `python scripts/vault.py backup`.
2. `task down`, then `task up`. Services return by themselves from Git.
3. Databases that services had asked for live in the cluster. Their content is lost with it.

## Replace a key

| Key | How |
|---|---|
| A service's secret | Save a new value in the portal and release. Visitors notice nothing |
| The key for reading images | `python scripts/registry_token.py`, then `python scripts/registry_access.py` and `docker compose up -d` |
| The platform's accounts in the cluster | `python scripts/cluster_access.py` |
| The GitHub App's key | Make a new one in the App's settings on GitHub, put it in `.env`, `docker compose up -d`, then delete the old one |
