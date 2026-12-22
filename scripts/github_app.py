"""Create the platform's GitHub App with exactly the permissions it needs.

Usage: python scripts/github_app.py ORGANIZATION
Open the printed address and press the button. GitHub asks you to confirm, then
returns the App's key to this script, which stores it in .env without showing it.
"""

import html
import json
import re
import secrets
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ENV = Path(__file__).resolve().parents[1] / ".env"
PORT = 28190
HOME = f"http://127.0.0.1:{PORT}"
PERMISSIONS = {
    "administration": "write",  # create repositories and protect main
    "contents": "write",  # first commit and upgrade branches
    "workflows": "write",  # the pipeline file is part of the first commit
    "pull_requests": "write",  # template upgrades
    "actions": "write",  # follow pipelines and run them again
}


def save(owner, app):
    key = app["pem"].strip().replace("\r", "").replace("\n", "\\n") + "\\n"
    values = {
        "IDP_GITHUB_OWNER": owner,
        "IDP_GITHUB_APP_ID": str(app["id"]),
        "IDP_GITHUB_APP_PRIVATE_KEY": f'"{key}"',
    }
    store(values)


def store(values):
    """Replace settings in .env."""
    lines = ENV.read_text(encoding="ascii").splitlines()
    lines = [line for line in lines if line.split("=")[0] not in values]
    lines += [f"{name}={value}" for name, value in values.items()]
    ENV.write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", sys.argv[1]):
        sys.exit(__doc__)
    if not ENV.exists():
        sys.exit("Run python scripts/dev_env.py first.")
    if re.search(r"^IDP_GITHUB_APP_ID=\S", ENV.read_text(encoding="ascii"), re.MULTILINE):
        sys.exit("An App is already configured in .env. Remove those lines to replace it.")
    owner, state, done = sys.argv[1], secrets.token_urlsafe(24), []
    manifest = {
        "name": f"idp-provisioner-{secrets.token_hex(3)}",
        "url": f"https://github.com/{owner}",
        "description": "Creates service repositories for the Internal Developer Platform.",
        "redirect_url": f"{HOME}/callback",
        "public": False,
        "hook_attributes": {"url": "https://example.com/unused", "active": False},
        "default_permissions": PERMISSIONS,
        "default_events": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            if self.headers.get("Host") != f"127.0.0.1:{PORT}":
                return self.page(400, "Wrong address.")
            if url.path == "/":
                action = f"https://github.com/organizations/{owner}/settings/apps/new?state={state}"
                items = "".join(f"<li>{name}: {level}" for name, level in PERMISSIONS.items())
                return self.page(
                    200,
                    f"<p>This creates a private GitHub App in <b>{owner}</b> with these repository "
                    f"permissions:<ul>{items}</ul><form method=post action='{action}'>"
                    f"<input type=hidden name=manifest value='{html.escape(json.dumps(manifest))}'>"
                    "<button>Continue to GitHub</button></form>",
                )
            if url.path != "/callback" or done:
                return self.page(404, "Nothing here.")
            if not secrets.compare_digest(query.get("state", ""), state):
                return self.page(400, "This request did not start here.")
            code = urllib.parse.quote(query.get("code", ""), safe="")
            request = urllib.request.Request(
                f"https://api.github.com/app-manifests/{code}/conversions",
                b"",
                {"Accept": "application/vnd.github+json", "User-Agent": "developer-platform"},
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as reply:
                    app = json.load(reply)
            except OSError as error:
                return self.page(502, f"GitHub did not return the App: {type(error).__name__}")
            save(owner, app)
            done.append(app["slug"])
            self.send_response(303)
            self.send_header("Location", f"{app['html_url']}/installations/new")
            self.end_headers()

        def page(self, status, body):
            data = f"<!doctype html><title>GitHub App setup</title><h1>GitHub App setup</h1>{body}"
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(data.encode())

        def log_message(self, *_):
            pass  # addresses contain a one-time code

    server = HTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Open {HOME}/ in the browser where you are signed in to GitHub.", flush=True)
    while not done:
        server.handle_request()
    print(f"Created {done[0]} and saved its key in .env. Now install it on the organization.")


if __name__ == "__main__":
    main()
