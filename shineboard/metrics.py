# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""Read-only queries of the monitoring host's Prometheus, for the sessions.

Prometheus is reached at `prometheus_url` (the end of the monitoring host's
tunnel on this server, docs/metrics.md). Only its query API is used: an
instant or a range query, and the names of the series and of the nodes. What
comes back is compact text, cut to a size a session can read.
"""

from __future__ import annotations

import datetime
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request

from .config import Config

MAX_QUERY = 2000
MAX_RANGE = datetime.timedelta(days=31)
MAX_POINTS = 1000  # per series of a range query
MAX_SERIES = 60
MAX_TEXT = 30_000
MAX_ANSWER = 5_000_000
STEPS = [15, 30, 60, 120, 180, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400]
# Labels the scrape adds to every series; the node label names the node.
SCRAPE_LABELS = ("instance", "job")
RELATIVE = re.compile(r"-(\d+)([smhdw])")
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


class MetricsError(Exception):
    pass


def parse_time(text: str, now: datetime.datetime) -> datetime.datetime:
    """now, -6h (s, m, h, d, w), 2026-11-29, 2026-11-29T10:00:00Z (or with an offset), or Unix seconds."""
    text = text.strip()
    if text in ("", "now"):
        return now
    match = RELATIVE.fullmatch(text)
    if match:
        return now - datetime.timedelta(seconds=int(match.group(1)) * UNITS[match.group(2)])
    if re.fullmatch(r"\d{9,11}(\.\d+)?", text):
        return datetime.datetime.fromtimestamp(float(text), datetime.timezone.utc)
    try:
        when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise MetricsError(f"Not a time: {text!r} (now, -6h, 2026-11-29T10:00:00Z or Unix seconds)") from None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when


def parse_step(text: str) -> int:
    match = re.fullmatch(r"(\d+)([smhd]?)", text.strip())
    if not match:
        raise MetricsError(f"Not a step: {text!r} (such as 60, 5m or 1h)")
    seconds = int(match.group(1)) * UNITS.get(match.group(2) or "s", 1)
    if seconds < 1:
        raise MetricsError("The step is at least a second")
    return seconds


def _get(cfg: Config, path: str, params: list[tuple[str, str]]) -> object:
    if not cfg.prometheus_url:
        raise MetricsError("This board has no Prometheus set (prometheus_url): the monitoring host is not connected.")
    url = cfg.prometheus_url.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ShineBoard"})
    # No proxy from the environment: the address is this server's own.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=cfg.prometheus_timeout_seconds) as answer:
            body = answer.read(MAX_ANSWER + 1)
    except urllib.error.HTTPError as e:
        body = e.read(100_000)
        try:
            data = json.loads(body)
            raise MetricsError(f"Prometheus: {data.get('errorType', 'error')}: {data.get('error', '')}") from None
        except (ValueError, AttributeError):
            raise MetricsError(f"Prometheus answered HTTP {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise MetricsError(f"Prometheus does not answer ({reason}): the monitoring host's tunnel may be down.") from None
    if len(body) > MAX_ANSWER:
        raise MetricsError("Prometheus's answer is over 5 MB: narrow the query (a node, a shorter range, a longer step).")
    try:
        data = json.loads(body)
    except ValueError:
        raise MetricsError("Prometheus's answer is not JSON") from None
    if not isinstance(data, dict) or data.get("status") != "success":
        raise MetricsError(f"Prometheus: {data.get('error', 'no success') if isinstance(data, dict) else 'bad answer'}")
    return data.get("data")


def _labels(metric: dict) -> str:
    name = metric.get("__name__", "")
    labels = {k: v for k, v in metric.items() if k != "__name__"}
    if "node" in labels:
        for k in SCRAPE_LABELS:
            labels.pop(k, None)
    inner = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    return f"{name}{{{inner}}}" if inner or not name else name


def _number(value: str) -> str:
    try:
        x = float(value)
    except ValueError:
        return value
    if math.isnan(x) or math.isinf(x):
        return value
    if x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return f"{x:.6g}"


def _stamp(seconds: float, with_date: bool) -> str:
    when = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%MZ" if with_date else "%H:%M")


def _cut(lines: list[str], note: str) -> str:
    out, size = [], 0
    for i, line in enumerate(lines):
        if size + len(line) + 1 > MAX_TEXT:
            out.append(f"… {len(lines) - i} more lines cut ({note}).")
            break
        out.append(line)
        size += len(line) + 1
    return "\n".join(out)


def query(cfg: Config, promql: str, start: str = "", end: str = "", step: str = "", at: str = "",
          now: datetime.datetime | None = None) -> str:
    promql = promql.strip()
    if not promql:
        raise MetricsError("Give a PromQL query, such as porc_host_steal_of_busy_percent")
    if len(promql) > MAX_QUERY:
        raise MetricsError(f"The query is over {MAX_QUERY} characters")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if not start:
        if end or step:
            raise MetricsError("A range needs its start (such as -6h); without one the query is at a moment (at).")
        moment = parse_time(at, now)
        data = _get(cfg, "/api/v1/query", [("query", promql), ("time", f"{moment.timestamp():.3f}")])
        return _instant(data, moment)
    first, last = parse_time(start, now), parse_time(end, now)
    if last <= first:
        raise MetricsError("The range's end is after its start")
    if last - first > MAX_RANGE:
        raise MetricsError("A range is at most 31 days")
    span = (last - first).total_seconds()
    seconds = parse_step(step) if step else next((s for s in STEPS if span / s <= 120), STEPS[-1])
    if span / seconds > MAX_POINTS:
        raise MetricsError(f"{int(span / seconds)} points a series: take a step of at least {math.ceil(span / MAX_POINTS)} s")
    data = _get(cfg, "/api/v1/query_range", [
        ("query", promql), ("start", f"{first.timestamp():.3f}"), ("end", f"{last.timestamp():.3f}"), ("step", str(seconds))])
    return _range(data, first, last, seconds)


def _instant(data: object, moment: datetime.datetime) -> str:
    if not isinstance(data, dict):
        raise MetricsError("Prometheus's answer has no data")
    kind, result = data.get("resultType"), data.get("result")
    head = f"At {moment.strftime('%Y-%m-%dT%H:%M:%SZ')}"
    if kind in ("scalar", "string"):
        return f"{head}: {_number(str(result[1]))}"
    if kind != "vector":
        raise MetricsError(f"Prometheus gave a {kind}, not a vector")
    if not result:
        return f"{head}: no series."
    lines = [f"{head}, {len(result)} series:"]
    for item in sorted(result, key=lambda r: _labels(r.get("metric", {}))):
        lines.append(f"{_labels(item.get('metric', {}))} {_number(str(item['value'][1]))}")
    return _cut(lines, "narrow the query")


def _range(data: object, first: datetime.datetime, last: datetime.datetime, step: int) -> str:
    if not isinstance(data, dict) or data.get("resultType") != "matrix":
        raise MetricsError("Prometheus gave no range of series")
    result = sorted(data.get("result") or [], key=lambda r: _labels(r.get("metric", {})))
    with_date = first.date() != last.date()
    head = (f"{first.strftime('%Y-%m-%dT%H:%MZ')} to {last.strftime('%Y-%m-%dT%H:%MZ')}, a point each {step} s, "
            f"{len(result)} series")
    if not result:
        return head + ": none."
    lines = [head + (f" (the first {MAX_SERIES} shown):" if len(result) > MAX_SERIES else ":")]
    for item in result[:MAX_SERIES]:
        values = item.get("values") or []
        numbers = []
        for _, v in values:
            try:
                x = float(v)
            except ValueError:
                continue
            if not (math.isnan(x) or math.isinf(x)):
                numbers.append(x)
        summary = (f"min {_number(str(min(numbers)))}, mean {_number(str(sum(numbers) / len(numbers)))}, "
                   f"max {_number(str(max(numbers)))}, last {_number(str(values[-1][1]))}") if numbers else "no numbers"
        lines.append(f"{_labels(item.get('metric', {}))}: {len(values)} points; {summary}")
        lines.append("  " + " · ".join(f"{_stamp(float(t), with_date)} {_number(str(v))}" for t, v in values))
    return _cut(lines, "narrow the query, or take a longer step")


def names(cfg: Config, prefix: str = "", limit: int = 200) -> str:
    if not re.fullmatch(r"[A-Za-z_:]?[A-Za-z0-9_:]*", prefix):
        raise MetricsError("A prefix is the start of a series' name, such as porc_ or fhs_")
    limit = max(1, min(limit, 1000))
    params = [("match[]", f'{{__name__=~"{prefix}.*"}}')] if prefix else []
    found = _get(cfg, "/api/v1/label/__name__/values", params) or []
    nodes = _get(cfg, "/api/v1/label/node/values", []) or []
    types: dict = {}
    try:
        metadata = _get(cfg, "/api/v1/metadata", [])
        if isinstance(metadata, dict):
            types = {k: (v[0].get("type", "") if v else "") for k, v in metadata.items()}
    except MetricsError:
        pass
    lines = [f"Nodes that report: {', '.join(nodes) if nodes else 'none yet'}.",
             f"{len(found)} series{' named ' + prefix + '…' if prefix else ''}"
             + (f" (the first {limit} shown)" if len(found) > limit else "") + ":"]
    for name in found[:limit]:
        kind = types.get(name, "")
        lines.append(f"{name}{' (' + kind + ')' if kind else ''}")
    return _cut(lines, "give a longer prefix")
