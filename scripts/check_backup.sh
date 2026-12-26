#!/bin/sh
# Lose everything but the encrypted copy and its private key, and get the databases back.
# Uses throwaway containers only. Needs Docker.
set -eu
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
name=idp-backup-test-$$
# The same few rights as in compose.yaml.
rights="--cap-drop ALL --cap-add SETUID --cap-add SETGID --security-opt no-new-privileges"
# shellcheck disable=SC2086
run() { docker run --rm $rights --network "$name" -v "$name:/away" -e PGPASSWORD=x -e BACKUP_SERVER="$name-db" -e BACKUP_TARGET=/away "$@"; }
finish() {
  docker rm -f "$name-db" > /dev/null 2>&1 || true
  docker volume rm -f "$name" > /dev/null 2>&1 || true
  docker network rm "$name" > /dev/null 2>&1 || true
}
trap finish EXIT
fail() { echo "FAIL $*"; exit 1; }
docker build -q -t idp-backup:test infrastructure/backup > /dev/null
docker network create --internal "$name" > /dev/null
server() {
  docker run -d --rm --name "$name-db" --network "$name" --memory 512m --tmpfs /var/lib/postgresql \
    -e POSTGRES_PASSWORD=x -e PGPASSWORD=x --entrypoint docker-entrypoint.sh idp-backup:test postgres > /dev/null
  for _ in $(seq 60); do docker exec "$name-db" pg_isready -q -h 127.0.0.1 -U postgres && return; sleep 0.5; done
  fail "no server"
}
sql() { docker exec -i "$name-db" psql -U postgres -v ON_ERROR_STOP=1 -At "$@"; }
key=$(docker run --rm --entrypoint age-keygen idp-backup:test 2> /dev/null)
public=$(printf '%s\n' "$key" | sed -n 's/^# public key: //p')

server
sql -c "CREATE ROLE shop LOGIN PASSWORD 'secret-of-shop'" -c "CREATE DATABASE shop OWNER shop" > /dev/null
sql -d shop -c "CREATE TABLE orders AS SELECT n, md5(n::text) AS what FROM generate_series(1, 5000) n" > /dev/null
before=$(sql -d shop -c "SELECT md5(string_agg(what, ',' ORDER BY n)) FROM orders")
said=$(run --tmpfs /backups -e BACKUP_RECIPIENT="$public" idp-backup:test now) || fail "$said"
printf '%s\n' "$said"
printf '%s\n' "$said" | grep -q "^checked .* all 1 tables" || fail "the backup was not restored as a check"
file=$(run idp-backup:test latest)
run --entrypoint sh idp-backup:test -c "! grep -aq -e orders -e secret-of-shop '/away/$file' && head -c 21 '/away/$file' | grep -q age-encryption.org" || fail "the copy is not encrypted"

# The computer is gone. A new server knows nothing.
docker rm -f "$name-db" > /dev/null
server
[ "$(sql -c "SELECT count(*) FROM pg_database WHERE datname = 'shop'")" = 0 ] || fail "the server was not empty"
printf '%s\n' "$key" | run -i --entrypoint sh idp-backup:test -c \
  "umask 077; cat > /tmp/key; sh /backup.sh fetch '$file' | age -d -i /tmp/key | gunzip | psql -q -h $name-db -U postgres -d template1" > /dev/null 2>&1
[ "$(sql -d shop -c "SELECT md5(string_agg(what, ',' ORDER BY n)) FROM orders")" = "$before" ] || fail "the content is different"
[ "$(sql -c "SELECT count(*) FROM pg_authid WHERE rolname = 'shop' AND rolpassword IS NOT NULL")" = 1 ] || fail "the login is missing"

# A backup that cannot be restored, or sent, must not be called a success.
if run --tmpfs /backups -e BACKUP_RECIPIENT="$public" -e BACKUP_TARGET=/dev/null/x idp-backup:test now > /dev/null 2>&1; then
  fail "a copy that did not arrive was called a success"
fi
echo "PASS everything came back from the encrypted copy alone"
