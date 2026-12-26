#!/bin/sh
# Run the backend tests in five parts at once, each with its own throwaway database.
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
part a "ruff format --no-cache --check . && ruff check --no-cache . && alembic upgrade head && pytest $options --ignore tests/test_creations.py --ignore tests/test_deployments.py --ignore tests/test_infrastructure.py --ignore tests/test_pipelines.py --ignore tests/test_contract.py" & a=$!
part b "alembic upgrade head && pytest $options tests/test_creations.py" & b=$!
part c "alembic upgrade head && pytest $options tests/test_deployments.py" & c=$!
part d "alembic upgrade head && pytest $options tests/test_infrastructure.py tests/test_pipelines.py" & d=$!
# Generated requests to every address. More parts than this only wait for the processor.
part f "alembic upgrade head && pytest $options tests/test_contract.py" & f=$!
here=$(pwd -W 2> /dev/null || pwd)
MSYS_NO_PATHCONV=1 docker run --rm --network none -v "$here:/w:ro" -w /w idp-backend:test sh -c \
  "ruff format --no-cache --check scripts tests && ruff check --no-cache scripts tests" > "$logs/e" 2>&1 & e=$!
failed=0
for job in $a $b $c $d $e $f; do wait "$job" || failed=1; done
cat "$logs/a" "$logs/b" "$logs/c" "$logs/d" "$logs/e" "$logs/f"
rm -r "$logs"
exit $failed
