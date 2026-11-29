#!/usr/bin/env bash
# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.
#
# Lets the monitoring host give ShineBoard its Prometheus (docs/metrics.md). An
# account of its own, prom-tunnel, takes the monitoring host's key, which may
# only open a tunnel from this server's 127.0.0.1:19090 to that Prometheus: no
# command, no shell, no other port, nothing reached on this server. ShineBoard
# then reads Prometheus at http://127.0.0.1:19090 (prometheus_url).
#
#   sudo bash deploy/metrics-tunnel.sh 'ssh-ed25519 AAAA... shine-monitor@host'
#   sudo bash deploy/metrics-tunnel.sh --remove
#
# The monitoring host's own side is Shinerium's scripts/monitor/setup.sh board.

set -euo pipefail

ACCOUNT=prom-tunnel
ACCOUNT_HOME=/var/lib/prom-tunnel
NOLOGIN=/usr/sbin/nologin
PORT=19090
CONF=${SHINEBOARD_CONFIG:-/etc/shineboard/shineboard.toml}

die() { echo "ERROR: $*" >&2; exit 1; }
usage() { echo "Usage: sudo bash deploy/metrics-tunnel.sh 'ssh-ed25519 AAAA... comment'   (or --remove)" >&2; exit 2; }

[[ $EUID -eq 0 ]] || die "run as root (sudo)"
SSHD=$(command -v sshd || echo /usr/sbin/sshd)
[[ -x $SSHD ]] || die "no sshd on this server"
[[ $# -eq 1 ]] || usage
[[ -f $CONF ]] || die "no $CONF: is ShineBoard installed here?"

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
"$SSHD" -T -C "user=$ACCOUNT,host=localhost,addr=127.0.0.1" > "$work/sshd" 2> "$work/sshd.err" ||
    { cat "$work/sshd.err" >&2; die "sshd -T failed: sshd's settings could not be read"; }
setting() { awk -v k="$1" '$1 == k { $1 = ""; sub(/^ /, ""); print }' "$work/sshd"; }
keys_file() {
    local path
    path=$(setting authorizedkeysfile | awk '{ print $1 }')
    path=${path:-.ssh/authorized_keys}
    [[ $path != *%[!hu%]* ]] || die "AuthorizedKeysFile $path: only %h, %u and %% are understood here"
    path=${path//%h/$1}; path=${path//%u/$ACCOUNT}; path=${path//%%/%}
    [[ $path == /* ]] || path="$1/$path"
    printf '%s\n' "$path"
}
restart_board() {
    shineboard check > /dev/null || die "shineboard check failed after changing $CONF"
    systemctl restart shineboard
}

if [[ $1 == --remove ]]; then
    if getent passwd "$ACCOUNT" > /dev/null; then
        home=$(getent passwd "$ACCOUNT" | cut -d: -f6)
        rm -f -- "$(keys_file "$home")"
        pkill -KILL -u "$ACCOUNT" 2> /dev/null || true
        sleep 1
        userdel "$ACCOUNT"
        [[ $home != "$ACCOUNT_HOME" ]] || rm -rf -- "$ACCOUNT_HOME"
    fi
    if grep -q '^prometheus_url[[:space:]]*=' "$CONF"; then
        sed -i '/^# The monitoring host.s Prometheus, through its tunnel/d; /^prometheus_url[[:space:]]*=/d' "$CONF"
        restart_board
    fi
    echo "Removed: ShineBoard has no metrics tools now, and the monitoring host's key opens nothing here."
    exit 0
fi

key=$1
[[ $key == "ssh-ed25519 AAAA"* ]] || die "the key is the line of the monitoring host's .pub file, beginning with ssh-ed25519"
[[ $key != *$'\n'* && $key != *$'\r'* ]] || die "the key is one line"
printf '%s\n' "$key" > "$work/key.pub"
ssh-keygen -lf "$work/key.pub" > /dev/null 2>&1 || die "not a public key that ssh-keygen reads"

case "$(setting allowtcpforwarding)" in
    yes|all|remote) ;;
    *) die "sshd does not let $ACCOUNT open a tunnel (AllowTcpForwarding $(setting allowtcpforwarding)): allow it for that user, as AllowTcpForwarding remote under 'Match User $ACCOUNT'" ;;
esac
[[ $(setting pubkeyauthentication) != no ]] || die "sshd takes no keys (PubkeyAuthentication no)"
allowed=$(setting allowusers)
if [[ -n $allowed ]] && ! tr ' ' '\n' <<< "$allowed" | grep -Eqx "($ACCOUNT|\*)(@.*)?"; then
    die "sshd lets in only the users AllowUsers names ($allowed): add $ACCOUNT there, then run this again"
fi
[[ -z $(setting allowgroups) ]] || die "sshd lets in only the groups AllowGroups names: put $ACCOUNT in one of them, then run this again"

if ! getent passwd "$ACCOUNT" > /dev/null; then
    useradd --system --home-dir "$ACCOUNT_HOME" --no-create-home --shell "$NOLOGIN" \
        --comment 'ShineBoard, the monitoring host tunnel only' "$ACCOUNT"
fi
[[ $(getent passwd "$ACCOUNT" | cut -d: -f7) == "$NOLOGIN" ]] || die "the account $ACCOUNT exists with a shell of its own: it is not this script's"
home=$(getent passwd "$ACCOUNT" | cut -d: -f6)
[[ $home == "$ACCOUNT_HOME" ]] || die "the account $ACCOUNT exists with the home $home, not $ACCOUNT_HOME: it is not this script's"
# No password that works, but not a locked account: sshd refuses a locked one
# ('!') even its keys where it does not use PAM.
usermod -p '*' "$ACCOUNT"
keys=$(keys_file "$home")
keys_dir=$(dirname -- "$keys")
# The account owns nothing: its home and its key belong to root. A keys' folder
# outside its home (AuthorizedKeysFile /etc/ssh/authorized_keys/%u, say) is
# shared with other accounts: it is left as it is, and only checked.
mkdir -p -- "$home"
chown root:root "$home"
chmod 0755 "$home"
if [[ $keys_dir == "$home" || $keys_dir == "$home"/* ]]; then
    mkdir -p -- "$keys_dir"
    chown root:root "$keys_dir"
    chmod 0755 "$keys_dir"
else
    [[ -d $keys_dir ]] || { mkdir -p -- "$keys_dir"; chmod 0755 "$keys_dir"; }
    [[ $(stat -c '%U %A' "$keys_dir") == "root d"????-??-? ]] ||
        die "$keys_dir, where sshd reads the keys, is not root's alone: sshd would not trust it"
fi
# permitopen: a port nothing listens on, so that the key reaches nothing here;
# permitlisten: the one place the tunnel may listen.
printf 'restrict,port-forwarding,permitlisten="127.0.0.1:%s",permitopen="127.0.0.1:1",command="%s" %s\n' \
    "$PORT" "$NOLOGIN" "$key" > "$keys.new"
chown root:root "$keys.new"
chmod 0644 "$keys.new"
mv -f -- "$keys.new" "$keys"

if ! grep -q '^prometheus_url[[:space:]]*=' "$CONF"; then
    printf '\n# The monitoring host'"'"'s Prometheus, through its tunnel (deploy/metrics-tunnel.sh).\nprometheus_url = "http://127.0.0.1:%s"\n' "$PORT" >> "$CONF"
    restart_board
fi

hostkey=$(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub 2> /dev/null | awk '{ print $2 }')
sshport=$(setting port | head -n 1)
echo "The monitoring host's key may open its tunnel to 127.0.0.1:$PORT here, as $ACCOUNT, and nothing else."
echo "ShineBoard reads Prometheus at $(sed -n 's/^prometheus_url[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$CONF")."
echo "On the monitoring host:"
[[ -n $hostkey ]] || hostkey='<the ED25519 key of this server>'
echo "  sudo sh /opt/shine-monitor/setup.sh board <this server's name> $sshport --host-key $hostkey"
