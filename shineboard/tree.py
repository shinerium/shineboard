# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""The shared tree's deliveries on the board.

The sessions build the node on one tree, the branch main of a private repository
on GitHub (until 23 December 2026 the `shine` folder on the user's computer,
which follows it now). The tree's scripts/tree.py makes every delivery to it, one
numbered commit, and prints the delivery's text: who, when, from which build to
which, a title, and the files by folder with their owners. The board keeps these
texts, so that a session's brief says what others changed in its area, and
anybody sees who changed a file last. The files' contents stay on GitHub."""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from dataclasses import dataclass, field

from . import board, db

NOBODY = "?"  # changes found in the folder that no session had recorded
USER = "USER"  # the user's own changes
MAX_TEXT = 400_000
MAX_TITLE = 400
LATELY = 7  # days within which two sessions' changes of one file are told

HEAD_RE = re.compile(
    r"^#(\d{1,6}) (\?|[A-Za-z][A-Za-z0-9]{1,9}) (\d{4}-\d\d-\d\dT\d\d:\d\dZ) (\S+) > (\S+)(?: taken #(\d{1,6}))?"
    r"(?: commit ([0-9a-f]{7,40}))?$"
)
GROUP_RE = re.compile(r'^("(?:[^"\\]|\\.)*"|\S+) ([A-Z][A-Z0-9]{1,9}|-): (.+)$')
TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[^\s;"]+|;')
COUNT_RE = re.compile(r"^\((\d+) files\)$")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
KINDS = {"M": "changed", "A": "new", "D": "removed"}


class TreeError(board.BoardError):
    pass


@dataclass
class Delivery:
    number: int
    session: str
    at: str
    before: str
    build: str
    taken: int | None
    title: str = ""
    notes: list[str] = field(default_factory=list)
    files: list[tuple[str, str, str]] = field(default_factory=list)  # (path, M A or D, owner)
    count: int = 0
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def _plain(token: str) -> str:
    return json.loads(token) if token.startswith('"') else token


def _group(line: str, d: Delivery) -> bool:
    """One line of files: `docs/ COM: M README.md; A new.md "a name.md"`."""
    m = GROUP_RE.match(line)
    if not m:
        return False
    folder, owner = _plain(m.group(1)), m.group(2)
    folder = "" if folder == "./" else folder
    for part in _parts(m.group(3)):
        if len(part) < 2 or part[0] not in KINDS:
            return False
        kind, names = part[0], part[1:]
        many = COUNT_RE.match(" ".join(names))
        if many:  # a vendored module as one line
            d.files.append((folder, kind, owner))
            d.count += int(many.group(1))
        else:
            d.files += [(folder + _plain(n), kind, owner) for n in names]
            d.count += len(names)
    return True


def _parts(text: str) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for token in TOKEN_RE.findall(text):
        if token == ";":
            out.append([])
        else:
            out[-1].append(token)
    return out


def parse(text: str) -> list[Delivery]:
    """The deliveries in a text of scripts/tree.py: each is a first line, a title,
    `!` notes and the files' lines, up to an empty line. What the script prints
    around them (where to put the text) is passed over."""
    if len(text) > MAX_TEXT:
        raise TreeError(f"the text is {len(text)} characters; at most {MAX_TEXT}")
    found: list[Delivery] = []
    d: Delivery | None = None
    for i, line in enumerate(text.splitlines(), start=1):
        line = line.rstrip()
        m = HEAD_RE.match(line)
        if m:
            d = Delivery(int(m.group(1)), m.group(2).upper(), m.group(3), m.group(4), m.group(5),
                         int(m.group(6)) if m.group(6) else None, lines=[line])
            found.append(d)
        elif d is None:
            continue
        elif not line:
            if not d.title:
                raise TreeError(f"#{d.number} has no title on line {i}")
            d = None
        elif not d.title:
            d.title = line[:MAX_TITLE]
            d.lines.append(line)
        elif line.startswith("! "):
            d.notes.append(line[2:])
            d.lines.append(line)
        elif _group(line, d):
            d.lines.append(line)
        else:
            raise TreeError(f"line {i} is not a delivery's line: {line[:120]!r}. Give the text as scripts/tree.py "
                            "printed it (tree.py show N prints it again)")
    if not found:
        raise TreeError("no delivery in the text: it begins with a line such as "
                        "`#25 DAO 2026-12-23T03:10Z 0.2.6-5bc698ea > 0.2.6-77aa01c2` (tree.py show N prints it)")
    for d in found:
        if not d.title:
            raise TreeError(f"#{d.number} has no title")
        if len({p for p, _, _ in d.files}) != len(d.files) and not any(p.endswith("/") for p, _, _ in d.files):
            raise TreeError(f"#{d.number} names a file twice")
    return found


# --- writing --------------------------------------------------------------------


def deliver(conn: sqlite3.Connection, session: str, text: str, client: str = "", now: dt.datetime | None = None) -> str:
    """Puts deliveries on the board, and answers with what the session should
    know: whose areas they touch, who else changed the same files lately, and
    the deliveries that are not on the board yet."""
    now = now or db.utcnow()
    session = board.session_name(conn, session)
    found = parse(text)
    said: list[str] = []
    with db.write(conn):
        for d in found:
            who = d.session if d.session in (NOBODY, USER) else board.session_name(conn, d.session)
            old = conn.execute("SELECT text FROM tree_deliveries WHERE number = ?", (d.number,)).fetchone()
            if old is not None:
                if old["text"] != d.text:
                    raise TreeError(f"#{d.number} is on the board already, with another text: tree_log(number={d.number})")
                said.append(f"#{d.number} is on the board already.")
                continue
            conn.execute(
                "INSERT INTO tree_deliveries(number, session, at, before, build, taken, title, notes, files, text, "
                "posted_by, posted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (d.number, who, d.at, d.before, d.build, d.taken, d.title, "\n".join(d.notes), d.count, d.text,
                 session, db.iso(now)),
            )
            conn.executemany(
                "INSERT OR IGNORE INTO tree_files(number, path, kind, owner) VALUES (?, ?, ?, ?)",
                [(d.number, p, k, o) for p, k, o in d.files],
            )
            board.audit(conn, session, client, "tree_deliver", f"#{d.number}", f"{who}: {d.count} files, {d.build}")
            said.append(_told(conn, d, who))
        gone = _missing(conn)
    if gone:
        said.append(f"Not on the board yet: {_numbers(gone)}. `python3 scripts/tree.py show N` prints a delivery's text; "
                    "any session may put it here.")
    return "\n".join(said)


def _told(conn: sqlite3.Connection, d: Delivery, who: str) -> str:
    out = [f"#{d.number} of {_name(who)} is on the board: {_many(d.count)}, the tree is {d.build}."]
    others: dict[str, list[str]] = {}
    for p, _, o in d.files:
        if o not in ("-", who):
            others.setdefault(o, []).append(p)
    if others:
        out.append("In others' areas, who see it in their briefs: "
                   + "; ".join(f"{o}: {_some(ps, 6)}" for o, ps in sorted(others.items())) + ".")
    since = (dt.datetime.fromisoformat(d.at.replace("Z", "+00:00")) - dt.timedelta(days=LATELY)).strftime("%Y-%m-%dT%H:%MZ")
    lately = conn.execute(
        "SELECT f2.path, e.session, e.number FROM tree_files f JOIN tree_files f2 ON f2.path = f.path "
        "JOIN tree_deliveries e ON e.number = f2.number "
        "WHERE f.number = ? AND e.number < ? AND e.session != ? AND e.at >= ? ORDER BY f2.path, e.number DESC",
        (d.number, d.number, who, since),
    ).fetchall()
    if lately:
        out.append(f"Changed by others too in the last {LATELY} days: {_by_path(lately, 8)}.")
    return " ".join(out)


def _name(session: str) -> str:
    return "nobody known" if session == NOBODY else "the user" if session == USER else session


def _some(paths: list[str], n: int) -> str:
    return ", ".join(paths[:n]) + (f" and {len(paths) - n} more" if len(paths) > n else "")


def _by_path(rows, n: int) -> str:
    """docs/README.md (P2P #24, GEO #19); …"""
    got: dict[str, list[str]] = {}
    for r in rows:
        got.setdefault(r["path"], []).append(f"{_name(r['session'])} #{r['number']}")
    parts = [f"{p} ({_some(who, 4)})" for p, who in list(got.items())[:n]]
    return "; ".join(parts) + (f"; and {len(got) - n} more files" if len(got) > n else "")


def _many(n: int, one: str = "file", more: str = "files") -> str:
    return f"{n} {one if n == 1 else more}"


def _numbers(ns: list[int]) -> str:
    return ", ".join(f"#{n}" for n in ns[:20]) + (f" and {len(ns) - 20} more" if len(ns) > 20 else "")


def _missing(conn: sqlite3.Connection) -> list[int]:
    have = {r["number"] for r in conn.execute("SELECT number FROM tree_deliveries")}
    return [n for n in range(max(have, default=0)) if n not in have]


# --- reading ----------------------------------------------------------------------


def newest(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tree_deliveries ORDER BY number DESC LIMIT 1").fetchone()


def commit_of(text: str) -> str:
    """The commit that a delivery's first line names, if it does."""
    m = HEAD_RE.match(text.split("\n", 1)[0])
    return (m.group(7) or "") if m else ""


def _at(at: str) -> str:
    return at.replace("T", " ").replace("Z", " UTC")


def _line(r: sqlite3.Row) -> str:
    return (f"#{r['number']} · {_at(r['at'])} · {_name(r['session'])} · {r['build']} · {_many(r['files'])} · "
            f"{board.lead(r['title'], 160)}")


def log(
    conn: sqlite3.Connection,
    since: str = "",
    session: str = "",
    path: str = "",
    number: int | None = None,
    limit: int = 20,
) -> str:
    """The deliveries, newest first; one in full; or those that changed a file or a folder."""
    if number is not None:
        r = conn.execute("SELECT * FROM tree_deliveries WHERE number = ?", (number,)).fetchone()
        if r is None:
            top = newest(conn)
            raise TreeError(f"no delivery #{number} on the board" + (f"; the newest is #{top['number']}" if top else ""))
        by = "" if r["posted_by"] == r["session"] else f" by {r['posted_by']}"
        return r["text"] + f"\n({_many(r['files'])}; put on the board{by} {_at(r['posted_at'][:16] + 'Z')})"
    where, args = ["1 = 1"], []
    since = since.strip().lstrip("#")
    if since:
        if DAY_RE.fullmatch(since):
            where.append("d.at >= ?")
            args.append(since)
        elif since.isdigit():
            where.append("d.number > ?")
            args.append(int(since))
        else:
            raise TreeError("since is a delivery's number, such as 18, or a day, YYYY-MM-DD")
    if session.strip():
        name = session.strip().upper()
        where.append("d.session = ?")
        args.append(name if name in (USER, NOBODY) else board.session_name(conn, name))
    path = path.strip().lstrip("/")
    if path:
        test, extra = _path_test(path)
        where.append(f"EXISTS (SELECT 1 FROM tree_files f WHERE f.number = d.number AND {test})")
        args += extra
    limit = max(1, min(int(limit), 100))
    sql = " AND ".join(where)
    total, files = conn.execute(f"SELECT count(*), total(files) FROM tree_deliveries d WHERE {sql}", args).fetchone()
    rows = conn.execute(f"SELECT * FROM tree_deliveries d WHERE {sql} ORDER BY number DESC LIMIT ?", (*args, limit)).fetchall()
    top = newest(conn)
    if top is None:
        return "No deliveries on the board yet."
    head = f"The tree is at #{top['number']}, {top['build']}."
    if not rows:
        return f"{head} No delivery on the board fits."
    out = [f"{head} {_many(total, 'delivery', 'deliveries')}" + (f", {_many(int(files))} in all" if not path else f" changed {path}")
           + (f"; the newest {len(rows)}" if total > len(rows) else "") + ":"]
    for r in rows:
        out.append("- " + _line(r))
        out += [f"  ! {n}" for n in r["notes"].split("\n") if n]
        if path:
            test, extra = _path_test(path)
            hit = conn.execute(f"SELECT path, kind FROM tree_files f WHERE number = ? AND {test} ORDER BY path",
                               (r["number"], *extra)).fetchall()
            out.append("  " + _some([f"{h['kind']} {h['path']}" for h in hit], 12))
    return "\n".join(out)


def _path_test(path: str) -> tuple[str, list[str]]:
    """A file, a folder with all in it, or a bare name anywhere in the tree."""
    like = path.rstrip("/").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    test = "(f.path = ? OR f.path LIKE ? ESCAPE '\\'"
    args = [path, like + "/%"]
    if "/" not in path:
        test += " OR f.path LIKE ? ESCAPE '\\'"
        args.append("%/" + like)
    return test + ")", args


def brief_lines(conn: sqlite3.Connection, session: str, since: str) -> list[str]:
    """For a session's brief: where the tree is, what came since the last one, and
    what others changed in the session's area."""
    top = newest(conn)
    if top is None:
        return []
    out = ["", f"The tree: #{top['number']} ({_name(top['session'])}, {_at(top['at'])}), {top['build']}."]
    came = conn.execute(
        "SELECT session, count(*) AS n, total(files) AS f FROM tree_deliveries WHERE posted_at > ? AND number > 0 "
        "GROUP BY session ORDER BY n DESC, session", (since,)
    ).fetchall()
    if came:
        out[-1] += (f" Since your last brief: {_many(sum(r['n'] for r in came), 'delivery', 'deliveries')}, {_many(int(sum(r['f'] for r in came)))} ("
                    + ", ".join(f"{_name(r['session'])} {r['n']}" for r in came) + "); tree_log() lists them.")
    mine = conn.execute(
        "SELECT f.path, d.session, d.number FROM tree_files f JOIN tree_deliveries d ON d.number = f.number "
        "WHERE d.posted_at > ? AND f.owner = ? AND d.session != ? ORDER BY d.number DESC, f.path",
        (since, session, session),
    ).fetchall()
    if mine:
        out.append(f"  Changed by others in your area: {_by_path(mine, 10)}.")
    return out


def shared(conn: sqlite3.Connection, since: str) -> list[tuple[str, list[str]]]:
    """Files that two or more sessions changed since a day: [(path, ["P2P #24", …])]."""
    rows = conn.execute(
        "SELECT f.path, d.session, d.number FROM tree_files f JOIN tree_deliveries d ON d.number = f.number "
        "WHERE d.at >= ? AND d.session != ? AND f.path IN (SELECT f2.path FROM tree_files f2 "
        "JOIN tree_deliveries d2 ON d2.number = f2.number WHERE d2.at >= ? AND d2.session != ? "
        "GROUP BY f2.path HAVING count(DISTINCT d2.session) > 1) ORDER BY f.path, d.number DESC",
        (since, NOBODY, since, NOBODY),
    ).fetchall()
    got: dict[str, list[str]] = {}
    for r in rows:
        got.setdefault(r["path"], []).append(f"{_name(r['session'])} #{r['number']}")
    return sorted(got.items(), key=lambda kv: (-len({w.rsplit(" ", 1)[0] for w in kv[1]}), kv[0]))


def draft_lines(conn: sqlite3.Connection, since: str, until: str = "") -> list[str]:
    """For the release step's draft: each session's deliveries since a day."""
    rows = conn.execute(
        "SELECT number, session, files FROM tree_deliveries WHERE number > 0 AND at >= ? AND (? = '' OR substr(at, 1, 10) <= ?) "
        "ORDER BY session, number", (since, until, until)
    ).fetchall()
    got: dict[str, list[int]] = {}
    for r in rows:
        got.setdefault(r["session"], []).append(r["number"])
    top = newest(conn)
    if top is None:
        return []
    out = ["", "## Deliveries to the tree", "", f"The tree is at #{top['number']}, {top['build']}."]
    out += [f"- {_name(s)} {len(ns)}: {_numbers(ns)}" for s, ns in got.items()] or ["- none since"]
    gone = _missing(conn)
    if gone:
        out.append(f"- not on the board: {_numbers(gone)}")
    return out
