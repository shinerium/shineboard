# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""The sessions' logs: their handoff notes, one log for each session.

A session ends every block of work with a handoff note at the top of its log
(claude/working-agreement.md, "Handoff and session log"). The notes were kept in
Markdown project docs, which grew past what the sessions' tools read and write
in one go; here each note is an entry of its own. A session writes one with
log_write, reads the newest at its start (its brief shows the newest's Open
line), finds older ones with log_find and reads them with log_read. The
Markdown export gives the log as the doc was: its opening, the entries newest
first, and what followed them, byte for byte for what an import brought.

Nothing is deleted: an entry that is written again keeps its earlier text in
log_history. A log set private is left out of others' searches.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from dataclasses import dataclass, field

from . import board, db

MAX_HEADING = 600
MAX_BODY = 60_000          # a note written with log_write
MAX_IMPORT_ENTRY = 400_000  # an entry an import brings, as it was written
MAX_PART = 100_000          # one part of log_import
MAX_IMPORT = 3_000_000      # a whole doc
MAX_READ = 120_000          # what one log_read gives

# An entry's heading: "### <date>[ (n)][, evening] · <session> · …".
ENTRY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\b.* · ")
DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
TOP_RE = re.compile(r"^#{1,2} \S")
SESSION_IN_HEADING = "· {} ·"


class LogError(board.BoardError):
    """A log request the board refuses."""


# --- parsing a log doc --------------------------------------------------------


@dataclass
class Parsed:
    intro: str
    entries: list[tuple[str, str]]  # (heading, body), in the doc's order: newest first
    tail: str
    notes: list[str] = field(default_factory=list)


def _fence(stripped: str) -> str | None:
    for mark in ("```", "~~~"):
        if stripped.startswith(mark):
            return mark
    return None


def parse(text: str, heading: str = "") -> Parsed:
    """Splits a log doc into what comes before its entries, the entries, and what
    comes after them, so that joining the three gives the doc back byte for byte.

    An entry begins at a level-3 heading that matches the handoff form (a date,
    then " · "), or `heading` (a regular expression) when given; it ends where
    the next entry begins. The entries end at the first level-1 or level-2
    heading after the last of them. Lines inside fenced code blocks are text."""
    rx = re.compile(heading) if heading else ENTRY_RE
    lines = text.splitlines(keepends=True)
    kinds: list[str | None] = []
    fence: str | None = None
    for line in lines:
        s = line.rstrip("\r\n")
        st = s.lstrip()
        if fence:
            if st.startswith(fence) and not st.strip(fence[0]).strip():
                fence = None
            kinds.append("code")
            continue
        mark = _fence(st)
        if mark:
            fence = mark
            kinds.append("code")
        elif s.startswith("### ") and rx.match(s[4:]):
            kinds.append("entry")
        elif TOP_RE.match(s):
            kinds.append("top")
        else:
            kinds.append(None)
    starts = [i for i, k in enumerate(kinds) if k == "entry"]
    if not starts:
        raise LogError("no entries found: an entry is a heading `### <date> · <session> · …`")
    end = next((i for i in range(starts[-1] + 1, len(lines)) if kinds[i] == "top"), len(lines))
    entries = []
    for n, start in enumerate(starts):
        stop = starts[n + 1] if n + 1 < len(starts) else end
        head = lines[start]
        text_line = head.rstrip("\r\n")
        entries.append((text_line[4:], head[len(text_line):] + "".join(lines[start + 1:stop])))
    out = Parsed("".join(lines[: starts[0]]), entries, "".join(lines[end:]))
    inner = [lines[i].rstrip() for i in range(starts[0], end) if lines[i].startswith("### ") and kinds[i] is None]
    if inner:
        out.notes.append(f"{len(inner)} other level-3 headings stay in the entries before them, such as {inner[0][:80]!r}")
    if fence:
        out.notes.append("a fenced code block is not closed")
    return out


def join(p: Parsed) -> str:
    return p.intro + "".join("### " + h + b for h, b in p.entries) + p.tail


# --- helpers -------------------------------------------------------------------


def _day_of(heading: str) -> str:
    m = DATE_RE.match(heading)
    return m.group(1) if m else ""


def _stream(conn: sqlite3.Connection, session: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM log_streams WHERE session = ?", (session,)).fetchone()


def _ensure_stream(conn: sqlite3.Connection, session: str, t: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO log_streams(session, intro, tail, source, filename, private, updated_at) "
        "VALUES (?, ?, '', '', ?, 0, ?)",
        (session, default_intro(session), f"{session.lower()}-log.md", t),
    )


def default_intro(session: str, source: str = "", day: str = "") -> str:
    since = f" Its entries up to {day} came from `{source}`." if source else ""
    return (
        f"# {session}'s log\n\n"
        f"Handoff notes of the {session} session, newest first (`claude/working-agreement.md`, "
        f"\"Handoff and session log\"). The log is kept on ShineBoard; this file is its export.{since}\n\n"
    )


def _index(conn: sqlite3.Connection, eid: int, session: str, heading: str, body: str) -> None:
    conn.execute("DELETE FROM search WHERE kind = 'log' AND ref = ?", (str(eid),))
    conn.execute(
        "INSERT INTO search(kind, ref, title, body) VALUES ('log', ?, ?, ?)",
        (str(eid), heading, f"{session} {body}"),
    )


def _line_rx(name: str) -> re.Pattern:
    # Also with a word in parentheses before the colon: `- Done (on the user's word of today):`.
    names = "(?:" + "|".join(re.escape(n) for n in (FORMER.get(name, name), name)) + ")"
    return re.compile(r"^- (?:\*\*)?" + names + r"(?:\*\*)?(?:\s*\([^)]*\))?:(?:\*\*)?\s*(.*)$", re.IGNORECASE)


def missing_lines(body: str) -> list[str]:
    """The lines of the handoff form (LINE_NAMES) that a note lacks."""
    lines = body.splitlines()
    return [n for n in LINE_NAMES if not any(_line_rx(n).match(line) for line in lines)]


def form_note(body: str) -> str:
    """A word on a note that lacks lines of the handoff form; empty when whole."""
    gone = missing_lines(body)
    if not gone:
        return ""
    note = (f" The handoff form lacks: {', '.join(gone)} "
            "(claude/working-agreement.md, \"Handoff and session log\"); write the entry again or append them.")
    if "Needs" in gone:
        note += " A missing Needs line is a missing release decision."
    return note


def handoff_line(body: str, name: str) -> str:
    """The text of a handoff line, such as Open or Needs, with its sub-bullets."""
    rx = _line_rx(name)
    lines = body.splitlines()
    for i, line in enumerate(lines):
        m = rx.match(line)
        if not m:
            continue
        parts = [m.group(1)] if m.group(1) else []
        for more in lines[i + 1:]:
            if not more.strip() or more.startswith("- ") or more.startswith("#"):
                break
            parts.append(more.strip().lstrip("- ").strip())
        return board.one_line(" ".join(parts))
    return ""


def _private(conn: sqlite3.Connection, session: str) -> bool:
    row = _stream(conn, session)
    return bool(row and row["private"])


# --- writing -------------------------------------------------------------------


def write(
    conn: sqlite3.Connection,
    session: str,
    heading: str = "",
    body: str = "",
    entry: int | None = None,
    append: bool = False,
    client: str = "",
    now: dt.datetime | None = None,
) -> str:
    now = now or db.utcnow()
    session = board.session_name(conn, session)
    heading = board.one_line(heading)
    body = (body or "").strip("\n")
    if len(heading) > MAX_HEADING:
        raise LogError(f"the heading is one line of at most {MAX_HEADING} characters")
    if len(body) > MAX_BODY:
        raise LogError(f"the body is {len(body)} characters; at most {MAX_BODY}: put the details in a doc and name it")
    t = db.iso(now)
    with db.write(conn):
        if entry is not None:
            row = conn.execute("SELECT * FROM log_entries WHERE id = ?", (entry,)).fetchone()
            if row is None:
                raise LogError(f"no log entry {entry}")
            if row["session"] != session:
                raise LogError(f"entry {entry} is {row['session']}'s: a session writes its own log")
            if heading and not DATE_RE.match(heading):  # as in a new entry: the date and the session stay the entry's own
                lead, mark, _ = row["heading"].partition(SESSION_IN_HEADING.format(session) + " ")
                heading = lead + mark + _bare(heading, session) if mark else heading
            if append:
                if not body:
                    raise LogError("give the text to append in body")
                new_heading = heading or row["heading"]
                old = row["body"].rstrip("\r\n")
                new_body = old + "\n" + body + "\n\n"
            else:
                if not heading and not body:
                    raise LogError("give the new heading, the new body, or both")
                new_heading = heading or row["heading"]
                new_body = ("\n" + body + "\n\n") if body else row["body"]
            if heading:
                _check_heading(new_heading, session)
            conn.execute(
                "INSERT INTO log_history(entry_id, heading, body, replaced_at, replaced_by) VALUES (?, ?, ?, ?, ?)",
                (row["id"], row["heading"], row["body"], t, client),
            )
            conn.execute(
                "UPDATE log_entries SET heading = ?, body = ?, day = ?, updated_at = ? WHERE id = ?",
                (new_heading, new_body, _day_of(new_heading) or row["day"], t, row["id"]),
            )
            _index(conn, row["id"], session, new_heading, new_body)
            board.audit(conn, session, client, "log_append" if append else "log_edit", f"entry {row['id']}", new_heading)
            return (f"{session}'s log: entry {row['id']} " + ("appended to" if append else "written again")
                    + f": {board.lead(new_heading, 120)}." + form_note(new_body))
        if not heading or not body:
            raise LogError("a new entry needs a heading and a body")
        heading = _full_heading(conn, session, heading, now)
        _ensure_stream(conn, session, t)
        top = conn.execute("SELECT max(ord) FROM log_entries WHERE session = ?", (session,)).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO log_entries(session, ord, day, heading, body, source, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'mcp', ?, ?)",
            (session, (top or 0) + 1, _day_of(heading), heading, "\n" + body + "\n\n", t, t),
        )
        eid = cur.lastrowid
        _index(conn, eid, session, heading, body)
        conn.execute("UPDATE log_streams SET updated_at = ? WHERE session = ?", (t, session))
        board.audit(conn, session, client, "log_write", f"entry {eid}", heading)
    return f"{session}'s log: entry {eid} written ({len(body)} characters): {board.lead(heading, 140)}." + form_note(body)


def _check_heading(heading: str, session: str) -> None:
    if not DATE_RE.match(heading) or SESSION_IN_HEADING.format(session) not in heading:
        raise LogError(f"a heading reads `<YYYY-MM-DD> · {session} · built on <release>-<build>: …`; "
                       "or give it without the date and the board puts the date and the session first")


def _full_heading(conn: sqlite3.Connection, session: str, heading: str, now: dt.datetime) -> str:
    if DATE_RE.match(heading):
        _check_heading(heading, session)
        return heading
    day = board.board_day(conn, now)
    same = conn.execute("SELECT count(*) FROM log_entries WHERE session = ? AND day = ?", (session, day)).fetchone()[0]
    mark = f" ({same + 1})" if same else ""
    return f"{day}{mark} · {session} · {_bare(heading, session)}"


def _bare(heading: str, session: str) -> str:
    """A heading without the session before it."""
    for lead_in in (f"· {session} · ", f"{session} · "):
        heading = heading.removeprefix(lead_in)
    return heading


# --- importing a log doc -----------------------------------------------------------


def import_docs(
    conn: sqlite3.Connection,
    session: str,
    docs: list[tuple[str, str]],
    entries_only: bool = False,
    older: bool = False,
    heading: str = "",
    client: str = "cli",
    now: dt.datetime | None = None,
    fewer: bool = False,
) -> tuple[str, list[str]]:
    """Brings log docs onto the board: `docs` are (source, text), the oldest
    doc first. Without `older` the entries an earlier import brought are
    replaced, and the entries written on the board stay above them; with it the
    docs' entries go below every entry the log has. The stream takes the newest
    doc's opening and closing text, unless `entries_only` (a log that is a
    section of a larger doc): then it keeps a short opening of its own.
    An import that would bring fewer entries than the earlier import's is
    refused unless `fewer` (the owner's command line): a doc cut down to a
    pointer, with a few new notes under it, would otherwise drop the rest."""
    now = now or db.utcnow()
    session = board.session_name(conn, session)
    if not docs:
        raise LogError("no doc to import")
    parsed = []
    notes: list[str] = []
    for source, text in docs:
        if len(text) > MAX_IMPORT:
            raise LogError(f"{source} is {len(text)} characters; at most {MAX_IMPORT}")
        p = parse(text, heading)
        for h, b in p.entries:
            if len(b) > MAX_IMPORT_ENTRY:
                raise LogError(f"an entry of {source} is {len(b)} characters; at most {MAX_IMPORT_ENTRY}: {h[:80]}")
        notes += [f"{source}: {n}" for n in p.notes]
        parsed.append((source, p))
    t = db.iso(now)
    day = board.board_day(conn, now)
    # Oldest first: each doc's entries are newest first, and the docs come oldest first.
    flat = [(source, h, b) for source, p in parsed for (h, b) in reversed(p.entries)]
    with db.write(conn):
        _ensure_stream(conn, session, t)
        if not older:
            gone = conn.execute(
                "SELECT id FROM log_entries WHERE session = ? AND source LIKE 'import:%'", (session,)
            ).fetchall()
            if len(flat) < len(gone) and not fewer:
                raise LogError(
                    f"{session}'s log has {len(gone)} imported entries and this import has {len(flat)}: "
                    f"an import replaces them, so {len(gone) - len(flat)} would be lost. Write new notes "
                    "with log_write; import a doc again only whole, as it stood; a doc of entries older "
                    "than the log's goes in with older=True."
                )
            for r in gone:
                conn.execute("DELETE FROM search WHERE kind = 'log' AND ref = ?", (str(r["id"]),))
                conn.execute("DELETE FROM log_history WHERE entry_id = ?", (r["id"],))
                conn.execute("DELETE FROM log_entries WHERE id = ?", (r["id"],))
        low = conn.execute("SELECT min(ord) FROM log_entries WHERE session = ?", (session,)).fetchone()[0]
        base = (low if low is not None else 1) - len(flat)
        for i, (source, h, b) in enumerate(flat):
            cur = conn.execute(
                "INSERT INTO log_entries(session, ord, day, heading, body, source, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (session, base + i, _day_of(h), h, b, f"import:{source}", t, t),
            )
            _index(conn, cur.lastrowid, session, h, b)
        newest_source, newest = parsed[-1]
        if older:
            for source, p in parsed:
                if p.tail:
                    conn.execute("UPDATE log_streams SET tail = tail || ? WHERE session = ?", (p.tail, session))
                if p.intro.strip():
                    notes.append(f"{source}: its opening ({len(p.intro)} characters) is left out; the log keeps its own")
        elif entries_only:
            conn.execute(
                "UPDATE log_streams SET intro = ?, tail = '', source = ?, filename = ?, updated_at = ? WHERE session = ?",
                (default_intro(session, newest_source, day), newest_source, f"{session.lower()}-log.md", t, session),
            )
        else:
            name = newest_source.rsplit("/", 1)[-1] or f"{session.lower()}-log.md"
            conn.execute(
                "UPDATE log_streams SET intro = ?, tail = ?, source = ?, filename = ?, updated_at = ? WHERE session = ?",
                (newest.intro, newest.tail, newest_source, name, t, session),
            )
            for source, p in parsed[:-1]:
                if p.intro.strip() or p.tail.strip():
                    notes.append(f"{source}: its opening and closing text are left out; the newest doc's are kept")
        board.audit(conn, "owner" if client == "cli" else session, client, "log_import", session,
                    f"{len(flat)} entries from " + ", ".join(s for s, _ in docs))
        total = conn.execute("SELECT count(*) FROM log_entries WHERE session = ?", (session,)).fetchone()[0]
    newest_h = newest.entries[0][0] if newest.entries else ""
    return (f"{session}'s log: {len(flat)} entries imported from " + ", ".join(s for s, _ in docs)
            + f"; {total} in all. Newest imported: {board.lead(newest_h, 120)}"), notes


def import_part(
    conn: sqlite3.Connection,
    session: str,
    text: str,
    source: str,
    part: int = 1,
    parts: int = 1,
    older: bool = False,
    entries_only: bool = False,
    client: str = "",
    now: dt.datetime | None = None,
) -> str:
    """log_import: a doc's parts in order; the doc is imported once all are in."""
    now = now or db.utcnow()
    session = board.session_name(conn, session)
    source = board.one_line(source)
    if not source or len(source) > 200:
        raise LogError("name the doc the log comes from, such as claude/geo-log.md")
    if not 1 <= parts <= 60 or not 1 <= part <= parts:
        raise LogError("part is 1 to parts, and parts 1 to 60")
    text = text or ""
    if not text or len(text) > MAX_PART:
        raise LogError(f"a part is 1 to {MAX_PART} characters of the doc, in order")
    t = db.iso(now)
    with db.write(conn):
        if part == 1:
            conn.execute("DELETE FROM log_uploads WHERE session = ?", (session,))
        else:
            first = conn.execute("SELECT parts, source FROM log_uploads WHERE session = ? AND part = 1", (session,)).fetchone()
            if first is None or first["parts"] != parts or first["source"] != source:
                raise LogError("send part 1 first, with the same source and parts")
        conn.execute(
            "INSERT OR REPLACE INTO log_uploads(session, part, parts, source, text, at) VALUES (?, ?, ?, ?, ?, ?)",
            (session, part, parts, source, text, t),
        )
        have = conn.execute("SELECT part, text FROM log_uploads WHERE session = ? ORDER BY part", (session,)).fetchall()
    if len(have) < parts:
        return f"{session}: part {part} of {parts} of {source} kept; send the rest."
    whole = "".join(r["text"] for r in have)
    try:
        summary, notes = import_docs(conn, session, [(source, whole)], entries_only=entries_only, older=older,
                                     client=client or "mcp", now=now)
    finally:
        with db.write(conn):
            conn.execute("DELETE FROM log_uploads WHERE session = ?", (session,))
    return summary + ("" if not notes else "\nNotes: " + "; ".join(notes))


def set_private(conn: sqlite3.Connection, session: str, private: bool, now: dt.datetime | None = None) -> str:
    session = board.session_name(conn, session)
    t = db.iso(now or db.utcnow())
    with db.write(conn):
        _ensure_stream(conn, session, t)
        conn.execute("UPDATE log_streams SET private = ?, updated_at = ? WHERE session = ?", (1 if private else 0, t, session))
        board.audit(conn, "owner", "cli", "log_private", session, "on" if private else "off")
    return f"{session}'s log is " + ("private: left out of other sessions' searches." if private else "open to every session.")


# --- reading -------------------------------------------------------------------------


def _entry_text(row: sqlite3.Row) -> str:
    return "### " + row["heading"] + row["body"]


def read(conn: sqlite3.Connection, session: str = "", entries: list[int] | None = None, last: int = 1) -> str:
    entries = list(entries or [])
    if entries:
        if len(entries) > 10:
            raise LogError("read at most 10 entries at a time")
        rows = []
        for eid in entries:
            row = conn.execute("SELECT * FROM log_entries WHERE id = ?", (eid,)).fetchone()
            if row is None:
                rows.append((eid, None))
                continue
            if _private(conn, row["session"]):
                reader = board.session_name(conn, session) if session else ""
                if reader != row["session"]:
                    raise LogError(f"entry {eid} is in {row['session']}'s private log, which only {row['session']} reads")
            rows.append((eid, row))
    else:
        if not session:
            raise LogError("name the session whose log to read, or the entries")
        name = board.session_name(conn, session)
        last = max(1, min(int(last or 1), 10))
        found = conn.execute("SELECT * FROM log_entries WHERE session = ? ORDER BY ord DESC LIMIT ?", (name, last)).fetchall()
        if not found:
            return f"{name}'s log has no entries on the board."
        rows = [(r["id"], r) for r in found]
    out, size = [], 0
    for eid, row in rows:
        if row is None:
            out.append(f"Entry {eid}: no such entry.")
            continue
        edits = conn.execute("SELECT count(*) FROM log_history WHERE entry_id = ?", (eid,)).fetchone()[0]
        head = f"Entry {eid} · {row['session']} · written {row['created_at'][:10]}" + (f" · rewritten {edits}×" if edits else "")
        text = _entry_text(row).rstrip()
        if size + len(text) > MAX_READ:
            out.append(f"{head}: not shown, past {MAX_READ} characters in one read; read it alone.")
            continue
        size += len(text)
        out.append(head + "\n" + text)
    return "\n\n---\n\n".join(out)


LINE_NAMES = ("Done", "Needs", "Versions bumped", "Files", "Touched outside my area", "Tests", "Docs", "Open")
# A line's former name, which the notes written until then have: "Docs refreshed" named the
# documents' copies in the claude.ai project, which went on 23 December 2026.
FORMER = {"Docs": "Docs refreshed"}


def find(
    conn: sqlite3.Connection,
    query: str = "",
    session: str = "",
    since: str = "",
    until: str = "",
    lines: list[str] | None = None,
    limit: int = 20,
) -> str:
    limit = max(1, min(int(limit or 20), 100))
    where, args = [], []
    name = ""
    if session:
        name = board.session_name(conn, session)
        where.append("e.session = ?")
        args.append(name)
    else:
        where.append("e.session NOT IN (SELECT session FROM log_streams WHERE private = 1)")
    for value, op in ((since, ">="), (until, "<=")):
        if value:
            if not board.DAY_RE.match(value):
                raise LogError("since and until are dates, YYYY-MM-DD")
            where.append(f"e.day != '' AND e.day {op} ?")
            args.append(value)
    names = []
    for ln in lines or []:
        match = next((n for n in LINE_NAMES if (ln or "").strip().lower() in (n.lower(), FORMER.get(n, n).lower())), None)
        if not match:
            raise LogError("lines are handoff lines: " + ", ".join(LINE_NAMES))
        names.append(match)
    cond = " AND ".join(where)
    source, given = f"FROM log_entries e WHERE {cond}", args
    if query:
        fts = board._fts(query)
        if not fts:
            raise LogError("the query has no words to search for")
        source = f"FROM search JOIN log_entries e ON e.id = CAST(search.ref AS INTEGER) WHERE search MATCH ? AND search.kind = 'log' AND {cond}"
        given = [fts] + args
        rows = conn.execute(
            "SELECT e.*, snippet(search, 3, '[', ']', '…', 14) AS snip FROM search "
            "JOIN log_entries e ON e.id = CAST(search.ref AS INTEGER) "
            f"WHERE search MATCH ? AND search.kind = 'log' AND {cond} ORDER BY bm25(search, 0, 0, 5.0, 1.0), e.ord DESC LIMIT ?",
            [fts] + args + [limit],
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT e.*, '' AS snip FROM log_entries e WHERE {cond} ORDER BY e.session = ? DESC, e.day DESC, e.ord DESC LIMIT ?",
            args + [name, limit],
        ).fetchall()
    if not rows:
        return "No log entries found." + (board.ELSEWHERE if query else "")
    out = []
    for r in rows:
        out.append(f"- entry {r['id']} · {r['session']} · {board.lead(r['heading'], 170)}")
        if r["snip"]:
            out.append(f"  {board.one_line(r['snip'])}")
        for n in names:
            text = handoff_line(r["body"], n)
            if text:
                out.append(f"  {n}: {board.lead(text, 400)}")
    total = conn.execute(f"SELECT count(*) {source}", given).fetchone()[0]
    return board.shown(len(rows), total, "log entry", "log entries") + (", by relevance" if query else ", newest first") + ":\n" + "\n".join(out)


def brief_lines(conn: sqlite3.Connection, session: str) -> list[str]:
    row = conn.execute(
        "SELECT count(*) AS n FROM log_entries WHERE session = ?", (session,)
    ).fetchone()
    if not row["n"]:
        return ["", f"Your log: no entries on the board yet. A block of work ends with log_write(session=\"{session}\", "
                    "heading, body); an earlier log doc comes on with log_import."]
    newest = conn.execute("SELECT * FROM log_entries WHERE session = ? ORDER BY ord DESC LIMIT 1", (session,)).fetchone()
    out = ["", f"Your log ({row['n']} entries); the newest, entry {newest['id']}: {board.lead(newest['heading'], 160)}"]
    for name in ("Needs", "Open"):
        text = handoff_line(newest["body"], name)
        if text:
            out.append(f"  {name}: {board.lead(text, 360)}")
    return out


def overview(conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """Each session's number of entries and its newest entry's date."""
    return {
        r["session"]: (r["n"], r["newest"] or "")
        for r in conn.execute("SELECT session, count(*) AS n, max(day) AS newest FROM log_entries GROUP BY session")
    }


def export(conn: sqlite3.Connection, session: str) -> tuple[str, str]:
    """The log as one Markdown file: (file name, text)."""
    session = board.session_name(conn, session)
    stream = _stream(conn, session)
    intro = stream["intro"] if stream else default_intro(session)
    tail = stream["tail"] if stream else ""
    name = (stream["filename"] if stream and stream["filename"] else f"{session.lower()}-log.md")
    rows = conn.execute("SELECT heading, body FROM log_entries WHERE session = ? ORDER BY ord DESC", (session,)).fetchall()
    return name, intro + "".join("### " + r["heading"] + r["body"] for r in rows) + tail


def streams(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT s.name AS session, coalesce(l.private, 0) AS private, coalesce(l.source, '') AS source, "
        "(SELECT count(*) FROM log_entries e WHERE e.session = s.name) AS n, "
        "(SELECT max(day) FROM log_entries e WHERE e.session = s.name) AS newest "
        "FROM sessions s LEFT JOIN log_streams l ON l.session = s.name ORDER BY s.name"
    ).fetchall()
