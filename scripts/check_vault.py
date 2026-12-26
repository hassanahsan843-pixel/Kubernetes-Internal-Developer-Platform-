"""Try scripts/vault.py on throwaway Vaults: one unlocked by hand and one by a key service.

A second Vault plays the cloud's key service. For scripts/vault.py both look the same. Needs Docker.
"""

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import vault as tool  # noqa: E402

IMAGE = "hashicorp/vault:2.2.2"
NET = "idp-vault-check"
LINES = """
listener "tcp" {
  address     = "[::]:8200"
  tls_disable = true
}
storage "raft" {
  path = "/vault/file"
}
disable_mlock = true
api_addr      = "http://127.0.0.1:8200"
cluster_addr  = "http://127.0.0.1:8201"
"""
SEAL = """
seal "transit" {
  address    = "http://idp-vault-check-service:8200"
  token      = "only-here"
  key_name   = "idp"
  mount_path = "transit/"
}
"""
ADDRESS = ["-e", "VAULT_ADDR=http://127.0.0.1:8200", "-e", "SKIP_CHOWN=1", "-e", "SKIP_SETCAP=1"]


def docker(*command, text=None, check=True):
    done = subprocess.run(["docker", *command], input=text, capture_output=True, check=False)
    if check and done.returncode:
        sys.exit(f"docker {command[0]}: {done.stderr.decode()[-600:]}")
    return done.stdout


def start(name, config):
    script = f"cat > /tmp/storageconfig.hcl <<'X'\n{config}\nX\n"
    script += "mkdir -p /vault/file; exec vault server -config=/tmp/storageconfig.hcl"
    docker("run", "-d", "--name", name, "--network", NET, "--user", "vault", *ADDRESS,
           "--entrypoint", "sh", IMAGE, "-c", script)  # fmt: skip


def answers(name):
    for _ in range(60):
        if docker("exec", *ADDRESS, name, "vault", "status", "-format=json", check=False):
            return
        time.sleep(0.5)
    sys.exit(docker("logs", name).decode()[-600:] or f"{name} does not start")


def through(name):
    """What scripts/vault.py does with kubectl, with docker."""

    def vault(command, *, secret="", text="", check=True):
        script = f"read -r VAULT_TOKEN; export VAULT_TOKEN; exec {command}"
        done = subprocess.run(
            ["docker", "exec", "-i", *ADDRESS, name, "sh", "-c", script],
            input=f"{secret}\n{text}".encode(),
            capture_output=True,
            check=False,
        )
        if check and done.returncode:
            sys.exit(f"{command.split(' -')[0]}: {done.stderr.decode()[-500:]}")
        return done.stdout

    return vault


def sealed_after_restart(name):
    docker("restart", "-t", "2", name)
    answers(name)
    for _ in range(20):
        if not tool.status()["sealed"]:
            return False
        time.sleep(0.5)
    return True


def check(name, config, by_itself):
    start(name, config)
    answers(name)
    tool.vault = through(name)
    tool.configure = lambda root: tool.vault("vault secrets enable -path=x kv", secret=root)
    with tempfile.TemporaryDirectory() as folder:
        tool.KEYS = Path(folder) / "vault.json"
        tool.setup()
        root = tool.administrator()
        tool.vault("vault kv put x/a value=kept", secret=root)
        first = tool.key()
        tool.rotate()
        assert tool.key() != first, "the key is the same"
        assert not list(Path(folder).glob("vault-new*")), "a new key was left behind"
        assert sealed_after_restart(name) != by_itself, "unlocked in the wrong way"
        tool.unlock()
        old, new = first, tool.key()
        # The key before must be worth nothing now.
        tool.KEYS.write_text(json.dumps({"unlock_key": old}), "utf-8")
        try:
            tool.administrator()
        except SystemExit:
            pass
        else:
            sys.exit("FAIL the old key still makes administrators")
        tool.KEYS.write_text(json.dumps({"unlock_key": new}), "utf-8")
        root = tool.administrator()
        said = tool.vault("vault kv get -field=value x/a", secret=root)
        assert said.strip() == b"kept", "the content is gone"
        for what in ("generate-root", "rekey"):
            begun = tool.vault(f"vault operator {what} -init", check=False)
            assert not begun, f"strangers may begin a {what}"
    print(f"PASS {'unlocked by a key service' if by_itself else 'unlocked by hand'}")


def main():
    names = [f"{NET}-service", f"{NET}-hand", f"{NET}-cloud"]
    chart = Path(__file__).resolve().parents[1] / "infrastructure/platform/applications.yaml"
    assert re.search(r"chart: vault\n\s+targetRevision: 0\.35\.0", chart.read_text("utf-8")), (
        "The chart has another version. Set IMAGE to its Vault."
    )
    docker("network", "create", NET)
    try:
        docker("run", "-d", "--name", names[0], "--network", NET, *ADDRESS, IMAGE, "server",
               "-dev", "-dev-root-token-id=only-here",
               "-dev-listen-address=0.0.0.0:8200")  # fmt: skip
        answers(names[0])
        service = through(names[0])
        service("vault secrets enable transit", secret="only-here")
        service("vault write -f transit/keys/idp", secret="only-here")
        # At once, each in a process of its own.
        both = [subprocess.Popen([sys.executable, __file__, name]) for name in names[1:]]
        if any([process.wait() for process in both]):
            sys.exit("FAIL")
    finally:
        for name in names:
            docker("rm", "-f", "-v", name, check=False)
        docker("network", "rm", NET, check=False)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        cloud = sys.argv[1].endswith("cloud")
        check(sys.argv[1], LINES + SEAL * cloud, by_itself=cloud)
    else:
        main()
