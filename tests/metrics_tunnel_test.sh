#!/bin/sh
# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.
#
# deploy/metrics-tunnel.sh as root, in mount, network and process namespaces of
# its own (/etc and /var as overlays), against a real sshd: the account and its
# key, the setting it adds, and that the key opens the tunnel to 127.0.0.1:19090
# and nothing else. It needs root, unshare, sshd, ssh, curl and python3, and
# skips without them (tests/test_metrics_tunnel.py runs it).
set -eu
repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)

if [ "${1:-}" != --inside ]; then
    for cmd in unshare ip curl python3 ssh ssh-keygen useradd; do
        command -v "$cmd" > /dev/null || { echo "SKIP: $cmd missing"; exit 0; }
    done
    [ -x /usr/sbin/sshd ] || { echo 'SKIP: no sshd'; exit 0; }
    [ "$(id -u)" -eq 0 ] || { echo 'SKIP: needs root'; exit 0; }
    unshare --mount --net --pid --fork --kill-child --mount-proc true 2> /dev/null || { echo 'SKIP: unshare not allowed'; exit 0; }
    base=$(mktemp -d)
    trap 'rm -rf -- "$base"' EXIT
    TUNNEL_TEST_BASE="$base" unshare --mount --net --pid --fork --kill-child --mount-proc sh "$0" --inside
    exit
fi

base=$TUNNEL_TEST_BASE
mount -t tmpfs tmpfs "$base"
for dir in etc var; do
    mkdir -p "$base/$dir.up" "$base/$dir.work"
    mount -t overlay overlay -o "lowerdir=/$dir,upperdir=$base/$dir.up,workdir=$base/$dir.work" "/$dir"
done
mount -t tmpfs tmpfs /run
ip link set lo up
mkdir -p "$base/bin" /run/sshd /etc/shineboard
fail() { echo "FAIL: $*" >&2; [ -s "$base/out" ] && cat "$base/out" >&2; exit 1; }
has() { grep -qF -- "$1" "$2" || fail "$2 has no '$1'"; }

cat > "$base/bin/systemctl" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$TUNNEL_TEST_BASE/systemctl.log"
EOF
cat > "$base/bin/shineboard" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$TUNNEL_TEST_BASE/shineboard.log"
EOF
chmod 755 "$base/bin/"*
export PATH="$base/bin:$PATH" TUNNEL_TEST_BASE="$base"
printf 'public_url = "https://mcp.example.org"\n' > /etc/shineboard/shineboard.toml

ssh-keygen -A > /dev/null
cat > /etc/ssh/sshd_config <<'EOF'
Port 2222
ListenAddress 127.0.0.1
HostKey /etc/ssh/ssh_host_ed25519_key
PidFile /run/sshd.pid
UsePAM no
EOF
/usr/sbin/sshd -f /etc/ssh/sshd_config -E "$base/sshd.log"
python3 -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"prometheus\n")
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("127.0.0.1", 9999), H).serve_forever()' &
ssh-keygen -q -t ed25519 -N '' -C monitor -f "$base/monitor"
sleep 1

bash "$repo/deploy/metrics-tunnel.sh" "$(cat "$base/monitor.pub")" > "$base/out" 2>&1 || fail 'metrics-tunnel.sh'
has 'prometheus_url = "http://127.0.0.1:19090"' /etc/shineboard/shineboard.toml
has 'restart shineboard' "$base/systemctl.log"
has 'check' "$base/shineboard.log"
has "board <this server's name> 2222 --host-key $(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{ print $2 }')" "$base/out"
test "$(getent passwd prom-tunnel | cut -d: -f7)" = /usr/sbin/nologin || fail shell
test "$(stat -c '%U %a' /var/lib/prom-tunnel/.ssh/authorized_keys)" = 'root 644' || fail 'keys file'
echo 'PASS: the account, its key and prometheus_url'

monitor() {
    ssh -F /dev/null -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
        -o IdentitiesOnly=yes -i "$base/monitor" -p 2222 "$@"
}
monitor -N -o ExitOnForwardFailure=yes -R 127.0.0.1:19090:127.0.0.1:9999 prom-tunnel@127.0.0.1 > "$base/out" 2>&1 &
tunnel=$!
sleep 2
test "$(curl -fsS --noproxy '*' --max-time 5 http://127.0.0.1:19090/)" = prometheus || fail 'the tunnel'
kill "$tunnel"
echo 'PASS: the tunnel to 127.0.0.1:19090'

if monitor -N -o ExitOnForwardFailure=yes -R 127.0.0.1:19091:127.0.0.1:9999 prom-tunnel@127.0.0.1 > "$base/out" 2>&1; then
    fail 'another port to listen on'
fi
has 'remote port forwarding failed' "$base/out"
if monitor -W 127.0.0.1:9999 prom-tunnel@127.0.0.1 < /dev/null > "$base/out" 2>&1; then fail 'a forward into the server'; fi
monitor prom-tunnel@127.0.0.1 id > "$base/out" 2>&1 || true
has 'This account is currently not available.' "$base/out"
echo 'PASS: no other port, nothing reached on the server, no command'

bash "$repo/deploy/metrics-tunnel.sh" "$(cat "$base/monitor.pub")" > "$base/out" 2>&1 || fail 'run again'
test "$(grep -c '^prometheus_url' /etc/shineboard/shineboard.toml)" -eq 1 || fail 'setting twice'
bash "$repo/deploy/metrics-tunnel.sh" 'ssh-rsa AAAAB3 x' > "$base/out" 2>&1 && fail 'an RSA key taken'
bash "$repo/deploy/metrics-tunnel.sh" --remove > "$base/out" 2>&1 || fail 'remove'
if getent passwd prom-tunnel > /dev/null; then fail 'account left'; fi
if grep -q prometheus_url /etc/shineboard/shineboard.toml; then fail 'setting left'; fi
if monitor -N -o ExitOnForwardFailure=yes -R 127.0.0.1:19090:127.0.0.1:9999 prom-tunnel@127.0.0.1 > "$base/out" 2>&1; then
    fail 'a removed key works'
fi
echo 'PASS: run again, refused key, --remove'

useradd --system --home-dir /var/lib/someone-else --no-create-home --shell /usr/sbin/nologin prom-tunnel
bash "$repo/deploy/metrics-tunnel.sh" "$(cat "$base/monitor.pub")" > "$base/out" 2>&1 && fail "another's account taken"
has 'exists with the home /var/lib/someone-else' "$base/out"
test ! -e /var/lib/someone-else || fail "another's home made"
userdel prom-tunnel
cp /etc/ssh/sshd_config "$base/sshd_config"
echo 'AuthorizedKeysFile /etc/ssh/authorized_keys/%u' >> /etc/ssh/sshd_config
mkdir -p /etc/ssh/authorized_keys
chmod 0751 /etc/ssh/authorized_keys
bash "$repo/deploy/metrics-tunnel.sh" "$(cat "$base/monitor.pub")" > "$base/out" 2>&1 || fail 'a shared keys folder'
test "$(stat -c '%U %a' /etc/ssh/authorized_keys)" = 'root 751' || fail 'the shared folder changed'
grep -q 'permitlisten="127.0.0.1:19090"' /etc/ssh/authorized_keys/prom-tunnel || fail 'the key there'
bash "$repo/deploy/metrics-tunnel.sh" --remove > /dev/null 2>&1
cp "$base/sshd_config" /etc/ssh/sshd_config
echo "PASS: another's account left alone; a shared keys folder kept as it is"
