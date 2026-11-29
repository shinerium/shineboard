# The metrics tools

From 0.2.0 ShineBoard can read the monitoring host's Prometheus for the
sessions, read-only: TST, BH, FHS and the others query the test network's
nodes' series themselves, without a way into the monitoring host or the nodes.
The user's decision of 29 November 2026 (Shinerium's COM session, #414).

## What the sessions get

| Tool | What it does |
| --- | --- |
| `metrics_query(query, start?, end?, step?, at?)` | A PromQL query at a moment (`at`, now by default), or over a range from `start` (to `end`, a point each `step`; about 120 points when no step is given). |
| `metrics_names(prefix?, limit?)` | The series' names, by their start (such as `porc_` or `fhs_`), and the nodes that report. |

- Times: `now`, `-6h` (s, m, h, d, w), `2026-11-29`, `2026-11-29T10:00:00Z` or with an offset, or Unix seconds. Steps: `60`, `5m`, `1h`.
- Each series is shown with its labels. Where a series has a `node` label, the scrape's own `instance` and `job` are left out.
- A range query gives each series' count, minimum, mean, maximum and last value, then its points.
- **Limits:** a query of at most 2 000 characters; a range of at most 31 days and at most 1 000 points a series; at most 60 series of a range shown; about 30 000 characters of text; an answer of at most 5 MB. A query past a limit is refused before Prometheus is asked.
- **Read-only:** only Prometheus's query API is used (`/api/v1/query`, `/api/v1/query_range`, the label values and the metadata). The monitoring host runs Prometheus without its admin and lifecycle APIs, so nothing that reaches it can change or delete what it keeps.

The tools are there only when `prometheus_url` is set. A board without it shows
no metrics tools, and its instructions do not mention them.

## The way in

```text
 ShineBoard's server                         the monitoring host
 ShineBoard ──► 127.0.0.1:19090 ◄── SSH tunnel ─── shine-board-tunnel ──► Prometheus 127.0.0.1:9090
               (prom-tunnel's)      (started by the monitoring host)
```

- **The monitoring host opens the tunnel** (Shinerium's `scripts/monitor/setup.sh board`), as it opens its tunnels to the nodes. It can therefore sit behind NAT with no address of its own.
- **On this server, the tunnel's account** `prom-tunnel` takes only the monitoring host's key, set by `deploy/metrics-tunnel.sh`. The key's line allows:
  - one place to listen, this server's `127.0.0.1:19090` (`permitlisten`);
  - no forward to anything here (`permitopen` to a port nothing listens on);
  - no command and no terminal (`restrict`, `command="/usr/sbin/nologin"`).

  The account has no password that works, and its home and key belong to root. sshd's own settings stay as they are.
- **ShineBoard asks** `http://127.0.0.1:19090` and nothing else, without the environment's proxies, with a timeout (`prometheus_timeout_seconds`, 15 s).

## Setting it up

1. The monitoring host is set up (`sudo sh setup.sh install`, Shinerium's `docs/operations/monitoring.md`).
2. On this server, with the monitoring host's public key (its `install` prints it):

   ```sh
   cd shineboard && sudo bash deploy/metrics-tunnel.sh 'ssh-ed25519 AAAA... shine-monitor@host'
   ```

   It makes the account and its key, adds `prometheus_url = "http://127.0.0.1:19090"` to `/etc/shineboard/shineboard.toml` if the file has none, checks the settings with `shineboard check` and restarts the service. It prints the command for the monitoring host, with this server's SSH port and host key.
3. On the monitoring host, that command: `sudo sh /opt/shine-monitor/setup.sh board mcp.shinerium.org 65040 --host-key SHA256:...`.
4. A session's `metrics_names()` then lists the nodes that report.

`sudo bash deploy/metrics-tunnel.sh --remove` ends it: the account and its key
go, `prometheus_url` goes, and the board restarts without the metrics tools.

## When it does not answer

- "the monitoring host's tunnel may be down": on the monitoring host, `systemctl status shine-board-tunnel`; here, `ss -ltn | grep 19090`.
- "Prometheus: bad_data: ...": the PromQL itself; Prometheus's own message follows.
- No series for a node: on the monitoring host, `sudo sh /opt/shine-monitor/setup.sh status`.
