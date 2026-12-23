# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""The MCP tools the sessions call.

Each returns compact text: a session reads only what it asked for. The tools'
descriptions are in every session's context, so they are short.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from . import board, db, logs, metrics, releases, search, tree
from .config import Config

SessionArg = Annotated[str, Field(description="Your session's prefix, such as COM or FHS")]

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
SET = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


class Store:
    """Runs a board function with a connection of its own, off the event loop."""

    def __init__(self, path: str):
        self.path = path

    async def run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        def call() -> Any:
            with db.opened(self.path) as conn:
                return fn(conn, *args, **kwargs)

        try:
            return await anyio.to_thread.run_sync(call)
        except board.BoardError as e:
            raise ToolError(str(e)) from e


def _client() -> str:
    token = get_access_token()
    return token.client_id if token is not None else ""


def register(server: MCPServer, store: Store) -> None:
    @server.tool(
        description=(
            "Start every session here: what waits for your session, the notices to all since your last brief, "
            "the answers to your messages, your tasks and new decisions. A few KB; then read what you need."
        ),
        annotations=SET,
        structured_output=False,
    )
    async def board_brief(session: SessionArg) -> str:
        return await store.run(board.brief, session)

    @server.tool(
        description="Read messages in full: the body and every recipient's part of the status, with its note.",
        annotations=READ,
        structured_output=False,
    )
    async def board_read(ids: Annotated[list[int], Field(description="Message numbers, such as [412, 415]; at most 10")]) -> str:
        return await store.run(board.read, ids)

    @server.tool(
        description=(
            "Post a message from your session. Each session named in `to` gets an open part to answer; `all` is "
            "a notice to every session (no answer needed, or in force until `all_until`). The title is one line; "
            "the body is the notice as on the old board: what, its sources, Needs:, Touched outside my area:, For <session>:."
        ),
        annotations=WRITE,
        structured_output=False,
    )
    async def board_post(
        sender: SessionArg,
        to: Annotated[list[str], Field(description="Recipients: session prefixes, and/or all")],
        title: Annotated[str, Field(description="One line, what the message is about")],
        body: Annotated[str, Field(description="The message (Markdown allowed); point to docs rather than copy them")],
        reply_to: Annotated[int | None, Field(description="The message this answers, if any")] = None,
        all_until: Annotated[str, Field(description="For a notice to all that stays in force: until what, such as 'the next genesis'")] = "",
    ) -> str:
        return await store.run(board.post, sender, to, title, body, reply_to, all_until, client=_client())

    @server.tool(
        description=(
            "Set your session's part of a message's status. States: noted, done, answered, declined, blocked, "
            "waiting, open, no-answer. The note says what you did and where (doc and section). The sender may "
            "withdraw its message (state=withdrawn) or keep the part of all (part='all': in-force, no-answer, done)."
        ),
        annotations=SET,
        structured_output=False,
    )
    async def board_set_part(
        id: Annotated[int, Field(description="The message number")],
        session: SessionArg,
        state: Annotated[str, Field(description="The new state")],
        note: Annotated[str, Field(description="What you did, briefly, with where it is recorded")] = "",
        part: Annotated[str, Field(description="Leave empty for your own part; 'all' for the sender's part of all")] = "",
    ) -> str:
        return await store.run(board.set_part, id, session, state, note, part, client=_client())

    @server.tool(
        description=(
            "Search everything on the board by words, by relevance: the decisions, the messages (old ones too, with "
            "their parts' notes), the logs, the tasks, the tree's deliveries and the releases; `kinds` keeps to some. "
            "Or list the messages, newest first, by sender, recipient, state and date: with one of these, words "
            "search the messages alone."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def board_find(
        query: Annotated[str, Field(description="Words to find, such as 'relayer host'; empty to list messages")] = "",
        sender: Annotated[str, Field(description="Only messages from this session")] = "",
        to: Annotated[str, Field(description="Only messages to this session (or all)")] = "",
        state: Annotated[str, Field(description="Only messages with a part in this state (with `to`: that session's part)")] = "",
        since: Annotated[str, Field(description="From this date, YYYY-MM-DD")] = "",
        until: Annotated[str, Field(description="To this date, YYYY-MM-DD")] = "",
        active_only: Annotated[bool, Field(description="Only messages still open, in force or changed in the last 7 days")] = False,
        limit: Annotated[int, Field(description="At most about this many in all, 1 to 50")] = 20,
        kinds: Annotated[list[str] | None, Field(
            description="With words: only decision, message, log, task, delivery or release; empty for all")] = None,
    ) -> str:
        if query.strip() and not (sender or to or state or active_only):
            return await store.run(search.everywhere, query, kinds, since, until, limit)
        if kinds and await store.run(lambda conn: search.named(kinds)) != ["message"]:
            raise ToolError("sender, to, state and active_only are the messages' own, and other kinds are found by words: "
                            "give a query without them, or leave kinds out")
        return await store.run(board.find, query, sender, to, state, since, until, active_only, limit)

    @server.tool(
        description=(
            "List tasks (work items): a session's, or all; open ones unless you ask for others. The list gives the "
            "first words of a task's detail; `ids` gives the tasks named in full, closed ones too."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def board_tasks(
        session: Annotated[str, Field(description="Only this session's tasks; empty for all")] = "",
        status: Annotated[str, Field(description="open, in-progress, blocked, done or dropped")] = "",
        include_closed: Annotated[bool, Field(description="Also done and dropped tasks")] = False,
        ids: Annotated[list[int] | None, Field(description="Task numbers to read in full, such as [76, 115]; at most 10")] = None,
    ) -> str:
        return await store.run(board.tasks, session, status, include_closed, ids)

    @server.tool(
        description="Create a task of your session, or update one of yours by its id or ref (only the fields you give change).",
        annotations=WRITE,
        structured_output=False,
    )
    async def board_set_task(
        session: SessionArg,
        title: Annotated[str, Field(description="One line; needed for a new task")] = "",
        status: Annotated[str, Field(description="open, in-progress, blocked, done or dropped")] = "",
        ref: Annotated[str, Field(description="The work item's ID, such as COM-12, if it has one")] = "",
        id: Annotated[int | None, Field(description="The task's number, to update it")] = None,
        detail: Annotated[str | None, Field(description="A few lines: what is left, where the work is recorded")] = None,
        message_id: Annotated[int | None, Field(description="The message the task comes from")] = None,
    ) -> str:
        return await store.run(board.set_task, session, title, status, ref, id, detail, message_id, client=_client())

    @server.tool(
        description="The decisions recorded on the board (the user's, mostly): search by words, by the areas they concern or by date.",
        annotations=READ,
        structured_output=False,
    )
    async def board_decisions(
        query: Annotated[str, Field(description="Words to find; empty for the newest")] = "",
        area: Annotated[str, Field(description="Only decisions that concern this session")] = "",
        since: Annotated[str, Field(description="Decided on or after this date, YYYY-MM-DD")] = "",
        include_old: Annotated[bool, Field(description="Also superseded and revoked ones")] = False,
    ) -> str:
        return await store.run(board.decisions, query, area, since, include_old)

    @server.tool(
        description=(
            "Record a decision under a short key, with the date it was made and the doc that records it. Recording "
            "a key again replaces it; `supersedes` marks an older decision superseded."
        ),
        annotations=WRITE,
        structured_output=False,
    )
    async def board_record_decision(
        session: SessionArg,
        key: Annotated[str, Field(description="A short name, such as security-contact")],
        title: Annotated[str, Field(description="One line")],
        decision: Annotated[str, Field(description="What was decided, in a few sentences")],
        decided_on: Annotated[str, Field(description="YYYY-MM-DD")],
        areas: Annotated[list[str] | None, Field(description="The sessions it concerns")] = None,
        home: Annotated[str, Field(description="Where it is recorded: docs/design/porc/shining.md 4 in the node's tree, knowledge/apps/apps-plan.md 9 in the knowledge base")] = "",
        decided_by: Annotated[str, Field(description="Who decided: user unless otherwise")] = "user",
        supersedes: Annotated[str, Field(description="The key of a decision this one replaces")] = "",
    ) -> str:
        return await store.run(
            board.record_decision, session, key, title, decision, decided_on, areas, home, decided_by, supersedes, client=_client()
        )

    @server.tool(
        description="An overview: for each session, how many parts wait for it and how many of its messages others have open.",
        annotations=READ,
        structured_output=False,
    )
    async def board_overview() -> str:
        return await store.run(board.overview)

    @server.tool(
        description=(
            "Write your session's handoff note into its log (claude/working-agreement.md, \"Handoff and session log\"). "
            "`heading` is the line after `### `; without a date the board puts `<date> · <session> · ` first. `body` is "
            "the note's lines (Done, Needs, Versions bumped, Files, Touched outside my area, Tests, Docs, Open). "
            "With `entry`, your earlier entry is written again, or `append` adds to it; the earlier text is kept. "
            "The answer names any line of the form the note lacks."
        ),
        annotations=WRITE,
        structured_output=False,
    )
    async def log_write(
        session: SessionArg,
        heading: Annotated[str, Field(description="One line, such as 'built on 0.2.6-b0c8c6c9: what was done'")] = "",
        body: Annotated[str, Field(description="The note's lines, Markdown")] = "",
        entry: Annotated[int | None, Field(description="Your entry to write again or append to")] = None,
        append: Annotated[bool, Field(description="Add body to the end of the entry instead of replacing it")] = False,
    ) -> str:
        return await store.run(logs.write, session, heading, body, entry, append, client=_client())

    @server.tool(
        description=(
            "Read the release history: without `version` the releases, newest first; with it one release's row in "
            "full (0.2.6 is enough for 0.2.6-a0cc94a0)."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def release_read(
        version: Annotated[str, Field(description="Such as 0.3.0 or 0.2.6-a0cc94a0; empty for the list")] = "",
    ) -> str:
        return await store.run(releases.read, version)

    @server.tool(
        description=(
            "COM's release step (claude/working-agreement.md, Versioning): write a release's row. A new version goes "
            "on top; of an existing row only the cells given change, `append` adds to them, and the old row is kept. "
            "`rename` gives the planned row its built label (0.3.0 to 0.3.0-1a2b3c4d). A cell is one line: a line "
            "break becomes <br>, and a | is escaped."
        ),
        annotations=WRITE,
        structured_output=False,
    )
    async def release_write(
        session: SessionArg,
        version: Annotated[str, Field(description="The row, such as 0.3.0")],
        date: Annotated[str | None, Field(description="The Date cell, such as 2026-12-29 (built …), or planned")] = None,
        kind: Annotated[str | None, Field(description="The Kind cell: release, MINOR or PATCH, the network")] = None,
        contents: Annotated[str | None, Field(description="The Contents cell: by session, with IDs")] = None,
        needs: Annotated[str | None, Field(description="The Needs cell: new genesis, every node at once, or nothing")] = None,
        sha256: Annotated[str | None, Field(description="The binary's SHA-256")] = None,
        append: Annotated[bool, Field(description="Add to the cells given instead of replacing them")] = False,
        rename: Annotated[str, Field(description="The row's new version, such as 0.3.0-1a2b3c4d")] = "",
    ) -> str:
        return await store.run(releases.write, session, version, date, kind, contents, needs, sha256, append, rename,
                               client=_client())

    @server.tool(
        description=(
            "The release step's draft: the sessions' handoff notes since the last release (or `since`), gathered: the "
            "strongest Needs and the part it points to, the versions bumped, the touches outside an area, the "
            "sessions without a note, and a first draft of the row's contents. Private logs are left out."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def release_draft(
        since: Annotated[str, Field(description="From this day, YYYY-MM-DD; empty for the last release's day")] = "",
        until: Annotated[str, Field(description="To this day; empty for today")] = "",
    ) -> str:
        return await store.run(releases.draft, since, until)

    @server.tool(
        description=(
            "Put a delivery to the shared tree on the board: the text that `scripts/tree.py push` printed, as it is "
            "(several deliveries in one text are fine; a long text from the file that it names). The answer names the "
            "areas it touches, whose sessions see it in their briefs, "
            "files that others changed lately too, and deliveries that are not on the board yet: any session may put "
            "those here."
        ),
        annotations=WRITE,
        structured_output=False,
    )
    async def tree_deliver(
        session: SessionArg,
        text: Annotated[str, Field(description="The delivery's text, from its `#25 DAO 2026-…` line on")],
    ) -> str:
        return await store.run(tree.deliver, session, text, client=_client())

    @server.tool(
        description=(
            "The shared tree's deliveries, newest first: who changed what, when, and the build ID it made. `path` gives "
            "those that changed a file, a folder or a file name anywhere; `since` a delivery's number or a day; "
            "`number` one delivery with all its files. The contents and their history are on GitHub: git log, git show."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def tree_log(
        since: Annotated[str, Field(description="After this delivery (18), or from this day (YYYY-MM-DD)")] = "",
        session: Annotated[str, Field(description="Only this session's deliveries")] = "",
        path: Annotated[str, Field(description="Such as docs/README.md, core/vm or evm.go")] = "",
        number: Annotated[int | None, Field(description="One delivery, in full")] = None,
        limit: Annotated[int, Field(description="At most this many, 1 to 100")] = 20,
    ) -> str:
        return await store.run(tree.log, since, session, path, number, limit)

    @server.tool(
        description=(
            "Read log entries in full, as Markdown: a session's newest (`last`, 1 to 10), or the entries named. "
            "A log that the owner has set private is read only by its own session."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def log_read(
        session: Annotated[str, Field(description="Whose log; with entries, your own session")] = "",
        entries: Annotated[list[int] | None, Field(description="Entry numbers, such as [1203]; at most 10")] = None,
        last: Annotated[int, Field(description="Without entries: this many of the newest, 1 to 10")] = 1,
    ) -> str:
        return await store.run(logs.read, session, entries, last)

    @server.tool(
        description=(
            "Search the sessions' logs by words, or list a log's entries (headings, newest first), by session and "
            "date. `lines` adds handoff lines to each, such as [\"Needs\", \"Open\"] for a release step."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def log_find(
        query: Annotated[str, Field(description="Words to find; empty to list")] = "",
        session: Annotated[str, Field(description="Only this session's log")] = "",
        since: Annotated[str, Field(description="From this date, YYYY-MM-DD")] = "",
        until: Annotated[str, Field(description="To this date, YYYY-MM-DD")] = "",
        lines: Annotated[list[str] | None, Field(description="Handoff lines to show, such as Needs or Open")] = None,
        limit: Annotated[int, Field(description="At most this many, 1 to 100")] = 20,
    ) -> str:
        return await store.run(logs.find, query, session, since, until, lines, limit)

    @server.tool(
        description=(
            "Bring your session's earlier log doc onto the board: its Markdown in `parts` (in order, each at most "
            "100 000 characters), split into entries at its `### <date> · <session> · …` headings. An import again "
            "replaces what the last one brought; `older` adds an older doc's entries below. `entries_only` for a log "
            "that is a section of a larger doc."
        ),
        annotations=WRITE,
        structured_output=False,
    )
    async def log_import(
        session: SessionArg,
        text: Annotated[str, Field(description="This part of the doc, as it is")],
        source: Annotated[str, Field(description="The doc, such as claude/geo-log.md")],
        part: Annotated[int, Field(description="This part's number, from 1")] = 1,
        parts: Annotated[int, Field(description="How many parts the doc is sent in")] = 1,
        older: Annotated[bool, Field(description="The doc's entries are older than those on the board")] = False,
        entries_only: Annotated[bool, Field(description="Take the entries alone, not the doc's text around them")] = False,
    ) -> str:
        return await store.run(logs.import_part, session, text, source, part, parts, older, entries_only, client=_client())


def register_metrics(server: MCPServer, cfg: Config) -> None:
    """The read-only tools of the monitoring host's Prometheus (docs/metrics.md)."""

    async def run(fn: Callable[..., str], *args: Any) -> str:
        try:
            return await anyio.to_thread.run_sync(lambda: fn(cfg, *args))
        except metrics.MetricsError as e:
            raise ToolError(str(e)) from e

    @server.tool(
        description=(
            "Read the monitoring host's Prometheus (read-only): a PromQL query at a moment (`at`), or over a range "
            "from `start` (to `end`, a point each `step`). The nodes' series carry a `node` label: porc_ (the host's "
            "steal and the proofs, BH-23), fhs_ (the votes, FHS-189) and go-ethereum's. Times: now, -6h, "
            "2026-11-29T10:00:00Z."
        ),
        annotations=READ,
        structured_output=False,
    )
    async def metrics_query(
        query: Annotated[str, Field(description='PromQL, such as porc_host_steal_of_busy_percent{node="SCM01"}')],
        start: Annotated[str, Field(description="A range's start, such as -24h; empty for one moment")] = "",
        end: Annotated[str, Field(description="A range's end; empty for now")] = "",
        step: Annotated[str, Field(description="A range's step, such as 5m; empty for about 120 points")] = "",
        at: Annotated[str, Field(description="The moment of a query without a range; empty for now")] = "",
    ) -> str:
        return await run(metrics.query, query, start, end, step, at)

    @server.tool(
        description="The series the monitoring host's Prometheus has, by the start of their names (such as porc_ or fhs_), and the nodes that report.",
        annotations=READ,
        structured_output=False,
    )
    async def metrics_names(
        prefix: Annotated[str, Field(description="The names' start, such as porc_; empty for all")] = "",
        limit: Annotated[int, Field(description="At most this many names, 1 to 1000")] = 200,
    ) -> str:
        return await run(metrics.names, prefix, limit)
