#!/bin/bash
# Local snapshot. Keep a separate off-host backup for hardware failures.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
dir="$HOME/backups/shermos"
mkdir -p "$dir"
stamp=$(date -u +%Y%m%d)
tmp=$(mktemp -d "$dir/.in-progress.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
deploy/dc exec -T db pg_dump -U shermos -Fc shermos_bot > "$tmp/db.dump"
deploy/dc exec -T db pg_restore --list < "$tmp/db.dump" >/dev/null
tar -cf "$tmp/gallery.tar" -C data gallery
tar -tf "$tmp/gallery.tar" >/dev/null
mv "$tmp/db.dump" "$dir/$stamp.dump"
mv "$tmp/gallery.tar" "$dir/$stamp.gallery.tar"
find "$dir" -maxdepth 1 -type f \( -name '????????.dump' -o -name '????????.gallery.tar' \) -mtime +6 -delete
