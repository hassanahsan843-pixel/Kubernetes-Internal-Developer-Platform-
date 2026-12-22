#!/bin/sh
# Run the backend tests in two halves at once, each with its own throwaway database.
cd "$(dirname "$0")/.." || exit 1
docker compose -f compose.test.yaml build -q tests || exit 1
logs=$(mktemp -d)
half() {
  name=$1; shift
  compose="docker compose --progress quiet -p idp-test-$name -f compose.test.yaml"
  $compose run --rm -T tests sh -c "$*" > "$logs/$name" 2>&1
  code=$?
  $compose down -v > /dev/null 2>&1
  return $code
}
options="-q --show-capture=no -p no:cacheprovider"
half a "ruff format --no-cache --check . && ruff check --no-cache . && alembic upgrade head && pytest $options --ignore tests/test_creations.py" & a=$!
half b "alembic upgrade head && pytest $options tests/test_creations.py" & b=$!
wait $a; first=$?
wait $b; second=$?
cat "$logs/a" "$logs/b"
rm -r "$logs"
[ $first -eq 0 ] && [ $second -eq 0 ]
