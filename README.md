# mememo 2.0

Unlimited, fast, local memory for coding agents. Replaces Claude Code's `MEMORY.md`, which only loads the first 200 lines / 25KB and shares one file per launch directory.

> mememo 2.0 is a rewrite. The 1.x code-aware memory MCP server (code graph, embeddings, comprehension tools) is archived at [walangstudio/mememo-v1](https://github.com/walangstudio/mememo-v1).

- **Never forgets.** Markdown files are the source of truth. Edits are snapshotted to `history/`, superseded and deleted facts stay searchable (`--all`) and restorable.
- **No hallucinated recall.** Memories are stored verbatim, never summarized. Every recalled note carries its card id, date and path, and the block tells the model to say "don't know" when memory is silent.
- **Pinned rules and current facts.** Pinned notes load at every session start and after compaction, whatever the prompt says, so a rule worded unlike the question still applies. `import --facts` turns a curated MEMORY.md into dated pins.
- **Latest wins.** Ask for a version or status and the newest note comes first. Each note shows its age, and replaced notes drop out of recall and the session index.
- **Checks the remote.** Ask whether something is pushed, or which version a repo is on, and mememo reads its branches and tags live and puts them above the notes. If the remote cannot be reached, it says when it last looked. Only https and ssh origins without a password in the address are asked.
- **Finds notes asked with other words (optional).** A small local model matches by meaning: 34 of 44 reworded questions found in the top five on a real memory, against 12 with keywords. Very loose rewording still misses, because the cut-off favours silence over wrong notes.
- **Catches what you forget to save (optional).** Corrections and decisions from your messages are matched to the note they replace and wait for your OK.
- **Fast.** One stdlib Python process per prompt: p50 110-180 ms, p95 150-410 ms end to end on a loaded Windows dev box; the SQLite FTS5 query is 5-10 ms of that. Only prompts about where a repo stands wait for its remote.
- **Nothing to fail at startup.** No MCP server, no dependencies, no `.exe` launcher shim, and no background process unless you turn on vectors or capture. The hook fails open: a broken index never blocks a prompt.

## How it works

| Event | What mememo does |
|---|---|
| SessionStart | Sweeps changed files into the index, injects every pinned note (`<mememo-pinned>`, up to 6500 chars: rules as bare lines, then current facts with their dates and ids, newest first; a note with more than its claim says `details: show <id>`), then the save protocol plus a budgeted index (rules first, then this project, then recent), all under 9500 chars: Claude Code shows a hook's context over 10000 chars only as a 2 KB preview |
| UserPromptSubmit | BM25 search over ~700-char chunks, injects up to 6 relevant notes plus at most 2 a sharper search adds (top 3 with verbatim body), then, up to 2000 chars in all, at most 3 lines under each shown section, taken from any section of its note, that match the most prompt words (2 or more), with their date when it differs, and a note to search when none answers outright; skips notes already shown this session (except for state questions). When no note clears the relevance gate it injects one line: memory has nothing, so a remembered fact is UNKNOWN unless the code or the user says otherwise. When a question names something mid-sentence ("Heron Analytics") and every match only names it and is, by vector search, far from it in meaning, it gets only the matching rules, or that line when no rule matches. Without vectors nothing is held back. Adds a live `git ls-remote` summary when the prompt asks where a known repo stands |
| Stop (async) | Sweeps files the agent edited. With capture on, starts a background run when enough turns wait |

A memory is a card inside a topic file:

```
## The lighthouse staging database is on port 7000 (moved from 6543 on 2026-09-25).
id: m-d7eba12ad | date: 2026-09-25 | supersedes: m-d7ae7bb40
User said on 2026-09-25: "the lighthouse staging database moved again, now to port 7000." ...
```

`keys` (from `add --keys`) are searched like the claim, and shown by `search` but not in the injected notes: the subject, the attribute, and words a later question may use that the claim lacks. A question that names a two-word name ("Heron Analytics") gets the notes that name it first and its sibling ("Heron ERP") last; it still gets every note it would get without the name. A new card whose first two keys match a live card of the same type in the same lane supersedes it automatically when that card is not a rule and its body adds nothing to its claim (empty, or a quote or restatement of it); `add` prints what it linked and lists any other match as a possible older version, `--no-supersede` keeps both, and capture does the same with the keys its model proposes, never hiding a card newer than what was said. A card of another type than its file carries `type:` in its header.

Plain markdown (for example imported Claude topic files) works too: it is chunked by paragraph.

## Pinned notes

Search finds a note only when the prompt's words (or meaning, with vectors) reach it. Rules that must never break and the current state (release and its dates, branches, environments, finished investigations) should not depend on that: pin them, and they load at every session start and after every compaction, like the top of a well-kept MEMORY.md.

```
mememo add --type feedback --topic rules --claim "Never query prod during a release" --pin
mememo pin m-... [--undo]
mememo notes --pinned
mememo import ~/.claude/projects/<project>/memory --facts   # MEMORY.md's list items as dated, pinned notes
```

- A note that replaces a pinned one (`--supersedes`, `supersede`, same keys, or capture) takes its pin when the budget has room, and says so when it has not.
- Pins of this lane and global share 6500 chars (~1.6k tokens: about 31 facts of 130 chars, more if shorter; less with a very long install or home path, which session start repeats). Short claims fit more. Over that, `add --pin` saves the note unpinned and says so; pins added past it by hand are cut at session start with a line saying how many, and are recalled per prompt like any note.
- A pinned fact older than 14 days is marked `check: N days old` beside its date; rules are not.
- Per-prompt recall leaves out the pinned notes session start showed, before it ranks, so they take no place; a pinned card with a body still brings the body. `mememo status` lists possible conflicts: live notes with the same first two keys, or that differ only in their values.
- `--facts` reads list items and plain lines (indented or lower-case continuation lines joined), skips code, comments and index lines that point at the folder's topic files: a link first, or a short bold label and a list of links with no words of their own. A topic that differs from the lane's copy is named to merge by hand, its index line with it. Items under a heading naming rules, never, always, must or guardrails become rules and get pins first. A date a line starts with is its date (never later than the file); otherwise the file's.
- A long prompt searches on its 12 rarest words that some note has, not its 12 longest, so pasted text cannot push the telling word out.
- Keep commands that must never run (prod during a release) out of reach with a PreToolUse guard hook; memory can remind, not block.

Layout under `~/.mememo` (`MEMEMO_HOME`): `memory/global/`, `memory/repos/<owner>/<repo>/`, `memory/dirs/<slug>/`, `index.db` (rebuildable), `live/` (known checkouts and last checks), `capture.db` (queued turns and proposals), `spool/` (turns not yet in `capture.db`), `history/`, `hook.log`.

## Install

```
uv tool install git+https://github.com/walangstudio/mememo
mememo import ~/.claude/projects/<project>/memory   # optional: bring existing Claude memory
mememo install                                       # hooks into ~/.claude/settings.json, autoMemoryEnabled=false
```

`install` backs up the settings file and wires hooks to the base interpreter directly (`pythonw.exe -I -S .../hook.py`). The injected save protocol gives the agent the same fast path for CLI calls (`python.exe -I -S .../hook.py add ...`); the `mememo` launcher works for humans but can take seconds per call on Windows.

Switch off and back, in Claude Code or a terminal:

```
/mememo off            # or: mememo off. Hooks out, Claude's own memory back; memory files kept
/mememo on             # or: mememo on
/mememo status
```

The change applies to sessions started afterwards. Move memory as plain markdown:

```
mememo export ~/mememo-export                                    # every memory file, folders kept
mememo export ~/.claude/projects/<project>/memory --lane <lane>  # one lane flat, with a MEMORY.md index
mememo import ~/mememo-export --tree                             # another machine or home: a whole export
```

Export and import never overwrite a file; import names the ones that differ. `dirs/<slug>` lanes hash the folder path, so on another machine they match only the same path; move notes you need there into `global` or `repos/<owner>/<repo>`.

After upgrading, restart running agent sessions and let a running capture finish (`capture.lock` gone). One memory home belongs to one mememo build: don't share it between builds, or between Windows and WSL. Going back to an older build repeats notes already shown once.

## Search by meaning

```
uv tool install --force "mememo[vectors] @ git+https://github.com/walangstudio/mememo"
mememo vectors on        # downloads a 24 MB model once; --from <folder> for machines without internet
mememo vectors status | off
```

A background process on 127.0.0.1 keeps the model loaded (about 110 MB), starts when needed and exits after 30 idle minutes. If it is missing or slow, the prompt gets keyword results. Nothing is sent anywhere.
A bare question without a subject ("what is the status?") only matches this project's and global notes. `mememo sweep --rebuild` also repairs a damaged vector table.

## Capture

```
mememo capture on        # review mode: every proposal waits for you
mememo review            # list; then: review accept|reject <numbers|all>, review undo <number>
mememo capture status | run | auto | off
```

Off by default. Needs the `claude` CLI signed in to a subscription: waiting turns go through Haiku (is there a correction, fact, rule or finished work?) and Sonnet (which old note does it replace?), at most 40 calls a day. Your messages and the end of the agent's replies are stored in `capture.db` (readable by the owner only on Linux and macOS) with secrets redacted and control characters removed. Hooks never wait on `capture.db`: each message is first written, already redacted, as one file in `spool/`, and moved into `capture.db` when it is free, so many agents at once, or a long purge, lose no turn and slow no prompt.

- Deletion: messages older than 7 days are deleted, checked at most once a day at session start (also with capture off), after agent replies while capture is on, and by `capture status` and `review`. A message that a waiting proposal refers to stays until you accept or reject that proposal. The deletion first applies every message still waiting in `spool/`, so an old one is blanked like the rest and is never sent for analysis; one that cannot be applied yet (another process is applying it, or it is still locked) stays until it is. Files a hook left half-written or that could not be read (`.bad`) go after 7 days. `mememo capture off` deletes everything in `spool/`, every other message and every rejected, known or undone proposal at once; deleted rows are overwritten and the file is compacted, so the text is not left in `capture.db` or its `-wal` file. Notes you accepted stay in `memory/` and `history/`.

- Every proposal carries a verbatim quote, and code checks that it is in the turn. Pasted blocks, system text and messages from other agents are never evidence.
- `auto` saves a project fact only when the note is your whole message, word for word, and replaces at most one note. A reworded fact waits. Rules, preferences, anything touching them, the agent's own reports ("merged", "released") and doubtful matches always wait.
- Messages over 300 characters, with more than 3 lines or with a link may hold a paste nobody tagged, so in `auto` they wait too.
- Review guards against mistakes, not against an agent. An agent that can run commands can also run `mememo add` or `review accept`; the session note tells it to act only on numbers you name in the conversation, and nothing enforces that.
- Not perfect: on 24 updates of real notes it replaced the right one 22 times in one run and 20 in another. Start with `on`, not `auto`.

## Separate memories

```
mememo install --settings <project>/.claude/settings.json --home ~/.mememo-work
```

Hooks and every command the agent is given are bound to that folder. Claude Code runs the user's and the project's hooks side by side, so the global hook looks for a mememo hook in the project's own `.claude/settings.local.json` and `settings.json` (at or above `CLAUDE_PROJECT_DIR` and the hook's folder) and stays silent when it finds one bound to another home. When both use the same home, only one of them answers. Reinstall older project installs to get this.

- Start Claude inside the project. If the folder belongs to a bound project but Claude was started above it, that project's own hook is not loaded, so nothing answers there.
- If the check itself fails, for example because a settings file with hooks is cut off, the hook says nothing and writes an `ERROR binding` line to `hook.log`.
- In a terminal, `mememo <command>` picks the home in this order: `--home <folder>`, then `MEMEMO_HOME`, then the home the project's settings name for the current folder, then `~/.mememo`. `mememo status` shows which one and why. Project settings can only name a home you set up here with `install --home` (listed in `mememo-homes.json` next to your Claude settings), so a downloaded project cannot bring its own memory; otherwise the command stops and says so. `install` is never redirected.
- Home folders cannot contain a double quote, backtick, dollar sign or percent sign.

## Commands

```
mememo add --type feedback --topic ci --claim "Run clippy before push" --body "..." [--keys "subject, attribute, more words"] [--no-supersede] [--lane global|here] [--supersedes m-...,global/old.md] [--pin]
mememo pin m-... [--undo]   # load at every session start
mememo supersede m-new m-old global/old.md   # a path replaces that file's prose, never its cards
mememo search "query" [--full] [--all]
mememo live [repo]   # branches and tags on the remote, now
mememo notes <repo|lane> [--json] [--mentions]   # every live note about a project; --mentions: also ones that only name it in their body
mememo notes --pinned   # pinned notes of this folder's lane and global
mememo show m-d7eba12ad | global/ci.md
mememo status        # counts, lane, hook p50/p95, recent hook errors, possible conflicts
mememo sweep [--rebuild]
mememo restore global/ci.md [-n 0]
```

## Development

```
pytest -q tests
python bench/hook_latency.py 40
python bench/recall.py   # recall on an invented corpus; tests/test_recall.py holds the floors
ruff check src tests bench && black --check src tests bench
```
