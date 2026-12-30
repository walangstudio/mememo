# Changelog

## 2.7.0 - 2026-12-30

From a benchmark of 59 real memory misses mined from real Claude and Codex session logs (2.6.1: 43 of 59 vs 38 for the native memory files; three runs each). No-model check on the same memory: the line that answers reaches the prompt in 36 of 59 cases, 2.6.1 in 23.

- Recall adds, under each section it shows, up to 3 lines of that whole note (every section of a prose file, every piece of a card) that match the most prompt words (at least 2), best first, round robin over the notes, up to 2000 chars in all and never past the hook's size limit beside live-git output. A line from a section of another date shows that date. When it adds lines, the header says they were picked for shared words and to search unless a note states the answer outright: on the first dev build, longer excerpts made answers skip the lookup. The answer often sat in a section that matched fewer words than the one search picked, since a file's description and title match all its sections alike.
- `import --facts` skips MEMORY.md lines that are only a short bold label and topic-file links (`**Billing** - [Rates](rates.md), [Refunds](refunds.md)`): 23 of 33 imported lines were such (17 are now skipped; lines with words of their own stay), and as pins they crowded session start down to 5 listed files (15 now).
- The `vectors` extra pins `tokenizers<1`: the 1.0 release candidates moved `encode` off `Tokenizer`, so the vector process failed to start and recall fell back to keywords.

## 2.6.1 - 2026-12-28

From a second field-test run: 2.6.0 scored 17 of 22 against 20 for an organized MEMORY.md; this build scored 21 of 22, level with it (one run).

- Pinned block is compact: rules are bare lines, facts carry their date and id (to supersede them). Pins share 6500 chars; at 130-char claims that holds 31 facts where 2.6.0 held 29.
- A pinned note with more than its claim ends with `details: show <id>`: the detail is one command away (field test: 2 of 3 misses were in a pinned note's body).
- The pinned block says pins hold even when a request assumes otherwise, and to say so before acting.
- Search matches common short forms and their long forms both ways (prod/production, db/database, env, repo, config, ...), a short form only as a whole word, singular or plural: `app` does not match `apply`, nor `prod` `product`.
- `status` conflicts pair notes that differ only in values (numbers, versions, dates); names with digits (ticket keys, `svc1`) no longer count as values; versions with a prefix or suffix (`r4.2`, `py3.12`, `4.2-beta`, `2.6.1-rc.2`, `1.2.3rc1`), negatives and units (`100mbps`) do.
- Session start budgets by the real length of the install command (the protocol and capture notice repeat it): a long path shows fewer pins instead of passing 10000 chars.

## 2.6.0 - 2026-12-25

Pinned notes: rules and current facts that load at every session start, whatever the prompt says. From a real-work field test where a curated MEMORY.md beat mememo because a rule worded unlike the question never surfaced.

- `add --pin`, `mememo pin <id> [--undo]`, `notes --pinned`. Pinned notes open the session-start context (`<mememo-pinned>`), rules first, then facts newest first, with dates and ids. A fact older than 14 days is marked `(check: N days old)`.
- A note that replaces a pinned one (`--supersedes`, `supersede`, same keys, or capture) takes its pin, in the same write as the link.
- Pins of a lane and global share 6000 chars. Past that `add --pin` saves the note unpinned and says so. Session start as a whole stays under 9500 chars: Claude Code 2.1.358 shows hook context over 10000 chars only as a 2 KB preview, which would hide every note.
- Recall leaves out pinned notes session start showed, before ranking, so they take no place. Pins cut at session start, or pinned later, are recalled as usual; a pinned card with a body still brings it.
- `import <folder> --facts` turns MEMORY.md list items into dated notes, pinned while the budget lasts: wrapped lines joined, code, comments and index lines pointing at the folder's topic files skipped (a topic that differs is named to merge by hand), items under a rules heading saved as rules, a leading date kept (never later than the file). Idempotent.
- `status` lists possible conflicts: live notes with the same first two keys, or that differ only in their values.
- A prompt over 12 words searches on its rarest words that some note has, so a pasted log cannot push the telling name out.
- Capture no longer loses a turn when one process spools two events in the same clock tick (Windows clocks are coarse): the second was written over the first, or, once the first was applied, skipped as already applied.
- Field bench (`bench/field.py`, no model): 70 facts plus 5 rules worded unlike their questions, short and long-paste questions: native organized 145/145, mememo 2.5 141/145, mememo with pins 145/145. At 300 facts native's 200-line cap drops facts: 408/605, mememo with pins 605/605. History notes never marked as replaced still arrive beside the current one (dated); `status` lists them to supersede.

## 2.5.0 - 2026-12-18

Switch mememo on and off from Claude, and take memory out and back in as plain markdown.

- `/mememo on`, `/mememo off`, `/mememo status` in Claude Code. `install` writes the command to `~/.claude/commands/mememo.md` (never over a `/mememo` of your own); `mememo on` and `mememo off` do the same from a terminal. Off removes mememo's hooks and gives Claude its own memory back; on puts them back as they were, bound to the same memory home. The command may only run mememo. New sessions pick up the change.
- `mememo uninstall` (what off runs) takes out only mememo's hooks, keeps every other hook, also one in the same entry, and puts back the `autoMemoryEnabled` value install replaced. A value you set yourself stays. A file with no mememo hooks is left untouched. Memory files stay.
- `mememo export <folder>` copies every memory file out as plain markdown, keeping its folder. `--lane <lane>` copies one lane flat and lists the new files in the folder's `MEMORY.md` (made if missing), so the folder works as a Claude memory folder. Files already there are kept; a folder inside the memory home is refused.
- `mememo import <folder> --tree` brings a whole export back. Files already there are kept, and the ones whose content differs are named so you can merge them. Folders that are not lanes are named and skipped. Linked files are never copied.
- `install` and `uninstall` refuse a settings file they cannot read as one, read files saved with a BOM, back up before writing (newest five kept), replace the file in one step and keep a linked settings file linked. `--settings` defaults to `$CLAUDE_CONFIG_DIR/settings.json` when that is set.
- Codex: not yet. Its memory and hooks are configured differently; it follows.

## 2.4.1 - 2026-12-18

- Capture no longer starts analysing while a hook is still writing a prompt made in the same clock tick. Python 3.10 on Windows ticks in half milliseconds, so this could happen there.
- With vectors on, a read that only opens the index no longer counts as a change, so the worker stops re-syncing after its own writes. A commit seen in the -shm header before the -wal settles is no longer missed.
- Replacing a damaged index waits briefly for files Windows reports busy instead of failing.

## 2.4.0 - 2026-12-16

Recall finds the right note more often and never shows less than 2.3.0 did.

- Every note 2.3.0 would inject still arrives, laid out as before, except notes that only share a name the question asks about (see below). Search adds at most two more, only in room that is left.
- `add --keys "subject, attribute, more words"` gives a card words to be found by. Keys are searched like the claim and shown by `search`, not in the injected notes.
- A new card whose first two keys match a live card of the same type in the same lane replaces it on its own when that card is not a rule and its body adds nothing to its claim. `add` prints what it linked and lists other matches; `--no-supersede` keeps both. Capture does the same and never hides a card newer than what was said.
- A question that names a two-word name ("Heron Analytics") gets the notes that name it first and its sibling ("Heron ERP") last.
- When no note matches, one line says memory has nothing, so a remembered fact is unknown. With vectors on, a question naming something whose every match only shares the name gets that line (or the matching rules) instead of those notes.
- A note shown only as its claim comes back with its body when a later question needs it. Prompts of one session take turns on what the session was shown, and a clear or compact makes everything new again, also while a prompt is running.
- Memory files are locked by the operating system: a crashed writer no longer holds them.
- Capture hooks write each turn to `spool/` and never wait on `capture.db`. Before, a writer holding it for over 5 seconds (a purge, many agents at once) lost every turn in that time and held each prompt for 5 seconds. A message older than 7 days is never sent for analysis.
- Upgrading: restart running agent sessions and let a running capture finish. One memory home belongs to one build: two builds, or Windows and WSL, on one home are not supported. The first prompts after upgrading, or after going back to an older build, may repeat a note once.

## 2.3.0 - 2026-12-08

Optional search by meaning, optional capture, and separate memories per project. Everything new is off until you turn it on.

- `mememo vectors on` (extra `mememo[vectors]`): finds notes asked with other words through a small local model in a background process. Keyword results stay the fallback. "Latest" questions keep their newest-first path and only ask by meaning when it finds nothing.
- `mememo capture on`: corrections, facts, rules and finished work from your turns are matched to the note they replace and queued for `mememo review`. `capture auto` applies only project facts that are your whole message word for word, one replaced note at a time. Cards carry the day something was said, and an older statement never replaces a newer note.
- `mememo install --home <folder>` binds hooks and the advertised commands to one memory. A global install stays silent in a project bound to another one, also when that project's settings file is damaged.
- In a terminal, `mememo <command>` uses the home the project's settings name for the current folder, unless `--home` or `MEMEMO_HOME` says otherwise, and only if that home was set up on this computer with `install --home`. `mememo status` shows which one and why.
- Security, fixes 2.2.0: a live check could run a program named in the checkout's own git config, or a `git.exe` lying in the project on Windows. The remote is now asked from an empty folder with only your own git config, and programs are never taken from the current folder. Checkouts whose git files include other config, borrow objects from another repository or point to a network share are not read by git.
- Live checks ask only plain https and ssh origins without a password in the address; for others the block says the remote is not asked. Commit titles are no longer shown.
- More kinds of secrets are refused in notes and redacted in captured text, such as `SECRET_KEY=...`, bearer tokens, whole private keys, GitHub, GitLab and Slack tokens, and passwords in any URL.
- `mememo notes <repo|lane> [--json] [--mentions]` lists every live note about a project; `--mentions` adds notes that name it only in their body.
- `mememo sweep --rebuild` rebuilds in place and replaces a damaged index.
- Query words ending in "-ing" match the same notes as the index does.
- `bench/recall.py` measures recall on an invented corpus, with floors in the tests.

## 2.2.0 - 2026-12-08

Branches and tags are read from the remote before answering, not from a note.

- A prompt that asks where a known repo stands ("latest version", "is it pushed", "which branches") gets a `<live-git>` block above the notes: default branch, newest tag, remote branches newest first, local branches that are not on the remote. It tells the agent that the remote wins and to replace the note that disagrees.
- If the remote does not answer within 6 seconds, the block says so and gives the time of the last check.
- Known repos are learned at session start: the checkout you are in, or the ones directly below the folder you start in. Git runs with your existing access and never prompts. Nothing is fetched or written to the checkout.
- Only those prompts wait for the network (about 3 s here, reused for 2 minutes unless you push or fetch). All others are as fast as before.
- `mememo live [repo]` prints the same check for any agent or script.

## 2.1.0 - 2026-12-08

Recall answers "what is the latest" from the newest note instead of the best-worded one.

- State questions ("current version", "status", "where did we stop") list project notes strictly newest first and keep matching rules beside them. With no subject ("where did we leave off?") they mean the current project, and its newest match is always among the notes shown in full.
- The session index shows each file's newest live claim, not its first one, and drops files whose notes are all replaced. Rules from other projects no longer crowd out this project's notes.
- `--supersedes` accepts several refs and memory file paths. A path replaces the prose in that file (notes without an id) unless it is dated later than the card; cards are only replaced by id. Undated prose added to a replaced file stays hidden, so add new facts as cards. Unknown refs are now an error.
- `add` lists older live notes the new card may replace; `mememo supersede <new> <old>...` links them afterwards, `--undo` unlinks.
- Prose notes are dated from their own text, never from the file time, so a copy or git clone does not make them look new. A running log counts as its newest entry. Prose with no date is shown as undated and sorts last.
- Repeating a state question no longer skips the newest note and injects older ones.
- Recalled notes show their age, and the block says the newest date wins and to check the repo before calling something current.
- `bench/hook_latency.py` runs on a temporary copy, never on the live index.
- The first sweep after upgrading rereads every file. No memory file is changed.

## 2.0.0 - 2026-09-25

mememo 2.0: greenfield rewrite as a MEMORY.md replacement. mememo 1.x (code-aware memory MCP, code graph, embeddings) is archived at [walangstudio/mememo-v1](https://github.com/walangstudio/mememo-v1).

- Markdown cards as source of truth, SQLite FTS5 index, history snapshots, supersede links.
- Claude Code hooks: SessionStart digest, per-prompt recall with relevance gate and session dedupe, async Stop sweep.
- CLI: add, search, show, status, sweep, import, restore, install.
- Zero runtime dependencies; prompt hook p50 110-180 ms on Windows.
- Hooks and the agent-facing CLI call the base interpreter directly (`hook.py <args>` is the CLI), bypassing `.exe` launchers that cost up to 8 s per call on Windows.
