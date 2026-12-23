# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

import datetime as dt

import pytest

from shineboard import board, cli, db, releases, tree

T0 = dt.datetime(2026, 12, 23, 6, 0, tzinfo=dt.UTC)

BEGIN = ("#0 COM 2026-12-22T20:19Z - > 0.2.6-a37d71bb\nThe tree of 23 December 2026\n"
         "! the beginning: 6280 files, 3775 of them in vendor/\n")
FHS = ("#1 FHS 2026-12-22T21:00Z 0.2.6-a37d71bb > 0.2.6-11111111 taken #0\ndelivery 117: the readiness signal\n"
       "bft/smartfhs/ FHS: M a.go; A b.go \"c d.go\"\nbftnode/ -: M config.go\ndocs/ COM: M README.md\n")
P2P = ("#2 P2P 2026-12-22T22:00Z 0.2.6-11111111 > 0.2.6-22222222 taken #1\nP2P-26d: a probe's anchor\n"
       "! merged with others' changes: docs/README.md\n"
       "./ COM: M Makefile\ndocs/ COM: M README.md\np2p/ P2P: D old.go\nvendor/github.com/x/ -: M (12 files)\n")
FOUND = ("#3 ? 2026-12-22T23:00Z 0.2.6-22222222 > 0.2.6-33333333\nChanges found in the folder that no session had recorded\n"
         "bft/smartfhs/ FHS: M a.go\n")


def test_parse_reads_what_the_script_prints():
    printed = (FHS + "\n" + P2P + "\nOn the board: tree_deliver(session, text) with the text above.\n"
               "Still recorded by nobody (1): x.go\n")
    a, b = tree.parse(printed)
    assert (a.number, a.session, a.before, a.build, a.taken) == (1, "FHS", "0.2.6-a37d71bb", "0.2.6-11111111", 0)
    assert a.title == "delivery 117: the readiness signal" and a.notes == [] and a.count == 5
    assert a.files == [("bft/smartfhs/a.go", "M", "FHS"), ("bft/smartfhs/b.go", "A", "FHS"),
                       ("bft/smartfhs/c d.go", "A", "FHS"), ("bftnode/config.go", "M", "-"), ("docs/README.md", "M", "COM")]
    assert a.text == FHS and b.text == P2P
    assert b.notes == ["merged with others' changes: docs/README.md"]
    assert b.count == 15 and ("vendor/github.com/x/", "M", "-") in b.files and ("Makefile", "M", "COM") in b.files
    assert tree.parse(BEGIN)[0].taken is None and tree.parse(BEGIN)[0].files == []


def test_a_first_line_may_name_the_commit():
    text = FHS.replace("taken #0\n", "taken #0 commit 1a2b3c4d5e6f\n")
    d = tree.parse(text)[0]
    assert (d.number, d.build, d.taken, d.text) == (1, "0.2.6-11111111", 0, text)
    assert tree.commit_of(text) == "1a2b3c4d5e6f" and tree.commit_of(FHS) == "" and tree.commit_of("x") == ""
    assert tree.commit_of(BEGIN.replace("a37d71bb\n", "a37d71bb commit 9579defa57df\n")) == "9579defa57df"
    with pytest.raises(tree.TreeError, match="no delivery in the text"):
        tree.parse(text.replace("1a2b3c4d5e6f", "1a2b3c4d5e6f'x"))


def test_parse_refuses_what_it_cannot_read():
    for text, words in (
        ("nothing here", "no delivery in the text"),
        ("#1 FHS 2026-12-22T21:00Z a > b\n\n", "#1 has no title on line 2"),
        ("#1 FHS 2026-12-22T21:00Z a > b", "#1 has no title"),
        ("#1 FHS 2026-12-22T21:00Z a > b\ntitle\ndocs/ COM README.md\n", "line 3 is not a delivery's line"),
        ("#1 FHS 2026-12-22T21:00Z a > b\ntitle\ndocs/ COM: X README.md\n", "line 3 is not a delivery's line"),
        ("#1 FHS 2026-12-22T21:00Z a > b\ntitle\ndocs/ COM: M a.md a.md\n", "#1 names a file twice"),
        ("x" * (tree.MAX_TEXT + 1), "at most"),
    ):
        with pytest.raises(tree.TreeError, match=words):
            tree.parse(text)


def test_deliver_answers_with_areas_shared_files_and_gaps(conn):
    assert tree.deliver(conn, "COM", BEGIN, now=T0) == "#0 of COM is on the board: 0 files, the tree is 0.2.6-a37d71bb."
    out = tree.deliver(conn, "fhs", FHS, now=T0)
    assert out == ("#1 of FHS is on the board: 5 files, the tree is 0.2.6-11111111. In others' areas, who see it in their "
                   "briefs: COM: docs/README.md.")
    out = tree.deliver(conn, "P2P", P2P, now=T0)
    assert "COM: Makefile, docs/README.md." in out
    assert "Changed by others too in the last 7 days: docs/README.md (FHS #1)." in out
    assert tree.deliver(conn, "P2P", P2P, now=T0) == "#2 is on the board already."
    with pytest.raises(tree.TreeError, match="#2 is on the board already, with another text"):
        tree.deliver(conn, "P2P", P2P.replace("anchor", "answer"), now=T0)
    # A session's own earlier change is not another's.
    again = "#3 P2P 2026-12-22T23:30Z a > b\nmore\ndocs/ COM: M README.md\n"
    assert "in the last 7 days: docs/README.md (FHS #1)." in tree.deliver(conn, "P2P", again, now=T0)
    conn.execute("DELETE FROM tree_deliveries WHERE number = 3")
    # A gap is told, and any session fills it; nobody's changes are nobody's.
    late = "#5 DAO 2026-12-23T01:00Z a > 0.2.6-55555555\nDAO-17\ncmd/dao-portal/ DAO: M main.go\n"
    out = tree.deliver(conn, "DAO", late, now=T0)
    assert "Not on the board yet: #3, #4." in out and "tree.py show N" in out
    out = tree.deliver(conn, "DAO", FOUND, now=T0)
    assert out.startswith("#3 of nobody known is on the board: 1 file, the tree")
    assert "Changed by others too in the last 7 days: bft/smartfhs/a.go (FHS #1)." in out
    assert "Not on the board yet: #4." in out
    with pytest.raises(board.BoardError, match="unknown session"):
        tree.deliver(conn, "XYZ", late)
    with pytest.raises(board.BoardError, match="unknown session 'XYZ'"):
        tree.deliver(conn, "COM", late.replace("#5 DAO", "#6 XYZ"))
    assert conn.execute("SELECT count(*) FROM tree_deliveries").fetchone()[0] == 5
    assert conn.execute("SELECT posted_by FROM tree_deliveries WHERE number = 3").fetchone()[0] == "DAO"


def test_the_whole_commit_takes_the_place_of_its_first_digits(conn):
    """A text that differs from the board's in its commit alone, where one is the other's beginning."""
    whole = "1a2b3c4d5e6f" + "0" * 28
    short, full = (FHS.replace("taken #0\n", f"taken #0 commit {c}\n") for c in (whole[:12], whole))
    tree.deliver(conn, "FHS", FHS, now=T0)
    tree.deliver(conn, "FHS", short, now=T0)
    assert tree.commit_of(tree.log(conn, number=1)) == whole[:12]
    assert "names its whole commit now" in tree.deliver(conn, "COM", full, now=T0)
    assert tree.log(conn, number=1).startswith(full)
    # The shorter ones say nothing against it, and change nothing.
    for text in (short, FHS, full):
        assert tree.deliver(conn, "FHS", text, now=T0).startswith("#1 is on the board already.")
        assert tree.commit_of(tree.log(conn, number=1)) == whole
    for other in (full.replace("1a2b", "1a2c"), full.replace("a.go", "z.go")):
        with pytest.raises(tree.TreeError, match="with another text"):
            tree.deliver(conn, "FHS", other, now=T0)


def test_the_boards_commits_against_githubs(conn):
    main = {n: f"{n + 1:040x}" for n in range(4)}
    listed = "\n".join(f"#{n} {c}" for n, c in main.items())
    with pytest.raises(tree.TreeError, match="no delivery in the list"):
        tree.against(conn, "nothing\n")
    tree.deliver(conn, "COM", BEGIN, now=T0)
    tree.deliver(conn, "FHS", FHS.replace("taken #0\n", f"taken #0 commit {main[1][:12]}\n"), now=T0)
    tree.deliver(conn, "P2P", P2P.splitlines()[0] + f" commit {main[2]}\n" + "\n".join(P2P.splitlines()[1:]) + "\n", now=T0)
    same, said = tree.against(conn, listed)
    assert not same and said == ("GitHub's main has 4 deliveries, #0 to #3.\n- not on the board yet: #3\n"
                                 "- on the board without the whole commit: #0, #1")
    tree.deliver(conn, "COM", FOUND, now=T0)
    same, said = tree.against(conn, listed, fill=True)
    assert same and said == "GitHub's main has 4 deliveries, #0 to #3.\nThe board has the same commit for each."
    assert tree.against(conn, listed) == (same, said)
    assert tree.log(conn, number=1).startswith(FHS.replace("taken #0\n", f"taken #0 commit {main[1]}\n"))
    # A commit that somebody put in another's place, one past the script, and one that main lost.
    same, said = tree.against(conn, listed.replace(main[2], "f" * 40) + f"\n- {'e' * 40} a hand: a commit of its own\n", fill=True)
    assert not same and "- ANOTHER COMMIT than the board has: #2" in said and f"without a delivery's number: - {'e' * 40} a hand" in said
    assert tree.commit_of(tree.log(conn, number=2)) == main[2]
    same, said = tree.against(conn, "\n".join(listed.split("\n")[:3]))
    assert not same and "- on the board, and not on main: #3" in said


def test_two_old_changes_are_not_lately(conn):
    tree.deliver(conn, "COM", BEGIN, now=T0)
    tree.deliver(conn, "FHS", FHS.replace("2026-12-22T21:00Z", "2026-12-15T21:59Z"), now=T0)
    assert "Changed by others too" not in tree.deliver(conn, "P2P", P2P, now=T0)


def test_log_lists_finds_and_shows(conn):
    assert tree.log(conn) == "No deliveries on the board yet."
    for who, text in (("COM", BEGIN), ("FHS", FHS), ("P2P", P2P), ("COM", FOUND)):
        tree.deliver(conn, who, text, now=T0)
    out = tree.log(conn)
    assert out.startswith("The tree is at #3, 0.2.6-33333333. 4 deliveries, 21 files in all:\n- #3 · 2026-12-22 23:00 UTC · "
                          "nobody known · 0.2.6-33333333 · 1 file · Changes found")
    assert out.index("- #2 ·") < out.index("- #1 ·") < out.index("- #0 ·")
    assert "  ! merged with others' changes: docs/README.md" in out
    out = tree.log(conn, path="docs/README.md")
    assert "2 deliveries changed docs/README.md:" in out and "  M docs/README.md" in out and "- #3" not in out
    assert "- #1 ·" in tree.log(conn, path="bft") and "- #3 ·" in tree.log(conn, path="bft/smartfhs/")
    assert "1 delivery changed old.go:" in tree.log(conn, path="old.go")
    assert "No delivery on the board fits." in tree.log(conn, path="bft/smart")
    assert "No delivery on the board fits." in tree.log(conn, path="a%")
    out = tree.log(conn, since="#1")
    assert "- #2 ·" in out and "- #1 ·" not in out
    assert "- #0 ·" not in tree.log(conn, since="1") and "No delivery" in tree.log(conn, since="2026-12-23")
    assert "- #0 ·" in tree.log(conn, since="2026-12-22")
    assert "- #2 ·" not in tree.log(conn, session="fhs") and "- #1 ·" in tree.log(conn, session="fhs")
    assert "- #3 ·" in tree.log(conn, session="?")
    assert "4 deliveries, 21 files in all; the newest 1:" in tree.log(conn, limit=1)
    out = tree.log(conn, number=3)
    assert out.startswith(FOUND) and "put on the board by COM 2026-12-23 06:00 UTC" in out
    with pytest.raises(tree.TreeError, match="no delivery #9 on the board; the newest is #3"):
        tree.log(conn, number=9)
    with pytest.raises(tree.TreeError, match="since is a delivery's number"):
        tree.log(conn, since="yesterday")


def test_the_brief_says_what_others_changed_in_the_area(conn):
    before = T0 - dt.timedelta(hours=1)
    assert "The tree:" not in board.brief(conn, "COM", now=before)
    board.brief(conn, "FHS", now=before)
    board.brief(conn, "PQ", now=before)
    for who, text in (("COM", BEGIN), ("FHS", FHS), ("P2P", P2P), ("COM", FOUND)):
        tree.deliver(conn, who, text, now=T0)
    later = T0 + dt.timedelta(minutes=5)
    out = board.brief(conn, "COM", now=later)
    assert ("The tree: #3 (nobody known, 2026-12-22 23:00 UTC), 0.2.6-33333333. Since your last brief: 3 deliveries, 21 files "
            "(FHS 1, P2P 1, nobody known 1); tree_log() lists them.") in out.replace("nobody known 1, FHS 1, P2P 1", "FHS 1, P2P 1, nobody known 1")
    assert "  Changed by others in your area: Makefile (P2P #2); docs/README.md (P2P #2, FHS #1)." in out
    # Told once; the next brief has the state alone.
    again = board.brief(conn, "COM", now=later + dt.timedelta(minutes=5))
    assert "The tree: #3" in again and "Since your last brief: 3" not in again and "in your area" not in again
    assert "Changed by others in your area: bft/smartfhs/a.go (nobody known #3)." in board.brief(conn, "FHS", now=later)
    assert "in your area" not in board.brief(conn, "PQ", now=later)


def test_shared_files_and_the_release_draft(conn):
    for who, text in (("COM", BEGIN), ("FHS", FHS), ("P2P", P2P), ("COM", FOUND)):
        tree.deliver(conn, who, text, now=T0)
    assert tree.shared(conn, "2026-12-20") == [("docs/README.md", ["P2P #2", "FHS #1"])]
    assert tree.shared(conn, "2026-12-22T21:30Z") == []
    out = releases.draft(conn, since="2026-12-01")
    assert ("## Deliveries to the tree\n\nThe tree is at #3, 0.2.6-33333333.\n- nobody known 1: #3\n- FHS 1: #1\n"
            "- P2P 1: #2\n\n## Contents") in out
    assert "- none since" in releases.draft(conn, since="2026-12-24")


def test_a_renamed_session_keeps_its_deliveries(conn):
    tree.deliver(conn, "COM", BEGIN, now=T0)
    tree.deliver(conn, "FHS", FHS, now=T0)
    board.rename_session(conn, "FHS", "SMART")
    assert "SMART" in tree.log(conn, session="FHS") and "#1" in tree.log(conn, session="SMART")
    assert conn.execute("SELECT count(*) FROM tree_files WHERE owner = 'SMART'").fetchone()[0] == 3


def test_cli_post_and_log(cfg, conn, tmp_path, capsys):
    base = ["--config", str(tmp_path / "none.toml"), "--database", cfg.database, "tree"]
    f = tmp_path / "0000.txt"
    f.write_text(BEGIN)
    assert cli.main([*base, "post", str(f), "--session", "COM"]) == 0
    assert "#0 of COM is on the board" in capsys.readouterr().out
    assert cli.main([*base, "log", "--number", "0"]) == 0 and "the beginning" in capsys.readouterr().out
    f.write_text("no")
    assert cli.main([*base, "post", str(f), "--session", "COM"]) == 1
    assert "no delivery in the text" in capsys.readouterr().err
    f.write_text(f"#0 {'a' * 40}\n")
    assert cli.main([*base, "against", str(f)]) == 1 and "without the whole commit: #0" in capsys.readouterr().out
    assert cli.main([*base, "against", str(f), "--fill"]) == 0 and "the same commit for each" in capsys.readouterr().out
    assert cli.main([*base, "against"]) == 1 and "standard input" in capsys.readouterr().err


def test_an_older_database_gains_the_tables(tmp_path):
    path = str(tmp_path / "old.db")
    c = db.connect(path)
    db.init(c, ["COM"])
    c.execute("DROP TABLE tree_files")
    c.execute("DROP TABLE tree_deliveries")
    db.init(c, ["COM"])
    tree.deliver(c, "COM", BEGIN, now=T0)
    c.close()
