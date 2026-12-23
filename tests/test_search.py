# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""One search over everything on the board, in the tools and in the owner's view, and the
links to the documents, which are elsewhere."""

import datetime as dt
import re

import anyio
import httpx
import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from shineboard import board, cli, config, db, logs, releases, search, tree, web

from conftest import PASSWORD

T0 = dt.datetime(2026, 12, 23, 6, 0, tzinfo=dt.UTC)
ROOM = dict.fromkeys(search.KINDS, 9)
RELEASES = (
    "# Releases\n\n| Version | Date | Kind | Contents | Needs | Binary SHA-256 |\n| --- | --- | --- | --- | --- | --- |\n"
    "| 0.3.0 | planned | MINOR | **DAO:** the relayer's own host<br>and more \\| than that | new genesis |  |\n"
    "| 0.2.6-a0cc94a0 | 2026-11-29 (built 2026-11-28) | PATCH | the service | nothing | `0dbe7f` |\n"
)
DELIVERY = ("#1 DAO 2026-12-22T21:00Z 0.2.6-a37d71bb > 0.2.6-11111111 taken #0\nDAO-20: the portal's lines\n"
            "! not tested: the windows\ncmd/airdrop-relayer/ DAO: M main.go\ndocs/operations/ DAO: M airdrop-relayer.md\n")


def number(text: str) -> int:
    return int(re.search(r"#(\d+)", text).group(1))


@pytest.fixture
def full(conn):
    """A board with the relayer in one of each kind, and something else beside it."""
    board.record_decision(conn, "DAO", "relayer-own-vps-030", "The relayer moves to a VPS of its own", "From the 0.3.0 network on.",
                          "2026-12-08", ["DAO"], "docs/design/dao.md 14.1")
    board.record_decision(conn, "COM", "gas-unit", "The unit is gwei", "On every page.", "2026-12-15", ["COM"])
    m = number(board.post(conn, "SEC", ["DAO", "COM"], "What may share a host", "The relayer's wallet stands alone.", now=T0))
    board.set_part(conn, m, "COM", "done", "noted in the list", now=T0)
    board.post(conn, "FHS", ["COM"], "Delivery 65", "Status calls answer.", now=T0 - dt.timedelta(days=30))
    logs.write(conn, "COM", "the services listed", "- Done: the relayer's host\n- Needs: nothing", now=T0)
    logs.write(conn, "SEC", "a finding", "- Done: the relayer, looked at", now=T0)
    board.set_task(conn, "DAO", "Set the relayer up", "open", "DAO-19", now=T0)
    tree.deliver(conn, "DAO", DELIVERY, now=T0)
    releases.import_doc(conn, "claude/releases.md", RELEASES, now=T0)
    return conn


def test_everything_is_found_by_kind(full):
    out = search.everywhere(full, "relayer")
    first, *rest = out.split("\n")
    assert first == ("By relevance: 1 decision, 1 message, 2 log entries, 1 task, 1 delivery to the tree, 1 release.")
    assert [l for l in rest if l.endswith("reads one in full):")] == [
        "Decisions (board_decisions reads one in full):", "Messages (board_read reads one in full):",
        "Log entries (log_read reads one in full):", "Tasks (board_tasks reads one in full):",
        "Deliveries to the tree (tree_log reads one in full):", "Releases (release_read reads one in full):"]
    assert "- relayer-own-vps-030 · 2026-12-08 — The relayer moves to a VPS of its own" in rest
    assert "- #1 · 2026-12-23 · SEC → DAO, COM · open for DAO — What may share a host" in rest
    assert "- entry 1 · 2026-12-23 · COM — the services listed" in rest, "its date and its session once"
    assert "- task 1 · 2026-12-23 · DAO · open — DAO-19 Set the relayer up" in rest
    assert "- #1 · 2026-12-22 · DAO — DAO-20: the portal's lines" in rest, "found by a file's path"
    assert "- 0.3.0 · planned — MINOR" in rest and "gwei" not in out and "Delivery 65" not in out
    assert "  …" in out or "[relayer]" in out
    # A file's name, a hash and a note's words are words too.
    assert "- #1 · 2026-12-22" in search.everywhere(full, "airdrop-relayer.md")
    assert "- 0.2.6-a0cc94a0 · 2026-11-29 (built 2026-11-28) — PATCH" in search.everywhere(full, "0dbe7f")
    assert "- #1 · 2026-12-22" in search.everywhere(full, "windows", ["delivery"])


def test_kinds_dates_and_room(full):
    only = search.everywhere(full, "relayer", ["decisions", "Log"])
    assert only.startswith("By relevance: 1 decision, 2 log entries.") and "Messages" not in only
    assert search.named(None) == list(search.KINDS) and search.named(["release", "deliveries", ""]) == ["delivery", "release"]
    with pytest.raises(board.BoardError, match="no kind doc: the kinds are decision, message, log, task, delivery, release"):
        search.everywhere(full, "relayer", ["doc"])
    with pytest.raises(board.BoardError, match="YYYY-MM-DD"):
        search.everywhere(full, "relayer", since="yesterday")
    with pytest.raises(board.BoardError, match="no words"):
        search.everywhere(full, " ?! ")
    assert search.everywhere(full, "relayer", until="2026-12-08").startswith("By relevance: 1 decision.")
    late = search.everywhere(full, "relayer", since="2026-12-23")
    assert late.startswith("By relevance: 1 message, 2 log entries, 1 task, 1 release."), "a planned release is after every day"
    assert search.everywhere(full, "relayer", until="2026-01-01") == "Nothing on the board has any of these words in those days."
    for i in range(30):
        board.post(full, "FHS", ["COM"], f"Relayer note {i}", "x", now=T0)
    many = search.everywhere(full, "relayer")
    assert "8 of 31 messages" in many and "1 decision," in many, "the messages leave the others their room"
    assert "20 of 31 messages" in search.everywhere(full, "relayer", ["message"])
    assert "This has some of the words. By relevance: 1 decision, 4 of 30 messages," in search.everywhere(full, "relayer wallet")
    assert "1 of 31 messages" in search.everywhere(full, "relayer", limit=1)


def test_words_that_nothing_has_whole(full):
    first, more = search.look(full, "relayer wallet", ROOM)
    assert first.word == "" and [(g.kind, g.total) for g in first.groups] == [("message", 1)]
    # One hit is little: what has some of the words comes after it, without the one that is there already.
    assert more.word == search.AFTER and {g.kind: g.total for g in more.groups} == {
        "decision": 1, "log": 2, "task": 1, "delivery": 1, "release": 1}
    out = search.everywhere(full, "relayer wallet")
    assert out.startswith("By relevance: 1 message.\n\nMessages (board_read") and out.count("What may share a host") == 1
    assert "\n\nThis has some of the words. By relevance: 1 decision, 2 log entries, 1 task, " in out
    for i in range(4):
        board.post(full, "FHS", ["COM"], f"A relayer's wallet {i}", "x", now=T0)
    assert [f.word for f in search.look(full, "relayer wallet", ROOM)] == [""], "five are enough"
    assert [f.word for f in search.look(full, "gwei", ROOM)] == [""], "one word has no parts"
    out = search.everywhere(full, "relay walle")
    assert out.startswith("Nothing has all these words as they are; this has words that begin so. By relevance: 5 messages.")
    out = search.everywhere(full, "which host has the relayer's zebra")
    assert out.startswith("Nothing has all these words; this has some of them. By relevance: ") and "What may share a host" in out
    assert search.everywhere(full, "zebra") == "Nothing on the board has any of these words."


def test_a_private_log_is_the_owners(full):
    logs.set_private(full, "SEC", True)
    assert "1 log entry" in search.everywhere(full, "relayer") and "a finding" not in search.everywhere(full, "relayer")
    assert "a finding" not in search.everywhere(full, "looked at")
    [found] = search.look(full, "relayer", ROOM, owner=True)
    assert {g.kind: g.total for g in found.groups}["log"] == 2
    assert "a finding" not in search.everywhere(full, "wallet looked"), "nor in what has some of the words"


def test_the_index_follows_releases_and_older_boards(full, cfg, capsys, monkeypatch):
    releases.write(full, "COM", "0.3.0", rename="0.3.0-1a2b3c4d", contents="the zebra", now=T0)
    assert "- 0.3.0-1a2b3c4d · planned" in search.everywhere(full, "zebra")
    assert "release" not in search.everywhere(full, "relayer", ["release", "decision"]).replace("releases", ""), "the old cell is gone"
    releases.import_doc(full, "claude/releases.md", RELEASES.replace("0.3.0 |", "0.4.0 |"), now=T0)
    assert full.execute("SELECT group_concat(ref) FROM (SELECT ref FROM search WHERE kind = 'release' ORDER BY ref)").fetchone()[0] == "0.2.6-a0cc94a0,0.4.0"
    # A board from before 0.7.0 has neither in its index: init, which every update runs, brings them in once.
    with db.write(full):
        full.execute("DELETE FROM search WHERE kind IN ('delivery', 'release')")
    monkeypatch.setattr(cli, "load", lambda path=None: cfg)
    cli.main(["init"])
    assert "The search has 3 more deliveries and releases." in capsys.readouterr().out
    assert search.fill(full) == 0
    assert "- #1 · 2026-12-22" in search.everywhere(full, "airdrop-relayer.md")
    assert "1 release." in search.everywhere(full, "relayer", ["release"])


async def call(url: str, token: str, args: dict) -> tuple[bool, str]:
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as h:
        async with streamable_http_client(url, http_client=h) as streams, ClientSession(streams[0], streams[1]) as s:
            await s.initialize()
            r = await s.call_tool("board_find", args)
            return bool(r.is_error), r.content[0].text


def test_the_tool_looks_everywhere_by_words(live, capsys, monkeypatch):
    monkeypatch.setattr(cli, "load", lambda path=None: live)
    assert cli.main(["token", "create", "t1"]) == 0
    token = capsys.readouterr().out.strip()
    with db.opened(live.database) as conn:
        board.post(conn, "PQ", ["COM"], "The relayer", "its host")
        board.set_task(conn, "DAO", "Set the relayer up")

    def ask(**args):
        return anyio.run(call, live.resource, token, args)

    assert ask(query="relayer")[1].startswith("By relevance: 1 message, 1 task.")
    assert ask(query="relayer", sender="PQ")[1].startswith("1 message, newest first by relevance:")
    assert ask(sender="PQ")[1].startswith("1 message, newest first:") and ask()[1].startswith("1 message")
    assert ask(query="relayer", kinds=["task"])[1].startswith("By relevance: 1 task.")
    assert ask(sender="PQ", kinds=["message"])[1].startswith("1 message")
    bad, text = ask(sender="PQ", kinds=["task"])
    assert bad and "the messages' own" in text


def test_the_owners_view(live, full):
    with httpx.Client(base_url=live.base) as c:
        assert c.get("/board/find", params={"q": "relayer"}).status_code == 303
        assert c.get("/board/release/0.3.0").status_code == 303
        assert c.post("/board/login", data={"password": PASSWORD}).status_code == 303
        for i in range(25):
            board.post(full, "FHS", ["COM"], f"The relayer's <b>note</b> {i}", "a relayer <img src=x>", now=T0)
        logs.set_private(full, "SEC", True)
        page = c.get("/board/find", params={"q": "relayer"}).text
        heads = re.findall(r"<h2 id='\w+'>([^<]+)</h2>", page)
        assert heads == ["1 decision", "26 messages", "2 log entries", "1 task", "1 delivery to the tree", "1 release"]
        for place in ("/board/decisions#d-relayer-own-vps-030", "/board/m/27", "/board/log/SEC/2", "/board/tasks#t-1", "/board/tree/1",
                      "/board/release/0.3.0"):
            assert f"href='{place}'" in page, place
        assert "<mark>relayer</mark>" in page and "<b>note" not in page and "&lt;b&gt;note" in page
        assert "<mark>relayer</mark> &lt;img src=x&gt;" in page and "<img" not in page
        assert "<a href='https://git.example/find?q=relayer&amp;t=1' rel='noreferrer'>The same words in the documents</a>" in page
        assert "<a href='/board/find?q=relayer&amp;kind=message'>All 26 messages</a>" in page
        rest = c.get("/board/find", params={"q": "relayer", "kind": "message"}).text
        assert "<a href='#log'>2 log entries</a> · <a href='#task'>1 task</a>" in page and "value='relayer'>" in page
        assert re.findall(r"<h2 id='message'>([^<]+)</h2>", rest) == ["26 messages"] and rest.count("<tr>") == 26 and "All 26" not in rest
        assert "id='d-relayer-own-vps-030'" in c.get("/board/decisions").text and "id='t-1'" in c.get("/board/tasks").text
        two = c.get("/board/find", params={"q": "relayer gwei"}).text
        assert "Nothing has all these words; this has some of them." in two and "id='message'" in two
        two = c.get("/board/find", params={"q": "relayer wallet"}).text
        assert "This has some of the words." in two and "<h2 id='message'>1 message</h2>" in two and "<h2 id='message1'>25 messages</h2>" in two
        assert "<a href='#log1'>2 log entries</a>" in two and "All 25" not in two
        assert "Give words to find." in c.get("/board/find").text and "Give words" in c.get("/board/find", params={"q": "?!"}).text
        assert "Nothing on the board has them." in c.get("/board/find", params={"q": "zebra"}).text
        odd = c.get("/board/find", params={"q": "a'b <i> & c", "kind": "x"}).text
        assert "<i>" not in odd and "find?q=a%27b+%3Ci%3E+%26+c&amp;t=1" in odd
        assert "value='a&#x27;b &lt;i&gt; &amp; c'>" in odd
        one = c.get("/board/release/0.3.0").text
        assert "<h2>Contents</h2><div class='body'><p><strong>DAO:</strong> the relayer&#x27;s own host</p><p>and more | than that</p></div>" in one
        assert c.get("/board/release/9.9.9").status_code == 404
        assert "<a href='/board/release/0.3.0'>0.3.0</a>" in c.get("/board/releases").text


def test_links_to_the_documents(cfg, live, full):
    docs = web.Docs(cfg.documents)
    at = "https://git.example/o/node/blob/main/docs/"
    for text, want in {
        "see `docs/design/dao.md` 14.1": f"see <code><a href='{at}design/dao.md' rel='noreferrer'>docs/design/dao.md</a></code> 14.1",
        "docs/design/dao.md.": f"<a href='{at}design/dao.md' rel='noreferrer'>docs/design/dao.md</a>.",
        "claude/x-plan.md section 9": "<a href='https://git.example/find?q=path:x-plan.md&amp;t=1' rel='noreferrer'>claude/x-plan.md</a> section 9",
        "claude/agreement.md": "<a href='https://docs.example/agreement' rel='noreferrer'>claude/agreement.md</a>",
    }.items():
        assert web.inline(text, docs) == want
    for text in ("https://git.example/docs/x.md", "docs/../../x/y.md", "docs/x.mdx", "mydocs/x.md", "docs/", "claude/<name>.md",
                 "docs/x.md-old"):
        assert "<a" not in web.inline(text, docs), text
    assert web.inline("docs/x.md and #12") == "docs/x.md and <a href='/board/m/12'>#12</a>", "no settings, no links"
    with httpx.Client(base_url=live.base) as c:
        c.post("/board/login", data={"password": PASSWORD})
        assert f"<a href='{at}design/dao.md' rel='noreferrer'>docs/design/dao.md</a> 14.1" in c.get("/board/decisions").text


def test_the_settings_for_the_documents(tmp_path):
    p = tmp_path / "s.toml"
    p.write_text('documents_search = "https://git.example/find?q={words}"\n[documents]\n"docs/" = "https://git.example/docs/"\n')
    assert config.load(str(p)).documents == {"docs/": "https://git.example/docs/"}
    for text, words in (
        ('[documents]\n"docs/" = "http://git.example/"\n', "https"),
        ('[documents]\n"docs/" = 3\n', "a table of paths"),
        ('documents = "x"\n', "a table of paths"),
        ('documents_search = "https://git.example/find"\n', "{words}"),
        ('documents_search = "javascript:{words}"\n', "https"),
    ):
        p.write_text(text)
        with pytest.raises(ValueError, match=re.escape(words)):
            config.load(str(p))
