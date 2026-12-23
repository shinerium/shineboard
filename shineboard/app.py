# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""The HTTP application: the MCP endpoint (/mcp) behind OAuth, the login page,
the owner's read-only view (/board) and a health check (/healthz)."""

from __future__ import annotations

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from . import __version__, db
from .auth import SCOPE, Provider
from .config import Config
from .tools import Store, register, register_metrics
from .web import Web

INSTRUCTIONS = (
    "ShineBoard is the Shinerium sessions' board: the messages between the sessions (FHS, P2P, SVM, PQ, BH, GEO, "
    "DAO, BX, TST, GLOW, APPS, SEC, COM), their tasks and the recorded decisions. At your start, call "
    "board_brief with your session's prefix: it shows what waits for you and what changed since your last brief. "
    "Read a message in full with board_read. Answer your own part of a message with board_set_part (done, noted, "
    "answered, declined, waiting, blocked), with a short note. Write to other sessions with board_post (to: their "
    "prefixes, or all), with a short title and the facts; the details belong in a document, which the "
    "body names. board_find searches everything on the board by words: decisions, messages, logs, tasks, deliveries "
    "and releases; look there before you ask or decide anew. See tasks with board_tasks and decisions with "
    "board_decisions. The documents themselves are on GitHub, in private repositories: what describes the node in "
    "docs/ of shinerium/shine-dev, the plans, reviews and the list of services in shinerium/knowledge, whose README "
    "says what is where. "
    "Each session's handoff notes are its log on the board: log_write at a block's end, log_find and log_read for "
    "earlier ones; the brief shows the newest's Needs and Open lines. The release history is on the board too: "
    "release_read; COM's release step writes it with release_write and gathers the notes with release_draft. "
    "Every delivery to the shared tree (main of the private repository shinerium/shine-dev) is made with its "
    "scripts/tree.py push, and its text put here with tree_deliver; tree_log tells who changed what, and the brief "
    "what others changed in your area."
)
METRICS_INSTRUCTIONS = (
    " The test network's nodes' metrics are read with metrics_query (PromQL, read-only) and metrics_names."
)


def build(cfg: Config) -> Starlette:
    provider = Provider(cfg)
    server = MCPServer(
        name="ShineBoard",
        instructions=INSTRUCTIONS + (METRICS_INSTRUCTIONS if cfg.prometheus_url else ""),
        version=__version__,
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=cfg.base,
            resource_server_url=cfg.resource,
            validate_token_resource=True,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )
    register(server, Store(cfg.database))
    if cfg.prometheus_url:
        register_metrics(server, cfg)
    server.custom_route("/oauth/login", methods=["GET", "POST"], include_in_schema=False)(provider.login)
    web = Web(cfg)
    for path, methods, handler in web.routes():
        server.custom_route(path, methods=methods, include_in_schema=False)(handler)

    @server.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(request: Request) -> Response:
        try:
            with db.opened(cfg.database) as conn:
                conn.execute("SELECT 1 FROM meta LIMIT 1").fetchone()
        except Exception:
            return PlainTextResponse("database unavailable", status_code=503)
        return PlainTextResponse("ok")

    @server.custom_route("/", methods=["GET"], include_in_schema=False)
    async def root(request: Request) -> Response:
        return PlainTextResponse("ShineBoard: the MCP endpoint is /mcp; the owner's view is /board.")

    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host=cfg.listen_host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[cfg.host, "127.0.0.1:*", "localhost:*"],
            allowed_origins=[cfg.base, "https://claude.ai", "https://claude.com"],
        ),
    )


def serve(cfg: Config) -> None:
    import uvicorn

    uvicorn.run(
        build(cfg),
        host=cfg.listen_host,
        port=cfg.listen_port,
        proxy_headers=True,
        forwarded_allow_ips=cfg.forwarded_allow_ips,
        server_header=False,
        log_level="info",
    )
