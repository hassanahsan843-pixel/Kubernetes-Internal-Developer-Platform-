"""Runs Terraform for one requested resource, inside the runner and nowhere else.

Only the runner holds the cluster account that can write and the login for the state.
Terraform gets those two and nothing else from this process.
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from base64 import b64decode
from pathlib import Path

from app.core.config import get_settings
from app.environments.cluster import Cluster, Unreachable

PLAN_SECONDS, APPLY_SECONDS = 300, 1200
SECRET = "kubernetes_secret_v1"  # noqa: S105
PLACES = {  # where the cluster keeps what the modules make
    SECRET: "/api/v1/namespaces/{}/secrets/{}",
    "kubernetes_service_v1": "/api/v1/namespaces/{}/services/{}",
    "kubernetes_deployment_v1": "/apis/apps/v1/namespaces/{}/deployments/{}",
    "kubernetes_stateful_set_v1": "/apis/apps/v1/namespaces/{}/statefulsets/{}",
    "kubernetes_network_policy_v1": "/apis/networking.k8s.io/v1/namespaces/{}/networkpolicies/{}",
    "kubernetes_manifest": "/apis/postgresql.cnpg.io/v1/namespaces/{}/clusters/{}",
}


class TerraformError(Exception):
    """The message is safe to show: Terraform hides sensitive values, and it is short."""


class Stale(Exception):
    """The state is no longer the one that the plan was made from."""


def configuration(module: str, state_key: str, inputs: dict) -> dict:
    """The whole configuration: one reviewed module and its checked inputs."""
    source = str(Path(get_settings().terraform_modules) / module)
    return {
        "terraform": {"backend": {"pg": {"schema_name": state_key}}},
        "provider": {"kubernetes": {}},
        "module": {"this": {"source": source, **inputs}},
        "output": {"connection": {"value": "${module.this.connection}"}},
    }


def summarize(plan: dict) -> list[dict]:
    """What would happen, by name only. Values can be sensitive, so none are kept."""
    found = []
    for item in plan.get("resource_changes", []):
        change = item["change"]
        actions = set(change["actions"]) - {"no-op", "read"}
        if not actions:
            continue
        before, after = change.get("before") or {}, change.get("after") or {}
        fields = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        kind = "replace" if actions == {"create", "delete"} else actions.pop()
        found.append({
            "resource": f"{item['type'].removeprefix('kubernetes_')} {item['name']}",
            "action": kind, "fields": fields if kind == "update" else [],
        })  # fmt: skip
    return found


class Workspace:
    """A directory of its own for each run, gone afterwards."""

    def __init__(self, module: str, state_key: str, inputs: dict):
        self._folder = tempfile.TemporaryDirectory(prefix="terraform-")
        self.path = Path(self._folder.name)
        self.inputs = inputs
        content = json.dumps(configuration(module, state_key, inputs))
        (self.path / "main.tf.json").write_text(content, encoding="utf-8")

    def __enter__(self):
        self.run("init", "-lockfile=readonly" if self._lock() else "-upgrade=false")
        return self

    def __exit__(self, *_):
        self._folder.cleanup()

    def _lock(self) -> bool:
        """The provider checksums recorded when the runner's image was built."""
        source = Path(get_settings().terraform_modules) / "providers.lock.hcl"
        if not source.exists():
            return False
        (self.path / ".terraform.lock.hcl").write_bytes(source.read_bytes())
        # Terraform compares the whole list, also where a module needs only some of them.
        (self.path / "providers.tf").write_bytes(source.with_name("providers.tf").read_bytes())
        return True

    def _environment(self) -> dict[str, str]:
        settings = get_settings()
        return {
            "PATH": os.environ["PATH"], "HOME": str(self.path),
            "TF_CLI_CONFIG_FILE": settings.terraform_cli_config,
            "TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "CHECKPOINT_DISABLE": "1",
            "PG_CONN_STR": settings.terraform_state_url.get_secret_value(),
            "KUBE_HOST": settings.cluster_url, "KUBE_TLS_SERVER_NAME": settings.cluster_name,
            "KUBE_CLUSTER_CA_CERT_DATA": b64decode(settings.cluster_ca).decode(),
            "KUBE_TOKEN": settings.terraform_cluster_token.get_secret_value(),
        }  # fmt: skip

    def run(self, *command: str, seconds: int = PLAN_SECONDS, fine=(0,)) -> tuple[int, str]:
        try:
            # The arguments are fixed words and checked names, and no shell reads them.
            done = subprocess.run(  # noqa: S603
                ["terraform", *command, *(["-no-color"] if command[0] != "state" else [])],  # noqa: S607
                cwd=self.path, env=self._environment(), capture_output=True, text=True,
                timeout=seconds, check=False,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise TerraformError(f"Terraform did not finish in {seconds // 60} minutes.") from None
        if done.returncode not in fine:
            if "Saved plan is stale" in done.stderr:
                raise Stale
            raise TerraformError(reason(done.stderr))
        return done.returncode, done.stdout

    def serial(self) -> str:
        """Which version of the state this is. A resource that never existed has none."""
        _, state = self.run("state", "pull")
        found = json.loads(state) if state.strip() else {}
        return f"{found['lineage']}:{found['serial']}" if found.get("lineage") else "none"

    def plan(self, *, destroy: bool, file: Path | None = None) -> tuple[list[dict], str | None]:
        """Returns the changes and, when a file is given, the digest of the plan saved there."""
        self.run("validate")
        options = ["-destroy"] if destroy else []
        code, _ = self.run("plan", "-detailed-exitcode", "-lock-timeout=60s", "-out=plan.bin",
                           *options, fine=(0, 2))  # fmt: skip
        if code == 0:
            return [], None
        _, shown = self.run("show", "-json", "plan.bin")
        content = (self.path / "plan.bin").read_bytes()
        if file:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.unlink(missing_ok=True)
            with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as target:
                target.write(content)
        return summarize(json.loads(shown)), hashlib.sha256(content).hexdigest()

    def adopt(self) -> None:
        """Take over what an interrupted change made but could not write down.

        Without this, every later plan would fail because these things already exist.
        """
        self.run("plan", "-lock-timeout=60s", "-out=left.bin")
        _, shown = self.run("show", "-json", "left.bin")
        missing = [
            item for item in json.loads(shown).get("resource_changes", [])
            if item["change"]["actions"] == ["create"] and item["type"] in PLACES
        ]  # fmt: skip
        if not missing:
            return
        token = get_settings().terraform_cluster_token.get_secret_value()
        try:
            with Cluster(token=token) as cluster:
                for item in missing:
                    self._take_over(cluster, item)
        except Unreachable as error:
            raise TerraformError(str(error)) from None

    def _take_over(self, cluster: Cluster, item: dict) -> None:
        after = item["change"]["after"]
        manifest = after.get("manifest")
        place = manifest["metadata"] if manifest else after["metadata"][0]
        namespace, name = place["namespace"], place["name"]
        path = PLACES[item["type"]].format(namespace, name)
        found = cluster.get(path)
        if found is None:
            return
        labels = found["metadata"].get("labels", {})
        if (labels.get("idp/resource"), labels.get("idp/service")) != (
                self.inputs["name"], self.inputs["service"]):  # fmt: skip
            raise TerraformError(f"{name} already exists and belongs to something else.")
        if item["type"] == SECRET:
            # Reading it would write the password into the state. A new one is made instead.
            cluster.delete(path)
            return
        address = f"{namespace}/{name}"
        if manifest:
            address = (f"apiVersion={manifest['apiVersion']},kind={manifest['kind']},"
                       f"namespace={namespace},name={name}")  # fmt: skip
        self.run("import", "-lock-timeout=60s", item["address"], address)

    def apply(self, file: Path, digest: str, serial: str) -> None:
        """Apply exactly the approved plan, or nothing."""
        try:
            content = file.read_bytes()
        except FileNotFoundError:
            raise Stale from None
        if hashlib.sha256(content).hexdigest() != digest:
            raise TerraformError("The saved plan is not the one that was approved.")
        if self.serial() != serial:
            raise Stale
        self.run("apply", "-lock-timeout=60s", str(file), seconds=APPLY_SECONDS)

    def connection(self) -> dict | None:
        _, found = self.run("output", "-json")
        return json.loads(found).get("connection", {}).get("value")


def reason(output: str) -> str:
    """The first error, without Terraform's drawing characters."""
    text = re.sub(r"[│╷╵]", "", output)
    found = re.search(r"Error: (.+?)(?:\n\s*\n\s*with |\Z)", text, re.DOTALL)
    return " ".join((found[1] if found else "Terraform failed").split())[:400]


def plan_file(run_id) -> Path:
    return Path(get_settings().terraform_plans) / f"{run_id}.tfplan"
