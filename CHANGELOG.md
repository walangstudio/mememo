# Changelog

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
