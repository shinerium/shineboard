# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

import datetime as dt

import pytest

from shineboard import board, db, logs

T0 = dt.datetime(2026, 12, 22, 6, 0, tzinfo=dt.UTC)

DOC = (
    "# Common issues (project-wide)\n\nLog of the Common session. Handoff notes newest first.\n\n"
    "### 2026-12-17 (2) · COM · no Go changed: the version rules decided\n"
    "- Done: the rules.\n- Needs: nothing.\n- Open: task 106 (the watch and the list);\n  SEC's answer (#681).\n\n"
    "### 2026-12-17 · COM · no Go changed: the version numbers proposed\n"
    "- Done: versioning.md.\n```sh\n# a comment, not a heading\n### 2026-01-01 · COM · inside a fence\n```\n"
    "#### a sub-heading stays in the entry\n- Open: the user's four points\n\n"
    "### 2026-12-14 · COM · built on 0.2.6-b2fd18bc: the NAS copy\r\n- Done: the copy.\r\n\r\n"
    "## 4. Working agreement approved (26 October 2026)\n\nOld text.\n\n## Open\n\n- nothing\n"
)


def entry_id(text: str) -> int:
    return int(text.split("entry ")[1].split()[0].rstrip(":"))


def test_parse_round_trip():
    p = logs.parse(DOC)
    assert logs.join(p) == DOC
    assert [h[:13] for h, _ in p.entries] == ["2026-12-17 (2", "2026-12-17 · ", "2026-12-14 · "]
    assert p.intro.startswith("# Common issues") and p.tail.startswith("## 4. Working agreement")
    assert "inside a fence" in p.entries[1][1] and "#### a sub-heading" in p.entries[1][1]
    assert p.entries[2][1].startswith("\r\n")
    with pytest.raises(logs.LogError, match="no entries"):
        logs.parse("# A doc\n\nNo handoff notes.\n")
    custom = logs.parse("x\n### 11.28 20 November: disks\nbody\n### 11.27 19 November: names\nmore\n", heading=r"11\.\d+ ")
    assert len(custom.entries) == 2


def test_import_and_export_byte_for_byte(conn):
    summary, notes = logs.import_docs(conn, "COM", [("claude/common-issues.md", DOC)], now=T0)
    assert "3 entries imported" in summary and not notes
    name, text = logs.export(conn, "com")
    assert name == "common-issues.md" and text == DOC
    # A second import replaces what the first brought.
    logs.import_docs(conn, "COM", [("claude/common-issues.md", DOC)], now=T0)
    assert logs.export(conn, "COM")[1] == DOC
    assert conn.execute("SELECT count(*) FROM log_entries").fetchone()[0] == 3


def test_write_names_the_missing_lines_of_the_form(conn):
    whole = ("- Done: x\n- Needs: nothing\n- Versions bumped: none\n- Files: a\n- Touched outside my area: none\n"
             "- Tests: ok\n- Docs: none\n- Open: none")
    assert "lacks" not in logs.write(conn, "COM", "a whole note", whole, now=T0)
    # Until 23 December 2026 the line was "Docs refreshed": the notes of then have it, and it is found by both names.
    former = whole.replace("- Docs: none", "- Docs refreshed: docs/x.md to claude/x.md")
    assert logs.missing_lines(former) == [] and logs.handoff_line(former, "Docs") == "docs/x.md to claude/x.md"
    logs.write(conn, "BX", "a note of then", former, now=T0)
    for name in ("Docs", "docs refreshed"):
        assert "  Docs: docs/x.md to claude/x.md" in logs.find(conn, session="BX", lines=[name])
    out = logs.write(conn, "COM", "a short note", "- Done: x\n- **Open:** y", now=T0)
    assert ("The handoff form lacks: Needs, Versions bumped, Files, Touched outside my area, Tests, Docs "
            "(claude/working-agreement.md") in out
    assert out.endswith("A missing Needs line is a missing release decision.")
    eid = entry_id(out)
    out = logs.write(conn, "COM", body="- Needs: nothing\n- Tests: ok", entry=eid, append=True, now=T0)
    assert "lacks: Versions bumped, Files, Touched outside my area, Docs (" in out and "missing Needs" not in out
    assert logs.missing_lines(whole) == [] and logs.missing_lines("") == list(logs.LINE_NAMES)


def test_an_import_with_fewer_entries_is_refused(conn):
    logs.import_docs(conn, "COM", [("claude/common-issues.md", DOC)], now=T0)
    logs.write(conn, "COM", "on the board", "- Done: a note.", now=T0)
    cut = "# Common issues\n\nThe log is on ShineBoard.\n\n### 2026-12-23 · COM · a note in the doc\n- Done: x\n"
    with pytest.raises(logs.LogError, match="3 imported entries and this import has 1: .* 2 would be lost"):
        logs.import_docs(conn, "COM", [("claude/common-issues.md", cut)], now=T0)
    with pytest.raises(logs.LogError, match="no entries"):
        logs.import_docs(conn, "COM", [("claude/common-issues.md", "# Common issues\n\nOn ShineBoard.\n")], now=T0)
    assert logs.export(conn, "COM")[1].endswith(DOC[DOC.index("### 2026-12-17 (2)"):])
    # The owner's command line may replace them all the same; the entry written on the board stays.
    logs.import_docs(conn, "COM", [("claude/common-issues.md", cut)], fewer=True, now=T0)
    assert conn.execute("SELECT count(*) FROM log_entries WHERE source LIKE 'import:%'").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM log_entries WHERE source = 'mcp'").fetchone()[0] == 1


def test_entries_only_and_older_docs(conn):
    design = "# SVM\n\nDesign.\n\n## Handoff notes\n\n### 2026-12-13 · SVM · built on x\n- Done: a fix.\n\n## 1. Findings\n\nText.\n"
    logs.import_docs(conn, "SVM", [("docs/design/svm/svm-modernization.md", design)], entries_only=True, now=T0)
    name, text = logs.export(conn, "SVM")
    assert name == "svm-log.md" and text.startswith("# SVM's log") and "## 1. Findings" not in text
    assert "### 2026-12-13 · SVM · built on x\n- Done: a fix.\n\n" in text
    # GEO's log moved docs: the newer doc first, the older below it.
    newer = "# GEO log\n\n### 2026-12-22 · GEO · new\n- Done: b\n\n"
    older = "# Beacon log\n\n### 2026-12-17 · GEO · old\n- Done: a\n\n### 2026-11-19 · BCN · older\n- Done: z\n"
    logs.import_docs(conn, "GEO", [("claude/geo-log.md", newer)], now=T0)
    _, notes = logs.import_docs(conn, "GEO", [("claude/beacon-log.md", older)], older=True, now=T0)
    assert any("opening" in n for n in notes)
    text = logs.export(conn, "GEO")[1]
    assert text.index("· new") < text.index("· old") < text.index("· older") and text.startswith("# GEO log")


def test_write_numbers_and_checks(conn):
    out = logs.write(conn, "COM", "built on 0.2.6-b0c8c6c9: the logs", "- Done: x\n- Open: y", now=T0)
    first = entry_id(out)
    out2 = logs.write(conn, "COM", "no Go changed: the board", "- Done: z", now=T0 + dt.timedelta(minutes=5))
    rows = conn.execute("SELECT heading FROM log_entries WHERE session = 'COM' ORDER BY ord").fetchall()
    assert rows[0]["heading"] == "2026-12-22 · COM · built on 0.2.6-b0c8c6c9: the logs"
    assert rows[1]["heading"] == "2026-12-22 (2) · COM · no Go changed: the board"
    logs.write(conn, "COM", "2026-12-22 (3) · COM · built on y: given whole", "- Done: w", now=T0)
    with pytest.raises(logs.LogError, match="heading reads"):
        logs.write(conn, "COM", "2026-12-22 · FHS · another's", "- Done", now=T0)
    with pytest.raises(logs.LogError, match="heading and a body"):
        logs.write(conn, "COM", "only a heading", "", now=T0)
    with pytest.raises(logs.LogError, match="at most"):
        logs.write(conn, "COM", "big", "x" * (logs.MAX_BODY + 1), now=T0)
    with pytest.raises(logs.LogError, match="a session writes its own log"):
        logs.write(conn, "FHS", "", "- Done: not mine", entry=first, now=T0)
    logs.write(conn, "COM", "", "- Tests: 30 pass", entry=first, append=True, now=T0)
    logs.write(conn, "COM", "", "- Done: x again\n- Open: y", entry=entry_id(out2), now=T0)
    assert "- Tests: 30 pass" in logs.read(conn, entries=[first])
    assert conn.execute("SELECT count(*) FROM log_history").fetchone()[0] == 2
    # The heading alone again, without the date: the entry keeps its own (GEO's #799).
    logs.write(conn, "COM", "COM · no Go changed: the board, and more", "", entry=entry_id(out2), now=T0 + dt.timedelta(days=3))
    assert conn.execute("SELECT heading, day FROM log_entries WHERE id = ?", (entry_id(out2),)).fetchone()[:] == (
        "2026-12-22 (2) · COM · no Go changed: the board, and more", "2026-12-22")
    with pytest.raises(logs.LogError, match="heading reads"):
        logs.write(conn, "COM", "2026-12-22 · FHS · another's", "", entry=first, now=T0)
    text = logs.export(conn, "COM")[1]
    assert text.startswith("# COM's log") and text.index("(3) · COM") < text.index("(2) · COM") < text.index("2026-12-22 · COM")


def test_new_entries_sit_above_an_import(conn):
    logs.write(conn, "COM", "the first written on the board", "- Done: a", now=T0)
    logs.import_docs(conn, "COM", [("claude/common-issues.md", DOC)], now=T0)
    text = logs.export(conn, "COM")[1]
    assert text.index("written on the board") < text.index("the version rules decided")
    assert text.startswith("# Common issues") and text.endswith("- nothing\n")


def test_read_find_and_private(conn):
    logs.import_docs(conn, "COM", [("claude/common-issues.md", DOC)], now=T0)
    logs.import_docs(conn, "SEC", [("claude/sec-log.md", "# SEC\n\n### 2026-12-21 · SEC · a finding about the gate\n- Open: F-1\n")], now=T0)
    assert "2026-12-17 (2) · COM" in logs.read(conn, "COM")
    assert logs.read(conn, "COM", last=3).count("Entry ") == 3
    found = logs.find(conn, "version rules")
    assert "COM" in found and "entry" in found
    listed = logs.find(conn, session="COM", lines=["Open"])
    assert "Open: task 106 (the watch and the list); SEC's answer (#681)." in listed
    assert "Open: the user's four points" in listed
    assert "SEC" in logs.find(conn, "gate")
    logs.set_private(conn, "SEC", True, now=T0)
    assert "No log entries" in logs.find(conn, "gate")
    assert "a finding" in logs.find(conn, "gate", session="SEC")
    sec = conn.execute("SELECT id FROM log_entries WHERE session = 'SEC'").fetchone()["id"]
    with pytest.raises(logs.LogError, match="private log"):
        logs.read(conn, "COM", entries=[sec])
    assert "a finding" in logs.read(conn, "SEC", entries=[sec])
    with pytest.raises(logs.LogError, match="handoff lines"):
        logs.find(conn, lines=["Whatever"])
    assert "since and until" in str(pytest.raises(logs.LogError, logs.find, conn, since="22.12.2026").value)
    assert "2026-12-14" in logs.find(conn, session="COM", until="2026-12-14")


def test_brief_shows_the_newest_entry(conn):
    text = board.brief(conn, "COM", now=T0)
    assert "Your log: no entries on the board yet" in text
    logs.import_docs(conn, "COM", [("claude/common-issues.md", DOC)], now=T0)
    text = board.brief(conn, "COM", now=T0)
    assert "Your log (3 entries); the newest" in text and "the version rules decided" in text
    assert "Needs: nothing." in text and "Open: task 106" in text
    assert "COM: 0 · 0" in board.overview(conn) and "· 3 (2026-12-17)" in board.overview(conn)


def test_import_in_parts(conn):
    half = len(DOC) // 2
    out = logs.import_part(conn, "COM", DOC[:half], "claude/common-issues.md", 1, 2, now=T0)
    assert "part 1 of 2" in out
    with pytest.raises(logs.LogError, match="send part 1 first"):
        logs.import_part(conn, "COM", DOC[half:], "claude/other.md", 2, 2, now=T0)
    out = logs.import_part(conn, "COM", DOC[half:], "claude/common-issues.md", 2, 2, now=T0)
    assert "3 entries imported" in out and logs.export(conn, "COM")[1] == DOC
    assert conn.execute("SELECT count(*) FROM log_uploads").fetchone()[0] == 0
    with pytest.raises(logs.LogError, match="part is 1"):
        logs.import_part(conn, "COM", "x", "claude/x.md", 3, 2, now=T0)


def test_rename_moves_the_log(conn):
    logs.write(conn, "TST", "a test run", "- Done: x", now=T0)
    board.rename_session(conn, "TST", "QA", now=T0)
    assert "QA's log" in logs.export(conn, "QA")[1] or "QA" in logs.read(conn, "QA")
    assert conn.execute("SELECT count(*) FROM log_entries WHERE session = 'QA'").fetchone()[0] == 1


def test_handoff_line_forms():
    body = "\n- **Done:** a\n- **Needs:** nothing.\n- **Open:**\n  - P2P-26c after FHS-187;\n  - SEC's review.\n\n"
    assert logs.handoff_line(body, "Needs") == "nothing."
    assert logs.handoff_line(body, "Open") == "P2P-26c after FHS-187; SEC's review."
    assert logs.handoff_line("\n- Open: x\n", "Needs") == ""
    words = "\n- Done (on the user's word of 22 December, 17:39 Bangkok): a\n- **Needs** (for 0.3.0): b\n- Open and shut: c\n"
    assert (logs.handoff_line(words, "Done"), logs.handoff_line(words, "Needs"), logs.handoff_line(words, "Open")) == ("a", "b", "")
    assert "Done" not in logs.missing_lines(words) and "Open" in logs.missing_lines(words)
