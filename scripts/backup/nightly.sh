#!/bin/sh
# nightly.sh: the compose db-backup service's loop. Wakes every 5 minutes and runs
# pg_backup.sh once per day, in hour BACKUP_HOUR_UTC (default 20 UTC = 01:30-02:30 IST).
# A failed run is retried on the next wake-up within that hour.
set -u
hour="$(printf %02d "${BACKUP_HOUR_UTC:-20}")"
last=""
echo "{\"event\": \"backup_scheduler_started\", \"hour_utc\": \"$hour\"}"
while true; do
  today="$(date -u +%F)"
  if [ "$(date -u +%H)" = "$hour" ] && [ "$last" != "$today" ]; then
    if sh /scripts/pg_backup.sh; then
      last="$today"
    else
      echo "{\"event\": \"backup_failed\", \"retry_in_s\": 300}"
    fi
  fi
  sleep 300
done
