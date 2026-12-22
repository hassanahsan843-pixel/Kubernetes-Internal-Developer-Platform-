"""Create .env with random local passwords. An existing file is left alone."""

import base64
import secrets
from pathlib import Path

ENV = Path(__file__).resolve().parents[1] / ".env"
NAMES = [
    "POSTGRES_PASSWORD",
    "IDP_DB_OWNER_PASSWORD",
    "IDP_DB_APP_PASSWORD",
    "KEYCLOAK_DB_PASSWORD",
    "KEYCLOAK_ADMIN_PASSWORD",
    "IDP_OIDC_CLIENT_SECRET",
    "IDP_TEST_USER_PASSWORD",
]

if ENV.exists():
    print(".env already exists")
else:
    lines = [f"{name}={secrets.token_hex(20)}" for name in NAMES]
    lines.append(f"IDP_COOKIE_KEY={base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()}")
    ENV.write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    print("created .env")
