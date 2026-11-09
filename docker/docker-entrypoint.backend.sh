#!/bin/sh
set -e

# Run the backend as the unprivileged 'appuser'. We start as root only long
# enough to make the mounted data volume writable by appuser (a pre-existing
# root-owned volume would otherwise be unwritable after switching to non-root),
# then drop privileges via setpriv. The Python process — which parses untrusted
# uploads (KML / shapefile / GeoJSON) — therefore never runs as root.
if [ "$(id -u)" = "0" ]; then
    mkdir -p /data/projects /data/uploads /data/archive
    # Do not hide a failed ownership repair. Starting with a read-only data
    # volume would otherwise produce delayed, partial write failures.
    chown -R appuser:appuser /data
    exec setpriv --reuid=appuser --regid=appuser --init-groups "$@"
fi

exec "$@"
