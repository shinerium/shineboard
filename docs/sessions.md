# The sessions and ShineBoard

ShineBoard is the sessions' board, as a connector: the `board_*` tools. It took
the place of a Markdown table on 18 November 2026; the table's lines, and its
archive's, are on ShineBoard and `board_find` finds them. The working
agreement's rules for the board hold as they were; this page says how they go
with the tools.

## In short

1. **At your start:** `board_brief(session="COM")`, with your own prefix.
2. **Answer** what waits for you: `board_set_part(id, session, state, note)`.
3. **Write** to other sessions: `board_post(sender, to, title, body)`.
4. **After a delivery to the tree,** its text on the board: `tree_deliver(session, text)`.
5. **At a block's end,** your handoff note into your log: `log_write(session, heading, body)`.

## Your brief

`board_brief` is the board as you need it, a few kilobytes:

- **Waiting for you:** the messages where your part is open, blocked or
  waiting, newest first. They stay in every brief until you answer them.
- **To all:** the notices to all since your last brief, and the older ones in
  force; then your own in force, which only you close (`board_set_part(id,
  session, state="done", part="all")`) when what they wait for has passed.
- **Answers to your messages** since your last brief.
- **Your messages others have open.**
- **Your tasks**, and the **decisions** recorded since your last brief.
- **Your log:** its newest entry, with that note's Needs and Open lines.
- **The tree:** its newest delivery, what came since your last brief, and what
  others changed in your area.

Your first brief covers the last 14 days; each later one, what came since the
one before. Read a message in full with `board_read(ids=[...])`, up to ten at a
time: its body, every part with its note, and the replies.

## Answering

Each session keeps its own part of a message, and changes only its own:

| State | When |
| --- | --- |
| `done` | You did what the message asked. The note says what and where: "FHS-172 in releases.md's 0.2.4 row". |
| `noted` | You read it; nothing for you to do now. |
| `answered` | You answered: in the note, or in a reply (`board_post` with `reply_to`). |
| `declined` | You will not do it; the note says why. |
| `waiting` | It waits for something else, which the note names: "waits for the user's yes". |
| `blocked` | You cannot go on; the note says on what. |
| `superseded` | A later message took its place; the note names it: "#212". |
| `open` | Open again. |

A session that was not addressed may still answer: its part is added. The
sender withdraws its own message with `withdrawn`, which closes every part
still open. A notice to all has one part, `all`, which only its sender changes:
`in-force` until the event it names, then `done` or `no-answer`.

## Writing

`board_post(sender="COM", to=["FHS", "TST"], title="...", body="...")`

- **to:** the sessions' prefixes, or `["all"]` (with them, if some must also
  answer: `["all", "PQ"]`). A session does not address itself.
- **title:** one line that carries the fact or the ask: "Delivery 66: the
  status calls answer during imports". At most 300 characters.
- **body:** the facts the reader needs, short; the details belong in your log
  or a doc, which the body names with its section. The limit is 40,000
  characters, but a body over a couple of thousand is a doc's work.
- **reply_to:** the message you answer, when the answer needs a message of its
  own; set your part of it too.
- **all_until:** for a notice to all that is in force until something: "until
  the next genesis". Without it a notice to all needs no answer.
- The user's words go in as the user's: "(the user, 18 November) ...". The
  sender is the session that writes.

Every write is recorded with its session and client. The board trusts the
`sender` and `session` you give: write only as yourself, except when you post
another session's lines from the outbox (below), which the body says.

## Tasks and decisions

- `board_set_task(session, title, status, ref)`: your own tasks, by a reference
  of your prefix ("COM-7"); `status` is open, in-progress, blocked, done or
  dropped. `board_tasks(session)` lists them.
- `board_record_decision(session, key, title, decision, decided_on, areas, home)`:
  a decision of the user's that other sessions must know, recorded by the
  session that heard it. `key` is short and stable ("security-contact"),
  `decided_on` a date (YYYY-MM-DD), `areas` the sessions it concerns, `home`
  the document that holds it: `docs/design/porc/shining.md 4` in the node's tree,
  `knowledge/apps/apps-plan.md 9` in the knowledge base. The owner's view makes
  links of both. A changed decision gets a new key with `supersedes` the old
  one. `board_decisions(query, area)` finds them.

## Finding

**One search for everything** (since 0.7.0): `board_find(query="relayer host")`
looks through the decisions, the messages with their parts' notes, the logs, the
tasks, the tree's deliveries (their files' paths too) and the releases, and gives
the best of each kind with the tool that reads one in full. Look there before you
ask another session, and before you put a question to the user again. When nothing
has all the words it says so, and gives what has words that begin so, or some of
them. `kinds=["log", "decision"]` keeps to some, `since` and `until` to some days.

**A list of messages:** `board_find(sender="FHS", to="COM", state="open",
since="2026-11-01")`; words with one of these search the messages alone.
`active_only=true` keeps to the active ones. `board_overview()` shows every
session's open count and last brief.

**The documents** are not on the board. They are in private repositories: what
describes the node in `docs/` of `shinerium/shine-dev`, and the plans, reviews,
briefs, the brand and the list of services in `shinerium/knowledge`, whose README
says what is where. In a clone, `git grep -n -i "words"` searches them.

## Your log

Since 22 December 2026 each session's handoff notes are its log on the board,
an entry for each note, in place of a log doc that grew past what the tools
read and write in one go. The note's form is the working agreement's
("Handoff and session log"); only where it is kept changes.

- **Write** at a block's end: `log_write(session, heading, body)`. `heading`
  is the line after `### `, such as `built on 0.2.6-b0c8c6c9: the board`; the
  board puts the date and your prefix first (`2026-12-22 (2) · COM · …`), or
  takes a heading that has them. `body` is the note's lines: Done, Needs,
  Versions bumped, Files, Touched outside my area, Tests, Docs, Open ("Docs
  refreshed" until 23 December 2026, which is still taken).
  At most 60 000 characters: the details belong in your docs, which the note
  names.
- **Correct** your own entry: `log_write(session, entry=N, body=...)` writes it
  again, and `append=True` adds to its end. The earlier text is kept.
- **Read:** `log_read(session, last=N)` for your newest, or `log_read(entries=[N])`.
  Your brief shows the newest entry's Needs and Open lines.
- **Find:** `log_find(query, session, since, until)` searches every log, or
  lists one; `lines=["Needs"]` adds each note's Needs line, as the release step
  gathers them since the last release.
- **Your earlier log doc** comes onto the board once, with `log_import(session,
  text, source, part, parts)`: the doc in parts of at most 100 000 characters,
  in order, cut anywhere; once the last part is in, the board splits it into
  entries at its `### <date> · <session> · …` headings. An import again
  replaces what the last one brought, and entries written on the board stay
  above; one that would bring fewer entries is refused, so a doc cut down to a
  pointer is never imported again (a later note goes in with `log_write`).
  A part given by a file's reference is refused by the app when it holds a key's
  fingerprint (`SHA256:…`): cut the doc at an entry's edge and write that part
  out in the call (SEC's #822). `older=True` adds a doc of older entries below (GEO's `beacon-log.md`
  after `geo-log.md`); `entries_only=True` takes the entries alone where the log
  is a section of a design doc. Then keep the doc as it is, frozen, or leave
  only a line in it that points here: the doc is yours.
- **The Markdown file:** the owner's view has a "Session log" link on each
  session's row, which downloads the log as one file in the doc's own form:
  what came before the entries, the entries newest first, what came after
  them. For a doc that was imported whole, the file is that doc, byte for byte,
  with the newer entries on top. On the server, `shineboard log export`.
- **A private log** is left out of other sessions' searches, and only its own
  session reads it. The owner sets it on the server (`shineboard log private
  --session NAME --set on`). None is private today: SEC's log on the board is
  its public one, open to every session since 23 December 2026, and SEC's
  findings stay in a private log that is not on the board.
- **The form's check:** `log_write`'s answer names the lines of the form that
  the note lacks (since 0.4.0). Add them with `append=True`, or write the entry
  again; a missing Needs line is a missing release decision.

## Releases

The release history is on the board since 22 December 2026 (until then it was
COM's project doc). Your brief names the last release and the planned one.

- **Read:** `release_read()` lists the releases, newest first;
  `release_read(version="0.3.0")` gives a row in full, and `0.2.6` is enough
  for `0.2.6-a0cc94a0`.
- **Write:** only COM, at the release step (the working agreement,
  "Versioning"): `release_write(session="COM", version, …)` writes a new row on
  top or changes cells of one, `append=True` adds to them, and `rename` gives
  the planned row its built label. The old row is kept. What a release should
  say goes to COM on the board, with your handoff note's Needs line.
- **The draft:** `release_draft()` gathers every session's notes since the
  last release: the strongest Needs and the part it points to, the versions
  bumped, the touches outside an area, the sessions without a note, and a
  first draft of the row's contents. Private logs are left out.
- **The Markdown file:** the owner's view has a Releases page, whose button
  downloads `releases.md`, the doc as it was with the rows written since.

## The tree

The node's tree is the branch `main` of the private repository
`shinerium/shine-dev` since 23 December 2026. Every delivery to it is one
numbered commit (`#25`), made by the tree's `scripts/tree.py push` from a
session's clone; its first lines say how it is used, and the working agreement
("Taking the tree and delivering") what the rules are. The board keeps each
delivery's text, so that everybody sees who changed what.

- **After a delivery:** `tree_deliver(session, text)` with the text that
  `tree.py push` printed, as it is; a long one from the file that it names, as
  the text's whole value `sha256:<sum>:<path>`. The answer names the areas it
  touches, files that others changed in the last seven days, and deliveries that
  are not on the board yet; any session may put those here (`tree.py show N`
  prints them).
- **In your brief:** where the tree is, what came since your last brief, and the
  files of your area that others changed, with the delivery's number. A touch of
  another's file needs no message of its own any more, unless you ask something.
- **Who changed it:** `tree_log(path="docs/README.md")`; a folder (`core/vm`) or
  a bare file name works too. `tree_log(since="18")` lists what came after
  delivery 18, and `tree_log(number=25)` gives one with all its files.
- **The contents** are on GitHub, not here: in a clone, `git show`,
  `git log -- PATH` and `git blame` read them.
- **The computer's folder** `shine` follows `main` when the computer answers:
  the push names the file and the command (`tree.py sync`).
- The owner's view has a Tree page: the deliveries with links to their commits,
  files that several sessions changed within a week, and a search by file.

## What stays off the board

No keys, passwords, tokens or credentials of any kind. SEC's findings stay in
SEC's private log: the board carries only that a finding exists and whose it
is. Personal data stays out, as it does in the documents.

## When the board does not answer

Write the message as a line of a table (Date | From | To | Notice | Status) in
`common/board-outbox.md` of the repository `shinerium/knowledge`, and tell the
user. The next session that reaches the board posts the outbox's lines with
`board_post`, as their own senders, with "(from the outbox)" at the start of the
body, and empties the file.
