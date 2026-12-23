"""Create .env with random local passwords. Values that exist are left alone."""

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
    "IDP_TERRAFORM_LAYERS_PASSWORD",
    "IDP_TERRAFORM_REQUESTS_PASSWORD",
]

text = ENV.read_text(encoding="ascii") if ENV.exists() else ""
present = {line.split("=")[0] for line in text.splitlines()}
lines = [f"{name}={secrets.token_hex(20)}" for name in NAMES if name not in present]
if "IDP_COOKIE_KEY" not in present:
    lines.append(f"IDP_COOKIE_KEY={base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()}")
if lines:
    if text and not text.endswith("\n"):
        text += "\n"
    ENV.write_text(text + "\n".join(lines) + "\n", encoding="ascii", newline="\n")
print(f"added {len(lines)} values to .env" if lines else ".env is complete")
