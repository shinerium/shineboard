# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""One search over everything on the board.

Whoever looks for a fact does not know whether a decision, a message, a log, a
task, a delivery to the tree or a release holds it. `look` goes through them all
at once; `everywhere` gives what it found as the tools' text, and the owner's
view as a page. Each kind has room of its own, so that two hundred messages do
not hide the one decision. The project's documents are in their repositories,
not here.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from . import board, db, releases, tree

# Each kind: the tool that reads one in full, and its share of a list's lines.
KINDS = {
    "decision": ("board_decisions", 0.25),
    "message": ("board_read", 0.4),
    "log": ("log_read", 0.25),
    "task": ("board_tasks", 0.15),
    "delivery": ("tree_log", 0.15),
    "release": ("release_read", 0.1),
}
NAMES = {
    "decision": ("decision", "decisions"),
    "message": ("message", "messages"),
    "log": ("log entry", "log entries"),
    "task": ("task", "tasks"),
    "delivery": ("delivery to the tree", "deliveries to the tree"),
    "release": ("release", "releases"),
}
# Its table, joined to the words' index; its date; what puts the newer first.
SOURCES = {
    "decision": ("decisions t ON t.id = CAST(search.ref AS INTEGER)", "t.decided_on", "t.id"),
    "message": ("messages t ON t.id = CAST(search.ref AS INTEGER)", "t.day", "t.id"),
    "log": ("log_entries t ON t.id = CAST(search.ref AS INTEGER)", "t.day", "t.id"),
    "task": ("tasks t ON t.id = CAST(search.ref AS INTEGER)", "substr(t.updated_at, 1, 10)", "t.id"),
    "delivery": ("tree_deliveries t ON t.number = CAST(search.ref AS INTEGER)", "substr(t.at, 1, 10)", "t.number"),
    "release": ("releases t ON t.version = search.ref", "release_day(t.line)", "t.ord"),
}
# A log entry's heading begins with its date and its session, which a hit names already.
HEAD_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?: \(\d+\))? · (?:[A-Z][A-Z0-9]{1,9} · )?")
# How the words were found, the strictest way first.
WAYS = {
    "all": "",
    "starts": "Nothing has all these words as they are; this has words that begin so.",
    "some": "Nothing has all these words; this has some of them.",
}
# What has all the words is little when it is less than this: then what has some of them
# comes after it, in half the room.
LITTLE = 5
AFTER = "This has some of the words."


@dataclass
class Hit:
    ref: str       # what the reading tool takes: #915, a decision's key, an entry's or a task's number, a version
    day: str
    who: str
    title: str
    state: str     # what is still open of it, or how it stands; empty when nothing needs a word
    snippet: str   # the words in their place, between [ and ], or the marks that were asked for


@dataclass
class Group:
    kind: str
    total: int
    hits: list[Hit]


@dataclass
class Found:
    word: str      # what to say of it: one of WAYS, or AFTER
    groups: list[Group]


def _matches(query: str) -> list[tuple[str, str]]:
    """The query as the index takes it, in each of the WAYS."""
    terms = board.terms(query)
    out = [("all", " ".join(terms)), ("starts", " ".join(t + "*" for t in terms))]
    return out + ([("some", " OR ".join(terms))] if len(terms) > 1 else [])


def _hit(conn: sqlite3.Connection, kind: str, r: sqlite3.Row) -> Hit:
    snip = board.one_line(r["snip"] or "")
    if kind == "decision":
        state = "" if r["status"] == "in-force" else r["status"] + (f" by {r['superseded_by']}" if r["superseded_by"] else "")
        return Hit(r["key"], r["decided_on"], r["decided_by"], r["title"], state, snip)
    if kind == "message":
        parts = board._parts(conn, r["id"])
        still = [p["session"] for p in parts if p["state"] in board.OPEN_STATES]
        state = f"open for {', '.join(still)}" if still else "in force" if any(p["state"] == "in-force" for p in parts) else ""
        return Hit(str(r["id"]), r["day"], f"{r['sender']} → {board._to(parts)}", r["title"], state, snip)
    if kind == "log":
        return Hit(str(r["id"]), r["day"], r["session"], HEAD_RE.sub("", r["heading"]) or r["heading"], "", snip)
    if kind == "task":
        return Hit(str(r["id"]), r["updated_at"][:10], r["area"], (f"{r['ref']} " if r["ref"] else "") + r["title"], r["status"], snip)
    if kind == "delivery":
        return Hit(str(r["number"]), r["at"][:10], tree._name(r["session"]), r["title"], "", snip)
    c = releases.cells(r["line"]) + ["", ""]
    return Hit(r["version"], board.lead(c[1], 60), "", c[2], "", snip)


def look(
    conn: sqlite3.Connection,
    query: str,
    room: dict[str, int],
    since: str = "",
    until: str = "",
    owner: bool = False,
    marks: tuple[str, str] = ("[", "]"),
) -> list[Found]:
    """What has the query's words, by kind (at most `room` of each) and by relevance: the strictest of
    the WAYS that finds anything, and when that is LITTLE, what has some of the words after it.
    Private logs are the owner's alone."""
    if not board.terms(query):
        raise board.BoardError("the query has no words to search for")
    for value in (since, until):
        if value and not board.DAY_RE.match(value):
            raise board.BoardError("since and until are dates, YYYY-MM-DD")
    conn.create_function("release_day", 1, releases.day_of, deterministic=True)

    def groups(match: str, room: dict[str, int], seen: dict[str, list[str]]) -> list[Group]:
        out = []
        for kind, most in room.items():
            table, day, newer = SOURCES[kind]
            cond, args = "search MATCH ? AND search.kind = ?", [match, kind]
            if kind == "log" and not owner:
                cond += " AND t.session NOT IN (SELECT session FROM log_streams WHERE private = 1)"
            for value, op in ((since, ">="), (until, "<=")):
                if value:
                    cond += f" AND {day} != '' AND {day} {op} ?"
                    args.append(value)
            if seen.get(kind):
                cond += f" AND search.ref NOT IN ({', '.join('?' * len(seen[kind]))})"
                args += seen[kind]
            total = conn.execute(f"SELECT count(*) FROM search JOIN {table} WHERE {cond}", args).fetchone()[0]
            if not total:
                continue
            rows = conn.execute(
                f"SELECT t.*, search.ref AS found, snippet(search, 3, ?, ?, '…', 14) AS snip FROM search JOIN {table} "
                f"WHERE {cond} ORDER BY bm25(search, 0, 0, 5.0, 1.0), {newer} DESC LIMIT ?", [*marks, *args, most]
            ).fetchall()
            seen.setdefault(kind, []).extend(r["found"] for r in rows)
            out.append(Group(kind, total, [_hit(conn, kind, r) for r in rows]))
        return out

    ways, seen = _matches(query), {}
    for n, (way, match) in enumerate(ways):
        found = groups(match, room, seen)
        if not found:
            continue
        out = [Found(WAYS[way], found)]
        if n < len(ways) - 1 and ways[-1][0] == "some" and sum(g.total for g in found) < LITTLE:
            more = groups(ways[-1][1], {k: (most + 1) // 2 for k, most in room.items()}, seen)
            out += [Found(AFTER, more)] if more else []
        return out
    return []


def named(kinds: list[str] | None) -> list[str]:
    """The kinds asked for, in the lists' order; all of them when none is named."""
    asked = {(k or "").strip().lower() for k in kinds or []} - {""}
    plural = {"deliveries": "delivery"} | {k + "s": k for k in KINDS}
    asked = {plural.get(a, a) for a in asked}
    unknown = sorted(asked - set(KINDS))
    if unknown:
        raise board.BoardError(f"no kind {', '.join(unknown)}: the kinds are {', '.join(KINDS)}")
    return [k for k in KINDS if not asked or k in asked]


def everywhere(
    conn: sqlite3.Connection, query: str, kinds: list[str] | None = None, since: str = "", until: str = "", limit: int = 20
) -> str:
    limit = max(1, min(int(limit or 20), 50))
    asked = named(kinds)
    share = 1 / sum(KINDS[k][1] for k in asked) if len(asked) < len(KINDS) else 1
    found = look(conn, query, {k: max(1, round(limit * KINDS[k][1] * share)) for k in asked}, since, until)
    if not found:
        return "Nothing on the board has any of these words" + (" in those days." if since or until else ".")
    out = []
    for f in found:
        out += ([""] if out else []) + [(f.word + " " if f.word else "") + "By relevance: "
                                        + ", ".join(board.shown(len(g.hits), g.total, *NAMES[g.kind]) for g in f.groups) + "."]
        for g in f.groups:
            out += ["", f"{NAMES[g.kind][1][0].upper()}{NAMES[g.kind][1][1:]} ({KINDS[g.kind][0]} reads one in full):"]
            for h in g.hits:
                head = {"message": "#", "delivery": "#", "log": "entry ", "task": "task "}.get(g.kind, "") + h.ref
                facts = " · ".join(x for x in (head, h.day, h.who if g.kind != "decision" else "", h.state) if x)
                out.append(f"- {facts} — {board.lead(h.title, 170)}")
                if h.snippet:
                    out.append(f"  {h.snippet}")
    return "\n".join(out)


def fill(conn: sqlite3.Connection) -> int:
    """Puts into the words' index the deliveries and the releases that came before it took them (0.7.0)."""
    n = 0
    with db.write(conn):
        for kind, table, key, index in (("delivery", "tree_deliveries", "number", tree._index),
                                        ("release", "releases", "version", releases._index)):
            have = {r["ref"] for r in conn.execute("SELECT ref FROM search WHERE kind = ?", (kind,))}
            for r in conn.execute(f"SELECT {key} AS k FROM {table} ORDER BY {key}").fetchall():
                if str(r["k"]) not in have:
                    index(conn, r["k"])
                    n += 1
    return n
