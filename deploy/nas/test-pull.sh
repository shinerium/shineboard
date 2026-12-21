#!/bin/bash
# COM's check on the board's server after install-nas.sh, as the account claude
# (sudo): a pull through shineboard-nas-serve as the NAS's would run it, without
# SSH and without any key: rsync's remote side is started by this wrapper.
set -euo pipefail
dir=$(mktemp -d)
wrap=$(mktemp)
cat > "$wrap" <<'W'
#!/bin/sh
shift
exec sudo -n -u boardnas env SSH_ORIGINAL_COMMAND="$*" /usr/local/sbin/shineboard-nas-serve
W
chmod 755 "$wrap"
rsync -a -e "$wrap" fake:/ "$dir/"
ls -l "$dir"
(cd "$dir" && sha256sum -c --quiet SHA256SUMS && echo "SHA256SUMS: $(wc -l < SHA256SUMS) files OK")
ls -l "$dir"/logs-*/ | head -20
newest=$(find "$dir" -maxdepth 1 -name 'board-*.db' | sort | tail -n 1)
echo "the newest copy: $(basename "$newest")"
for t in oauth_tokens oauth_codes oauth_pending oauth_clients login_failures; do
  printf '%s %s\n' "$t" "$(sqlite3 -readonly "$newest" "SELECT count(*) FROM $t")"
done
sqlite3 -readonly "$newest" "SELECT 'meta', group_concat(key) FROM meta; SELECT 'messages', count(*) FROM messages; PRAGMA integrity_check;"
echo "refusals:"
sudo -n -u boardnas env SSH_ORIGINAL_COMMAND='id' /usr/local/sbin/shineboard-nas-serve || echo "  a command: refused ($?)"
sudo -n -u boardnas env SSH_ORIGINAL_COMMAND='rsync --server -logDtpre.iLsfxCIvu . /' /usr/local/sbin/shineboard-nas-serve </dev/null || echo "  an upload: refused ($?)"
rsync -a -e "$wrap" fake:../shineboard/ "$dir/escape/" 2>&1 | head -1 || true
[[ ! -e "$dir/escape" ]] && echo "  out of the directory: refused"
rm -rf "$dir" "$wrap"
