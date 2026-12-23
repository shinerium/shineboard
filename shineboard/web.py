# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""A read-only view of the board for the owner's browser, behind the same password.

Server-rendered HTML with one stylesheet: no scripts, nothing from elsewhere.
"""

from __future__ import annotations

import datetime as dt
import html
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, quote_plus

import anyio
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from . import auth, board, db, logs, releases, search, tree
from .config import Config

STYLE = """
:root { --bg: #ffffff; --fg: #1d2433; --muted: #5c667a; --line: #dfe3ea; --accent: #273459; --amber: #b07800;
        --open: #b3261e; --closed: #2e7d32; --code: #f3f5f8; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #11151d; --fg: #e6e9ef; --muted: #9aa3b5; --line: #2a3140; --accent: #9fb3e8; --amber: #ffb80f;
          --open: #ff8a80; --closed: #81c784; --code: #1b212c; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 980px; margin: 0 auto; padding: 16px; }
h1 { font-size: 1.4rem; margin: .4em 0; } h2 { font-size: 1.1rem; margin: 1.4em 0 .4em; }
a { color: var(--accent); }
nav { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; border-bottom: 1px solid var(--line); padding-bottom: 8px; }
nav form { margin-left: auto; display: flex; gap: 6px; }
input[type=search], input[type=password] { padding: 6px 8px; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--fg); }
button { padding: 6px 12px; border: 1px solid var(--accent); border-radius: 6px; background: var(--accent); color: var(--bg); cursor: pointer; }
button.secondary { background: transparent; color: var(--accent); }
a.button { display: inline-block; padding: 2px 10px; border: 1px solid var(--accent); border-radius: 6px; text-decoration: none; font-size: .9rem; }
table { width: 100%; border-collapse: collapse; } td, th { text-align: left; vertical-align: top; padding: 6px 8px; border-bottom: 1px solid var(--line); }
th { color: var(--muted); font-weight: 600; font-size: .85rem; }
.muted { color: var(--muted); } .error { color: var(--open); } .nowrap { white-space: nowrap; }
.state-open, .state-blocked, .state-waiting { color: var(--open); font-weight: 600; }
.state-in-force { color: var(--amber); font-weight: 600; }
.state-done, .state-noted, .state-answered, .state-no-answer { color: var(--closed); }
mark { background: transparent; color: inherit; font-weight: 700; }
code { background: var(--code); padding: 0 3px; border-radius: 3px; font-size: .92em; overflow-wrap: anywhere; }
.body p { margin: .6em 0; overflow-wrap: anywhere; }
ul.parts { padding-left: 1.2em; } label { display: block; margin: 12px 0; }
.offscreen { position: absolute; left: -10000px; top: auto; width: 1px; height: 1px; overflow: hidden; }
"""


# How many of each kind the search page shows at first; its links show all of one.
PAGE_ROOM = {"decision": 10, "message": 10, "log": 8, "task": 6, "delivery": 6, "release": 4}
ALL_ROOM = 200


class Docs:
    """Links to the project's documents, which are in repositories and not on the board (config.py, `documents`)."""

    def __init__(self, places: dict[str, str]):
        self.places = places
        ways = [re.escape(k) + (r"[\w./-]*\w\.md" if k.endswith("/") else "") for k in places]
        self.rx = re.compile(r"(?<![\w./-])(" + "|".join(ways) + r")(?![\w/-]|\.\w)") if ways else None

    def __call__(self, escaped: str) -> str:
        return self.rx.sub(self._link, escaped) if self.rx else escaped

    def _link(self, m: re.Match) -> str:
        path = m.group(1)
        if ".." in path:
            return path
        # The longest that fits: one document's own address goes before its folder's.
        key = max((k for k in self.places if path == k or (k.endswith("/") and path.startswith(k))), key=len)
        to = self.places[key]
        if "{name}" in to:
            to = to.replace("{name}", quote(path.rsplit("/", 1)[-1], safe=""))
        elif key.endswith("/"):
            to += quote(path[len(key):])
        return f"<a href='{esc(to)}' rel='noreferrer'>{path}</a>"


NO_DOCS = Docs({})


def inline(text: str, docs: Docs = NO_DOCS) -> str:
    """Escaped text with `code`, **bold**, links to #messages and to the documents it names; no other markup passes."""
    out = docs(html.escape(text or ""))
    out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", out)
    return re.sub(r"(?<![\w/&])#(\d+)\b", r"<a href='/board/m/\1'>#\1</a>", out)


def render(text: str, docs: Docs = NO_DOCS) -> str:
    """inline() in paragraphs."""
    return "".join(f"<p>{inline(p, docs).replace(chr(10), '<br>')}</p>" for p in (text or "").split("\n\n") if p.strip())


def esc(s: Any) -> str:
    return html.escape(str(s if s is not None else ""))


def states_html(parts) -> str:
    return "; ".join(f"{esc(p['session'])}: <span class='state-{esc(p['state'])}'>{esc(p['state'])}</span>" for p in parts)


class Web:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.docs = Docs(cfg.documents)

    async def _run(self, fn: Callable[..., Any], *args: Any) -> Any:
        def call() -> Any:
            with db.opened(self.cfg.database) as conn:
                return fn(conn, *args)

        return await anyio.to_thread.run_sync(call)

    async def _secret(self) -> str:
        return await self._run(lambda conn: db.get_meta(conn, "cookie_secret") or "")

    async def _authed(self, request: Request) -> bool:
        return auth.cookie_valid(await self._secret(), request.cookies.get(auth.COOKIE))

    def _frame(self, title: str, body: str, status: int = 200, words: str = "") -> Response:
        nav = (
            "<nav><a href='/board'><strong>ShineBoard</strong></a><a href='/board/tasks'>Tasks</a>"
            "<a href='/board/decisions'>Decisions</a><a href='/board/releases'>Releases</a><a href='/board/tree'>Tree</a>"
            "<a href='/board/logout'>Log out</a>"
            "<form method='get' action='/board/find'><input type='search' name='q' placeholder='Search'"
            f"{' value=' + chr(39) + esc(words) + chr(39) if words else ''}>"
            "<button type='submit'>Find</button></form></nav>"
        )
        return auth.page(title, nav + body, status)

    def routes(self) -> list[tuple[str, list[str], Callable]]:
        return [
            ("/board/style.css", ["GET"], self.style),
            ("/board/login", ["GET", "POST"], self.login),
            ("/board/logout", ["GET"], self.logout),
            ("/board", ["GET"], self.home),
            ("/board/m/{id:int}", ["GET"], self.message),
            ("/board/s/{name}", ["GET"], self.session),
            ("/board/find", ["GET"], self.find),
            ("/board/tasks", ["GET"], self.tasks),
            ("/board/decisions", ["GET"], self.decisions),
            ("/board/log/{file}", ["GET"], self.log),
            ("/board/log/{name}/{entry:int}", ["GET"], self.log_entry),
            ("/board/releases", ["GET"], self.releases),
            ("/board/releases.md", ["GET"], self.releases_md),
            ("/board/release/{version}", ["GET"], self.release),
            ("/board/tree", ["GET"], self.tree),
            ("/board/tree/{number:int}", ["GET"], self.tree_delivery),
        ]

    async def style(self, request: Request) -> Response:
        return Response(STYLE, media_type="text/css", headers={"Cache-Control": "max-age=3600", "X-Content-Type-Options": "nosniff"})

    async def login(self, request: Request) -> Response:
        nxt = request.query_params.get("next", "/board")
        if not nxt.startswith("/board"):
            nxt = "/board"
        error = ""
        status = 200
        if request.method == "POST":
            form = await request.form()
            nxt = str(form.get("next") or "/board")
            if not nxt.startswith("/board"):
                nxt = "/board"
            failure = await self._run(auth.check_login, auth.client_ip(request), str(form.get("password") or ""))
            if not failure:
                response = RedirectResponse(nxt, status_code=303)
                auth.set_cookie(response, self.cfg, await self._secret())
                return response
            error = f"<p class='error'>{esc(failure)}</p>"
            status = 429 if failure == auth.BLOCKED else 401
        body = (
            f"<h1>ShineBoard</h1>{error}<form method='post' action='/board/login'>"
            f"<input type='hidden' name='next' value='{esc(nxt)}'>"
            f"{auth.USERNAME_FIELD}"
            "<label>Password <input type='password' name='password' autocomplete='current-password' autofocus></label>"
            "<button type='submit'>Log in</button></form>"
        )
        return auth.page("Log in", body, status if error else 200)

    async def logout(self, request: Request) -> Response:
        response = RedirectResponse("/board/login", status_code=303)
        response.delete_cookie(auth.COOKIE, path="/")
        return response

    def _need_login(self, request: Request) -> Response:
        return RedirectResponse("/board/login?next=" + quote(request.url.path + ("?" + request.url.query if request.url.query else "")), status_code=303)

    def _rows(self, conn, messages) -> str:
        rows = []
        for m in messages:
            parts = board._parts(conn, m["id"])
            rows.append(
                f"<tr><td><a href='/board/m/{m['id']}'>#{m['id']}</a><br><span class='muted'>{esc(m['day'])}</span></td>"
                f"<td><a href='/board/s/{esc(m['sender'])}'>{esc(m['sender'])}</a></td>"
                f"<td><a href='/board/m/{m['id']}'>{esc(m['title'])}</a><br><span class='muted'>{states_html(parts)}</span></td></tr>"
            )
        if not rows:
            return "<p class='muted'>None.</p>"
        return "<table><tr><th>No.</th><th>From</th><th>Message and parts</th></tr>" + "".join(rows) + "</table>"

    async def home(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)

        def fn(conn):
            now = db.utcnow()
            counts = logs.overview(conn)
            sessions = []
            for s in conn.execute("SELECT * FROM sessions ORDER BY name").fetchall():
                waiting = conn.execute(
                    "SELECT count(*) FROM parts WHERE session = ? AND state IN ('open', 'blocked', 'waiting')", (s["name"],)
                ).fetchone()[0]
                sessions.append((s["name"], waiting, s["last_brief_at"] or "never", counts.get(s["name"], (0, ""))))
            recent = conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT 400").fetchall()
            active = [m for m in recent if board.is_active(m, board._parts(conn, m["id"]), now)][:80]
            return sessions, self._rows(conn, active)

        sessions, table = await self._run(fn)
        cells = "".join(
            f"<tr><td><a href='/board/s/{esc(n)}'>{esc(n)}</a></td><td class='{'state-open' if w else 'muted'}'>{w}</td>"
            f"<td class='muted'>{esc(b)}</td><td>{self._log_cell(n, count, newest)}</td></tr>"
            for n, w, b, (count, newest) in sessions
        )
        body = (
            "<h1>The board</h1><h2>Sessions</h2><table><tr><th>Session</th><th>Waiting for it</th><th>Last brief</th>"
            f"<th>Session log</th></tr>{cells}</table><h2>Active messages</h2>{table}"
        )
        return self._frame("Board", body)

    async def message(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)
        mid = request.path_params["id"]

        def fn(conn):
            m = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
            if m is None:
                return None
            parts = board._parts(conn, mid)
            replies = conn.execute("SELECT * FROM messages WHERE reply_to = ? ORDER BY id", (mid,)).fetchall()
            return m, parts, replies

        found = await self._run(fn)
        if found is None:
            return self._frame("Not found", "<h1>No such message</h1>", 404)
        m, parts, replies = found
        items = "".join(
            f"<li><strong>{esc(p['session'])}</strong>: <span class='state-{esc(p['state'])}'>{esc(p['state'])}</span>"
            f"{(' — ' + inline(p['note'], self.docs)) if p['note'] else ''} <span class='muted'>({esc(p['updated_at'][:10])})</span></li>"
            for p in parts
        )
        reply = f" · reply to <a href='/board/m/{m['reply_to']}'>#{m['reply_to']}</a>" if m["reply_to"] else ""
        rep = (
            "<h2>Replies</h2><ul>" + "".join(f"<li><a href='/board/m/{r['id']}'>#{r['id']}</a> {esc(r['sender'])} — {esc(r['title'])}</li>" for r in replies) + "</ul>"
            if replies else ""
        )
        body = (
            f"<p class='muted'>#{m['id']} · {esc(m['day'])} · <a href='/board/s/{esc(m['sender'])}'>{esc(m['sender'])}</a>"
            f" → {esc(', '.join(p['session'] for p in parts))}{reply} · {esc(m['source'])}</p>"
            f"<h1>{esc(m['title'])}</h1><div class='body'>{render(m['body'], self.docs)}</div>"
            f"<h2>Parts</h2><ul class='parts'>{items}</ul>{rep}"
        )
        return self._frame(f"#{m['id']}", body)

    async def session(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)
        name = request.path_params["name"].upper()

        def fn(conn):
            if conn.execute("SELECT 1 FROM sessions WHERE name = ?", (name,)).fetchone() is None:
                return None
            waiting = conn.execute(
                "SELECT m.* FROM parts p JOIN messages m ON m.id = p.message_id WHERE p.session = ? "
                "AND p.state IN ('open', 'blocked', 'waiting') ORDER BY m.id DESC", (name,)
            ).fetchall()
            theirs = conn.execute(
                "SELECT DISTINCT m.* FROM messages m JOIN parts p ON p.message_id = m.id WHERE m.sender = ? "
                "AND p.state IN ('open', 'blocked', 'waiting') ORDER BY m.id DESC", (name,)
            ).fetchall()
            recent = conn.execute("SELECT * FROM messages WHERE sender = ? ORDER BY id DESC LIMIT 30", (name,)).fetchall()
            counts = logs.overview(conn).get(name, (0, ""))
            return self._rows(conn, waiting), self._rows(conn, theirs), self._rows(conn, recent), counts

        found = await self._run(fn)
        if found is None:
            return self._frame("Not found", "<h1>No such session</h1>", 404)
        waiting, theirs, recent, (count, newest) = found
        body = (
            f"<h1>{esc(name)}</h1><p>{self._log_cell(name, count, newest)}</p><h2>Waiting for {esc(name)}</h2>{waiting}"
            f"<h2>{esc(name)}'s messages others have open</h2>{theirs}<h2>Sent by {esc(name)}, newest</h2>{recent}"
        )
        return self._frame(name, body)

    @staticmethod
    def _log_cell(name: str, count: int, newest: str) -> str:
        if not count:
            return "<span class='muted'>none yet</span>"
        return (
            f"<a class='button' href='/board/log/{esc(name)}.md' download>Session log</a> "
            f"<a href='/board/log/{esc(name)}' class='muted'>{count} entries · {esc(newest)}</a>"
        )

    @staticmethod
    def _markdown(filename: str, text: str, fallback: str) -> Response:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or fallback
        return Response(
            text.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{safe}"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            },
        )

    async def releases(self, request: Request) -> Response:
        """/board/releases lists the release history; its button downloads releases.md."""
        if not await self._authed(request):
            return self._need_login(request)

        def fn(conn):
            return [(r["version"], releases.cells(r["line"]) + ["", "", "", ""]) for r in releases._rows(conn)]

        rows = await self._run(fn)
        items = "".join(
            f"<tr><td><a href='/board/release/{quote(v)}'>{esc(v)}</a></td><td class='muted'>{esc(board.lead(c[1], 80))}</td><td>{esc(board.lead(c[2], 200))}</td>"
            f"<td class='muted'>{esc(board.lead(c[4], 160))}</td></tr>"
            for v, c in rows
        )
        body = (
            "<h1>Releases</h1><p><a class='button' href='/board/releases.md' download>releases.md</a> "
            f"<span class='muted'>{len(rows)} releases, the newest first</span></p>"
            + (f"<table><tr><th>Version</th><th>Date</th><th>Kind</th><th>Needs</th></tr>{items}</table>"
               if rows else "<p class='muted'>None on the board yet.</p>")
        )
        return self._frame("Releases", body)

    async def release(self, request: Request) -> Response:
        """/board/release/VERSION: one release's row in full."""
        if not await self._authed(request):
            return self._need_login(request)
        version = request.path_params["version"]

        def fn(conn):
            row = conn.execute("SELECT line FROM releases WHERE version = ?", (version,)).fetchone()
            return None if row is None else (releases._columns(conn), releases.cells(row["line"]))

        found = await self._run(fn)
        if found is None:
            return self._frame("Not found", "<h1>No such release</h1>", 404)
        names, values = found
        # A cell is one line of a table: its breaks are <br>, its pipes escaped.
        body = "<p class='muted'><a href='/board/releases'>Releases</a></p>" + f"<h1>{esc(version)}</h1>" + "".join(
            f"<h2>{esc(names[i] if i < len(names) else '')}</h2><div class='body'>"
            f"{render(v.replace('<br>', chr(10) * 2).replace(chr(92) + '|', '|'), self.docs)}</div>"
            for i, v in enumerate(values) if i and v
        )
        return self._frame(version, body)

    async def releases_md(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)
        filename, text = await self._run(releases.export)
        return self._markdown(filename, text, "releases.md")

    @staticmethod
    def _local(at: str, zone) -> str:
        return dt.datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(zone).strftime("%Y-%m-%d %H:%M")

    @staticmethod
    def _note(note: str) -> str:
        return "state-open" if note.startswith("not tested") else "muted"

    async def tree(self, request: Request) -> Response:
        """/board/tree: what the shared tree is now, and every delivery to it.
        `path` shows those that changed a file, a folder or a file name; `before` goes back."""
        if not await self._authed(request):
            return self._need_login(request)
        path = request.query_params.get("path", "").strip()
        before = request.query_params.get("before", "")

        def fn(conn):
            top = tree.newest(conn)
            if top is None:
                return None
            where, args = ["1 = 1"], []
            if before.isdigit():
                where.append("number < ?")
                args.append(int(before))
            if path:
                test, extra = tree._path_test(path)
                where.append(f"EXISTS (SELECT 1 FROM tree_files f WHERE f.number = d.number AND {test})")
                args += extra
            rows = conn.execute(f"SELECT * FROM tree_deliveries d WHERE {' AND '.join(where)} ORDER BY number DESC LIMIT 101",
                                args).fetchall()
            areas = {}
            for r in rows:
                areas[r["number"]] = [o["owner"] for o in conn.execute(
                    "SELECT DISTINCT owner FROM tree_files WHERE number = ? AND owner NOT IN ('-', ?) ORDER BY owner",
                    (r["number"], r["session"]))]
            week = (db.utcnow() - dt.timedelta(days=tree.LATELY)).strftime("%Y-%m-%dT%H:%MZ")
            return top, rows, areas, tree.shared(conn, week), tree._missing(conn), board.zone(conn)

        found = await self._run(fn)
        if found is None:
            return self._frame("Tree", "<h1>The tree</h1><p class='muted'>No deliveries on the board yet.</p>")
        top, rows, areas, shared, gone, zone = found
        items = "".join(
            f"<tr><td><a href='/board/tree/{r['number']}'>#{r['number']}</a><br><span class='muted nowrap'>{esc(self._local(r['at'], zone))}</span></td>"
            f"<td>{esc(tree._name(r['session']))}</td><td>{esc(r['title'])}"
            + "".join(f"<br><span class='{self._note(n)}'>{esc(n)}</span>" for n in r["notes"].split("\n") if n)
            + f"</td><td>{r['files']}</td><td>{esc(', '.join(areas[r['number']])) or '–'}</td>"
            f"<td class='muted nowrap'>{esc(r['build'])}</td></tr>"
            for r in rows[:100]
        )
        many = "".join(
            f"<tr><td><a href='/board/tree?path={quote(p)}'>{esc(p)}</a></td><td>{esc(', '.join(who))}</td></tr>"
            for p, who in shared[:30]
        )
        body = (
            f"<h1>The tree</h1><p>Now at <a href='/board/tree/{top['number']}'>#{top['number']}</a>, build "
            f"<strong>{esc(top['build'])}</strong>: {esc(tree._name(top['session']))}, {esc(self._local(top['at'], zone))}. "
            + (f"<a href='{esc(self.cfg.tree_url)}' rel='noreferrer'>On GitHub</a>. " if self.cfg.tree_url else "")
            + f"<span class='muted'>Times: {esc(zone.key)}.</span></p>"
            "<form method='get' action='/board/tree'><input type='search' name='path' placeholder='A file or a folder' "
            f"value='{esc(path)}'><button type='submit'>Who changed it</button></form>"
            + (f"<p class='state-open'>Not on the board: {esc(tree._numbers(gone))}</p>" if gone else "")
            + (f"<h2>Changed by several sessions in the last {tree.LATELY} days</h2><table><tr><th>File</th>"
               f"<th>Deliveries</th></tr>{many}</table>" if many and not path and not before else "")
            + f"<h2>Deliveries{' that changed ' + esc(path) if path else ''}</h2>"
            + (f"<table><tr><th>No.</th><th>Session</th><th>What</th><th>Files</th><th>Others' areas</th><th>Build</th></tr>"
               f"{items}</table>" if rows else "<p class='muted'>None.</p>")
            + (f"<p><a href='/board/tree?before={rows[99]['number']}{'&path=' + quote(path) if path else ''}'>Older</a></p>"
               if len(rows) > 100 else "")
        )
        return self._frame("Tree", body)

    async def tree_delivery(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)
        n = request.path_params["number"]

        def fn(conn):
            r = conn.execute("SELECT * FROM tree_deliveries WHERE number = ?", (n,)).fetchone()
            files = conn.execute("SELECT * FROM tree_files WHERE number = ? ORDER BY path", (n,)).fetchall()
            return r, files, board.zone(conn)

        r, files, zone = await self._run(fn)
        if r is None:
            return self._frame("Not found", "<h1>No such delivery</h1>", 404)
        commit = tree.commit_of(r["text"])
        items = "".join(
            f"<tr><td><a href='/board/tree?path={quote(f['path'])}'>{esc(f['path'])}</a></td>"
            f"<td>{esc(tree.KINDS[f['kind']])}</td>"
            f"<td class='{'muted' if f['owner'] in ('-', r['session']) else 'state-open'}'>{esc(f['owner'])}</td></tr>"
            for f in files
        )
        body = (
            f"<h1>#{n} · {esc(tree._name(r['session']))}</h1><p>{esc(r['title'])}</p>"
            + "".join(f"<p class='{self._note(x)}'>{esc(x)}</p>" for x in r["notes"].split("\n") if x)
            + f"<p class='muted'>{esc(self._local(r['at'], zone))} ({esc(zone.key)}) · {esc(r['before'])} → {esc(r['build'])}"
            + (f" · on a copy of #{r['taken']}" if r["taken"] is not None else "")
            + f" · {tree._many(r['files'])}</p>"
            + (f"<p><a href='{esc(self.cfg.tree_url.rstrip('/'))}/commit/{commit}' rel='noreferrer'>The changes, on GitHub</a></p>"
               if self.cfg.tree_url and commit else "")
            + (f"<table><tr><th>File</th><th></th><th>Area</th></tr>{items}</table>" if files else "")
        )
        return self._frame(f"Delivery #{n}", body)

    async def log(self, request: Request) -> Response:
        """/board/log/NAME.md downloads the log as one Markdown file; /board/log/NAME lists its entries."""
        if not await self._authed(request):
            return self._need_login(request)
        file = request.path_params["file"]
        download = file.endswith(".md")
        name = (file[:-3] if download else file).upper()
        if not board.SESSION_NAME.fullmatch(name):
            return self._frame("Not found", "<h1>No such session</h1>", 404)

        def fn(conn):
            if conn.execute("SELECT 1 FROM sessions WHERE name = ?", (name,)).fetchone() is None:
                return None
            if download:
                return logs.export(conn, name)
            rows = conn.execute(
                "SELECT id, day, heading FROM log_entries WHERE session = ? ORDER BY ord DESC", (name,)
            ).fetchall()
            stream = conn.execute("SELECT * FROM log_streams WHERE session = ?", (name,)).fetchone()
            return rows, stream

        found = await self._run(fn)
        if found is None:
            return self._frame("Not found", "<h1>No such session</h1>", 404)
        if download:
            filename, text = found
            return self._markdown(filename, text, f"{name.lower()}-log.md")
        rows, stream = found
        items = "".join(
            f"<tr><td><a href='/board/log/{esc(name)}/{r['id']}'>{r['id']}</a></td><td class='muted'>{esc(r['day'])}</td>"
            f"<td>{esc(r['heading'])}</td></tr>"
            for r in rows
        )
        about = []
        if stream is not None and stream["source"]:
            about.append(f"imported from <code>{esc(stream['source'])}</code>")
        if stream is not None and stream["private"]:
            about.append("private: left out of other sessions' searches")
        body = (
            f"<h1>{esc(name)}'s log</h1><p><a class='button' href='/board/log/{esc(name)}.md' download>Session log</a> "
            f"<span class='muted'>{len(rows)} entries{('; ' + '; '.join(about)) if about else ''}</span></p>"
            + (f"<table><tr><th>Entry</th><th>Date</th><th>Heading</th></tr>{items}</table>" if rows else "<p class='muted'>No entries.</p>")
        )
        return self._frame(f"{name}'s log", body)

    async def log_entry(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)
        name = request.path_params["name"].upper()
        eid = request.path_params["entry"]
        row = await self._run(lambda conn: conn.execute(
            "SELECT * FROM log_entries WHERE id = ? AND session = ?", (eid, name)).fetchone())
        if row is None:
            return self._frame("Not found", "<h1>No such entry</h1>", 404)
        body = (
            f"<p class='muted'><a href='/board/log/{esc(name)}'>{esc(name)}'s log</a> · entry {row['id']} · "
            f"{esc(row['source'])}</p><h1>{esc(row['heading'])}</h1><div class='body'>{render(row['body'], self.docs)}</div>"
        )
        return self._frame(f"{name} {row['id']}", body)

    @staticmethod
    def _place(kind: str, h: search.Hit) -> str:
        return {
            "decision": f"/board/decisions#d-{h.ref}", "message": f"/board/m/{h.ref}", "log": f"/board/log/{h.who}/{h.ref}",
            "task": f"/board/tasks#t-{h.ref}", "delivery": f"/board/tree/{h.ref}", "release": f"/board/release/{h.ref}",
        }[kind]

    def _hits(self, q: str, g: search.Group, part: int = 0) -> str:
        """One kind's hits; `part` is 0 for what has all the words, 1 for what has some of them after it."""
        rows = "".join(
            f"<tr><td class='nowrap'><a href='{esc(self._place(g.kind, h))}'>"
            f"{esc(h.day if g.kind == 'decision' else ('#' if g.kind in ('message', 'delivery') else '') + h.ref)}</a>"
            + (f"<br><span class='muted'>{esc(h.day)}</span>" if g.kind != "decision" else "")
            + f"</td><td><a href='{esc(self._place(g.kind, h))}'>{esc(board.lead(h.title, 200))}</a>"
            f" <span class='muted'>{esc(h.ref if g.kind == 'decision' else h.who)}</span>"
            + (f" <span class='state-{'open' if h.state.startswith('open') else 'closed'}'>{esc(h.state)}</span>" if h.state else "")
            + (f"<br><span class='muted'>{esc(h.snippet).replace(chr(1), '<mark>').replace(chr(2), '</mark>')}</span>" if h.snippet else "")
            + "</td></tr>"
            for h in g.hits
        )
        many = search.NAMES[g.kind][1]
        more = ""
        if g.total > len(g.hits) and not part:
            more = (f"<p class='muted'>The first {len(g.hits)}.</p>" if len(g.hits) >= ALL_ROOM else
                    f"<p><a href='/board/find?q={quote_plus(q)}&amp;kind={g.kind}'>All {g.total} {esc(many)}</a></p>")
        return f"<h2 id='{g.kind}{part or ''}'>{esc(self._count(g))}</h2><table>{rows}</table>{more}"

    @staticmethod
    def _count(g: search.Group) -> str:
        return f"{g.total} {search.NAMES[g.kind][0 if g.total == 1 else 1]}"

    async def find(self, request: Request) -> Response:
        """/board/find: everything on the board that has the words, by kind; `kind` shows all of one."""
        if not await self._authed(request):
            return self._need_login(request)
        q = request.query_params.get("q", "").strip()
        kind = request.query_params.get("kind", "")
        room = {kind: ALL_ROOM} if kind in search.KINDS else PAGE_ROOM

        def fn(conn):
            return search.look(conn, q, room, owner=True, marks=(chr(1), chr(2))) if board.terms(q) else None

        found = await self._run(fn)
        body = f"<h1>Search{': ' + esc(q) if q else ''}</h1>"
        if found is None:
            return self._frame("Search", body + "<p class='muted'>Give words to find.</p>")
        if self.cfg.documents_search:
            to = self.cfg.documents_search.replace("{words}", quote_plus(q))
            body += f"<p><a href='{esc(to)}' rel='noreferrer'>The same words in the documents</a></p>"
        if kind in search.KINDS:
            body += f"<p><a href='/board/find?q={quote_plus(q)}'>Everything on the board</a></p>"
        for n, f in enumerate(found):
            if f.word:
                body += f"<p class='muted'>{esc(f.word)}</p>"
            if len(f.groups) > 1:
                body += "<p>" + " · ".join(f"<a href='#{g.kind}{n or ''}'>{esc(self._count(g))}</a>" for g in f.groups) + "</p>"
            body += "".join(self._hits(q, g, n) for g in f.groups)
        return self._frame("Search", body if found else body + "<p class='muted'>Nothing on the board has them.</p>", words=q)

    async def tasks(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)
        rows = await self._run(lambda conn: conn.execute("SELECT * FROM tasks ORDER BY status IN ('done', 'dropped'), area, id").fetchall())
        cells = "".join(
            f"<tr id='t-{t['id']}'><td>{t['id']}</td><td>{esc(t['area'])}</td><td>{esc(t['ref'] or '')}</td>"
            f"<td class='state-{esc(t['status'])}'>{esc(t['status'])}</td><td>{esc(t['title'])}"
            f"{('<br><span class=muted>' + inline(t['detail'], self.docs) + '</span>') if t['detail'] else ''}</td></tr>"
            for t in rows
        )
        body = "<h1>Tasks</h1>" + (
            f"<table><tr><th>No.</th><th>Session</th><th>Ref</th><th>Status</th><th>Task</th></tr>{cells}</table>" if rows else "<p class='muted'>None.</p>"
        )
        return self._frame("Tasks", body)

    async def decisions(self, request: Request) -> Response:
        if not await self._authed(request):
            return self._need_login(request)
        rows = await self._run(lambda conn: conn.execute("SELECT * FROM decisions ORDER BY decided_on DESC, id DESC").fetchall())
        cells = "".join(
            f"<tr id='d-{esc(d['key'])}'><td class='nowrap'>{esc(d['decided_on'])}</td><td><strong>{esc(d['title'])}</strong> <span class='muted'>({esc(d['key'])}"
            f"{', ' + esc(d['status']) if d['status'] != 'in-force' else ''})</span><div class='body'>{render(d['decision'], self.docs)}</div>"
            f"<span class='muted'>{esc(d['areas'])}{' · ' + inline(d['home'], self.docs) if d['home'] else ''}</span></td></tr>"
            for d in rows
        )
        body = "<h1>Decisions</h1>" + (
            f"<table><tr><th>Decided</th><th>Decision</th></tr>{cells}</table>" if rows else "<p class='muted'>None.</p>"
        )
        return self._frame("Decisions", body)
