"""Back up, check and restore the platform's databases.

Usage: python scripts/database.py backup | list | copy FOLDER | drill | restore FILE
       python scripts/database.py keys FILE | kit | fetch KEYFILE | open KEYFILE FOLDER

  backup   saves all databases now, restores them once as a check, and sends an encrypted copy
           away. The service "backup" also does it once a day
  copy     copies all backups to a folder, best on another disk
  drill    saves, restores into an empty server beside the real one, and compares every table.
           Also looks for the last audit entry of the backup before in the real server
  restore  replaces the databases by a backup, after saving what is there now

Copies elsewhere can only be read with a private key that is not on this computer:
  keys     makes a pair. The private one goes to FILE, best on a stick. .env gets the public one
  kit      sends .env, Vault's unlock key and its newest copy away, encrypted. Do it after
           changing a key
  fetch    on a new computer: gets the newest copy and puts it into the list, for "restore"
  open     on a new computer: unpacks the newest kit into a folder

A backup holds sessions and password hashes. Keep copies where only you can read them.
"""

import io
import re
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose"]
VOLUME = "idp-control_backups"  # the whole name. Searching for it also finds "backups-away"
SPARE = "idp-restore-drill"
USERS = ["api", "worker", "terraform", "keycloak", "portal"]
# A role that is in use cannot be dropped. It exists already, so nothing is missing.
HARMLESS = re.compile(
    r'role "postgres" (already exists|cannot be dropped)|current user cannot'
    r'|cannot drop the currently open database|database "template1" already'
)
# template1 is what the restore itself is connected to. It is empty in every server.
COUNT = """
SELECT format('SELECT %L, count(*) FROM %I.%I', schemaname || '.' || relname, schemaname, relname)
FROM pg_stat_user_tables ORDER BY 1 \\gexec
"""


def run(*command, text=None, check=True):
    return subprocess.run(command, input=text, cwd=ROOT, check=check, capture_output=True,
                          text=True, encoding="utf-8")  # fmt: skip


def backup():
    said = run(*COMPOSE, "run", "--rm", "-T", "--no-deps", "--entrypoint", "sh", "backup",
               "/backup.sh", "now").stdout  # fmt: skip
    print(said.strip())
    return re.search(r"saved (\S+)", said)[1]


def files():
    return run(*COMPOSE, "run", "--rm", "-T", "--no-deps", "--entrypoint", "sh", "backup",
               "-c", "cd /backups && ls -1 *.sql.gz").stdout.split()  # fmt: skip


def counts(*server):
    """The number of rows of every table in every database."""
    query = "SELECT datname FROM pg_database WHERE NOT datistemplate"
    names = run(*server, "psql", "-U", "postgres", "-Atc", query).stdout.split()
    found = {}
    for name in names:
        rows = run(*server, "psql", "-U", "postgres", "-d", name, "-At", text=COUNT).stdout
        found |= {f"{name}.{t}": int(n) for t, n in (r.split("|") for r in rows.split())}
    return found


def load(file, *server):
    """Play a backup into a server. Returns what went wrong."""
    command = ["docker", "run", "--rm", "--network", "none", "-v", f"{VOLUME}:/b:ro",
               "--entrypoint", "gunzip", image(), "-c", f"/b/{file}"]  # fmt: skip
    reader = subprocess.Popen(command, stdout=subprocess.PIPE)
    done = subprocess.run([*server, "psql", "-q", "-U", "postgres", "-d", "template1"],
                          stdin=reader.stdout, capture_output=True, text=True, check=False,
                          encoding="utf-8")  # fmt: skip
    wrong = [w for w in done.stderr.splitlines() if "ERROR" in w and not HARMLESS.search(w)]
    if reader.wait() or done.returncode:
        wrong.append(f"the backup could not be read to its end: {done.stderr[-300:]}")
    return wrong


def image():
    return run(*COMPOSE, "config", "--images", "postgres").stdout.split()[0]


def tool(script, data=None):
    """Run a script where age, rclone and the other place are at hand."""
    done = subprocess.run([*COMPOSE, "run", "--rm", "-T", "--no-deps", "--entrypoint", "sh",
                           "backup", "-eo", "pipefail", "-c", f"umask 077; {script}"],
                          input=data, cwd=ROOT, check=False, capture_output=True)  # fmt: skip
    if done.returncode:
        sys.exit(f"That did not work: {done.stderr.decode(errors='replace')[-400:]}")
    return done.stdout


def keys(name):
    file, env = Path(name).resolve(), ROOT / ".env"
    if file.exists() or ROOT in file.parents:
        sys.exit("Choose a new file outside this folder, best on a stick or another disk.")
    held = env.read_text("utf-8")
    if re.search(r"^BACKUP_RECIPIENT=.", held, re.MULTILINE):
        sys.exit("There is a key already. Older copies need it. To replace it on purpose, delete "
                 "BACKUP_RECIPIENT from .env and keep the old private key.")  # fmt: skip
    made = tool("age-keygen 2>/dev/null").decode()
    file.write_text(made, "ascii")
    file.chmod(0o600)
    public = re.search(r"public key: (age1\w+)", made)[1]
    end = "" if held.endswith("\n") else "\n"
    env.write_text(f"{held}{end}BACKUP_RECIPIENT={public}\n", "utf-8", newline="\n")
    print(f"The private key is in {file}. Keep it, and a second one elsewhere: without it nobody "
          "can read a copy. Now set BACKUP_TARGET, see docs/operations/recovery.md")  # fmt: skip


def kit():
    """What a backup alone does not give back: the keys."""
    held = [
        ROOT / ".env",
        ROOT / ".kube/vault.json",
        *ROOT.glob(".kube/vault-old-*.json"),
        *sorted(ROOT.glob(".kube/vault-2*.snap"))[-1:],
    ]
    held = [file for file in held if file.exists()]
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as tar:
        for file in held:
            tar.add(file, file.relative_to(ROOT).as_posix())
    ready = 'test -n "$BACKUP_RECIPIENT" && test -n "$BACKUP_TARGET"'
    if tool(f"{ready} && echo yes || echo no").strip() != b"yes":
        sys.exit("Nothing was sent. It needs a key and a place: docs/operations/recovery.md")
    name = f"/tmp/kit-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.tar"
    print(tool(f"cat > {name}; sh /backup.sh send {name}", packed.getvalue()).decode().strip())
    print("Inside:", ", ".join(file.name for file in held))


def newest(pattern, key, then):
    find = f"rclone --quiet lsf --include '{pattern}' \"$BACKUP_TARGET\" | sort | tail -n 1"
    return tool(f"cat > /tmp/key; name=$({find}); [ -n \"$name\" ] || exit 3; "
                f"rclone --quiet cat \"$BACKUP_TARGET/$name\" | age -d -i /tmp/key {then}",
                Path(key).read_bytes())  # fmt: skip


def fetch(key):
    newest("*.sql.gz.age", key, '> /backups/.fetched; gunzip -c < /backups/.fetched > /dev/null; '
           'mv /backups/.fetched "/backups/${name%.age}"')  # fmt: skip
    print(f"Fetched. Newest in the list: {files()[-1]}")


def open_kit(key, folder):
    packed = newest("kit-*.tar.age", key, "")
    target = Path(folder).resolve()
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
        tar.extractall(target, filter="data")
        print(f"Unpacked into {target}: {', '.join(tar.getnames())}")


def audit_kept(file):
    """Whether the audit log still ends the way it did, or goes on from there.

    The hash chain proves that no entry was changed. It cannot show that the last ones are gone.
    """
    show = f"gunzip -c '/backups/{file}' | sed -n '/^COPY public.audit_logs /,/^\\\\\\.$/p'"
    said = run(*COMPOSE, "run", "--rm", "-T", "--no-deps", "--entrypoint", "sh", "backup",
               "-c", show).stdout  # fmt: skip
    rows = [line.split("\t") for line in said.splitlines() if "\t" in line]
    if not rows:
        return False
    number, digest = max((int(row[0]), row[-1]) for row in rows)
    query = f"SELECT hash FROM audit_logs WHERE seq = {number}"
    found = run(*COMPOSE, "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "idp",
                "-Atc", query).stdout.strip()  # fmt: skip
    print(f"The backup {file} ends with audit entry {number}. Still there: {found == digest}")
    return found == digest


def drill():
    real = [*COMPOSE, "exec", "-T", "postgres"]
    earlier = files()[-1:]
    before = counts(*real)
    file = backup()
    after = counts(*real)
    run("docker", "rm", "-f", SPARE, check=False)
    begin = time.monotonic()
    try:
        run("docker", "run", "-d", "--rm", "--name", SPARE, "--network", "none", "--memory",
            "512m", "--tmpfs", "/var/lib/postgresql", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
            image())  # fmt: skip
        spare = ["docker", "exec", "-i", SPARE]
        while run(*spare, "pg_isready", "-h", "127.0.0.1", check=False).returncode:
            if time.monotonic() - begin > 60:
                sys.exit("The empty server did not start.")
            time.sleep(0.5)
        wrong = load(file, *spare)
        took = time.monotonic() - begin
        restored = counts(*spare)
    finally:
        run("docker", "rm", "-f", SPARE, check=False)
    for name in sorted(before.keys() | restored.keys()):
        low, high = sorted((before.get(name, -1), after.get(name, -1)))
        if not low <= restored.get(name, -1) <= high:
            wrong.append(f"{name}: {restored.get(name)} rows instead of {low} to {high}")
    if earlier and not audit_kept(earlier[0]):
        wrong.append("Audit entries are missing or were replaced since the backup before. That is "
                     "only right if an older backup was restored in between.")  # fmt: skip
    print(f"{len(restored)} tables, {sum(restored.values())} rows, restored in {took:.0f} s")
    print("\n".join(["FAIL", *wrong]) if wrong else "PASS every table is complete")
    sys.exit(bool(wrong))


def restore(file):
    if file not in files():
        sys.exit(f"There is no backup {file}. See: python scripts/database.py list")
    begin = time.monotonic()
    print("Saving what is there now.")
    backup()
    # Before anything stops: can the chosen file be read to its end, the way load() reads it?
    run("docker", "run", "--rm", "--network", "none", "-v", f"{VOLUME}:/b:ro", "--entrypoint",
        "gunzip", image(), "-t", f"/b/{file}")  # fmt: skip
    run(*COMPOSE, "stop", *USERS)
    wrong = load(file, *COMPOSE, "exec", "-T", "postgres")
    if wrong:
        sys.exit("\n".join(["The restore failed. The platform stays stopped.", *wrong]))
    # Brings an older backup up to the current schema too.
    run(*COMPOSE, "up", "-d", "--wait")
    print(f"The platform runs on {file} after {time.monotonic() - begin:.0f} s.")


def copy(folder):
    target = Path(folder).resolve()
    target.mkdir(parents=True, exist_ok=True)
    run(*COMPOSE, "cp", "backup:/backups/.", str(target))
    print(f"{len(list(target.glob('*.sql.gz')))} backups in {target}")


if __name__ == "__main__":
    alone = {"backup": backup, "list": lambda: print("\n".join(files())), "drill": drill}
    alone["kit"] = kit
    given = {"restore": restore, "copy": copy, "keys": keys, "fetch": fetch}
    if len(sys.argv) == 2 and sys.argv[1] in alone:
        alone[sys.argv[1]]()
    elif len(sys.argv) == 3 and sys.argv[1] in given:
        given[sys.argv[1]](sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == "open":
        open_kit(*sys.argv[2:])
    else:
        sys.exit(__doc__)
