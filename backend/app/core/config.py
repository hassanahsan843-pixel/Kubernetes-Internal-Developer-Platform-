from functools import lru_cache
from typing import Self
from urllib.parse import urlsplit

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IDP_")

    database_url: SecretStr  # postgresql://... for the restricted runtime role
    # What one process may open at once. charts/idp-platform and tests/unit/test_connections.py add
    # up all processes and refuse a sum that the database does not allow.
    database_connections: int = 10
    public_url: str = "http://localhost:28173"  # the portal, which also forwards /api
    oidc_issuer: str = "http://localhost:28180/realms/idp"  # as browsers see it
    oidc_internal_url: str = "http://keycloak:8080/realms/idp"  # as this service reaches it
    oidc_client_id: str = "idp-portal"
    oidc_client_secret: SecretStr
    cookie_key: SecretStr  # Fernet key protecting the short-lived login cookie
    cookie_secure: bool = True  # browsers also accept Secure cookies on localhost
    session_hours: int = 8
    bootstrap_admin_email: str = ""
    # A GitHub App in an organization. Empty means repository creation is switched off.
    github_api_url: str = "https://api.github.com"
    github_owner: str = ""
    github_app_id: str = ""
    github_app_private_key: SecretStr = SecretStr("")
    # A classic token with only read:packages. The registry does not accept GitHub Apps.
    registry_token: SecretStr = SecretStr("")
    # Where the list of known vulnerabilities is kept between scans. Empty switches scans off.
    scanner_cache: str = ""
    github_webhook_secret: SecretStr = SecretStr("")  # empty means webhooks are refused
    # A cluster account that can only read. Empty means every environment shows as unknown.
    cluster_url: str = ""
    cluster_name: str = "localhost"  # the name in the cluster's certificate
    cluster_ca: str = ""  # base64
    cluster_token: SecretStr = SecretStr("")
    # Requested databases and storage. Only the runner has the three values after the switch.
    terraform_enabled: bool = False
    terraform_state_url: SecretStr = SecretStr("")
    terraform_cluster_token: SecretStr = SecretStr("")  # writes in the data namespaces only
    terraform_cli_config: str = "/srv/terraform/terraform.rc"
    terraform_modules: str = "/srv/terraform/modules"
    terraform_plans: str = "/var/lib/idp-terraform"
    telemetry_url: str = ""  # the collector for the platform's own traces and logs
    telemetry_host: str = "telemetry.idp.localhost"  # its name at the gateway
    # Where visitors' requests arrive. {host} becomes the address of the service.
    gateway_url: str = "http://host.docker.internal:28080"
    services_domain: str = "idp.localhost"  # a service is NAME.ENVIRONMENT.this
    pull_secret_name: str = ""  # for clusters whose machines cannot hold the registry's key
    # Advice about releases from a model trained on made-up data. It never decides anything.
    risk_estimates: bool = False
    # The charts at one exact commit. Changing it is a reviewed change to this file.
    chart_commit: str = "059dee6dcbd6ae8588b762955f5b6f7c2441ae67"
    template_source: str = (
        "https://github.com/hassanahsan843-pixel/Kubernetes-Internal-Developer-Platform-.git"
    )
    # Releases and incidents are announced here, as {"text": ...}. Slack, Mattermost and others
    # understand that. It names services and reasons, so choose who reads there. Empty means off.
    notify_url: SecretStr = SecretStr("")
    metrics_port: int = 9100  # of the worker. Two on the same machine need different ones
    worker_heartbeat_seconds: float = 10
    worker_stalled_seconds: float = 30

    @model_validator(mode="after")
    def safe_outside_this_computer(self) -> Self:
        """A platform with a real address must not start with settings for one computer."""
        host = urlsplit(self.public_url).hostname or ""
        if host in ("localhost", "127.0.0.1") or host.endswith((".localhost", ".test")):
            return self
        plain = [name for name in ("public_url", "oidc_issuer")
                 if not getattr(self, name).startswith("https://")]  # fmt: skip
        if plain or not self.cookie_secure:
            raise ValueError(f"needs https: {', '.join(plain) or 'cookie_secure'}")
        return self

    @property
    def github_available(self) -> bool:
        key = self.github_app_private_key.get_secret_value()
        return bool(self.github_owner and self.github_app_id and key)

    @property
    def sqlalchemy_url(self) -> str:
        url = self.database_url.get_secret_value()
        return url.replace("postgresql://", "postgresql+psycopg://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
