#!/bin/sh
# Run scheduler.py as PUID:PGID. `docker exec <container> arxiv-daily ...` comes through here too.
set -eu

if [ "$(id -u)" = 0 ]; then
    uid=${PUID:-1000}
    gid=${PGID:-1000}
    # ssh needs the running uid to have a passwd entry.
    [ "$(id -g app)" = "$gid" ] || groupmod -o -g "$gid" app
    [ "$(id -u app)" = "$uid" ] || usermod -o -u "$uid" app
    [ "$(stat -c %u:%g /data)" = "$uid:$gid" ] || chown "$uid:$gid" /data
    exec setpriv --reuid="$uid" --regid="$gid" --init-groups env HOME=/home/app python3 /app/scheduler.py "$@"
fi
exec python3 /app/scheduler.py "$@"
