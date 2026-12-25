#!/bin/sh
# Saves all databases once a day, also when the computer was off at the usual time.
# "backup.sh now" saves once and ends. scripts/database.py uses that.
set -eu
umask 077
cd /backups

save() {
  file="$(date -u +%Y%m%dT%H%M%SZ).sql.gz"
  pg_dumpall -h postgres -U postgres --clean --if-exists > .unfinished
  # The last line is only there when nothing was cut off.
  tail -n 5 .unfinished | grep -q "database cluster dump complete"
  gzip -c .unfinished > "$file.part"
  rm .unfinished
  mv "$file.part" "$file"
  # Two weeks of them are enough.
  ls -1 ./*.sql.gz | sort -r | tail -n +15 | xargs -r rm --
  echo "saved $file ($(wc -c < "$file") bytes)"
}

if [ "${1:-}" = now ]; then save; exit; fi
while true; do
  if [ -z "$(find . -name '*.sql.gz' -mmin -1430)" ]; then save || echo "the backup failed, next try in 5 minutes"; fi
  sleep 300
done
