# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""The release history on the board, and the release step's draft.

Until 22 December 2026 the history was COM's project doc claude/releases.md:
a Markdown table with one row per release, the newest on top, with text
before and after it. The board keeps each row as the line it is in the doc,
so that an import and an export give the doc back byte for byte; a row
written on the board is built from its cells. The draft gathers the
sessions' handoff notes since the last release for the release step
(claude/working-agreement.md, Versioning)."""

from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
from dataclasses import dataclass

from . import board, db, logs

STEWARD = "COM"
MAX_ROW = 200_000
MAX_IMPORT = 3_000_000
MAX_DRAFT = 120_000
VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:-[0-9a-z]+)?")
DATE_CELL_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\b")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
HEADER_RE = re.compile(r"^\|\s*Version\s*\|", re.IGNORECASE)
SEP_RE = re.compile(r"^\|\s*:?-{3,}")
DEFAULT_HEADER = "| Version | Date | Kind | Contents | Needs | Binary SHA-256 |\n| --- | --- | --- | --- | --- | --- |\n"
# The cells after Version, in the doc's order.
FIELDS = ("date", "kind", "contents", "needs", "sha256")
NEEDS_ORDER = ("new genesis", "every node at once", "nothing", "unclear", "no Needs line")


class ReleaseError(board.BoardError):
    pass


@dataclass
class Parsed:
    intro: str
    header: str
    rows: list[tuple[str, str]]  # (version, the row's line with its ending), newest first
    tail: str


def cells(line: str) -> list[str]:
    """A table row's cells, split at the pipes that no backslash escapes."""
    body = line.rstrip("\r\n").strip()
    parts = re.split(r"(?<!\\)\|", body)
    if parts and not parts[0].strip():
        parts = parts[1:]
    if parts and not parts[-1].strip() and body.endswith("|"):
        parts = parts[:-1]
    return [p.strip() for p in parts]


def day_of(line: str) -> str:
    """The day of a release's row; a planned one is after every other."""
    m = DATE_CELL_RE.match((cells(line) + ["", ""])[1])
    return m.group(1) if m else "9999-12-31"


def version_of(cell: str) -> str:
    m = VERSION_RE.search(cell.replace("`", "").replace("*", ""))
    return m.group(0) if m else ""


def parse(text: str) -> Parsed:
    """The doc's table: its head (`| Version | … |` and the `| --- |` line), its
    rows up to the first line that is not a row, and the text around it."""
    lines = text.splitlines(keepends=True)
    start = None
    fence = ""
    for i, line in enumerate(lines):
        s = line.lstrip()
        if fence:
            if s.startswith(fence):
                fence = ""
            continue
        if s.startswith("```") or s.startswith("~~~"):
            fence = s[:3]
            continue
        if HEADER_RE.match(line) and i + 1 < len(lines) and SEP_RE.match(lines[i + 1]):
            start = i
            break
    if start is None:
        raise ReleaseError("no release table: a line `| Version | … |` and its `| --- |` line")
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    j = start + 2
    while j < len(lines) and lines[j].startswith("|"):
        c = cells(lines[j])
        v = version_of(c[0]) if c else ""
        if not v:
            raise ReleaseError(f"the row on line {j + 1} has no version in its first cell: {lines[j][:80]!r}")
        if v in seen:
            raise ReleaseError(f"{v} has two rows (line {j + 1})")
        seen.add(v)
        rows.append((v, lines[j]))
        j += 1
    return Parsed("".join(lines[:start]), lines[start] + lines[start + 1], rows, "".join(lines[j:]))


def join(p: Parsed) -> str:
    return p.intro + p.header + "".join(line for _, line in p.rows) + p.tail


def _ending(text: str) -> str:
    return "\r\n" if text.endswith("\r\n") else "\n"


def _cell_text(value: str) -> str:
    """A cell is one line: a line break becomes <br>, and a | not yet escaped is."""
    text = re.sub(r"\r\n|\r|\n", "<br>", value.strip())
    return re.sub(r"(?<!\\)\|", r"\\|", text)


def _doc(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM release_doc WHERE id = 1").fetchone()


def _columns(conn: sqlite3.Connection) -> list[str]:
    doc = _doc(conn)
    return cells((doc["header"] if doc else DEFAULT_HEADER).splitlines()[0])


def _rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM releases ORDER BY ord DESC").fetchall()


def _index(conn: sqlite3.Connection, version: str) -> None:
    """The words by which the search finds a release: all of its row."""
    row = conn.execute("SELECT line FROM releases WHERE version = ?", (version,)).fetchone()
    conn.execute("DELETE FROM search WHERE kind = 'release' AND ref = ?", (version,))
    if row is not None:
        c = [v.replace("<br>", " ").replace("\\|", "|") for v in cells(row["line"])]
        conn.execute(
            "INSERT INTO search(kind, ref, title, body) VALUES ('release', ?, ?, ?)",
            (version, " ".join([version, *c[1:3]]), " ".join(c[3:])),
        )


# --- import and export ---------------------------------------------------------


def import_doc(
    conn: sqlite3.Connection,
    source: str,
    text: str,
    fewer: bool = False,
    client: str = "cli",
    now: dt.datetime | None = None,
) -> str:
    """Brings the release doc onto the board. The rows an earlier import brought
    are replaced (refused when this one has fewer, unless `fewer`); the rows
    written on the board stay above them."""
    now = now or db.utcnow()
    if len(text) > MAX_IMPORT:
        raise ReleaseError(f"{source} is {len(text)} characters; at most {MAX_IMPORT}")
    p = parse(text)
    t = db.iso(now)
    with db.write(conn):
        imported = conn.execute("SELECT count(*) FROM releases WHERE source LIKE 'import:%'").fetchone()[0]
        written = {r["version"] for r in conn.execute("SELECT version FROM releases WHERE source NOT LIKE 'import:%'")}
        clash = [v for v, _ in p.rows if v in written]
        if clash:
            raise ReleaseError(f"{', '.join(clash)}: written on the board already; the import would give it two rows")
        if len(p.rows) < imported and not fewer:
            raise ReleaseError(
                f"the board has {imported} imported releases and this doc {len(p.rows)}: an import replaces them, "
                f"so {imported - len(p.rows)} would be lost. Import the doc whole, as it stood."
            )
        conn.execute("DELETE FROM releases WHERE source LIKE 'import:%'")
        low = conn.execute("SELECT min(ord) FROM releases").fetchone()[0]
        base = (low if low is not None else 1) - len(p.rows)
        for i, (v, line) in enumerate(reversed(p.rows)):
            conn.execute(
                "INSERT INTO releases(version, ord, line, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (v, base + i, line, f"import:{source}", t, t),
            )
        conn.execute("DELETE FROM search WHERE kind = 'release'")
        for r in _rows(conn):
            _index(conn, r["version"])
        name = os.path.basename(source) or "releases.md"
        conn.execute(
            "INSERT INTO release_doc(id, intro, header, tail, source, filename, updated_at) VALUES (1, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET intro = excluded.intro, header = excluded.header, tail = excluded.tail, "
            "source = excluded.source, filename = excluded.filename, updated_at = excluded.updated_at",
            (p.intro, p.header, p.tail, source, name, t),
        )
        board.audit(conn, "owner" if client == "cli" else STEWARD, client, "release_import", source,
                    f"{len(p.rows)} releases")
    newest = p.rows[0][0] if p.rows else "none"
    return f"{len(p.rows)} releases imported from {source}; the newest row is {newest}."


def export(conn: sqlite3.Connection) -> tuple[str, str]:
    """The release doc as one Markdown file: its opening, the table with the
    newest row on top, and its closing text."""
    doc = _doc(conn)
    rows = _rows(conn)
    if doc is None:
        doc = {"intro": "# Releases\n\n", "header": DEFAULT_HEADER, "tail": "", "filename": "releases.md"}
    text = doc["intro"] + doc["header"] + "".join(r["line"] for r in rows) + doc["tail"]
    return doc["filename"] or "releases.md", text


# --- reading and writing ---------------------------------------------------------


def _find(conn: sqlite3.Connection, version: str) -> sqlite3.Row:
    version = version.strip()
    row = conn.execute("SELECT * FROM releases WHERE version = ?", (version,)).fetchone()
    if row is not None:
        return row
    like = conn.execute(
        "SELECT * FROM releases WHERE version LIKE ? ESCAPE '\\' ORDER BY ord DESC",
        (version.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "-%",),
    ).fetchall()
    if len(like) == 1:
        return like[0]
    if like:
        raise ReleaseError(f"{version} names {len(like)} rows: " + ", ".join(r["version"] for r in like))
    raise ReleaseError(f"no release {version} on the board (release_read() lists them)")


def read(conn: sqlite3.Connection, version: str = "") -> str:
    rows = _rows(conn)
    if not version.strip():
        if not rows:
            return "No releases on the board yet."
        out = ["Releases, the newest first (release_read(version) gives a row in full):"]
        for r in rows:
            c = cells(r["line"]) + ["", "", ""]
            out.append(f"- {r['version']} · {board.lead(c[1], 60)} · {board.lead(c[2], 160)} "
                       f"({len(r['line'])} characters)")
        return "\n".join(out)
    row = _find(conn, version)
    names = _columns(conn)
    c = cells(row["line"])
    out = [f"## {row['version']}", ""]
    for i, value in enumerate(c[1:], start=1):
        name = names[i] if i < len(names) else f"Column {i + 1}"
        out += [f"**{name}:** {value}", ""]
    changed = conn.execute("SELECT count(*) FROM release_history WHERE version = ?", (row["version"],)).fetchone()[0]
    source = "imported from " + row["source"][7:] if row["source"].startswith("import:") else "written on the board"
    out.append(f"({source}; updated {row['updated_at']}" + (f"; written again {changed} times" if changed else "") + ")")
    return "\n".join(out)


def write(
    conn: sqlite3.Connection,
    session: str,
    version: str,
    date: str | None = None,
    kind: str | None = None,
    contents: str | None = None,
    needs: str | None = None,
    sha256: str | None = None,
    append: bool = False,
    rename: str = "",
    client: str = "",
    now: dt.datetime | None = None,
) -> str:
    """COM's release step: a new release's row on top, or cells of a row
    changed (`append` adds to them). The row's earlier line is kept."""
    now = now or db.utcnow()
    session = board.session_name(conn, session)
    if session != STEWARD:
        raise ReleaseError("the release history is COM's (claude/working-agreement.md, Versioning): "
                           "post on the board what a release should say")
    version = (version or "").strip()
    rename = (rename or "").strip()
    for v in (version, rename):
        if v and not VERSION_RE.fullmatch(v):
            raise ReleaseError(f"{v!r}: a version reads 0.3.0, or 0.2.6-a0cc94a0 with its build")
    if not version:
        raise ReleaseError("name the release: version, such as 0.3.0")
    given = {f: v for f, v in zip(FIELDS, (date, kind, contents, needs, sha256)) if v is not None and v.strip()}
    if not given and not rename:
        raise ReleaseError("give a cell to write (date, kind, contents, needs, sha256) or rename")
    t = db.iso(now)
    with db.write(conn):
        if _doc(conn) is None:
            conn.execute(
                "INSERT INTO release_doc(id, intro, header, tail, source, filename, updated_at) "
                "VALUES (1, '# Releases\n\n', ?, '', '', 'releases.md', ?)",
                (DEFAULT_HEADER, t),
            )
        names = _columns(conn)
        n = len(names)
        row = conn.execute("SELECT * FROM releases WHERE version = ?", (version,)).fetchone()
        if row is None:
            if append:
                raise ReleaseError(f"no row {version} to add to: write its cells first")
            if rename:
                raise ReleaseError(f"no row {version} to rename")
            current = [version] + [""] * (n - 1)
            ending = _ending(_doc(conn)["header"])
        else:
            current = (cells(row["line"]) + [""] * n)[: max(n, len(cells(row["line"])))]
            ending = _ending(row["line"]) if row["line"].endswith("\n") else "\n"
        for field, value in given.items():
            i = FIELDS.index(field) + 1
            if i >= n:
                raise ReleaseError(f"the table has no column for {field}")
            text = _cell_text(value)
            current[i] = f"{current[i]} {text}" if append and current[i] else text
        if rename:
            if conn.execute("SELECT 1 FROM releases WHERE version = ?", (rename,)).fetchone():
                raise ReleaseError(f"{rename} has a row already")
            current[0] = rename
        line = "| " + " | ".join(current) + " |" + ending
        if len(line) > MAX_ROW:
            raise ReleaseError(f"the row would be {len(line)} characters; at most {MAX_ROW}: name a doc for the details")
        if row is None:
            top = conn.execute("SELECT max(ord) FROM releases").fetchone()[0]
            conn.execute(
                "INSERT INTO releases(version, ord, line, source, created_at, updated_at) VALUES (?, ?, ?, 'mcp', ?, ?)",
                (version, (top or 0) + 1, line, t, t),
            )
            what = "written, on top"
        else:
            conn.execute(
                "INSERT INTO release_history(version, line, replaced_at, replaced_by) VALUES (?, ?, ?, ?)",
                (row["version"], row["line"], t, client),
            )
            conn.execute("UPDATE releases SET version = ?, line = ?, updated_at = ? WHERE version = ?",
                         (rename or version, line, t, version))
            if rename:
                conn.execute("UPDATE release_history SET version = ? WHERE version = ?", (rename, version))
            what = ("added to" if append else "written again") + (f", now {rename}" if rename else "")
        for v in {version, rename or version}:
            _index(conn, v)
        board.audit(conn, session, client, "release_write", rename or version, ", ".join(sorted(given)) or "rename")
    return f"Release {version}: {what} ({', '.join(sorted(given)) or 'its name'}; the row is {len(line)} characters)."


# --- the draft --------------------------------------------------------------------


def needs_kind(needs: str) -> str:
    """What a note's Needs line asks of the release, by its first clause."""
    if not needs.strip():
        return "no Needs line"
    first = re.split(r"[;(.]|\s[-–—]\s", needs.strip().lower(), maxsplit=1)[0].strip()
    first = re.sub(r"^[*_`\s]+", "", first)
    if re.search(r"\b(a )?new genesis\b|\bnext genesis\b|\breset\b", first):
        return "new genesis"
    if "every node" in first or "all nodes" in first:
        return "every node at once"
    if re.match(r"(nothing|none|no\b)", first):
        return "nothing"
    return "unclear"


def _none(text: str) -> bool:
    first = re.split(r"[;(.]", text.strip().lower(), maxsplit=1)[0].strip()
    first = re.sub(r"^[*_`\s]+", "", first)
    return not first or bool(re.match(r"(none|nothing|no\b)", first))


def _after_session(heading: str, session: str) -> str:
    marker = f" · {session} · "
    return heading.split(marker, 1)[1] if marker in heading else heading


def draft(conn: sqlite3.Connection, since: str = "", until: str = "") -> str:
    """The sessions' handoff notes since the last release, gathered for the
    release step: the Needs and the part they point to, the versions bumped,
    the touches outside an area, the sessions without a note, and a first
    draft of the row's contents. Private logs (SEC's) are left out."""
    rows = _rows(conn)
    last = planned = None
    for r in rows:
        c = cells(r["line"]) + [""]
        m = DATE_CELL_RE.match(c[1])
        if m and last is None:
            last = (r["version"], m.group(1))
        if not m and "planned" in c[1].lower() and planned is None:
            planned = r["version"]
    for name, value in (("since", since), ("until", until)):
        if value and not DAY_RE.fullmatch(value):
            raise ReleaseError(f"{name} is a day, YYYY-MM-DD")
    if not since:
        if last is None:
            raise ReleaseError("no release with a date on the board: give since=YYYY-MM-DD")
        since = last[1]
    private = {r["session"] for r in conn.execute("SELECT session FROM log_streams WHERE private = 1")}
    entries = conn.execute(
        "SELECT * FROM log_entries WHERE day >= ? AND (? = '' OR day <= ?) ORDER BY session, ord DESC",
        (since, until, until),
    ).fetchall()
    by: dict[str, list[sqlite3.Row]] = {}
    for e in entries:
        if e["session"] not in private:
            by.setdefault(e["session"], []).append(e)
    sessions = [r["name"] for r in conn.execute("SELECT name FROM sessions ORDER BY name")]
    with_log = {r["session"] for r in conn.execute("SELECT DISTINCT session FROM log_entries")}

    kinds: dict[str, list[str]] = {k: [] for k in NEEDS_ORDER}
    bumped: list[str] = []
    touched: list[str] = []
    contents: list[str] = []
    for session in sorted(by):
        heads = []
        for e in by[session]:
            label = f"{session} {e['day']}"
            needs = logs.handoff_line(e["body"], "Needs")
            kind = needs_kind(needs)
            kinds[kind].append(label if kind in ("nothing",) else f"{label}: {board.lead(needs or e['heading'], 200)}")
            v = logs.handoff_line(e["body"], "Versions bumped")
            if v and not _none(v):
                bumped.append(f"- {label}: {board.lead(v, 300)}")
            tch = logs.handoff_line(e["body"], "Touched outside my area")
            if tch and not _none(tch):
                touched.append(f"- {label}: {board.lead(tch, 300)}")
            heads.append(f"{board.lead(_after_session(e['heading'], session), 240)} ({e['day']})")
        contents.append(f"**{session}:** " + "; ".join(heads) + ".")

    strongest = next((k for k in NEEDS_ORDER[:3] if kinds[k]), "nothing")
    part = "MINOR" if strongest in ("new genesis", "every node at once") else "PATCH"
    span = f"{since} to {until}" if until else f"{since} on"
    out = [
        "# The release step's draft",
        "",
        f"The sessions' notes of {span}"
        + (f" (the last release, {last[0]}, is of {last[1]})" if last else "")
        + (f"; the planned row is {planned}" if planned else "")
        + f". {len(entries) - sum(1 for e in entries if e['session'] in private)} notes from {len(by)} sessions.",
        "",
        "## Needs",
        "",
        f"- The strongest: **{strongest}**, so before 1.0.0 a **{part}** "
        "(docs/reference/versioning.md, section 2); a bump that old peers cannot read makes it a MINOR too.",
    ]
    for k in NEEDS_ORDER:
        if not kinds[k]:
            continue
        if k == "nothing":
            out.append(f"- nothing: {', '.join(kinds[k])}")
        else:
            out.append(f"- {k}:")
            out += [f"  - {x}" for x in kinds[k]]
    out += ["", "## Versions bumped", ""] + (bumped or ["- none"])
    out += ["", "## Touched outside an area", ""] + (touched or ["- none"])
    quiet = [s for s in sessions if s not in by and s not in private]
    if quiet:
        no_log = [s for s in quiet if s not in with_log]
        out += ["", f"## No note since {since}", "",
                "- " + ", ".join(quiet) + (f" (no log on the board yet: {', '.join(no_log)})" if no_log else "")]
    if private:
        out += ["", f"Left out, private: {', '.join(sorted(private))}'s log; its needs come on the board."]
    from . import tree  # it builds on the board, as this module does

    out += tree.draft_lines(conn, since, until)
    out += ["", "## Contents, a first draft of the row's cell", ""] + contents
    text = "\n".join(out) + "\n"
    if len(text) > MAX_DRAFT:
        text = text[:MAX_DRAFT].rsplit("\n", 1)[0] + "\n\n(cut here: give since and until for a shorter span)\n"
    return text


def brief_line(conn: sqlite3.Connection) -> str:
    """One line for the brief: the last release and the planned one."""
    last = planned = None
    for r in _rows(conn):
        c = cells(r["line"]) + [""]
        m = DATE_CELL_RE.match(c[1])
        if m and last is None:
            last = f"{r['version']} ({m.group(1)})"
        elif not m and "planned" in c[1].lower() and planned is None:
            planned = r["version"]
        if last and planned:
            break
    if not last and not planned:
        return ""
    parts = ([f"the last {last}"] if last else []) + ([f"{planned} planned"] if planned else [])
    return "Releases: " + "; ".join(parts) + ". release_read(version) for a row."
