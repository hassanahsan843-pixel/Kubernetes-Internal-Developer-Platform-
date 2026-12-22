from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IDP_")

    database_url: SecretStr  # postgresql://... for the restricted runtime role
    public_url: str = "http://localhost:28000"
    portal_url: str = "http://localhost:28000/api/v1/me"
    oidc_issuer: str = "http://localhost:28180/realms/idp"  # as browsers see it
    oidc_internal_url: str = "http://keycloak:8080/realms/idp"  # as this service reaches it
    oidc_client_id: str = "idp-portal"
    oidc_client_secret: SecretStr
    cookie_key: SecretStr  # Fernet key protecting the short-lived login cookie
    cookie_secure: bool = True  # browsers also accept Secure cookies on localhost
    session_hours: int = 8
    bootstrap_admin_email: str = ""
    worker_heartbeat_seconds: float = 10
    worker_stalled_seconds: float = 30

    @property
    def sqlalchemy_url(self) -> str:
        url = self.database_url.get_secret_value()
        return url.replace("postgresql://", "postgresql+psycopg://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
