#!/bin/bash
# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.
#
# The board's copy for the NAS (BX's #640): run as root on the board's
# server, from this directory, with the NAS key's public line:
#   sudo ./install-nas.sh 'ssh-ed25519 AAAA… nas-pull@…'
# It installs rsync (for rrsync), makes the account boardnas, which can log in
# only with that key and only to shineboard-nas-serve, the directories, the
# three scripts and their timers, and makes the first copy. Run again, it
# puts the same in place; a new key replaces the old one.
set -euo pipefail

key=${1:-}
if [[ ! $key =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+(\ [A-Za-z0-9@._-]+)?$ ]]; then
  echo "Usage: $0 'ssh-ed25519 AAAA… comment': the NAS key's public line." >&2
  exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
[[ $(id -u) == 0 ]] || { echo "Run as root." >&2; exit 2; }
getent passwd shineboard >/dev/null || { echo "No user shineboard: is ShineBoard installed here?" >&2; exit 1; }

if ! command -v rrsync >/dev/null; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends rsync
fi
command -v rrsync >/dev/null || { echo "rsync brought no rrsync." >&2; exit 1; }

getent group boardnas >/dev/null || groupadd --system boardnas
if ! getent passwd boardnas >/dev/null; then
  useradd --system --gid boardnas --home-dir /var/lib/boardnas --no-create-home \
    --shell /bin/sh --comment 'ShineBoard NAS pull, read-only' boardnas
fi
usermod --lock boardnas
usermod --append --groups boardnas shineboard

install -d -o root -g boardnas -m 0750 /var/lib/boardnas
install -d -o root -g root -m 0755 /var/lib/boardnas/.ssh
install -d -o boardnas -g boardnas -m 0750 /var/lib/boardnas/reports
install -d -o shineboard -g boardnas -m 0750 /var/backups/shineboard-nas
install -d -o shineboard -g shineboard -m 0700 /var/backups/shineboard-nas-stage

keys=/var/lib/boardnas/.ssh/authorized_keys
printf 'restrict,command="/usr/local/sbin/shineboard-nas-serve" %s\n' "$key" > "$keys.new"
chmod 0644 "$keys.new"
mv -f "$keys.new" "$keys"

install -o root -g root -m 0755 "$here/shineboard-nas-export" "$here/shineboard-nas-serve" \
  "$here/shineboard-nas-watch" /usr/local/sbin/
install -o root -g root -m 0644 "$here/shineboard-nas-export.service" "$here/shineboard-nas-export.timer" \
  "$here/shineboard-nas-watch.service" "$here/shineboard-nas-watch.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --quiet --now shineboard-nas-export.timer shineboard-nas-watch.timer
systemctl start shineboard-nas-export.service
ls -l /var/backups/shineboard-nas
echo "The NAS logs in as boardnas, on this host's SSH port, and reads / (the directory above)."
