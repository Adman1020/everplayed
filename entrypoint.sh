#!/bin/sh
# Make the data folder writable, then run as an ordinary user (Unraid's nobody:users unless told otherwise).
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"
if [ "$(id -u)" = 0 ]; then
  mkdir -p /data
  [ "$(stat -c %u:%g /data)" = "$PUID:$PGID" ] || chown -R "$PUID:$PGID" /data
  exec setpriv --reuid "$PUID" --regid "$PGID" --clear-groups "$@"
fi
exec "$@"
