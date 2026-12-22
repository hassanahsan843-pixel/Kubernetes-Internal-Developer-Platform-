"""Store the key the platform uses to read images. It is not shown on screen.

Usage: python scripts/registry_token.py
GitHub's registry does not accept GitHub Apps, only classic personal access tokens.
Create one with the single scope read:packages, then paste it when asked.
"""

import getpass
import sys
import urllib.error
import urllib.request

from github_app import ENV, store


def scopes(token):
    """What GitHub says this token may do, or None if it is not valid."""
    request = urllib.request.Request(
        "https://api.github.com/rate_limit", headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as reply:
            granted = reply.headers.get("X-OAuth-Scopes") or ""
    except urllib.error.HTTPError:
        return None
    return {scope.strip() for scope in granted.split(",") if scope.strip()}


def main():
    if not ENV.exists():
        sys.exit("Run python scripts/dev_env.py first.")
    token = getpass.getpass("Paste the token and press Enter (nothing will appear): ").strip()
    if not token.isascii() or not token.isalnum() and not token.replace("_", "").isalnum():
        sys.exit("That does not look like a token. Nothing was saved.")
    granted = scopes(token)
    if granted is None:
        sys.exit("GitHub does not accept this token. Nothing was saved.")
    if granted != {"read:packages"}:
        found = ", ".join(sorted(granted)) or "none"
        sys.exit(f"The only scope must be read:packages. This token has: {found}. Nothing saved.")
    store({"IDP_REGISTRY_TOKEN": token})
    print("Saved in .env. Now run: docker compose up -d --wait")


if __name__ == "__main__":
    main()
