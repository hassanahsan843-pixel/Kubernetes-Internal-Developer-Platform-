#!/bin/sh
# Run the backend tests in three parts at once, each with its own throwaway database.
cd "$(dirname "$0")/.." || exit 1
docker compose -f compose.test.yaml build -q tests || exit 1
logs=$(mktemp -d)
part() {
  name=$1; shift
  compose="docker compose --progress quiet -p idp-test-$name -f compose.test.yaml"
  $compose run --rm -T tests sh -c "$*" > "$logs/$name" 2>&1
  code=$?
  $compose down -v > /dev/null 2>&1
  return $code
}
options="-q --show-capture=no -p no:cacheprovider"
part a "ruff format --no-cache --check . && ruff check --no-cache . && alembic upgrade head && pytest $options --ignore tests/test_creations.py --ignore tests/test_deployments.py" & a=$!
part b "alembic upgrade head && pytest $options tests/test_creations.py" & b=$!
part c "alembic upgrade head && pytest $options tests/test_deployments.py" & c=$!
failed=0
for job in $a $b $c; do wait "$job" || failed=1; done
cat "$logs/a" "$logs/b" "$logs/c"
rm -r "$logs"
exit $failed
