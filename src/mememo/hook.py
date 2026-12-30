"""Agent hook entrypoint. Run as: python -I -S <this file>. Stdlib only, always exits 0 (fail open)."""

import contextlib
import json
import os
import sqlite3
import sys
import time

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # after stdlib: backports can't shadow it

from mememo import binding, index, live, search, store, vectors  # noqa: E402

DEFAULT_HOME = store.home()  # what a hook without --home uses, before any binding


def _seen_file(sid):
    return os.path.join(store.home(), "sessions", "".join(c for c in sid if c.isalnum() or c in "-_") + ".txt")


def _marks(path, gen):
    """(marks of generation gen, whether the file holds others) of a session file, each mark written "<gen>:<mark>":
    a bare id is what main marks (origin/main writes it bare, as generation 0), "!id" HEAD showed whole, "~id" HEAD
    showed as its claim alone. Unreadable is empty, all of it: recall matters more than not repeating a note. Bytes
    that are not text, or a torn last mark (dropped), say the file holds others, so it is written over."""
    try:
        with open(path, "rb") as f:
            data = f.read()
        words = data.decode("utf-8").split()
    except FileNotFoundError:
        return set(), False
    except (OSError, UnicodeDecodeError) as e:
        _warn(f"ERROR session read {e}")
        return set(), isinstance(e, UnicodeDecodeError)
    torn = bool(data) and not data.endswith(b"\n")
    pairs = [w.split(":", 1) if ":" in w else ("0", w) for w in (words[:-1] if torn else words)]
    mine = {m for g, m in pairs if g == str(gen)}
    return mine, torn or len(mine) < len(pairs)


def _generation(seen_path, prune=False):
    """The session's generation: the largest name in <seen>.clears/, where each clear makes a file named by an id
    larger than any before it (_forget), or 0 before any clear. A clear takes no lock and deletes nothing, so it is
    never lost in a write it races; marks planned under an earlier generation are void. prune, under the session lock,
    removes every clear file but the newest, which no clear lowers. None: it cannot be told."""
    d = seen_path + ".clears"
    try:  # ponytail: one listdir of a dir pruned to one file per prompt
        ids = {n: int(n) for n in os.listdir(d) if n.isascii() and n.isdigit()}
    except FileNotFoundError:
        return 0
    except OSError as e:
        _warn(f"ERROR session read {e}")
        return None
    gen = max(ids.values(), default=0)
    for name, n in ids.items() if prune else ():
        if n < gen:
            with contextlib.suppress(OSError):
                os.remove(os.path.join(d, name))
    return gen


def _warn(line):
    print(f"mememo: {line}", file=sys.stderr)
    _log(line)


def _prompt(data):
    lane = store.lane_for(data.get("cwd"))
    con = index.connect(readonly=True)
    prompt = data.get("prompt") or ""
    sid = data.get("session_id") or ""
    pinned = _pins_shown(sid) if sid else set()
    plain = []  # what origin/main's pipeline returns here
    skip = set() if search.is_state(prompt) else {i for i in pinned if i[:1] != "+"}  # state: newest, pinned or not
    hits = search.search(con, prompt, lane, unknown=True, _main=plain, skip=skip)
    search.focus(con, hits, prompt)
    con.close()
    # Said out loud: without it a model guesses, or writes a lookup it cannot run. Not for notes shown earlier.
    nothing = search.NOTHING_PINNED if pinned else search.NOTHING
    block = "" if hits or not search.terms(prompt) else nothing
    # A repeated "what is the latest" must not skip the newest note and answer from the older ones.
    remember = sid and (hits or plain) and not search.is_state(data.get("prompt") or "")
    shown, full = [], []
    lv = _live(data, lane)
    limit = search.SESSION_CHARS - len(lv) - 1  # the agent sees both; over 10000 chars only a preview
    if not remember:
        block = block or search.recall_block(hits, shown=shown, limit=limit)
        return "\n".join(filter(None, (lv, block))), len(shown)
    seen_path = _seen_file(sid)
    with contextlib.ExitStack() as held:  # prompts of one session run one at a time: read, plan, write
        try:
            os.makedirs(os.path.dirname(seen_path), exist_ok=True)
            held.enter_context(store._locked(seen_path))  # a dead holder's lock is freed by the OS: no stale wait
            locked = True
        except OSError as e:  # recall still goes out; marks are only written under the lock
            _warn(f"ERROR session lock {e}")
            locked = False
        gen = _generation(seen_path, prune=locked)
        locked = locked and gen is not None  # an unknown generation reads nothing and marks nothing
        marks, others = _marks(seen_path, gen) if gen is not None else (set(), False)
        # what main shows here: its own hits it has not returned before in this session, laid out as main lays them out
        base = [h for h in plain if h["id"] not in marks]
        hits = [h for h in hits if "!" + h["id"] not in marks]
        again = {m[1:] for m in marks if m.startswith("~")}  # comes back only when it can now show its body
        block = block or search.recall_block(hits, shown=shown, full=full, base=base, again=again, limit=limit)
        whole = {h["id"] for h in full}
        # main marks every hit it returns; HEAD marks only what the block holds, and how
        new = [h["id"] for h in base] + [("!" if not h["body"] or h["id"] in whole else "~") + h["id"] for h in shown]
        try:
            if locked:  # a file that holds older generations, or bytes that are not text, is written over
                with open(seen_path, "w" if others else "a", encoding="utf-8") as f:
                    f.write("".join(f"{gen}:{m}\n" for m in ([*marks, *new] if others else new)))
        except (OSError, UnicodeError) as e:
            _warn(f"ERROR session write {e}")
    return "\n".join(filter(None, (lv, block))), len(shown)


def _pins_shown(sid):
    """Card ids of the pinned notes this session's start showed whole: search leaves them out before it ranks, so
    they take no place a note the agent has not seen could have. Unreadable is none: a repeat beats a miss."""
    try:
        with open(_seen_file(sid) + ".pins", encoding="utf-8") as f:
            return set(f.read().split())
    except (OSError, UnicodeError):
        return set()


def _bare_pins(con, ids):
    """The pinned cards shown: bare when every chunk is only its claim (showing the claim showed all of it)."""
    rows = con.execute(
        f"select card_id, claim, body from chunks where current=1 and card_id in ({','.join('?' * len(ids))})",
        list(ids),
    ).fetchall()
    full = {c for c, t, b in rows if not index._bare(t, b or "")}
    return sorted({c for c, _, _ in rows} - full) + sorted("+" + c for c in full)  # "+": shown, but has a body


def _mark_pins(sid, bare):
    """Every session start (also after a clear or compact) writes what it showed. A pinned card with a body is not
    listed: recall may bring the body. Pins added later, or cut at session start, are recalled as usual."""
    if not sid:
        return
    path = _seen_file(sid) + ".pins"
    if not bare and not os.path.exists(path):
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write("\n".join(bare))
        os.replace(path + ".tmp", path)
    except OSError as e:
        _warn(f"ERROR session pins {e}")


def _live(data, lane):
    try:  # notes must still arrive when the check breaks
        repo = live.wanted(data.get("prompt") or "", lane)
        return live.block(repo) if repo else ""
    except Exception as e:
        _log(f"ERROR live {type(e).__name__}: {e}")
        return ""


def _forget(seen_path):
    """A clear starts a new generation by making one new file (_generation) and returns its id; a prompt that planned
    before it, and writes after it, writes marks of the old generation, which no later prompt reads. The memory index
    must still arrive. Not an append to the session file: on Windows an append is a seek and a write, which a racing
    write loses. A generation that cannot be read drops the clear, logged; prompts that cannot read it read no marks."""
    try:
        os.makedirs(seen_path + ".clears", exist_ok=True)
        gen = _generation(seen_path)
        if gen is None:
            return None
        n = max(time.time_ns(), gen + 1)  # never an id used before, also when the clock steps back
        while True:
            try:  # two clears at once: each gets its own id
                os.close(os.open(os.path.join(seen_path + ".clears", str(n)), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            except FileExistsError:
                n += 1
                continue
            newest = _generation(seen_path)
            if newest is None or newest <= n:
                if os.path.exists(seen_path):  # so a clear file removed by hand revives no marks
                    with contextlib.suppress(OSError), store._locked(seen_path, wait=0):  # busy: generations void them
                        open(seen_path, "w").close()
                return n
            n = newest + 1  # a clear that picked its id later made it first: this one must come after it
    except OSError as e:
        _warn(f"ERROR session clear {e}")


def _session_start(data):
    sid = data.get("session_id") or ""
    if sid and data.get("source") in ("clear", "compact"):
        _forget(_seen_file(sid))
    try:
        live.remember(data.get("cwd") or os.getcwd())
    except Exception as e:  # the memory index must still arrive
        _log(f"ERROR live {type(e).__name__}: {e}")
    con = index.connect()
    try:
        index.sweep(con)
    except sqlite3.OperationalError as e:  # another process is writing: the index as it is beats no memory at all
        _log(f"ERROR sweep {e}")
    lane = store.lane_for(data.get("cwd"))
    pin_ids = set()
    ctx = search.digest(con, lane, shown=pin_ids)
    bare = _bare_pins(con, pin_ids)
    con.close()
    if vectors.config() and not vectors.alive(vectors.BUDGET):  # so the first prompt of the session already finds it
        vectors.start()
    try:
        if os.path.exists(os.path.join(store.home(), "capture.db")):
            from mememo import capture

            ctx += capture.notice()
    except Exception as e:
        _log(f"ERROR capture {type(e).__name__}: {e}")
    _mark_pins(sid, bare if len(ctx) <= 10000 else [])  # over that the agent sees a preview: nothing was shown
    return ctx, 0


def _capture(name, data):
    try:  # capture must never cost the agent a note, nor a single import while it is off
        if os.path.exists(os.path.join(store.home(), "capture.mode")):
            from mememo import capture

            getattr(capture, name)(data)
    except Exception as e:
        _log(f"ERROR capture {type(e).__name__}: {e}")


def main():
    if os.environ.get("MEMEMO_CAPTURE_CHILD"):  # the capture model's own session
        return
    t, started = time.perf_counter(), time.time()
    data = json.loads(sys.stdin.buffer.read() or b"{}")
    try:
        if binding.yields(data, DEFAULT_HOME):
            return
    except Exception as e:  # not knowing whose memory this is, say nothing rather than the wrong home's notes
        _log(f"ERROR binding {type(e).__name__}: {e}")
        return
    event = data.get("hook_event_name", "")
    ctx, n = "", 0
    if event == "UserPromptSubmit":
        _capture("record_prompt", data)
        if (data.get("prompt") or "").lstrip().startswith("/"):
            return
        ctx, n = _prompt(data)
    elif event == "SessionStart":
        ctx, n = _session_start(data)
    elif event == "Stop":
        try:
            index.sweep()
        except sqlite3.OperationalError as e:
            _log(f"ERROR sweep {e}")
        _capture("on_stop", {**data, "hook_started": started})
    if len(ctx) > 10000:  # Claude Code would show a 2 KB preview of it instead
        _log(f"ERROR {event} context {len(ctx)} chars is over the 10000 the agent shows")
    if ctx:
        out = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": ctx}}
        sys.stdout.buffer.write(json.dumps(out).encode())
    _log(f"{event} hits={n} chars={len(ctx)} ms={(time.perf_counter() - t) * 1000:.0f}")


def _log(line):
    try:
        with open(os.path.join(store.home(), "hook.log"), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError:
        pass


if __name__ == "__main__":
    args = sys.argv[1:]
    while args[:1] in (["--home"], ["--project"]) and (args[0] == "--project" or len(args) > 1):
        if args[0] == "--home":  # hooks and the advertised command are bound to one home
            binding.bind(args[1])
            args = args[2:]
        else:  # installed in a project's settings
            binding.project, args = True, args[1:]
    if args:  # CLI mode: same fast interpreter path the hooks use, no .exe shim
        from mememo import cli

        cli.main(args)
        sys.exit(0)
    try:
        main()
    except BaseException as e:  # never block the agent
        _log(f"ERROR {type(e).__name__}: {e}")
    sys.exit(0)
