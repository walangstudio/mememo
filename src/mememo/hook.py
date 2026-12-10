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
    that are not text say the file holds others, so it is written over."""
    try:
        with open(path, "rb") as f:
            words = f.read().decode("utf-8").split()
    except FileNotFoundError:
        return set(), False
    except (OSError, UnicodeDecodeError) as e:
        _warn(f"ERROR session read {e}")
        return set(), isinstance(e, UnicodeDecodeError)
    pairs = [w.split(":", 1) if ":" in w else ("0", w) for w in words]
    mine = {m for g, m in pairs if g == str(gen)}
    return mine, len(mine) < len(pairs)


def _generation(seen_path):
    """How many clears the session has had: clear n is the file <seen>.clear.<n> (_forget), so a clear takes no lock,
    deletes nothing and is never lost in a write it races. Marks planned under an earlier generation are void.
    None: it cannot be told."""
    n = 0  # ponytail: a stat per clear on every prompt and an empty file per clear, kept like the session files
    while True:
        try:
            os.stat(f"{seen_path}.clear.{n + 1}")
        except FileNotFoundError:
            return n
        except OSError as e:
            _warn(f"ERROR session read {e}")
            return None
        n += 1


def _warn(line):
    print(f"mememo: {line}", file=sys.stderr)
    _log(line)


def _prompt(data):
    lane = store.lane_for(data.get("cwd"))
    con = index.connect(readonly=True)
    plain = []  # what origin/main's pipeline returns here
    hits = search.search(con, data.get("prompt") or "", lane, unknown=True, _main=plain)
    con.close()
    # Said out loud: without it a model guesses, or writes a lookup it cannot run. Not for notes shown earlier.
    block = "" if hits or not search.terms(data.get("prompt") or "") else search.NOTHING
    sid = data.get("session_id") or ""
    # A repeated "what is the latest" must not skip the newest note and answer from the older ones.
    remember = sid and (hits or plain) and not search.is_state(data.get("prompt") or "")
    shown, full = [], []
    if not remember:
        block = block or search.recall_block(hits, shown=shown)
        return "\n".join(filter(None, (_live(data, lane), block))), len(shown)
    seen_path = _seen_file(sid)
    with contextlib.ExitStack() as held:  # prompts of one session run one at a time: read, plan, write
        try:
            os.makedirs(os.path.dirname(seen_path), exist_ok=True)
            held.enter_context(store._locked(seen_path))  # a dead holder's lock is freed by the OS: no stale wait
            locked = True
        except OSError as e:  # recall still goes out; marks are only written under the lock
            _warn(f"ERROR session lock {e}")
            locked = False
        gen = _generation(seen_path)
        locked = locked and gen is not None  # an unknown generation reads nothing and marks nothing
        marks, others = _marks(seen_path, gen) if gen is not None else (set(), False)
        # what main shows here: its own hits it has not returned before in this session, laid out as main lays them out
        base = [h for h in plain if h["id"] not in marks]
        hits = [h for h in hits if "!" + h["id"] not in marks]
        again = {m[1:] for m in marks if m.startswith("~")}  # comes back only when it can now show its body
        block = block or search.recall_block(hits, shown=shown, full=full, base=base, again=again)
        whole = {h["id"] for h in full}
        # main marks every hit it returns; HEAD marks only what the block holds, and how
        new = [h["id"] for h in base] + [("!" if not h["body"] or h["id"] in whole else "~") + h["id"] for h in shown]
        try:
            if locked:  # a file that holds older generations, or bytes that are not text, is written over
                with open(seen_path, "w" if others else "a") as f:
                    f.write("".join(f"{gen}:{m}\n" for m in ([*marks, *new] if others else new)))
        except OSError as e:
            _warn(f"ERROR session write {e}")
    return "\n".join(filter(None, (_live(data, lane), block))), len(shown)


def _live(data, lane):
    try:  # notes must still arrive when the check breaks
        repo = live.wanted(data.get("prompt") or "", lane)
        return live.block(repo) if repo else ""
    except Exception as e:
        _log(f"ERROR live {type(e).__name__}: {e}")
        return ""


def _forget(seen_path):
    """A clear starts a new generation by making one new file (_generation); a prompt that planned before it, and
    writes after it, writes marks of the old generation, which no later prompt reads. The memory index must still
    arrive. Not an append to the session file: on Windows an append is a seek and a write, which a racing write loses.
    """
    try:
        os.makedirs(os.path.dirname(seen_path), exist_ok=True)
        n = _generation(seen_path)
        if n is None:
            return
        while True:
            try:  # two clears at once: each gets its own number
                os.close(os.open(f"{seen_path}.clear.{n + 1}", os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return
            except FileExistsError:
                n += 1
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
    ctx = search.digest(con, store.lane_for(data.get("cwd")))
    con.close()
    if vectors.config() and not vectors.alive(vectors.BUDGET):  # so the first prompt of the session already finds it
        vectors.start()
    try:
        if os.path.exists(os.path.join(store.home(), "capture.db")):
            from mememo import capture

            ctx += capture.notice()
    except Exception as e:
        _log(f"ERROR capture {type(e).__name__}: {e}")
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
