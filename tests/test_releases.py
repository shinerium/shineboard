# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

import datetime as dt

import pytest

from shineboard import board, logs, releases

T0 = dt.datetime(2026, 12, 22, 6, 0, tzinfo=dt.UTC)

DOC = (
    "# Releases\n\nOne row per release, the newest first.\n\n"
    "| Version | Date | Kind | Contents | Needs | Binary SHA-256 |\n"
    "| --- | --- | --- | --- | --- | --- |\n"
    "| 0.3.0 | planned | MINOR, with the next genesis | **FHS:** delivery 113; a pipe \\| in it | new genesis |  |\n"
    "| 0.2.6-a0cc94a0 | 2026-11-29 (built 2026-11-28) | release, PATCH | **COM:** the service | nothing | `0dbe…` |\r\n"
    "| 0.2.5-a9d57ff0 | 2026-11-24 | release, PATCH | FHS-181 | every node at once | `1a2b…` |\n"
    "\nRelease step: see the agreement.\n"
)


def test_parse_round_trip_and_cells():
    p = releases.parse(DOC)
    assert releases.join(p) == DOC
    assert [v for v, _ in p.rows] == ["0.3.0", "0.2.6-a0cc94a0", "0.2.5-a9d57ff0"]
    assert p.intro.startswith("# Releases") and p.tail == "\nRelease step: see the agreement.\n"
    c = releases.cells(p.rows[0][1])
    assert c[3] == "**FHS:** delivery 113; a pipe \\| in it" and c[5] == "" and len(c) == 6
    with pytest.raises(releases.ReleaseError, match="no release table"):
        releases.parse("# Releases\n\nNone yet.\n")
    with pytest.raises(releases.ReleaseError, match="two rows"):
        releases.parse("| Version | Date |\n| --- | --- |\n| 0.1.0 | a |\n| 0.1.0 | b |\n")


def test_import_export_and_the_fewer_guard(conn):
    assert "3 releases imported" in releases.import_doc(conn, "claude/releases.md", DOC, now=T0)
    name, text = releases.export(conn)
    assert name == "releases.md" and text == DOC
    releases.import_doc(conn, "claude/releases.md", DOC, now=T0)
    assert releases.export(conn)[1] == DOC
    short = DOC.replace("| 0.2.5-a9d57ff0 | 2026-11-24 | release, PATCH | FHS-181 | every node at once | `1a2b…` |\n", "")
    with pytest.raises(releases.ReleaseError, match="3 imported releases and this doc 2"):
        releases.import_doc(conn, "claude/releases.md", short, now=T0)
    assert releases.export(conn)[1] == DOC
    releases.import_doc(conn, "claude/releases.md", short, fewer=True, now=T0)
    assert releases.export(conn)[1] == short


def test_write_new_rows_cells_append_rename_and_history(conn):
    releases.import_doc(conn, "claude/releases.md", DOC, now=T0)
    with pytest.raises(releases.ReleaseError, match="COM's"):
        releases.write(conn, "FHS", "0.3.0", contents="mine")
    with pytest.raises(releases.ReleaseError, match="a version reads"):
        releases.write(conn, "COM", "v0.3", kind="x")
    with pytest.raises(releases.ReleaseError, match="give a cell"):
        releases.write(conn, "COM", "0.3.0")
    with pytest.raises(releases.ReleaseError, match="no row 0.3.1 to add to"):
        releases.write(conn, "COM", "0.3.1", contents="x", append=True)
    out = releases.write(conn, "COM", "0.3.0", contents="**GEO:** GEO-12, a | b\nsecond line", append=True)
    assert "added to" in out
    row = releases.cells(conn.execute("SELECT line FROM releases WHERE version = '0.3.0'").fetchone()[0])
    assert row[3] == "**FHS:** delivery 113; a pipe \\| in it **GEO:** GEO-12, a \\| b<br>second line"
    assert row[4] == "new genesis"
    releases.write(conn, "COM", "0.3.0", date="2026-12-29 (built 2026-12-28)", sha256="`abcd…`", rename="0.3.0-1a2b3c4d")
    text = releases.export(conn)[1]
    assert "| 0.3.0-1a2b3c4d | 2026-12-29 (built 2026-12-28) | MINOR, with the next genesis |" in text
    assert conn.execute("SELECT count(*) FROM release_history WHERE version = '0.3.0-1a2b3c4d'").fetchone()[0] == 2
    with pytest.raises(releases.ReleaseError, match="has a row already"):
        releases.write(conn, "COM", "0.2.5-a9d57ff0", kind="x", rename="0.2.6-a0cc94a0")
    # A new release goes on top; the rest of the doc stays as it was.
    releases.write(conn, "COM", "0.3.1", date="planned", kind="PATCH", needs="nothing")
    text = releases.export(conn)[1]
    assert text.index("| 0.3.1 | planned | PATCH |  | nothing |  |\n") < text.index("| 0.3.0-1a2b3c4d")
    assert text.endswith("| `1a2b…` |\n\nRelease step: see the agreement.\n")
    assert "\r\n" in text  # the 0.2.6 row keeps its own line ending
    # An import cannot give a written row a second one.
    with pytest.raises(releases.ReleaseError, match="written on the board already"):
        releases.import_doc(conn, "claude/releases.md", DOC.replace("| 0.3.0 |", "| 0.3.1 |"), fewer=True, now=T0)


def test_read_list_row_and_prefix(conn):
    assert releases.read(conn) == "No releases on the board yet."
    releases.import_doc(conn, "claude/releases.md", DOC, now=T0)
    listing = releases.read(conn)
    assert listing.index("- 0.3.0 · planned") < listing.index("- 0.2.6-a0cc94a0 · 2026-11-29")
    row = releases.read(conn, "0.2.6")
    assert row.startswith("## 0.2.6-a0cc94a0") and "**Needs:** nothing" in row and "**Binary SHA-256:** `0dbe…`" in row
    assert "imported from claude/releases.md" in row
    with pytest.raises(releases.ReleaseError, match="no release 0.9"):
        releases.read(conn, "0.9")
    with pytest.raises(releases.ReleaseError, match="names 2 rows"):
        releases.write(conn, "COM", "0.2.6-b0000000", date="2026-12-01")
        releases.read(conn, "0.2.6")


def test_needs_kinds():
    assert releases.needs_kind("new genesis (the Next genesis entries added)") == "new genesis"
    assert releases.needs_kind("**new genesis**: the 0.3.0 reset") == "new genesis"
    assert releases.needs_kind("every node at once (a format old peers cannot read)") == "every node at once"
    assert releases.needs_kind("nothing (no Go changed); the 0.3.0 genesis carries X") == "nothing"
    assert releases.needs_kind("nothing; the next genesis carries it") == "nothing"
    assert releases.needs_kind("none") == "nothing"
    assert releases.needs_kind("the user's word on the list") == "unclear"
    assert releases.needs_kind("") == "no Needs line"


def test_draft_gathers_the_notes_since_the_last_release(conn):
    releases.import_doc(conn, "claude/releases.md", DOC, now=T0)
    note = ("- Done: FHS-201.\n- Needs: new genesis (Next genesis: the register)\n- Versions bumped: none\n"
            "- Files: x\n- Touched outside my area: `docs/README.md` (COM's): a row\n- Tests: go test ./...\n"
            "- Docs refreshed: none\n- Open: none")
    logs.import_docs(conn, "FHS", [("docs/design/consensus/smartfhs-integration.md",
                                    "# FHS\n\n## Handoff notes\n\n"
                                    f"### 2026-12-17 · FHS · built on 0.2.6-716122b7: delivery 113\n{note}\n\n"
                                    "### 2026-11-20 · FHS · built on 0.2.4-x: delivery 99\n- Needs: every node at once\n\n"
                                    "## Next\n")], entries_only=True, now=T0)
    logs.write(conn, "P2P", "2026-11-29 · P2P · built on 0.2.6-a0cc94a0: the release's day",
               "- Done: a fix.\n- Needs: nothing\n", now=T0)
    logs.write(conn, "P2P", "built on 0.2.6-a: shnsync/3",
               "- Done: P2P-26c.\n- Needs: every node at once\n- Versions bumped: shnsync/2 to shnsync/3\n", now=T0)
    logs.write(conn, "GLOW", "no node code: the site", "- Done: the page.\n- Open: none\n", now=T0)
    logs.write(conn, "SEC", "a finding", "- Done: secret.\n- Needs: new genesis\n", now=T0)
    logs.set_private(conn, "SEC", True)
    text = releases.draft(conn)
    assert "of 2026-11-29 on (the last release, 0.2.6-a0cc94a0, is of 2026-11-29); the planned row is 0.3.0" in text
    assert "The strongest: **new genesis**, so before 1.0.0 a **MINOR**" in text
    assert "FHS 2026-12-17: new genesis (Next genesis: the register)" in text
    assert "delivery 99" not in text  # before the last release
    assert "- nothing: P2P 2026-11-29" in text  # the release's own day counts
    assert "- every node at once:\n  - P2P 2026-12-22: every node at once" in text
    assert "- no Needs line:\n  - GLOW 2026-12-22:" in text
    assert "- P2P 2026-12-22: shnsync/2 to shnsync/3" in text
    assert "- FHS 2026-12-17: `docs/README.md` (COM's): a row" in text
    assert "a finding" not in text and "**SEC:**" not in text and "Left out, private: SEC's log" in text
    assert "## No note since 2026-11-29" in text and "COM" in text.split("## No note since")[1]
    assert "**FHS:** built on 0.2.6-716122b7: delivery 113 (2026-12-17)." in text
    only = releases.draft(conn, since="2026-12-20", until="2026-12-31")
    assert "FHS 2026-12-17" not in only and "of 2026-12-20 to 2026-12-31" in only
    with pytest.raises(releases.ReleaseError, match="since is a day"):
        releases.draft(conn, since="yesterday")


def test_brief_names_the_releases(conn):
    assert releases.brief_line(conn) == ""
    releases.import_doc(conn, "claude/releases.md", DOC, now=T0)
    assert releases.brief_line(conn) == ("Releases: the last 0.2.6-a0cc94a0 (2026-11-29); 0.3.0 planned. "
                                         "release_read(version) for a row.")
    assert "Releases: the last 0.2.6-a0cc94a0" in board.brief(conn, "PQ", now=T0)


def test_cli_release_and_log_exports(cfg, conn, tmp_path, capsys):
    from shineboard import cli

    doc = tmp_path / "releases.md"
    doc.write_bytes(DOC.encode("utf-8"))
    base = ["--config", str(tmp_path / "none.toml"), "--database", cfg.database]
    assert cli.main(base + ["release", "import", str(doc), "--source", "claude/releases.md"]) == 0
    assert "3 releases imported from claude/releases.md" in capsys.readouterr().out
    out = tmp_path / "out"
    out.mkdir()
    assert cli.main(base + ["release", "export", "--out", str(out)]) == 0
    assert (out / "releases.md").read_bytes() == DOC.encode("utf-8")
    assert cli.main(base + ["release", "draft"]) == 0 and "The release step's draft" in capsys.readouterr().out
    assert cli.main(base + ["release", "list", "--row", "0.2.5"]) == 0 and "## 0.2.5-a9d57ff0" in capsys.readouterr().out
    # The logs for the NAS: from a copy of the database, the private ones left out.
    logs.write(conn, "COM", "a note", "- Done: x", now=T0)
    logs.write(conn, "SEC", "a finding", "- Done: secret", now=T0)
    logs.set_private(conn, "SEC", True)
    nas = tmp_path / "nas"
    nas.mkdir()
    assert cli.main(base + ["log", "export", "--all", "--skip-private", "--dir", str(nas)]) == 0
    files = list(nas.iterdir())
    assert len(files) == 1 and "a note" in files[0].read_text() and "secret" not in files[0].read_text()
    every = tmp_path / "every"
    every.mkdir()
    assert cli.main(base + ["log", "export", "--all", "--dir", str(every)]) == 0
    assert len(list(every.iterdir())) == 2
