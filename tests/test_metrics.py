# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""The metrics tools against a stand-in for Prometheus's query API: the queries
sent, the text that comes back, the limits, the errors, and the tools over MCP
only where the board has a Prometheus."""

import datetime
import http.server
import json
import threading
import time
from urllib.parse import parse_qs, urlparse

import anyio
import httpx2
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from shineboard import app, cli, metrics
from shineboard.config import Config

from conftest import free_port, make_cfg

NOW = datetime.datetime(2026, 11, 29, 12, 0, tzinfo=datetime.timezone.utc)


def vector(*items):
    return {"resultType": "vector", "result": [{"metric": m, "value": [NOW.timestamp(), v]} for m, v in items]}


class FakePrometheus:
    """Answers /api/v1/... from `answers` (path -> data, or (status, body)), and keeps what it was asked."""

    def __init__(self):
        self.asked = []
        self.answers = {}
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlparse(self.path)
                fake.asked.append((url.path, parse_qs(url.query)))
                answer = fake.answers.get(url.path, (404, b'{"status":"error","errorType":"not_found","error":"no such path"}'))
                if isinstance(answer, tuple):
                    status, body = answer
                else:
                    status, body = 200, json.dumps({"status": "success", "data": answer}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def prom():
    fake = FakePrometheus()
    yield fake
    fake.close()


def cfg_for(prom, **kwargs):
    return Config(prometheus_url=prom.url, prometheus_timeout_seconds=5, **kwargs)


def test_times_and_steps():
    assert metrics.parse_time("now", NOW) == NOW
    assert metrics.parse_time("-6h", NOW) == NOW - datetime.timedelta(hours=6)
    assert metrics.parse_time("-2d", NOW) == NOW - datetime.timedelta(days=2)
    assert metrics.parse_time("2026-11-29T10:00:00Z", NOW).hour == 10
    assert metrics.parse_time("2026-11-29T17:00:00+07:00", NOW) == datetime.datetime(2026, 11, 29, 10, tzinfo=datetime.timezone.utc)
    assert metrics.parse_time("2026-11-28", NOW) == datetime.datetime(2026, 11, 28, tzinfo=datetime.timezone.utc)
    assert metrics.parse_time("1795996800", NOW).year == 2026
    for bad in ("yesterday", "-6x", "6h"):
        with pytest.raises(metrics.MetricsError, match="Not a time"):
            metrics.parse_time(bad, NOW)
    assert metrics.parse_step("5m") == 300 and metrics.parse_step("60") == 60 and metrics.parse_step("1h") == 3600
    with pytest.raises(metrics.MetricsError):
        metrics.parse_step("soon")


def test_instant_query(prom):
    prom.answers["/api/v1/query"] = vector(
        ({"__name__": "porc_host_steal_of_busy_percent", "node": "SCM08", "instance": "127.0.0.1:16002", "job": "shine"}, "3.5"),
        ({"__name__": "porc_host_steal_of_busy_percent", "node": "BEACON24", "instance": "127.0.0.1:16001", "job": "shine"}, "0.2"),
    )
    text = metrics.query(cfg_for(prom), "porc_host_steal_of_busy_percent", now=NOW)
    assert text.splitlines() == [
        "At 2026-11-29T12:00:00Z, 2 series:",
        'porc_host_steal_of_busy_percent{node="BEACON24"} 0.2',
        'porc_host_steal_of_busy_percent{node="SCM08"} 3.5',
    ]
    path, params = prom.asked[-1]
    assert path == "/api/v1/query" and params["query"] == ["porc_host_steal_of_busy_percent"]
    assert float(params["time"][0]) == NOW.timestamp()
    # A moment of its own; a series without a node keeps its scrape labels.
    prom.answers["/api/v1/query"] = vector(({"__name__": "up", "instance": "127.0.0.1:9090", "job": "prometheus"}, "1"))
    text = metrics.query(cfg_for(prom), "up", at="-1h", now=NOW)
    assert 'up{instance="127.0.0.1:9090",job="prometheus"} 1' in text
    assert float(prom.asked[-1][1]["time"][0]) == (NOW - datetime.timedelta(hours=1)).timestamp()
    prom.answers["/api/v1/query"] = {"resultType": "vector", "result": []}
    assert metrics.query(cfg_for(prom), "nothing", now=NOW).endswith("no series.")
    prom.answers["/api/v1/query"] = {"resultType": "scalar", "result": [NOW.timestamp(), "42"]}
    assert metrics.query(cfg_for(prom), "scalar(1)", now=NOW).endswith(": 42")


def test_range_query(prom):
    start = NOW - datetime.timedelta(hours=6)
    points = [[start.timestamp() + i * 180, str(2 + i % 3)] for i in range(121)]
    prom.answers["/api/v1/query_range"] = {"resultType": "matrix", "result": [
        {"metric": {"__name__": "fhs_vote_delay_ms", "node": "SCM01", "quantile": "0.95", "instance": "x", "job": "shine"},
         "values": points}]}
    text = metrics.query(cfg_for(prom), 'fhs_vote_delay_ms{quantile="0.95"}', start="-6h", now=NOW)
    lines = text.splitlines()
    assert lines[0] == "2026-11-29T06:00Z to 2026-11-29T12:00Z, a point each 180 s, 1 series:"
    assert lines[1] == 'fhs_vote_delay_ms{node="SCM01",quantile="0.95"}: 121 points; min 2, mean 2.99174, max 4, last 2'
    assert lines[2].startswith("  06:00 2 · 06:03 3 · 06:06 4")
    params = prom.asked[-1][1]
    assert params["step"] == ["180"] and float(params["start"][0]) == start.timestamp()
    # A step given, and a range over days stamps its dates.
    metrics.query(cfg_for(prom), "x", start="-3d", step="1h", now=NOW)
    assert prom.asked[-1][1]["step"] == ["3600"]
    prom.answers["/api/v1/query_range"] = {"resultType": "matrix", "result": [
        {"metric": {"__name__": "x"}, "values": [[(NOW - datetime.timedelta(days=2)).timestamp(), "1"]]}]}
    assert "2026-11-27T12:00Z 1" in metrics.query(cfg_for(prom), "x", start="-3d", now=NOW)


def test_limits(prom):
    cfg = cfg_for(prom)
    with pytest.raises(metrics.MetricsError, match="at most 31 days"):
        metrics.query(cfg, "x", start="-40d", now=NOW)
    with pytest.raises(metrics.MetricsError, match="points a series"):
        metrics.query(cfg, "x", start="-7d", step="60", now=NOW)
    with pytest.raises(metrics.MetricsError, match="end is after its start"):
        metrics.query(cfg, "x", start="-1h", end="-2h", now=NOW)
    with pytest.raises(metrics.MetricsError, match="needs its start"):
        metrics.query(cfg, "x", step="5m", now=NOW)
    with pytest.raises(metrics.MetricsError, match="over 2000 characters"):
        metrics.query(cfg, "x" * 2001, now=NOW)
    with pytest.raises(metrics.MetricsError, match="Give a PromQL query"):
        metrics.query(cfg, " ", now=NOW)
    assert prom.asked == []
    # A long answer is cut to what a session can read.
    many = [({"__name__": "series", "node": f"N{i:04d}", "detail": "x" * 80}, str(i)) for i in range(2000)]
    prom.answers["/api/v1/query"] = vector(*many)
    text = metrics.query(cfg, "series", now=NOW)
    assert len(text) <= metrics.MAX_TEXT + 200 and "more lines cut (narrow the query)" in text


def test_errors(prom):
    prom.answers["/api/v1/query"] = (400, b'{"status":"error","errorType":"bad_data","error":"parse error at char 4"}')
    with pytest.raises(metrics.MetricsError, match="Prometheus: bad_data: parse error at char 4"):
        metrics.query(cfg_for(prom), "up{", now=NOW)
    prom.answers["/api/v1/query"] = (503, b"busy")
    with pytest.raises(metrics.MetricsError, match="answered HTTP 503"):
        metrics.query(cfg_for(prom), "up", now=NOW)
    closed = Config(prometheus_url=f"http://127.0.0.1:{free_port()}", prometheus_timeout_seconds=2)
    with pytest.raises(metrics.MetricsError, match="tunnel may be down"):
        metrics.query(closed, "up", now=NOW)
    with pytest.raises(metrics.MetricsError, match="no Prometheus set"):
        metrics.query(Config(), "up", now=NOW)


def test_names(prom):
    prom.answers["/api/v1/label/__name__/values"] = ["porc_host_busy_percent", "porc_host_steal_percent"]
    prom.answers["/api/v1/label/node/values"] = ["BEACON24", "SCM08"]
    prom.answers["/api/v1/metadata"] = {"porc_host_busy_percent": [{"type": "gauge", "help": "", "unit": ""}]}
    text = metrics.names(cfg_for(prom), "porc_")
    assert text.splitlines() == [
        "Nodes that report: BEACON24, SCM08.",
        "2 series named porc_…:",
        "porc_host_busy_percent (gauge)",
        "porc_host_steal_percent",
    ]
    assert prom.asked[0][1]["match[]"] == ['{__name__=~"porc_.*"}']
    with pytest.raises(metrics.MetricsError, match="start of a series' name"):
        metrics.names(cfg_for(prom), 'x"}')


def test_config_checks(tmp_path):
    from shineboard import config

    path = tmp_path / "shineboard.toml"
    path.write_text('prometheus_url = "ftp://127.0.0.1:19090"\n')
    with pytest.raises(ValueError, match="prometheus_url must be an http"):
        config.load(str(path))
    path.write_text('prometheus_url = "http://127.0.0.1:19090"\nprometheus_timeout_seconds = 0\n')
    with pytest.raises(ValueError, match="prometheus_timeout_seconds"):
        config.load(str(path))
    path.write_text('tree_url = "git@github.com:o/n"\n')
    with pytest.raises(ValueError, match="tree_url must be a repository's https address"):
        config.load(str(path))
    path.write_text('prometheus_url = "http://127.0.0.1:19090"\ntree_url = "https://github.com/o/n"\n')
    assert config.load(str(path)).prometheus_url == "http://127.0.0.1:19090"


def serve(cfg):
    server = uvicorn.Server(uvicorn.Config(app.build(cfg), host="127.0.0.1", port=cfg.listen_port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    return server


def token_for(cfg, capsys, name):
    original = cli.load
    cli.load = lambda path=None: cfg
    try:
        assert cli.main(["token", "create", name]) == 0
    finally:
        cli.load = original
    return capsys.readouterr().out.strip()


async def over_mcp(url, token, calls):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
        async with streamable_http_client(url, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                listed = await session.list_tools()
                results = [await session.call_tool(name, args) for name, args in calls]
                return init.instructions, {t.name for t in listed.tools}, results


def test_tools_over_mcp(tmp_path, prom, capsys):
    prom.answers["/api/v1/query"] = vector(({"__name__": "fhs_seat", "node": "SCM01", "instance": "i", "job": "shine"}, "1"))
    port = free_port()
    cfg = make_cfg(tmp_path, port)
    cfg.prometheus_url = prom.url
    server = serve(cfg)
    try:
        token = token_for(cfg, capsys, "metrics-test")
        instructions, names, results = anyio.run(over_mcp, cfg.resource, token, [
            ("metrics_query", {"query": "fhs_seat"}),
            ("metrics_query", {"query": "fhs_seat", "start": "-40d"}),
        ])
    finally:
        server.should_exit = True
    assert {"metrics_query", "metrics_names", "board_brief"} <= names
    assert "metrics_query" in instructions
    assert not results[0].is_error and 'fhs_seat{node="SCM01"} 1' in results[0].content[0].text
    assert results[1].is_error and "at most 31 days" in results[1].content[0].text


def test_no_tools_without_prometheus(tmp_path, capsys):
    port = free_port()
    cfg = make_cfg(tmp_path, port)
    server = serve(cfg)
    try:
        token = token_for(cfg, capsys, "no-metrics")
        instructions, names, _ = anyio.run(over_mcp, cfg.resource, token, [])
    finally:
        server.should_exit = True
    assert "board_brief" in names and not {"metrics_query", "metrics_names"} & names
    assert "metrics_query" not in instructions
