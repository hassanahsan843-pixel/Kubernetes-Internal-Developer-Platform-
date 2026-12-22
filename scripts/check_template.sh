#!/bin/sh
# Generate a project from the committed template, then lint, test, build and probe it.
# Usage: scripts/check_template.sh TEMPLATE   (needs git, uv and docker)
set -eu
out=$(mktemp -d); name=$(printf "check-%s-with-the-longest-allowed-service-name" "$1" | cut -c1-40 | sed "s/-$/x/")
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$out"' EXIT
uvx --from "copier==9.19.1" copier copy --quiet --defaults --vcs-ref HEAD \
  -d template="$1" -d service="$name" -d team=platform -d description='Says "hi": & more' . "$out/p"
cd "$out/p"
grep -q '^_commit:' .copier-answers.yml
grep -qE 'service-ci.yml@[0-9a-f]{40}$' .github/workflows/ci.yml  # pinned with the template
if grep -rnE '\{\{ |\{% ' . ; then echo "unrendered template text"; exit 1; fi
# In a container, so the result does not depend on this machine's tools or policies.
tar -c . | docker run --rm -i python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 sh -euc '
  mkdir /w; cd /w; tar -x --no-same-owner
  pip -q install --root-user-action=ignore --disable-pip-version-check uv==0.13.7
  uv sync -q --locked
  uv run --no-sync ruff format --diff .
  uv run --no-sync ruff check .
  uv run --no-sync pytest -q'
docker build -q -t "$name" .
docker run -d --name "$name" --read-only --cap-drop ALL "$name" >/dev/null
for path in livez readyz startupz metrics; do
  for try in 1 2 3 4 5 6 7 8 9 10; do
    if docker exec "$name" python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/$path', timeout=3)" 2>/dev/null; then
      echo "ok $path"; break
    fi
    [ "$try" = 10 ] && { docker logs "$name"; echo "FAIL $path"; exit 1; }
    sleep 1
  done
done
docker stop -t 10 "$name" >/dev/null
[ "$(docker inspect -f '{{.State.ExitCode}}' "$name")" != 137 ] || { echo "FAIL: did not stop cleanly"; exit 1; }
echo "PASS $1"
