#!/bin/sh
# During a release the old and the new version run side by side. Prove that this works:
#   1. the API still accepts and returns what the version before did
#   2. the new migrations work on a database with data
#   3. the version before still passes its tests on the new database
# Usage: sh scripts/check_compatibility.sh [COMMIT]   (the version before, by default origin/main)
# A change of the API that is meant to break goes into docs/api-changes.txt, with its reason.
set -eu
cd "$(dirname "$0")/.."
before=$(git rev-parse --verify "${1:-origin/main}^{commit}")
work=$(mktemp -d)
compose="docker compose --progress quiet -p idp-test-upgrade -f compose.test.yaml"
finish() { $compose down -v > /dev/null 2>&1 || true; rm -rf "$work"; }
trap finish EXIT
git archive "$before" backend | tar -x -C "$work"
docker build -q --target test -t idp-backend:before "$work/backend" > /dev/null & one=$!
docker build -q --target test -t idp-backend:test backend > /dev/null & two=$!
wait $one; wait $two

describe() {
  docker run --rm --network none -e IDP_DATABASE_URL=postgresql://x -e IDP_OIDC_CLIENT_SECRET=x \
    -e IDP_COOKIE_KEY=x "$1" python -c 'import json; from app.main import app; print(json.dumps(app.openapi()))'
}
describe idp-backend:before > "$work/before.json"
describe idp-backend:test > "$work/after.json"
here=$(cd "$work" && (pwd -W 2> /dev/null || pwd))
docs=$(cd docs && (pwd -W 2> /dev/null || pwd))
MSYS_NO_PATHCONV=1 docker run --rm --network none -v "$here:/w:ro" -v "$docs:/docs:ro" \
  tufin/oasdiff@sha256:76c7878b4a0cb16fc11360f389cdc500f05ab13d972689d5aba079c085b86f64 \
  breaking /w/before.json /w/after.json --fail-on ERR --err-ignore /docs/api-changes.txt
echo "PASS the API still fits the version before"

if git diff --quiet "$before" -- backend/migrations; then
  echo "PASS no new migration"
  exit 0
fi
some="tests/test_platform.py tests/test_deployments.py tests/test_pipelines.py"
old() { TEST_IMAGE=idp-backend:before $compose run --rm -T tests sh -c "$1"; }
old "alembic upgrade head && pytest -q --show-capture=no -p no:cacheprovider $some"
$compose run --rm -T tests alembic upgrade head
old "pytest -q --show-capture=no -p no:cacheprovider $some"
echo "PASS the version before works on the new database"
