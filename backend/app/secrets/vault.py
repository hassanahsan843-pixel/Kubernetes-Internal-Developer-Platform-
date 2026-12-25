"""Hands secrets to Vault. The platform's role there can write, but never read them back.

Requests go through the cluster's own API, and the platform proves who it is with the account
it already has there. So Vault needs no door to the outside, and no further key exists.
"""

import httpx

from app.core.config import get_settings
from app.environments.cluster import Cluster, Unreachable

BASE = "/api/v1/namespaces/vault/services/https:vault:8200/proxy/v1"


class Sealed(Exception):
    """Vault is locked after a restart, until a person unlocks it."""


class Vault:
    def __init__(self, cluster: Cluster):
        self.http = cluster.http
        self.token = ""

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        # Errors say what happened and never what was sent.
        try:
            reply = self.http.request(
                method, f"{BASE}/{path}", json=body, headers={"X-Vault-Token": self.token},
                extensions={"sni_hostname": get_settings().cluster_name},
            )  # fmt: skip
        except httpx.HTTPError:
            raise Unreachable("Vault did not answer.") from None
        if reply.status_code == 503:
            raise Sealed
        if not reply.is_success:
            raise Unreachable(f"Vault answered {reply.status_code}.")
        try:
            return reply.json() if reply.content else {}
        except ValueError:
            raise Unreachable("Vault gave an answer that cannot be read.") from None

    def sign_in(self) -> None:
        jwt = get_settings().cluster_token.get_secret_value()
        reply = self._call("POST", "auth/kubernetes/login", {"role": "platform", "jwt": jwt})
        self.token = reply["auth"]["client_token"]

    def write(self, namespace: str, name: str, value: str) -> int:
        """Store a new version and return its number. Older versions stay for rollbacks."""
        reply = self._call("POST", f"services/data/{namespace}/{name}", {"data": {"value": value}})
        return reply["data"]["version"]


def store(namespace: str, name: str, value: str, cluster=Cluster) -> int:
    with cluster() as api:
        vault = Vault(api)
        vault.sign_in()
        return vault.write(namespace, name, value)
