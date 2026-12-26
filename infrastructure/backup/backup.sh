#!/bin/sh
# Saves all databases once a day, also when the computer was off at the usual time. Each backup is
# restored into an empty server at once, because one that was never restored is only a hope.
#
#   backup.sh                 runs for good
#   backup.sh now             saves once, checks it and sends it away. scripts/database.py uses this
#   backup.sh send FILE       only encrypts and sends a file
#   backup.sh fetch NAME      writes one encrypted copy to the output
#
# BACKUP_RECIPIENT   public key of age. Whoever holds the private one can read copies. It is not here
# BACKUP_TARGET      where rclone puts copies, for example ":gcs,env_auth:my-bucket/idp" or a folder
# Without both, nothing leaves this computer, and the log says so every time.
set -eu
umask 077
cd "${BACKUP_FOLDER:-/backups}"
server="-h ${BACKUP_SERVER:-postgres} -U postgres"
export RCLONE_CONFIG=/dev/null HOME=/tmp

# As in scripts/database.py: these exist already in a new server, so nothing is missing.
harmless='role "postgres" (already exists|cannot be dropped)|current user cannot|cannot drop the currently open database|database "template1" already'

count() {  # the number of tables in all databases, asked with the given command
  for name in $("$@" -d postgres -Atc "SELECT datname FROM pg_database WHERE NOT datistemplate"); do
    "$@" -d "$name" -Atc "SELECT count(*) FROM pg_stat_user_tables"
  done | awk '{sum += $1} END {print sum + 0}'
}

check() {
  spare=/tmp/spare
  as="gosu postgres"
  $as rm -rf $spare; $as mkdir -m 700 $spare
  $as initdb -D $spare/data -U postgres > /dev/null 2>&1
  # Only through a file in this folder, never over the network.
  $as pg_ctl -D $spare/data -w -o "-k $spare -c listen_addresses='' -c shared_buffers=32MB -c fsync=off" start > /dev/null
  said=$(gunzip -c "$1" | $as psql -q -h $spare -U postgres -d template1 2>&1 > /dev/null | grep ERROR | grep -vE "$harmless" || true)
  here=$(count $as psql -h $spare -U postgres)
  $as pg_ctl -D $spare/data -m immediate stop > /dev/null
  $as rm -rf $spare
  # shellcheck disable=SC2086
  real=$(count psql $server)
  if [ -n "$said" ] || [ "$here" != "$real" ] || [ "$here" = 0 ]; then
    echo "$1 does not restore: $here of $real tables. $said" | head -c 600; echo; return 1
  fi
  echo "checked $1: all $here tables come back"
}

send() {
  if [ -z "${BACKUP_RECIPIENT:-}" ] || [ -z "${BACKUP_TARGET:-}" ]; then
    echo "NOT SENT AWAY: this backup is only on this computer. See docs/operations/recovery.md"
    return 0
  fi
  name="$(basename "$1").age"
  age -r "$BACKUP_RECIPIENT" -o "/tmp/$name" "$1"
  rclone --quiet copyto --immutable "/tmp/$name" "$BACKUP_TARGET/$name"
  # Ask the other side, instead of believing that it arrived.
  there=$(rclone --quiet lsf --format s "$BACKUP_TARGET/$name")
  size=$(wc -c < "/tmp/$name" | tr -d ' ')
  rm "/tmp/$name"
  [ "$there" = "$size" ] || { echo "$name did not arrive completely"; return 1; }
  echo "sent $name encrypted ($size bytes)"
}

save() {
  file="$(date -u +%Y%m%dT%H%M%SZ).sql.gz"
  # shellcheck disable=SC2086
  pg_dumpall $server --clean --if-exists > .unfinished || return 1
  # The last line is only there when nothing was cut off.
  tail -n 5 .unfinished | grep -q "database cluster dump complete" || return 1
  gzip -c .unfinished > "$file.part" || return 1
  rm .unfinished
  check "$file.part" || return 1
  mv "$file.part" "$file"
  echo "saved $file ($(wc -c < "$file") bytes)"
  # Two weeks of them are enough here. Rules of the other place decide about the copies there.
  ls -1 ./*.sql.gz | sort -r | tail -n +15 | xargs -r rm --
  send "$file" || { touch .unsent; return 1; }
  rm -f .unsent
}

tell() {
  echo "$1"
  [ -z "${IDP_NOTIFY_URL:-}" ] || wget -q -T 10 -O /dev/null --header "Content-Type: application/json" \
    --post-data "{\"text\": \"$1\"}" "$IDP_NOTIFY_URL" || echo "nobody could be told"
}

case "${1:-}" in
  now) save; exit ;;
  send) send "$2"; exit ;;
  fetch) rclone --quiet cat "$BACKUP_TARGET/$2"; exit ;;
  latest) rclone --quiet lsf --include "*.sql.gz.age" "$BACKUP_TARGET" | sort | tail -n 1; exit ;;
esac
trap 'exit 0' TERM INT
told=no
while true; do
  if [ -z "$(find . -name '*.sql.gz' -mmin -1430)" ]; then
    if save; then told=no
    elif [ $told = no ]; then tell "The platform's backup failed. It is tried again every 5 minutes."; told=yes
    fi
  elif [ -e .unsent ]; then
    # The computer may have been offline. The backup itself is fine.
    if send "$(ls -1 ./*.sql.gz | sort | tail -n 1)"; then rm .unsent; fi
  fi
  sleep 300 & wait $!
done
