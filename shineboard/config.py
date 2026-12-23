# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""The server's settings, from a TOML file (by default /etc/shineboard/shineboard.toml).

The file holds no secrets: the owner's password hash, the cookie key and the
tokens live in the database, which only the service's user reads.
"""

from __future__ import annotations

import os
import tomllib
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from dataclasses import dataclass, field, fields
from urllib.parse import urlparse

DEFAULT_PATH = "/etc/shineboard/shineboard.toml"

# The sessions of the working agreement (claude/working-agreement.md), by their
# ID prefixes. `shineboard sessions add` adds one later.
DEFAULT_SESSIONS = [
    "FHS", "P2P", "SVM", "PQ", "BH", "GEO", "DAO", "BX", "TST", "GLOW", "APPS", "SEC", "COM",
]

# Where Claude's apps send the owner back after the login: claude.ai's and
# claude.com's connector callback. Claude Code and other local clients use a
# localhost address, which allow_localhost_redirects admits.
DEFAULT_REDIRECTS = [
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
]


@dataclass
class Config:
    public_url: str = "http://127.0.0.1:8471"
    listen_host: str = "127.0.0.1"
    listen_port: int = 8471
    database: str = "/var/lib/shineboard/board.db"
    backup_dir: str = "/var/backups/shineboard"
    backup_keep_hourly: int = 48
    backup_keep_daily: int = 30
    access_token_minutes: int = 60
    refresh_token_days: int = 30
    allowed_redirect_uris: list[str] = field(default_factory=lambda: list(DEFAULT_REDIRECTS))
    allow_localhost_redirects: bool = True
    max_clients: int = 100
    forwarded_allow_ips: str = "127.0.0.1"
    # The zone of the messages' dates (the day a message is posted on); the
    # times themselves are UTC.
    day_zone: str = "UTC"
    sessions: list[str] = field(default_factory=lambda: list(DEFAULT_SESSIONS))
    # The monitoring host's Prometheus, which the metrics tools query read-only
    # (docs/metrics.md): its tunnel's end on this server, such as
    # http://127.0.0.1:19090. Empty: the board has no metrics tools.
    prometheus_url: str = ""
    prometheus_timeout_seconds: float = 15.0
    # The shared tree's repository, such as https://github.com/OWNER/NAME: the
    # Tree page links its deliveries to their commits there. Empty: no links.
    tree_url: str = ""
    # Where the project's documents are: the start of a document's path as the
    # sessions write it, and the https address that takes its place. The owner's
    # view makes links of them. A key without a closing / is one document; an
    # address with {name} gets the file's name. Empty: no links.
    documents: dict[str, str] = field(default_factory=dict)
    # A search through the documents, with {words}: the search page leads to it.
    documents_search: str = ""

    @property
    def base(self) -> str:
        return self.public_url.rstrip("/")

    @property
    def resource(self) -> str:
        """The MCP endpoint, which is the OAuth resource the tokens are for."""
        return self.base + "/mcp"

    @property
    def host(self) -> str:
        return urlparse(self.public_url).netloc

    @property
    def secure(self) -> bool:
        return self.public_url.startswith("https://")


def load(path: str | None = None) -> Config:
    """The settings from path, $SHINEBOARD_CONFIG or the default path; the
    defaults when no file is there."""
    path = path or os.environ.get("SHINEBOARD_CONFIG") or DEFAULT_PATH
    if not os.path.exists(path):
        return Config()
    with open(path, "rb") as f:
        data = tomllib.load(f)
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{path}: unknown settings: {', '.join(unknown)}")
    cfg = Config(**data)
    parsed = urlparse(cfg.public_url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc or parsed.path not in ("", "/"):
        raise ValueError(f"{path}: public_url must be a scheme and a host, such as https://mcp.shinerium.org")
    if cfg.prometheus_url:
        prom = urlparse(cfg.prometheus_url)
        if prom.scheme not in ("http", "https") or not prom.netloc or prom.query or prom.fragment:
            raise ValueError(f"{path}: prometheus_url must be an http(s) address, such as http://127.0.0.1:19090")
    if cfg.tree_url:
        repo = urlparse(cfg.tree_url)
        if repo.scheme != "https" or not repo.netloc or repo.query or repo.fragment:
            raise ValueError(f"{path}: tree_url must be a repository's https address, such as https://github.com/OWNER/NAME")
    if not isinstance(cfg.documents, dict) or not all(isinstance(v, str) for v in cfg.documents.values()):
        raise ValueError(f"{path}: [documents] is a table of paths and addresses")
    addresses = list(cfg.documents.values()) + ([cfg.documents_search] if cfg.documents_search else [])
    if any(urlparse(a).scheme != "https" or not urlparse(a).netloc for a in addresses):
        raise ValueError(f"{path}: the documents' addresses are https ones, such as https://github.com/OWNER/NAME/blob/main/")
    if cfg.documents_search and "{words}" not in cfg.documents_search:
        raise ValueError(f"{path}: documents_search needs {{words}} where the words go")
    if not 0 < cfg.prometheus_timeout_seconds <= 120:
        raise ValueError(f"{path}: prometheus_timeout_seconds must be between 0 and 120")
    try:
        ZoneInfo(cfg.day_zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"{path}: day_zone is not a time zone the system knows: {cfg.day_zone}") from None
    return cfg
